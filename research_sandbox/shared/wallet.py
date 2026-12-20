"""کیف پول کاغذی (Paper Wallet) مستقل برای هر مغز.

- هر کیف پول وضعیت، تاریخچه معاملات و سقف ضرر روزانه‌ی خودش را دارد؛ هیچ وضعیتی بین کیف‌پول‌ها مشترک نیست.
- پیش‌فرض‌ها از configs/research.json می‌آیند: ۱۰۰۰ USDT، اهرم ۵، isolated، ریسک ۱٪ هر معامله، سقف ضرر روزانه ۳٪.
- کارمزد به‌صورت پارامتر ورودی است. مقدار پیش‌فرض کارمزد در این فایل نیست؛ باید از config گرفته شود
  و تا تأیید صرافی «UNVERIFIED» بماند.
- هیچ ارسال سفارش واقعی ندارد. حالت live در این ماژول وجود ندارد.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

MARGIN_MODES = ("isolated", "cross")


class WalletError(ValueError):
    pass


@dataclass(frozen=True)
class WalletConfig:
    name: str
    initial_equity: float
    leverage: float
    margin_mode: str
    max_risk_pct: float
    max_daily_loss_pct: float
    fee_rate: float  # کارمزد هر طرف به‌صورت نسبت، مثلاً 0.0004 = 4 bps (UNVERIFIED تا تأیید صرافی)

    def validate(self) -> "WalletConfig":
        if not self.name:
            raise WalletError("name خالی است")
        if self.initial_equity <= 0:
            raise WalletError("initial_equity باید مثبت باشد")
        if not (0 < self.leverage <= 20):
            raise WalletError("leverage باید بین 0 و 20 باشد")
        if self.margin_mode not in MARGIN_MODES:
            raise WalletError(f"margin_mode نامعتبر: {self.margin_mode}")
        if not (0 < self.max_risk_pct <= 5):
            raise WalletError("max_risk_pct باید بین 0 و 5 باشد")
        if not (0 < self.max_daily_loss_pct <= 100):
            raise WalletError("max_daily_loss_pct نامعتبر است")
        if not (0 <= self.fee_rate < 0.01):
            raise WalletError("fee_rate نامعتبر است")
        return self

    @classmethod
    def from_research_config(cls, name: str, wallet_cfg: dict, fee_rate: float) -> "WalletConfig":
        return cls(
            name=name,
            initial_equity=float(wallet_cfg["initial_equity"]),
            leverage=float(wallet_cfg["leverage"]),
            margin_mode=str(wallet_cfg["margin_mode"]),
            max_risk_pct=float(wallet_cfg["max_risk_per_trade_pct"]),
            max_daily_loss_pct=float(wallet_cfg["max_daily_loss_pct"]),
            fee_rate=float(fee_rate),
        ).validate()


@dataclass
class Position:
    side: str  # "LONG" | "SHORT"
    entry_ts: int
    entry_price: float
    qty: float
    stop: float
    take_profit: float
    entry_idx: int
    open_fee: float


@dataclass
class ClosedTrade:
    side: str
    entry_ts: int
    exit_ts: int
    entry_idx: int
    exit_idx: int
    entry_price: float
    exit_price: float
    qty: float
    gross_pnl: float
    fees: float
    net_pnl: float
    reason: str


def utc_day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, timezone.utc).strftime("%Y-%m-%d")


class PaperWallet:
    def __init__(self, cfg: WalletConfig):
        self.cfg = cfg.validate()
        self.equity = cfg.initial_equity  # realized net equity (after fees)
        self.position: Optional[Position] = None
        self.trades: List[ClosedTrade] = []
        self.rejected: List[str] = []
        self._day: Optional[str] = None
        self._day_start_equity = cfg.initial_equity
        self._equity_curve: List[float] = [cfg.initial_equity]

    # ---------- وضعیت روز ----------
    def _roll_day(self, ts_ms: int) -> None:
        day = utc_day(ts_ms)
        if day != self._day:
            self._day = day
            self._day_start_equity = self.equity

    def daily_loss_pct(self) -> float:
        if self._day_start_equity <= 0:
            return 100.0
        return max(0.0, (self._day_start_equity - self.equity) / self._day_start_equity * 100.0)

    def daily_limit_hit(self) -> bool:
        return self.daily_loss_pct() >= self.cfg.max_daily_loss_pct

    # ---------- باز و بسته کردن ----------
    def can_open(self, ts_ms: int) -> Optional[str]:
        self._roll_day(ts_ms)
        if self.position is not None:
            return "position_open"
        if self.equity <= 0:
            return "equity_depleted"
        if self.daily_limit_hit():
            return "daily_loss_limit"
        return None

    def open(self, ts_ms: int, idx: int, side: str, price: float, stop_dist: float,
             take_profit_r: float = 2.0) -> Optional[Position]:
        """معامله‌ی جدید با حداکثر ریسک max_risk_pct از equity خالص.

        اندازه‌ی پوزیشن از سه قید پایین‌ترین را می‌گیرد: ریسک، اهرم، و توان مارجین (isolated).
        """
        reason = self.can_open(ts_ms)
        if reason:
            self.rejected.append(reason)
            return None
        if side not in ("LONG", "SHORT"):
            raise WalletError("side نامعتبر")
        if price <= 0 or stop_dist <= 0:
            raise WalletError("price و stop_dist باید مثبت باشند")
        risk_amount = self.equity * self.cfg.max_risk_pct / 100.0
        qty_by_risk = risk_amount / stop_dist
        qty_by_lev = (self.equity * self.cfg.leverage) / price
        qty = min(qty_by_risk, qty_by_lev)
        margin = qty * price / self.cfg.leverage
        if margin > self.equity * (1 + 1e-9):  # خطای ممیز شناور روی مرز اهرم
            self.rejected.append("insufficient_margin")
            return None
        open_fee = qty * price * self.cfg.fee_rate
        self.equity -= open_fee
        if side == "LONG":
            stop = price - stop_dist
            tp = price + take_profit_r * stop_dist
        else:
            stop = price + stop_dist
            tp = price - take_profit_r * stop_dist
        self.position = Position(side, ts_ms, price, qty, stop, tp, idx, open_fee)
        return self.position

    def _close(self, ts_ms: int, idx: int, price: float, reason: str) -> ClosedTrade:
        p = self.position
        assert p is not None
        sign = 1.0 if p.side == "LONG" else -1.0
        gross = sign * (price - p.entry_price) * p.qty
        close_fee = p.qty * price * self.cfg.fee_rate
        fees = p.open_fee + close_fee
        net = gross - fees  # خالص واقعی معامله (شامل هر دو کارمزد)
        self.equity += gross - close_fee  # open_fee قبلاً هنگام ورود از equity کم شده است
        t = ClosedTrade(p.side, p.entry_ts, ts_ms, p.entry_idx, idx, p.entry_price, price,
                        p.qty, gross, fees, net, reason)
        self.trades.append(t)
        self.position = None
        self._roll_day(ts_ms)
        self._equity_curve.append(self.equity)
        return t

    def on_bar(self, ts_ms: int, idx: int, o: float, h: float, l: float, c: float,
               horizon_bars: int) -> Optional[ClosedTrade]:
        """بررسی خروج روی کندل بسته‌شده‌ی idx. اگر هر دو سطح (SL و TP) در یک کندل باشند، SL اول فرض می‌شود."""
        self._roll_day(ts_ms)
        p = self.position
        if p is None:
            return None
        if p.side == "LONG":
            if l <= p.stop:
                return self._close(ts_ms, idx, p.stop, "STOP")
            if h >= p.take_profit:
                return self._close(ts_ms, idx, p.take_profit, "TAKE_PROFIT")
        else:
            if h >= p.stop:
                return self._close(ts_ms, idx, p.stop, "STOP")
            if l <= p.take_profit:
                return self._close(ts_ms, idx, p.take_profit, "TAKE_PROFIT")
        if idx - p.entry_idx + 1 >= horizon_bars:
            return self._close(ts_ms, idx, c, "TIME_EXIT")
        return None

    # ---------- گزارش ----------
    def max_drawdown_pct(self) -> float:
        peak = self._equity_curve[0]
        worst = 0.0
        for e in self._equity_curve:
            peak = max(peak, e)
            if peak > 0:
                worst = max(worst, (peak - e) / peak * 100.0)
        return worst

    def summary(self) -> dict:
        wins = [t for t in self.trades if t.net_pnl > 0]
        losses = [t for t in self.trades if t.net_pnl <= 0]
        gross_win = sum(t.net_pnl for t in wins)
        gross_loss = -sum(t.net_pnl for t in losses)
        return {
            "wallet": self.cfg.name,
            "initial_equity": self.cfg.initial_equity,
            "final_equity": round(self.equity, 6),
            "net_pnl": round(self.equity - self.cfg.initial_equity, 6),
            "return_pct": round((self.equity / self.cfg.initial_equity - 1) * 100, 4),
            "trades": len(self.trades),
            "win_rate": round(len(wins) / len(self.trades), 4) if self.trades else None,
            "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
            "fees_total": round(sum(t.fees for t in self.trades), 6),
            "gross_pnl_total": round(sum(t.gross_pnl for t in self.trades), 6),
            "exit_reasons": {r: sum(1 for t in self.trades if t.reason == r)
                             for r in sorted({t.reason for t in self.trades})},
            "exit_reason_net": {r: round(sum(t.net_pnl for t in self.trades if t.reason == r), 6)
                                for r in sorted({t.reason for t in self.trades})},
            "max_drawdown_pct": round(self.max_drawdown_pct(), 4),
            "rejected": {r: self.rejected.count(r) for r in sorted(set(self.rejected))},
            "open_position": self.position is not None,
            "leverage": self.cfg.leverage,
            "margin_mode": self.cfg.margin_mode,
            "risk_pct": self.cfg.max_risk_pct,
            "daily_loss_limit_pct": self.cfg.max_daily_loss_pct,
        }
