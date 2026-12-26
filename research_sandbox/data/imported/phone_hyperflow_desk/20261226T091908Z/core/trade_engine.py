"""PAPER trade simulation, LIVE risk checks, and verified exchange-trade accounting."""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .db import Database
from .flow_brain import spoof_trap_blocks_side, spoof_trap_event_count
from .hyperliquid_stream import SYMBOLS
from .settings import (
    DEFAULT_SETTINGS,
    FEE_RATE_PER_SIDE,
    LIVE_HARD_MAX_DAILY_LOSS_USDT,
    LIVE_HARD_MAX_LEVERAGE,
    LIVE_HARD_MAX_MARGIN_USDT,
    LIVE_HARD_MAX_OPEN_POSITIONS,
    live_unlock_enabled,
    pattern_blocklist_matches,
    symbol_rule_for,
)

FEE_RATE = FEE_RATE_PER_SIDE  # conservative estimate: 3.5 bps per side, applied to notional
BREAK_EVEN_MIN_NET_MARGIN_RETURN = 0.0025  # +0.25% net return on margin
BREAK_EVEN_MIN_PRICE_MOVE = 0.0035  # formal trailing activation at +0.35%
EARLY_BREAK_EVEN_TRIGGER_FRACTION = 0.0020  # protect after a +0.20% favorable price move
EARLY_BREAK_EVEN_LOCK_FRACTION = 0.0002  # +0.02% net buffer after estimated round-trip fees
BREAK_EVEN_PROFIT_BUFFER = float(DEFAULT_SETTINGS["break_even_lock_net_pct"]) / 100.0
TRAIL_DISTANCE_PCT = float(DEFAULT_SETTINGS["trail_distance_pct"]) / 100.0
LOSS_REDUCTION_DELAY_SECONDS = float(DEFAULT_SETTINGS["loss_reduction_sec"])
LOSS_REMAINING_SL_DISTANCE_RATIO = 1.0 - float(DEFAULT_SETTINGS["loss_reduction_factor"]) / 100.0
SYMBOL_COOLDOWN_SECONDS = float(DEFAULT_SETTINGS["cooldown_sec"])
FLOW_REVERSAL_IMBALANCE_5_THRESHOLD = 0.25
FLOW_REVERSAL_IMBALANCE_20_THRESHOLD = 0.10
ALLOWED_SIDES = {"LONG", "SHORT"}


class TradeError(ValueError):
    pass


def _finite(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise TradeError(f"{field} must be a number")
    if not math.isfinite(result):
        raise TradeError(f"{field} must be finite")
    return result


def _contract_base_symbol(value: Any) -> str:
    key = "".join(character for character in str(value or "").upper() if character.isalnum())
    return key[:-4] if key.endswith("USDT") and len(key) > 4 else key


class TradeEngine:
    """Manage PAPER simulation and validate LIVE records after exchange confirmation."""

    def __init__(
        self,
        db: Database,
        starting_balance: float = 10_000.0,
        max_open_positions: int | None = None,
        *,
        git_sha: str = "unknown",
        build_id: str = "unknown",
    ) -> None:
        self.db = db
        self.git_sha = str(git_sha or "unknown")[:128]
        self.build_id = str(build_id or "unknown")[:128]
        self._entry_lock = threading.RLock()
        self.starting_balance = float(db.get_setting("paper_start_balance", starting_balance))
        self.db.set_setting("paper_start_balance", self.starting_balance)
        if max_open_positions is not None:
            self.db.set_setting("max_open_positions", min(50, max(1, int(max_open_positions))))

    def _setting_float(self, key: str) -> float:
        """Read a validated numeric strategy setting, falling back defensively."""
        default = float(DEFAULT_SETTINGS[key])
        value = self.db.get_setting(key, default)
        if isinstance(value, bool):
            return default
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return result if math.isfinite(result) else default

    @property
    def max_open_positions(self) -> int:
        return max(1, int(self.db.get_setting("max_open_positions", DEFAULT_SETTINGS["max_open_positions"])))

    @property
    def auto_enabled(self) -> bool:
        # ``auto_enabled`` is read as a fallback for databases opened without
        # the normal settings migration; the canonical key is persisted below.
        saved = self.db.get_setting("auto_enabled_persist")
        if saved is None:
            saved = self.db.get_setting("auto_enabled", False)
        return bool(saved)

    def fee_rate_per_side(self, mode: str = "PAPER", maker: bool = False) -> float:
        """Return a decimal fee rate; dashboard values are entered in percent."""
        venue = str(self.db.get_setting("execution_venue", "paper")).lower()
        if str(mode).upper() == "LIVE" and venue in {"bitunix", "lbank"}:
            key = "maker_fee_pct" if maker else "taker_fee_pct"
            try:
                value = float(self.db.get_setting(key, 0.02 if maker else 0.06)) / 100.0
            except (TypeError, ValueError, OverflowError):
                value = FEE_RATE
            if math.isfinite(value) and 0.0 <= value <= 0.05:
                return value
        return FEE_RATE

    def entry_fee_rate(self, mode: str = "PAPER", maker: bool = False) -> float:
        """Entry fee rate: maker entries use the passive-side rate.

        PAPER maker entries are simulated with ``entry_maker_fee_pct`` (default
        0.01%, about a third of the taker rate); LIVE venues bill their
        configured ``maker_fee_pct``.
        """
        if not maker:
            return self.fee_rate_per_side(mode)
        venue = str(self.db.get_setting("execution_venue", "paper")).lower()
        if str(mode).upper() == "LIVE" and venue in {"bitunix", "lbank"}:
            return self.fee_rate_per_side(mode, maker=True)
        try:
            value = float(self.db.get_setting(
                "entry_maker_fee_pct", DEFAULT_SETTINGS["entry_maker_fee_pct"]
            )) / 100.0
        except (TypeError, ValueError, OverflowError):
            value = float(DEFAULT_SETTINGS["entry_maker_fee_pct"]) / 100.0
        if math.isfinite(value) and 0.0 <= value <= 0.05:
            return value
        return float(DEFAULT_SETTINGS["entry_maker_fee_pct"]) / 100.0

    @staticmethod
    def trade_entry_fee_rate(trade: dict[str, Any], default: float) -> float:
        """Recovered entry fee rate persisted with the trade at open time."""
        snapshot = trade.get("snapshot")
        if isinstance(snapshot, dict):
            raw = snapshot.get("entry_fee_rate")
            if isinstance(raw, bool) or raw is None:
                return float(default)
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                return float(default)
            if math.isfinite(value) and value >= 0.0:
                return value
        return float(default)

    def daily_loss_status(self, now: float | None = None, mode: str = "PAPER") -> dict[str, Any]:
        timestamp = time.time() if now is None else float(now)
        daily_pnl = self.db.daily_pnl(timestamp, mode=mode)
        if str(mode).upper() == "LIVE":
            try:
                configured = float(self.db.get_setting(
                    "live_max_daily_loss_usdt", LIVE_HARD_MAX_DAILY_LOSS_USDT
                ))
            except (TypeError, ValueError, OverflowError):
                configured = LIVE_HARD_MAX_DAILY_LOSS_USDT
            limit = min(LIVE_HARD_MAX_DAILY_LOSS_USDT, configured)
        else:
            paper_cap = self.db.get_setting("max_daily_loss_usdt_paper")
            legacy_cap = self.db.get_setting("max_daily_loss_usdt")
            if paper_cap is not None:
                limit = float(paper_cap)
            elif legacy_cap is not None:
                limit = float(legacy_cap)
            else:
                limit = float(DEFAULT_SETTINGS.get("max_daily_loss_usdt_paper", 100.0))
        utc_date = datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
        lockout_date = self.db.get_setting("daily_loss_lockout_date")
        threshold_breached = daily_pnl <= -limit
        return {
            "mode": str(mode).upper(),
            "daily_pnl_usdt": daily_pnl,
            "max_daily_loss_usdt": limit,
            "kill_switch_active": threshold_breached or lockout_date == utc_date,
            "threshold_breached": threshold_breached,
            "lockout_date": lockout_date,
            "utc_date": utc_date,
        }

    def enforce_daily_loss_kill_switch(
        self, now: float | None = None, mode: str = "PAPER"
    ) -> dict[str, Any]:
        with self._entry_lock:
            status = self.daily_loss_status(now, mode=mode)
            status["auto_disabled"] = False
            if status["threshold_breached"] and status["lockout_date"] != status["utc_date"]:
                self.db.set_setting("daily_loss_lockout_date", status["utc_date"])
                status["lockout_date"] = status["utc_date"]
                status["kill_switch_active"] = True
            if status["kill_switch_active"] and self.auto_enabled:
                self._set_auto_enabled_locked(False)
                status["auto_disabled"] = True
            return status

    def _ensure_daily_loss_clear(self, mode: str = "PAPER") -> None:
        status = self.enforce_daily_loss_kill_switch(mode=mode)
        if status["kill_switch_active"]:
            raise TradeError(
                f"{str(mode).upper()} daily loss Kill-Switch is active: "
                f"daily P&L {status['daily_pnl_usdt']:.2f} USDT reached the "
                f"-{status['max_daily_loss_usdt']:.2f} USDT limit"
            )

    def set_auto_enabled(self, enabled: bool) -> bool:
        with self._entry_lock:
            return self._set_auto_enabled_locked(enabled)

    def _set_auto_enabled_locked(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        if enabled:
            status = self.enforce_daily_loss_kill_switch()
            if status["kill_switch_active"]:
                raise TradeError(
                    "Daily loss Kill-Switch is active: "
                    f"daily P&L {status['daily_pnl_usdt']:.2f} USDT reached the "
                    f"-{status['max_daily_loss_usdt']:.2f} USDT limit"
                )
        self.db.set_settings({
            "auto_enabled_persist": enabled,
            # Keep the old key in sync for older builds that may still read it.
            "auto_enabled": enabled,
        })
        return enabled

    @staticmethod
    def _price(snapshot: dict[str, Any]) -> float:
        price = _finite(snapshot.get("mark_price") or snapshot.get("mid"), "market price")
        if price <= 0:
            raise TradeError("No positive live market price is available")
        return price

    @staticmethod
    def _paper_execution_price(
        snapshot: dict[str, Any], side: str, *, opening: bool, fallback: float,
        maker: bool = False,
    ) -> tuple[float, bool]:
        """Use a valid executable L2 side; otherwise return the estimated fallback.

        Taker entries cross the spread (buy the ask, sell the bid). Maker
        entries rest on the book edge (buy the bid, sell the ask) and never
        cross a crossed book either.
        """
        normalized_side = str(side).upper()
        if normalized_side not in ALLOWED_SIDES:
            return fallback, False

        def positive_quote(key: str) -> float | None:
            raw = snapshot.get(key)
            if isinstance(raw, bool) or raw is None:
                return None
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                return None
            return value if math.isfinite(value) and value > 0 else None

        bid = positive_quote("best_bid")
        ask = positive_quote("best_ask")
        # A crossed book is not an executable quote; never let one side of an
        # internally inconsistent snapshot masquerade as a fill.
        if bid is not None and ask is not None and bid >= ask:
            return fallback, False

        if opening and maker:
            quote = bid if normalized_side == "LONG" else ask
        elif opening:
            quote = ask if normalized_side == "LONG" else bid
        else:
            quote = bid if normalized_side == "LONG" else ask
        if quote is None:
            return fallback, False
        return quote, True

    @staticmethod
    def _risk_flags(snapshot: dict[str, Any]) -> set[str]:
        raw = snapshot.get("risk_flags") or []
        if isinstance(raw, str):
            flags = {raw.upper()}
        elif isinstance(raw, (list, tuple, set)):
            flags = {str(flag).upper() for flag in raw}
        else:
            flags = set()
        events = snapshot.get("wall_events") or []
        if isinstance(events, list) and any(
            isinstance(event, dict)
            and str(event.get("status", "")).upper() == "SPOOF_TRAP"
            for event in events
        ):
            flags.add("SPOOF_TRAP")
        return flags

    @staticmethod
    def _has_derivatives_context(snapshot: dict[str, Any]) -> bool:
        if snapshot.get("derivatives_context_available") is False:
            return False
        for name in ("funding_rate", "open_interest"):
            value = snapshot.get(name)
            if value is None or isinstance(value, bool):
                return False
            try:
                if not math.isfinite(float(value)):
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
        return True

    @staticmethod
    def _orderbook_alignment_allows(side: str, snapshot: dict[str, Any], threshold: float = 0.10) -> bool:
        def imbalance(name: str) -> float:
            try:
                value = float(snapshot.get(name, 0.0))
            except (TypeError, ValueError, OverflowError):
                return 0.0
            return value if math.isfinite(value) else 0.0

        thr = max(0.0, float(threshold))
        imbalance_5 = imbalance("imbalance_5")
        imbalance_20 = imbalance("imbalance_20")
        if side == "LONG":
            return imbalance_5 > thr or imbalance_20 > thr
        if side == "SHORT":
            return imbalance_5 < -thr or imbalance_20 < -thr
        return False

    @staticmethod
    def _break_even_stop(
        entry: float,
        long_side: bool,
        fee_rate: float = FEE_RATE,
        net_lock_fraction: float = BREAK_EVEN_PROFIT_BUFFER,
        entry_fee_rate: float | None = None,
    ) -> float:
        """Stop price whose net result after both fees reaches the configured lock."""
        fee = float(fee_rate)
        entry_fee = float(fee if entry_fee_rate is None else entry_fee_rate)
        target = float(net_lock_fraction)
        if long_side:
            return entry * (1.0 + entry_fee + target) / (1.0 - fee)
        return entry * (1.0 - entry_fee - target) / (1.0 + fee)

    @staticmethod
    def clamp_leverage_for_risk(leverage: float, whale_attack: bool = False) -> float:
        """Unified leverage hard cap: <= 5x normal, <= 3x during whale attack."""
        cap = 3.0 if whale_attack else 5.0
        return max(1.0, min(cap, float(leverage)))

    @staticmethod
    def enforce_monotonic_stop(old_stop: float, new_stop: float, long_side: bool) -> float:
        """Hard constraint: stop loss may ONLY tighten, never move into greater loss."""
        return max(float(old_stop), float(new_stop)) if long_side else min(float(old_stop), float(new_stop))

    def evaluate_whale_defense(
        self,
        symbol: str,
        current_price: float,
        ts: float,
        close_fraction: float = 1.0,
        rt_fee_pct: float = 0.20,
        safety_margin_pct: float = 0.05,
    ) -> list[dict[str, Any]]:
        """Whale Liquidity Sweep defense check for open trades in TradeEngine.

        Computes net PnL% after 0.20% RT fee + 0.05% safety margin. If >= 0,
        closes paper positions tagged ``EXIT_WHALE_DEFENSE`` (or recommends
        exit for LIVE); if in loss, leaves SL untouched.
        """
        sym = str(symbol or "").upper()
        frac = max(0.5, min(1.0, float(close_fraction)))
        hurdle = float(rt_fee_pct) + float(safety_margin_pct)
        actions: list[dict[str, Any]] = []
        for trade in self.db.get_open_trades(brain_id=self.brain_id):
            if str(trade.get("symbol") or "").upper() != sym:
                continue
            long_side = str(trade.get("side") or "LONG").upper() == "LONG"
            entry = float(trade.get("entry_price") or 0.0)
            if entry <= 0 or current_price <= 0:
                continue
            raw_pct = (
                ((current_price / entry) - 1.0) * 100.0
                if long_side else ((entry / current_price) - 1.0) * 100.0
            )
            net_pct = raw_pct - hurdle
            if net_pct < 0.0:
                actions.append({
                    "trade_id": int(trade["id"]),
                    "symbol": sym,
                    "action": "HOLD_BELOW_BE",
                    "net_pct": round(net_pct, 4),
                })
                continue
            mode = str(trade.get("mode") or "PAPER").upper()
            if mode == "PAPER":
                qty = float(trade["quantity"])
                fee_rate = self.fee_rate_per_side(mode)
                entry_rate = self.trade_entry_fee_rate(trade, fee_rate)
                direction = 1.0 if long_side else -1.0
                gross = (current_price - entry) * qty * direction
                fees = qty * entry * entry_rate + qty * current_price * fee_rate
                net_pnl = gross - fees
                self.db.close_trade(
                    int(trade["id"]), float(current_price), net_pnl, fees,
                    "EXIT_WHALE_DEFENSE", ts=float(ts), exit_price_source="WHALE_DEFENSE",
                    exit_fee_rate=fee_rate, entry_fee_rate=entry_rate,
                )
                self.db.adjust_paper_balance(net_pnl)
                actions.append({
                    "trade_id": int(trade["id"]),
                    "symbol": sym,
                    "action": "EXIT_WHALE_DEFENSE",
                    "fraction": round(frac, 4),
                    "net_pct": round(net_pct, 4),
                    "net_pnl": round(net_pnl, 6),
                })
            else:
                actions.append({
                    "trade_id": int(trade["id"]),
                    "symbol": sym,
                    "action": "EXIT_WHALE_DEFENSE_LIVE_REQUIRED",
                    "fraction": round(frac, 4),
                    "net_pct": round(net_pct, 4),
                })
        return actions

    def _flow_reversal_detected(self, snapshot: dict[str, Any], side: str) -> bool:
        """Require both order-book depths to cross the opposing-flow thresholds."""
        i5_threshold = self._setting_float("flow_reversal_imbalance_5_threshold")
        i20_threshold = self._setting_float("flow_reversal_imbalance_20_threshold")
        try:
            imbalance_5 = float(snapshot.get("imbalance_5"))
            imbalance_20 = float(snapshot.get("imbalance_20"))
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(imbalance_5) or not math.isfinite(imbalance_20):
            return False
        if str(side).upper() == "LONG":
            return (
                imbalance_5 < -i5_threshold
                and imbalance_20 < -i20_threshold
            )
        if str(side).upper() == "SHORT":
            return (
                imbalance_5 > i5_threshold
                and imbalance_20 > i20_threshold
            )
        return False

    @staticmethod
    def _net_return_pct(
        trade: dict[str, Any], exit_price: float, fee_rate: float,
        entry_fee_rate: float | None = None,
    ) -> float:
        """Return net price P&L as percentage points of entry notional."""
        entry = float(trade.get("entry_price") or 0.0)
        quantity = float(trade.get("quantity") or 0.0)
        notional = float(trade.get("notional_usdt") or 0.0)
        side = str(trade.get("side", "")).upper()
        if entry <= 0 or quantity <= 0 or notional <= 0 or side not in ALLOWED_SIDES:
            return 0.0
        direction = 1.0 if side == "LONG" else -1.0
        gross = (float(exit_price) - entry) * quantity * direction
        entry_rate = float(fee_rate if entry_fee_rate is None else entry_fee_rate)
        fees = quantity * entry * entry_rate + quantity * float(exit_price) * float(fee_rate)
        result = (gross - fees) / notional * 100.0
        return result if math.isfinite(result) else 0.0

    def _record_shadow_flow_exit(
        self, trade: dict[str, Any], ts: float, price: float
    ) -> bool:
        mode = str(trade.get("mode", "PAPER")).upper()
        exit_rate = self.fee_rate_per_side(mode)
        return self.db.record_trade_flow_exit(
            int(trade["id"]),
            float(ts),
            float(price),
            self._net_return_pct(
                trade, float(price), exit_rate,
                self.trade_entry_fee_rate(trade, exit_rate),
            ),
        )

    def account_summary(self) -> dict[str, float]:
        realized = self.db.realized_pnl()
        open_trades = self.db.get_open_trades()
        unrealized = sum(float(trade.get("unrealized_pnl") or 0.0) for trade in open_trades)
        used_margin = sum(float(trade.get("margin_usdt") or 0.0) for trade in open_trades)
        balance = self.starting_balance + realized
        equity = balance + unrealized
        total_pnl = realized + unrealized
        return {
            "starting_balance": self.starting_balance,
            "balance": balance,
            "equity": equity,
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "total_pnl": total_pnl,
            "pnl_pct": (total_pnl / self.starting_balance * 100.0) if self.starting_balance else 0.0,
            "used_margin": used_margin,
            "free_margin": max(0.0, balance - used_margin),
        }

    def _validate_order(
        self,
        symbol: str,
        side: str,
        margin_usdt: Any,
        leverage: Any,
        tp_pct: Any,
        sl_pct: Any,
        mode: str,
    ) -> tuple[float, float, float, float]:
        if mode.upper() == "LIVE":
            raise TradeError("LIVE orders must use Runtime's separately guarded Bitunix execution path")
        if mode.upper() != "PAPER":
            raise TradeError("mode must be PAPER; LIVE requires Runtime's separately guarded Bitunix path")
        symbol = str(symbol).upper()
        configured_symbols = self.db.get_setting("watchlist", list(SYMBOLS))
        symbols = tuple(configured_symbols) if isinstance(configured_symbols, list) and configured_symbols else SYMBOLS
        if symbol not in symbols:
            raise TradeError(f"Unsupported symbol; choose one of {', '.join(symbols)}")
        side = str(side).upper()
        if side not in ALLOWED_SIDES:
            raise TradeError("side must be LONG or SHORT")
        margin = _finite(margin_usdt, "margin_usdt")
        lev = _finite(leverage, "leverage")
        tp = _finite(tp_pct, "tp_pct")
        sl = _finite(sl_pct, "sl_pct")
        if margin <= 0 or margin > 1_000_000:
            raise TradeError("margin_usdt must be greater than 0 and at most 1,000,000")
        if lev < 1 or lev > 50:
            raise TradeError("leverage must be between 1x and 50x")
        if tp < 0 or tp > 50 or sl <= 0 or sl > 50:
            raise TradeError("TP% must be 0 (unlimited) or at most 50; SL% must be greater than 0 and at most 50")
        return margin, lev, tp, sl

    def prepare_live_manual(
        self, order: dict[str, Any], exchange_ticker: dict[str, Any]
    ) -> dict[str, Any]:
        """Validate a manually confirmed Bitunix order and compute exchange prices."""
        if not live_unlock_enabled():
            raise TradeError("LIVE is hard-locked; HYPERFLOW_LIVE_UNLOCKED must be true")
        venue = str(self.db.get_setting("execution_venue", "paper")).lower()
        if venue != "bitunix":
            raise TradeError("LIVE orders are supported only on Bitunix; LBank remains read-only")
        symbol = str(order.get("symbol", "")).upper()
        side = str(order.get("side", "")).upper()
        configured_symbols = self.db.get_setting("watchlist", list(SYMBOLS))
        symbols = tuple(configured_symbols) if isinstance(configured_symbols, list) and configured_symbols else SYMBOLS
        if symbol not in symbols:
            raise TradeError("Unsupported symbol; add an active Hyperliquid perpetual first")
        if side not in ALLOWED_SIDES:
            raise TradeError("side must be LONG or SHORT")
        margin = _finite(order.get("margin_usdt"), "margin_usdt")
        leverage = _finite(order.get("leverage"), "leverage")
        tp_pct = _finite(order.get("tp_pct", 0.0), "tp_pct")
        sl_pct = _finite(order.get("sl_pct"), "sl_pct")
        hard_margin = min(
            LIVE_HARD_MAX_MARGIN_USDT,
            _finite(self.db.get_setting("live_max_margin_usdt", LIVE_HARD_MAX_MARGIN_USDT), "live_max_margin_usdt"),
        )
        hard_leverage = min(
            LIVE_HARD_MAX_LEVERAGE,
            _finite(self.db.get_setting("live_max_leverage", LIVE_HARD_MAX_LEVERAGE), "live_max_leverage"),
        )
        if margin <= 0 or margin > hard_margin:
            raise TradeError(f"LIVE margin must be greater than 0 and at most {hard_margin:g} USDT")
        if leverage < 1 or leverage > hard_leverage or not leverage.is_integer():
            raise TradeError(f"LIVE leverage must be a whole number from 1x to {hard_leverage:g}x")
        if tp_pct < 0 or tp_pct > 50 or sl_pct <= 0 or sl_pct > 50:
            raise TradeError("TP% must be 0-50 and SL% must be greater than 0 and at most 50")
        if str(exchange_ticker.get("venue", "")).lower() != venue:
            raise TradeError("LIVE entry requires a fresh price directly from the selected exchange")
        price = self._price(exchange_ticker)
        self._ensure_daily_loss_clear(mode="LIVE")
        live_trades = [trade for trade in self.db.get_open_trades() if str(trade.get("mode")).upper() == "LIVE"]
        if any(trade["symbol"] == symbol for trade in live_trades):
            raise TradeError(f"An open LIVE {symbol} position already exists")
        live_position_limit = min(self.max_open_positions, LIVE_HARD_MAX_OPEN_POSITIONS)
        if len(live_trades) >= live_position_limit:
            raise TradeError(f"Maximum of {live_position_limit} open LIVE positions reached")
        notional = margin * leverage
        fee_rate = self.fee_rate_per_side("LIVE")
        daily = self.daily_loss_status(mode="LIVE")
        estimated_stop_loss = notional * sl_pct / 100.0
        estimated_round_trip_fees = notional * fee_rate * 2.0
        projected_daily_pnl = (
            daily["daily_pnl_usdt"] - estimated_stop_loss - estimated_round_trip_fees
        )
        if projected_daily_pnl <= -daily["max_daily_loss_usdt"]:
            raise TradeError(
                "Planned LIVE stop loss plus estimated fees would reach the hard daily loss limit"
            )
        is_long = side == "LONG"
        tp_enabled = tp_pct > 0
        tp_price = price * (1 + tp_pct / 100.0) if is_long else price * (1 - tp_pct / 100.0)
        sl_price = price * (1 - sl_pct / 100.0) if is_long else price * (1 + sl_pct / 100.0)
        return {
            "symbol": symbol,
            "side": side,
            "margin_usdt": margin,
            "leverage": int(leverage),
            "tp_pct": tp_pct,
            "sl_pct": sl_pct,
            "tp_enabled": tp_enabled,
            "entry_price": price,
            "tp_price": tp_price,
            "sl_price": sl_price,
            "quantity": notional / price,
            "notional_usdt": notional,
            "fee_rate": fee_rate,
            "margin_mode": str(self.db.get_setting("margin_mode", "isolated")),
            "ticker": dict(exchange_ticker),
        }

    def record_live_order(
        self,
        prepared: dict[str, Any],
        exchange_result: dict[str, Any],
        position: dict[str, Any],
        order_detail: dict[str, Any],
        signal_snapshot: dict[str, Any] | None = None,
        signal_id: int | None = None,
    ) -> dict[str, Any]:
        """Persist LIVE only after a filled order and its matching position are read back."""
        if not isinstance(exchange_result, dict) or not exchange_result.get("orderId"):
            raise TradeError("Bitunix did not confirm the order ID; inspect the exchange before retrying")
        if not isinstance(position, dict) or not position.get("positionId"):
            raise TradeError("Bitunix position confirmation is missing; do not retry until you inspect the exchange")
        if not isinstance(order_detail, dict):
            raise TradeError("Bitunix order fill detail is missing; do not retry until you inspect the exchange")
        expected_symbol = _contract_base_symbol(prepared.get("symbol"))
        actual_symbol = _contract_base_symbol(position.get("symbol"))
        detail_symbol = _contract_base_symbol(order_detail.get("symbol"))
        expected_side = "BUY" if str(prepared.get("side", "")).upper() == "LONG" else "SELL"
        position_mode = str(position.get("positionMode") or "").upper()
        expected_position_mode = str(prepared.get("position_mode") or "").upper()
        try:
            fill_price = _finite(position.get("avgOpenPrice"), "exchange average entry price")
            quantity = _finite(position.get("qty"), "exchange position quantity")
            filled_quantity = _finite(order_detail.get("tradeQty"), "confirmed fill quantity")
            planned_quantity = _finite(prepared.get("quantity"), "planned order quantity")
            submitted_quantity = _finite(exchange_result.get("quantity"), "submitted order quantity")
        except TradeError:
            raise
        if (
            str(order_detail.get("status", "")).upper() != "FILLED"
            or str(order_detail.get("orderId")) != str(exchange_result.get("orderId"))
            or str(order_detail.get("clientId") or "") != str(exchange_result.get("clientId") or "")
            or str(order_detail.get("side", "")).upper() != expected_side
            or order_detail.get("reduceOnly") is not False
            or detail_symbol != expected_symbol
            or actual_symbol != expected_symbol
            or str(position.get("side", "")).upper() != str(prepared.get("side", "")).upper()
            or position_mode not in {"ONE_WAY", "HEDGE"}
            or expected_position_mode not in {"ONE_WAY", "HEDGE"}
            or position_mode != expected_position_mode
            or fill_price <= 0 or quantity <= 0 or filled_quantity <= 0
            or planned_quantity <= 0 or submitted_quantity <= 0
            or abs(quantity - filled_quantity) > max(1e-12, abs(filled_quantity) * 1e-8)
            or abs(filled_quantity - submitted_quantity) > max(1e-12, abs(submitted_quantity) * 1e-8)
            or submitted_quantity - planned_quantity > max(1e-12, abs(planned_quantity) * 1e-8)
        ):
            raise TradeError("Bitunix fill detail and position do not exactly match this LIVE order")
        notional = quantity * fill_price
        if not math.isfinite(notional) or notional <= 0:
            raise TradeError("Confirmed Bitunix fill has an invalid notional; manual reconciliation required")
        fee_rate = float(prepared["fee_rate"])
        raw_entry_rate = prepared.get("entry_fee_rate")
        try:
            entry_fee_rate = float(raw_entry_rate) if raw_entry_rate is not None else fee_rate
        except (TypeError, ValueError, OverflowError):
            entry_fee_rate = fee_rate
        if not math.isfinite(entry_fee_rate) or entry_fee_rate < 0.0:
            entry_fee_rate = fee_rate
        is_long = prepared["side"] == "LONG"
        tp_enabled = bool(prepared["tp_enabled"])
        tp_pct = float(prepared["tp_pct"])
        sl_pct = float(prepared["sl_pct"])
        tp_price = fill_price * (1 + tp_pct / 100.0) if is_long else fill_price * (1 - tp_pct / 100.0)
        sl_price = fill_price * (1 - sl_pct / 100.0) if is_long else fill_price * (1 + sl_pct / 100.0)
        actual_leverage = _finite(position.get("leverage"), "confirmed position leverage")
        margin_value = position.get("margin")
        actual_margin = (
            _finite(margin_value, "confirmed position margin")
            if margin_value not in (None, "") else notional / actual_leverage
        )
        effective_margin = notional / actual_leverage
        if not math.isfinite(effective_margin) or effective_margin <= 0:
            raise TradeError("Confirmed Bitunix position has an invalid effective margin; manual reconciliation required")
        if (
            actual_margin > LIVE_HARD_MAX_MARGIN_USDT
            or effective_margin > LIVE_HARD_MAX_MARGIN_USDT
            or actual_leverage > LIVE_HARD_MAX_LEVERAGE
            or actual_leverage != float(prepared["leverage"])
        ):
            raise TradeError("Confirmed Bitunix position exceeds the requested LIVE margin or leverage; manual reconciliation required")
        actual_margin = max(actual_margin, effective_margin)
        now = time.time()
        safe_execution = {
            "venue": "bitunix",
            "exchange_order_id": str(exchange_result["orderId"]),
            "position_id": str(position["positionId"]),
            "client_id": str(exchange_result.get("clientId") or ""),
            "order_status": str(order_detail.get("status", "")).upper(),
            "filled_quantity": quantity,
            "position_mode": str(position.get("positionMode") or "").upper(),
            "ticker": prepared.get("ticker", {}),
            "protective_orders_submitted": bool(tp_enabled or sl_pct > 0),
        }
        snapshot = {
            "execution": safe_execution,
            "signal_snapshot": signal_snapshot or {},
            "git_sha": self.git_sha,
            "build_id": self.build_id,
            "entry_order_type": str(prepared.get("entry_order_type") or "taker"),
            "entry_fee_rate": entry_fee_rate,
        }
        trade_id = self.db.record_trade({
            "symbol": prepared["symbol"], "ts": now, "opened_at": now,
            "side": prepared["side"], "mode": "LIVE",
            "margin_usdt": actual_margin,
            "notional_usdt": notional, "leverage": actual_leverage,
            "quantity": quantity, "entry_price": fill_price, "current_price": fill_price,
            "tp_price": tp_price, "tp_enabled": tp_enabled,
            "sl_price": sl_price, "initial_sl_price": sl_price,
            "peak_price": fill_price, "break_even": False,
            "fees_estimate": notional * (entry_fee_rate + fee_rate),
            "pattern_key": (signal_snapshot or {}).get("prediction", {}).get("pattern_key"),
            "signal_id": signal_id, "snapshot": snapshot,
        })
        trade = self.db.get_trade(trade_id)
        if trade is None:
            raise TradeError("Bitunix accepted the order but the local trade record could not be loaded")
        return trade

    def _open(
        self,
        snapshot: dict[str, Any],
        symbol: str,
        side: str,
        margin: float,
        leverage: float,
        tp_pct: float,
        sl_pct: float,
        mode: str,
        pattern_key: str | None = None,
        signal_id: int | None = None,
        brain_id: str = "v1",
        sl_price: float | None = None,
        tp_price: float | None = None,
    ) -> dict[str, Any]:
        with self._entry_lock:
            return self._open_locked(
                snapshot, symbol, side, margin, leverage, tp_pct, sl_pct,
                mode, pattern_key, signal_id, brain_id, sl_price, tp_price,
            )

    def _open_locked(
        self,
        snapshot: dict[str, Any],
        symbol: str,
        side: str,
        margin: float,
        leverage: float,
        tp_pct: float,
        sl_pct: float,
        mode: str,
        pattern_key: str | None = None,
        signal_id: int | None = None,
        brain_id: str = "v1",
        sl_price_override: float | None = None,
        tp_price_override: float | None = None,
    ) -> dict[str, Any]:
        self._ensure_daily_loss_clear()
        symbol = str(symbol).upper()
        reference_price = self._price(snapshot)
        maker_entry = (
            str(mode).upper() == "AUTO"
            and str(self.db.get_setting("entry_order_type", "maker")).lower() == "maker"
        )
        if str(mode).upper() == "LIVE":
            price = reference_price
        else:
            price, _quote_used = self._paper_execution_price(
                snapshot, side, opening=True, fallback=reference_price,
                maker=maker_entry,
            )
        fee_rate = self.fee_rate_per_side(mode)
        entry_fee_rate = self.entry_fee_rate(mode, maker=maker_entry)
        risk_flags = self._risk_flags(snapshot)
        if "STOP_HUNT" in risk_flags and brain_id == "v1":
            raise TradeError("Entry blocked: STOP_HUNT risk flag; wait for the move and OI conditions to clear")
        if mode.upper() == "AUTO" and brain_id == "v1":
            if spoof_trap_blocks_side(snapshot, side):
                raise TradeError(f"Entry blocked: SPOOF_TRAP on the side opposed to {side}")
            if self._spoof_flood_blocks(snapshot):
                raise TradeError("Entry blocked: SPOOF_TRAP_FLOOD")
            if not self._has_derivatives_context(snapshot):
                raise TradeError("Entry blocked: DERIVATIVES_DATA_MISSING")
            if not getattr(self, "strategy_gates_tag_only", False):
                ob_thr = float(self.db.get_setting("orderbook_alignment_threshold_live", 0.10) or 0.10)
                if not self._orderbook_alignment_allows(side, snapshot, threshold=ob_thr):
                    raise TradeError("Entry blocked: ORDERBOOK_ALIGNMENT")
                gate_reason = self._auto_pattern_gate_reason(snapshot, str(pattern_key or ""))
                if gate_reason is not None:
                    raise TradeError(f"Entry blocked: {gate_reason}")
        now = float(snapshot.get("ts") or time.time())
        limits = self._brain_entry_limits(brain_id, symbol)
        last_closed_at = self.db.last_trade_closed_at(symbol, brain_id=brain_id)
        cooldown_seconds = limits["cooldown_sec"]
        if last_closed_at is not None:
            remaining = cooldown_seconds - (now - last_closed_at)
            if remaining > 0:
                raise TradeError(
                    f"{symbol} entry cooldown active; wait {remaining:.1f}s before re-entry"
                )
        open_trades = self.db.get_open_trades()
        brain_open = [
            trade for trade in open_trades
            if str(trade.get("brain_id") or "v1") == brain_id
        ]
        if any(trade["symbol"] == symbol for trade in brain_open):
            raise TradeError(f"An open {symbol} position already exists; close it before opening another")
        max_daily_trades = limits["max_daily_trades"]
        if max_daily_trades is not None:
            current = datetime.fromtimestamp(now, timezone.utc)
            day_start = current.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            opened_today = self.db.count_trades_opened_since(symbol, day_start, brain_id=brain_id)
            if opened_today >= int(max_daily_trades):
                raise TradeError(
                    f"{symbol} reached its daily entry cap of {int(max_daily_trades)} trades"
                )
        if len(brain_open) >= limits["max_open_positions"]:
            raise TradeError(
                f"Maximum of {limits['max_open_positions']} open paper positions reached"
            )
        account = self.account_summary()
        if margin > account["free_margin"]:
            raise TradeError(f"Insufficient free paper margin (available {account['free_margin']:.2f} USDT)")

        notional = margin * leverage
        daily_status = self.daily_loss_status()
        projected_after_fees = (
            daily_status["daily_pnl_usdt"] - notional * (entry_fee_rate + fee_rate)
        )
        if projected_after_fees <= -daily_status["max_daily_loss_usdt"]:
            raise TradeError(
                "Estimated round-trip fees for this order would reach the daily loss limit"
            )
        quantity = notional / price
        is_long = side == "LONG"
        tp_enabled = tp_pct > 0.0 or tp_price_override is not None
        tp_price = (
            price * (1.0 + tp_pct / 100.0) if is_long
            else price * (1.0 - tp_pct / 100.0)
        ) if tp_pct > 0.0 else price
        if tp_price_override is not None:
            tp_price = float(tp_price_override)
        sl_price = price * (1.0 - sl_pct / 100.0) if is_long else price * (1.0 + sl_pct / 100.0)
        if sl_price_override is not None:
            sl_price = float(sl_price_override)
        if tp_price <= 0 or sl_price <= 0:
            raise TradeError("TP/SL would create a non-positive price")
        if sl_price_override is not None:
            if is_long and sl_price >= price:
                raise TradeError("SL for a LONG entry must sit below the entry price")
            if not is_long and sl_price <= price:
                raise TradeError("SL for a SHORT entry must sit above the entry price")
        trade_snapshot = {
            **snapshot,
            "git_sha": self.git_sha,
            "build_id": self.build_id,
            "entry_order_type": "maker" if maker_entry else "taker",
            "entry_fee_rate": entry_fee_rate,
        }
        trade = {
            "symbol": symbol,
            "ts": now,
            "opened_at": now,
            "side": side,
            "mode": mode,
            "margin_usdt": margin,
            "notional_usdt": notional,
            "leverage": leverage,
            "quantity": quantity,
            "entry_price": price,
            "current_price": price,
            "tp_price": tp_price,
            "tp_enabled": tp_enabled,
            "sl_price": sl_price,
            "initial_sl_price": sl_price,
            "peak_price": price,
            "break_even": False,
            "fees_estimate": notional * (entry_fee_rate + fee_rate),
            "pattern_key": pattern_key,
            "signal_id": signal_id,
            "brain_id": brain_id,
            "snapshot": trade_snapshot,
        }
        trade_id = self.db.record_trade(trade)
        result = self.db.get_trade(trade_id)
        if result is None:
            raise TradeError("Could not load the newly created paper trade")
        return result

    def open_manual(
        self,
        order: dict[str, Any],
        snapshot: dict[str, Any] | None,
        mode: str = "PAPER",
    ) -> dict[str, Any]:
        # The LIVE check happens before looking at market data or persisting anything.
        if str(mode).upper() == "LIVE":
            raise TradeError("LIVE orders must use Runtime's separately guarded Bitunix execution path")
        self._ensure_daily_loss_clear()
        symbol = str(order.get("symbol", "")).upper()
        side = str(order.get("side", "")).upper()
        margin, leverage, tp, sl = self._validate_order(
            symbol, side, order.get("margin_usdt", order.get("size_usdt")),
            order.get("leverage"), order.get("tp_pct"), order.get("sl_pct"), mode,
        )
        if snapshot is None or snapshot.get("symbol") != symbol:
            raise TradeError(f"No live {symbol} price yet; wait for the market feed")
        return self._open(snapshot, symbol, side, margin, leverage, tp, sl, "MANUAL")

    def _auto_pattern_gate_reason(
        self, snapshot: dict[str, Any], pattern_key: str
    ) -> str | None:
        """Settings-driven pattern gates shared by AUTO entry checks."""
        key = str(pattern_key or "")
        if not key:
            return None
        if self.db.is_pattern_blocked(key):
            return "PATTERN_MANUALLY_BLOCKED"
        if pattern_blocklist_matches(self.db.get_setting("pattern_blocklist", ""), key):
            return "PATTERN_BLOCKLIST_BLOCKED"
        rules = symbol_rule_for(
            self.db.get_setting("symbol_rules", {}), str(snapshot.get("symbol", ""))
        )
        allow = [str(entry) for entry in (rules.get("pattern_allow") or [])]
        deny = [str(entry) for entry in (rules.get("pattern_deny") or [])]
        if any(key.startswith(prefix) for prefix in deny):
            return "SYMBOL_PATTERN_RULE"
        if allow and not any(key.startswith(prefix) for prefix in allow):
            return "SYMBOL_PATTERN_RULE"
        if self.db.pattern_entry_block_reason(key) is not None:
            return "NEGATIVE_PATTERN_BLOCKED"
        rolling_floor = self._setting_float("min_pattern_recent_win_rate_pct")
        rolling_window = int(self._setting_float("pattern_recent_window"))
        if rolling_floor > 0 and rolling_window > 0:
            win_rate, _samples = self.db.pattern_recent_win_rate(key, rolling_window)
            if win_rate is not None and win_rate < rolling_floor:
                return "PATTERN_RECENT_WIN_RATE"
        return None

    def _spoof_flood_blocks(self, snapshot: dict[str, Any]) -> bool:
        """True when SPOOF_TRAP wall events flood the configured window."""
        flood_count = int(self._setting_float("spoof_trap_event_block_count"))
        if flood_count <= 0:
            return False
        window_seconds = self._setting_float("spoof_trap_event_window_sec")
        return spoof_trap_event_count(snapshot, window_seconds) >= flood_count

    def _fingerprint_block_reason(self, signal_id: int) -> str | None:
        """دلیل مسدودی fingerprint سیگنال اگر در fingerprint_blocklist باشد."""
        from .pattern_fingerprint import matches_blocklist

        blocklist = self.db.get_setting("fingerprint_blocklist", "")
        if not blocklist:
            return None
        signal = self.db.get_signal(int(signal_id))
        if signal is None:
            return None
        fingerprint = str(signal.get("fingerprint", ""))
        if fingerprint and matches_blocklist(blocklist, fingerprint):
            return "FINGERPRINT_BLOCKED"
        return None

    def maybe_auto_open(
        self,
        snapshot: dict[str, Any],
        prediction: dict[str, Any],
        signal_id: int | None,
        brain_id: str = "v1",
        sl_price: float | None = None,
        tp_price: float | None = None,
    ) -> dict[str, Any] | None:
        brain_id = str(brain_id or "v1").lower()
        if self.enforce_daily_loss_kill_switch()["kill_switch_active"]:
            return None
        if not self.auto_enabled or signal_id is None:
            return None
        # ==== گِیت fingerprint: زیرالگوهای مسدودشده از داشبورد نظارتی ====
        # اگر اثر انگشت این سیگنال در fingerprint_blocklist باشد (دقیق یا
        # خانواده با *)، ورود برای همه مغزها مسدود و دلیلش ثبت می‌شود.
        fp_reason = self._fingerprint_block_reason(signal_id)
        if fp_reason is not None:
            prediction["entry_blocked"] = True
            prediction["block_reason"] = fp_reason
            return None
        if brain_id != "v1":
            return self._maybe_brain_auto_open(
                snapshot, prediction, signal_id, brain_id, sl_price, tp_price
            )
        prediction_risks = self._risk_flags(prediction)
        snapshot_risks = self._risk_flags(snapshot)
        if prediction.get("entry_blocked") or "STOP_HUNT" in (prediction_risks | snapshot_risks):
            return None
        side = str(prediction.get("side", "NEUTRAL")).upper()
        if side not in ALLOWED_SIDES:
            return None
        if (
            spoof_trap_blocks_side(snapshot, side)
            or spoof_trap_blocks_side(prediction, side)
        ):
            return None
        key = str(prediction.get("pattern_key", ""))
        if not getattr(self, "strategy_gates_tag_only", False):
            if self._auto_pattern_gate_reason(snapshot, key) is not None:
                return None
        if self._spoof_flood_blocks(snapshot):
            return None
        try:
            entry_snapshot = {**snapshot, "prediction": prediction, "signal_id": signal_id}
            sizing = self.db.get_settings(
                ("margin_usdt", "leverage", "tp_pct", "sl_pct"),
                {"margin_usdt": 100.0, "leverage": 3.0, "tp_pct": 1.00, "sl_pct": 0.30},
            )
            symbol = str(snapshot["symbol"]).upper()
            symbol_rules = symbol_rule_for(self.db.get_setting("symbol_rules", {}), symbol)
            sl_pct = float(symbol_rules.get("sl_pct", sizing["sl_pct"]))
            return self._open(
                snapshot=entry_snapshot,
                symbol=symbol,
                side=side,
                margin=float(sizing["margin_usdt"]),
                leverage=float(sizing["leverage"]),
                tp_pct=float(sizing["tp_pct"]),
                sl_pct=sl_pct,
                mode="AUTO",
                pattern_key=key,
                signal_id=signal_id,
            )
        except TradeError:
            # A rejected auto-entry (existing position, margin, etc.) is normal
            # and must not stop polling other markets.
            return None

    def _brain_entry_limits(self, brain_id: str, symbol: str) -> dict[str, Any]:
        """Cooldown / daily-cap / open-cap for one brain portfolio (per-brain)."""
        if brain_id == "v1":
            symbol_rules = symbol_rule_for(self.db.get_setting("symbol_rules", {}), symbol)
            return {
                "cooldown_sec": float(
                    symbol_rules.get("cooldown_sec", self._setting_float("cooldown_sec"))
                ),
                "max_daily_trades": symbol_rules.get("max_daily_trades"),
                "max_open_positions": self.max_open_positions,
            }
        if brain_id == "ens":
            return {
                "cooldown_sec": self._setting_float("ensemble_cooldown_sec"),
                "max_daily_trades": int(
                    self.db.get_setting("ensemble_max_daily_trades", DEFAULT_SETTINGS["ensemble_max_daily_trades"])
                ),
                "max_open_positions": max(1, int(self.db.get_setting(
                    "v2_max_open_positions", DEFAULT_SETTINGS["v2_max_open_positions"]
                ))),
            }
        return {
            "cooldown_sec": self._setting_float("v2_cooldown_sec"),
            "max_daily_trades": int(
                self.db.get_setting("v2_max_daily_trades", DEFAULT_SETTINGS["v2_max_daily_trades"])
            ),
            "max_open_positions": max(1, int(self.db.get_setting(
                "v2_max_open_positions", DEFAULT_SETTINGS["v2_max_open_positions"]
            ))),
        }

    def _maybe_brain_auto_open(
        self,
        snapshot: dict[str, Any],
        prediction: dict[str, Any],
        signal_id: int | None,
        brain_id: str,
        sl_price: float | None,
        tp_price: float | None,
    ) -> dict[str, Any] | None:
        """Entry path for the Brain_V2 / ensemble portfolios (own gates)."""
        if prediction.get("entry_blocked"):
            return None
        side = str(prediction.get("side", "NEUTRAL")).upper()
        if side not in ALLOWED_SIDES:
            return None
        if sl_price is None:
            sl_override = prediction.get("sl_price")
        else:
            sl_override = sl_price
        if tp_price is None:
            tp_override = prediction.get("tp_price")
        else:
            tp_override = tp_price
        try:
            entry_snapshot = {**snapshot, "prediction": prediction, "signal_id": signal_id}
            sizing = self.db.get_settings(
                ("margin_usdt", "leverage", "tp_pct", "sl_pct"),
                {"margin_usdt": 100.0, "leverage": 3.0, "tp_pct": 1.00, "sl_pct": 0.30},
            )
            return self._open(
                snapshot=entry_snapshot,
                symbol=str(snapshot["symbol"]).upper(),
                side=side,
                margin=float(sizing["margin_usdt"]),
                leverage=float(sizing["leverage"]),
                tp_pct=float(sizing["tp_pct"]),
                sl_pct=float(sizing["sl_pct"]),
                mode="AUTO",
                pattern_key=str(prediction.get("pattern_key", "")),
                signal_id=signal_id,
                brain_id=brain_id,
                sl_price=float(sl_override) if sl_override is not None else None,
                tp_price=float(tp_override) if tp_override is not None else None,
            )
        except (TradeError, TypeError, ValueError):
            return None

    def on_tick(
        self,
        snapshot: dict[str, Any],
        mode_filter: str | None = "PAPER",
        close_callback: Callable[[dict[str, Any], str], dict[str, Any] | None] | None = None,
        stop_update_callback: Callable[[dict[str, Any], float, bool], Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Manage marks/stops; LIVE closes require a successful exchange callback."""
        symbol = str(snapshot.get("symbol", "")).upper()
        try:
            reference_price = self._price(snapshot)
        except TradeError:
            return []
        try:
            tick_ts = float(snapshot.get("ts") or time.time())
        except (TypeError, ValueError, OverflowError):
            tick_ts = time.time()
        if not math.isfinite(tick_ts):
            tick_ts = time.time()

        net_lock_fraction = self._setting_float("break_even_lock_net_pct") / 100.0
        trail_distance_fraction = self._setting_float("trail_distance_pct") / 100.0
        loss_reduction_delay = self._setting_float("loss_reduction_sec")
        max_hold_seconds = self._setting_float("max_hold_minutes") * 60.0
        remaining_sl_ratio = max(
            0.0, min(1.0, 1.0 - self._setting_float("loss_reduction_factor") / 100.0)
        )
        closed: list[dict[str, Any]] = []
        selected_mode = str(mode_filter or "PAPER").upper()
        exit_mode = str(self.db.get_setting("exit_mode", "hybrid")).strip().lower()
        if exit_mode not in {"hybrid", "price_trail", "flow_reversal"}:
            exit_mode = "hybrid"

        # Continue shadow evaluation after a price/manual/venue close so each
        # activated trade can still record its first hypothetical flow exit.
        if self._flow_reversal_detected(snapshot, "LONG") or self._flow_reversal_detected(snapshot, "SHORT"):
            for shadow_trade in self.db.get_pending_flow_exit_trades(symbol, status="CLOSED"):
                shadow_side = str(shadow_trade.get("side", "")).upper()
                if not self._flow_reversal_detected(snapshot, shadow_side):
                    continue
                shadow_mode = str(shadow_trade.get("mode", "PAPER")).upper()
                if shadow_mode == "LIVE":
                    shadow_price = reference_price
                else:
                    shadow_price, _ = self._paper_execution_price(
                        snapshot, shadow_side, opening=False, fallback=reference_price
                    )
                self._record_shadow_flow_exit(shadow_trade, tick_ts, shadow_price)

        for trade in self.db.get_open_trades(symbol):
            trade_mode = str(trade.get("mode", "")).upper()
            if selected_mode == "LIVE" and trade_mode != "LIVE":
                continue
            if selected_mode != "LIVE" and trade_mode == "LIVE":
                continue
            long_side = trade["side"] == "LONG"
            if trade_mode == "LIVE":
                execution_price = reference_price
                execution_quote_used = False
                execution_price_source = "ESTIMATED_MARK_PRICE"
            else:
                execution_price, execution_quote_used = self._paper_execution_price(
                    snapshot, trade["side"], opening=False, fallback=reference_price
                )
                execution_price_source = (
                    ("BEST_BID" if long_side else "BEST_ASK")
                    if execution_quote_used else "MARK_OR_MID_ESTIMATE"
                )
            fee_rate = self.fee_rate_per_side(trade_mode)
            entry_rate = self.trade_entry_fee_rate(trade, fee_rate)
            direction = 1.0 if long_side else -1.0
            entry = float(trade["entry_price"])
            quantity = float(trade["quantity"])
            margin = float(trade["margin_usdt"])
            old_stop = float(trade["sl_price"])
            initial_stop = float(trade["initial_sl_price"])
            old_peak = float(trade["peak_price"])
            best = max(old_peak, execution_price) if long_side else min(old_peak, execution_price)
            is_break_even = bool(trade["break_even"])
            tp_was_enabled = bool(trade.get("tp_enabled", True))
            tp_enabled = tp_was_enabled
            tp_value = trade.get("tp_price")
            tp = float(tp_value) if tp_value is not None else 0.0
            # Preserve a TP that was armed when this tick arrived. Trail
            # activation may disable it for later ticks, but must not cancel a
            # target already crossed by this tick's executable price.
            tp_hit = (
                tp_was_enabled and tp > 0
                and (execution_price >= tp if long_side else execution_price <= tp)
            )
            stop = old_stop
            opened_at = float(trade.get("opened_at") or trade.get("ts") or tick_ts)
            trade_age = max(0.0, tick_ts - opened_at)
            full_break_even_stop = self._break_even_stop(
                entry, long_side, fee_rate, net_lock_fraction,
                entry_fee_rate=entry_rate,
            )
            early_break_even_stop = self._break_even_stop(
                entry, long_side, fee_rate, EARLY_BREAK_EVEN_LOCK_FRACTION,
                entry_fee_rate=entry_rate,
            )

            favorable_move = (best - entry) / entry if long_side else (entry - best) / entry
            gross_at_best = (best - entry) * quantity * direction
            fees_at_best = quantity * entry * entry_rate + quantity * best * fee_rate
            net_profit_at_best = gross_at_best - fees_at_best
            net_margin_return = net_profit_at_best / margin if margin > 0 else 0.0
            trail_start_pct = float(self.db.get_setting("trail_start_pct", 0.35)) / 100.0
            activation_ready = (
                favorable_move + 1e-12 >= trail_start_pct
                and net_margin_return + 1e-12 >= BREAK_EVEN_MIN_NET_MARGIN_RETURN
            )
            trail_was_active = trade.get("trail_activated_at") is not None
            trailing_active = trail_was_active or activation_ready
            early_break_even_ready = (
                favorable_move + 1e-12 >= EARLY_BREAK_EVEN_TRIGGER_FRACTION
            )

            if trailing_active:
                is_break_even = True
                if not tp_hit:
                    tp_enabled = False
            elif early_break_even_ready:
                # Protect at fee-adjusted break-even without starting the trail
                # or disabling TP before the configured +0.35% activation gate.
                is_break_even = True
            elif is_break_even:
                # Clear a stale legacy BE flag without loosening the already
                # registered stop. A missing qualifying peak is not permission
                # to move risk back toward the original, wider stop.
                is_break_even = False
                stop = max(stop, initial_stop) if long_side else min(stop, initial_stop)

            break_even_floor_stop = (
                full_break_even_stop if trailing_active else early_break_even_stop
            )
            if is_break_even:
                if long_side:
                    stop = max(stop, break_even_floor_stop)
                else:
                    stop = min(stop, break_even_floor_stop)
                if trailing_active and exit_mode != "flow_reversal":
                    trail_stop = (
                        best * (1.0 - trail_distance_fraction)
                        if long_side else best * (1.0 + trail_distance_fraction)
                    )
                    if long_side:
                        stop = max(stop, trail_stop)
                    else:
                        stop = min(stop, trail_stop)
            else:
                if trade_age >= loss_reduction_delay and net_profit_at_best <= 0.0:
                    initial_distance = abs(entry - initial_stop)
                    remaining_distance = initial_distance * remaining_sl_ratio
                    reduced_stop = entry - remaining_distance if long_side else entry + remaining_distance
                    stop = max(stop, reduced_stop) if long_side else min(stop, reduced_stop)

            # 6.5h funding-avoidance management phase: tighten SL to break-even if in profit
            if trade_age >= 6.5 * 3600.0:
                fav_pct = (
                    ((execution_price / entry) - 1.0) * 100.0
                    if long_side else ((entry / execution_price) - 1.0) * 100.0
                )
                if fav_pct >= 0.25:
                    be_guard = entry * (1.0 + 0.0025) if long_side else entry * (1.0 - 0.0025)
                    stop = self.enforce_monotonic_stop(stop, be_guard, long_side)

            # Hard constraint: SL may NEVER move backward toward greater loss
            stop = self.enforce_monotonic_stop(old_stop, stop, long_side)

            fee_estimate = quantity * entry * entry_rate + quantity * execution_price * fee_rate
            gross_unrealized = (execution_price - entry) * quantity * direction
            unrealized = gross_unrealized - fee_estimate
            self.db.update_trade_mark(
                int(trade["id"]), execution_price, stop, best, is_break_even, tp_enabled,
                unrealized, fee_estimate,
                trail_activated_at=tick_ts if activation_ready else None,
                trail_activation_price=best if activation_ready else None,
            )
            if trade_mode == "LIVE" and stop_update_callback is not None:
                epsilon = max(1e-12, abs(entry) * 1e-12)
                protection_changed = (
                    abs(stop - old_stop) > epsilon
                    or tp_enabled != bool(trade.get("tp_enabled", True))
                )
                if protection_changed:
                    try:
                        stop_update_callback(trade, stop, tp_enabled)
                    except Exception:
                        # Local management remains active; Runtime records the
                        # exchange-protection sync error and continues polling.
                        pass

            stop_hit = execution_price <= stop if long_side else execution_price >= stop
            flow_reversal_signal = (
                trailing_active and self._flow_reversal_detected(snapshot, trade["side"])
            )
            reason: str | None = None
            # A price stop already crossed remains authoritative; otherwise the
            # hybrid/flow mode exits immediately on the first opposing-flow tick.
            if stop_hit:
                if is_break_even:
                    trail_epsilon = entry * 1e-12
                    trail_is_active = trailing_active and (
                        stop > break_even_floor_stop + trail_epsilon
                        if long_side else stop < break_even_floor_stop - trail_epsilon
                    )
                    reason = "TRAILING_STOP" if trail_is_active else "BREAK_EVEN_STOP"
                else:
                    loss_reduced = (
                        stop > initial_stop + entry * 1e-12
                        if long_side else stop < initial_stop - entry * 1e-12
                    )
                    reason = "LOSS_REDUCTION_SL" if loss_reduced else "INITIAL_SL"
            elif flow_reversal_signal and exit_mode in {"hybrid", "flow_reversal"}:
                reason = "FLOW_REVERSAL_EXIT"
            elif tp_hit:
                reason = "TAKE_PROFIT"
            elif (
                (max_hold_seconds > 0.0 and not trailing_active and trade_age >= min(max_hold_seconds, 8.0 * 3600.0))
                or trade_age >= 8.0 * 3600.0
            ):
                # Hard cap 8h (funding avoidance) + configured scalp max_hold_minutes.
                reason = "MAX_HOLD_TIMEOUT"
            if reason:
                is_live = trade_mode == "LIVE"
                close_result: dict[str, Any] | None = None
                if is_live:
                    # Never mark a LIVE position closed locally until the
                    # exchange acknowledges a reducing order.
                    if close_callback is None:
                        if flow_reversal_signal:
                            self._record_shadow_flow_exit(trade, tick_ts, execution_price)
                        continue
                    try:
                        close_result = close_callback(trade, reason)
                    except Exception:
                        close_result = None
                    if (
                        not isinstance(close_result, dict)
                        or not (close_result.get("confirmed") or close_result.get("orderId"))
                    ):
                        if flow_reversal_signal:
                            self._record_shadow_flow_exit(trade, tick_ts, execution_price)
                        continue
                    average_fill_key = next((
                        key for key in ("avgPrice", "avg_price")
                        if close_result.get(key) not in (None, "")
                    ), None)
                    raw_exit_price = (
                        close_result.get(average_fill_key)
                        if average_fill_key is not None
                        else close_result.get("price") or execution_price
                    )
                    try:
                        exit_price = float(raw_exit_price)
                    except (TypeError, ValueError, OverflowError):
                        exit_price = execution_price
                        average_fill_key = None
                    if not math.isfinite(exit_price) or exit_price <= 0:
                        exit_price = execution_price
                        average_fill_key = None
                    exit_price_estimated = (
                        average_fill_key is None or bool(close_result.get("already_closed"))
                    )
                    exit_price_source = (
                        "ESTIMATED_MARK_PRICE"
                        if exit_price_estimated else "EXCHANGE_AVERAGE_FILL"
                    )
                else:
                    # Stops are marketable exits: a gap fills at the current
                    # executable side, with no synthetic slippage cap or BE floor.
                    # Missing/crossed quotes fall back to mark/mid and are
                    # persisted explicitly as estimates.
                    exit_price = execution_price
                    exit_price_estimated = not execution_quote_used
                    exit_price_source = execution_price_source
                exit_fees = quantity * entry * entry_rate + quantity * exit_price * fee_rate
                signed_gross = (exit_price - entry) * quantity * direction
                realized = signed_gross - exit_fees
                result = self.db.close_trade(
                    int(trade["id"]), exit_price, realized, reason, tick_ts,
                    fees_final=exit_fees,
                    exit_price_estimated=exit_price_estimated,
                    exit_price_source=exit_price_source,
                )
                if flow_reversal_signal:
                    shadow_price = (
                        exit_price
                        if reason == "FLOW_REVERSAL_EXIT" and result and result["status"] == "CLOSED"
                        else execution_price
                    )
                    self._record_shadow_flow_exit(trade, tick_ts, shadow_price)
                    result = self.db.get_trade(int(trade["id"]))
                if result:
                    closed.append(result)
            elif flow_reversal_signal:
                # In price_trail mode this is a counterfactual shadow exit;
                # the live position remains governed only by its price stop.
                self._record_shadow_flow_exit(trade, tick_ts, execution_price)
        return closed

    def close_one(
        self,
        trade_id: int,
        snapshot: dict[str, Any] | None = None,
        reason: str = "MANUAL_CLOSE",
    ) -> dict[str, Any]:
        trade = self.db.get_trade(trade_id)
        if trade is None or trade["status"] != "OPEN":
            raise TradeError("Open trade not found")
        if str(trade.get("mode", "")).upper() == "LIVE":
            raise TradeError("LIVE positions must be closed by the exchange adapter")
        if snapshot:
            reference_price = self._price(snapshot)
            price, quote_used = self._paper_execution_price(
                snapshot, trade["side"], opening=False, fallback=reference_price
            )
            exit_price_estimated = not quote_used
            exit_price_source = (
                ("BEST_BID" if trade["side"] == "LONG" else "BEST_ASK")
                if quote_used else "MARK_OR_MID_ESTIMATE"
            )
        else:
            price = float(trade["current_price"])
            exit_price_estimated = True
            exit_price_source = "LAST_MARK_ESTIMATE"
        long_side = trade["side"] == "LONG"
        gross = (price - float(trade["entry_price"])) * float(trade["quantity"])
        if not long_side:
            gross = -gross
        fee_rate = self.fee_rate_per_side(str(trade.get("mode", "PAPER")))
        entry_rate = self.trade_entry_fee_rate(trade, fee_rate)
        fees = float(trade["quantity"]) * (
            float(trade["entry_price"]) * entry_rate + price * fee_rate
        )
        result = self.db.close_trade(
            trade_id, price, gross - fees, reason, time.time(),
            fees_final=fees,
            exit_price_estimated=exit_price_estimated,
            exit_price_source=exit_price_source,
        )
        if result is None:
            raise TradeError("Trade could not be closed")
        return result

    def close_live_trade_after_ack(
        self, trade_id: int, exchange_result: dict[str, Any], reason: str = "MANUAL_CLOSE"
    ) -> dict[str, Any]:
        trade = self.db.get_trade(trade_id)
        if trade is None or trade["status"] != "OPEN" or str(trade.get("mode", "")).upper() != "LIVE":
            raise TradeError("Open LIVE trade not found")
        if not isinstance(exchange_result, dict) or not (
            exchange_result.get("confirmed") or exchange_result.get("orderId")
        ):
            raise TradeError("Exchange did not acknowledge the reducing order")
        average_fill_key = next((
            key for key in ("avgPrice", "avg_price")
            if exchange_result.get(key) not in (None, "")
        ), None)
        raw_price = (
            exchange_result.get(average_fill_key)
            if average_fill_key is not None
            else exchange_result.get("price") or trade["current_price"]
        )
        try:
            price = float(raw_price)
        except (TypeError, ValueError, OverflowError):
            price = float(trade["current_price"])
            average_fill_key = None
        if not math.isfinite(price) or price <= 0:
            price = float(trade["current_price"])
            average_fill_key = None
        exit_price_estimated = (
            average_fill_key is None or bool(exchange_result.get("already_closed"))
        )
        exit_price_source = (
            "ESTIMATED_MARK_PRICE" if exit_price_estimated else "EXCHANGE_AVERAGE_FILL"
        )
        direction = 1.0 if trade["side"] == "LONG" else -1.0
        gross = (price - float(trade["entry_price"])) * float(trade["quantity"]) * direction
        fee_rate = self.fee_rate_per_side("LIVE")
        entry_rate = self.trade_entry_fee_rate(trade, fee_rate)
        fees = float(trade["quantity"]) * (
            float(trade["entry_price"]) * entry_rate + price * fee_rate
        )
        result = self.db.close_trade(
            trade_id, price, gross - fees, reason, time.time(),
            fees_final=fees,
            exit_price_estimated=exit_price_estimated,
            exit_price_source=exit_price_source,
        )
        if result is None:
            raise TradeError("Exchange close was acknowledged but local close record failed")
        return result

    def close_all(self, latest: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        closed = []
        for trade in self.db.get_open_trades():
            if str(trade.get("mode", "")).upper() == "LIVE":
                continue
            snapshot = latest.get(trade["symbol"])
            try:
                closed.append(self.close_one(int(trade["id"]), snapshot, "CLOSE_ALL"))
            except TradeError:
                # Fall back to the last simulated mark if no current tick exists.
                closed.append(self.close_one(int(trade["id"]), None, "CLOSE_ALL_LAST_MARK"))
        return closed
