"""ROLL_3F_STRUCT — Isolated PAPER / SHADOW Engine with Dynamic Exit & Symbol Split.

Architecture (PM decision, 2026-12):
  * research_symbols = ("BTC", "ETH", "SOL")  — ALL tracked for research & training
  * live_symbols     = ("ETH", "SOL")         — ONLY these are eligible for PAPER/LIVE execution
  * BTC stays strictly in RESEARCH_SHADOW mode (never executed in PAPER/LIVE wallets).
  * applied_to_live  = False                  — HARD LOCK; never touches live DB or live orders.

Signal (strictly causal, 7-day rolling z-score over 4h-smoothed components):
  score = (-rz(funding_ma4h) - rz(basis_hl_minus_bx_ma4h) - rz(taker_open_imb_4h)) / 3
  * Entry LONG  when score >= +entry_thr  (default +0.80)
  * Entry SHORT when score <= -entry_thr  (default -0.80)

Dynamic 3-condition Exit (whichever fires FIRST closes the position):
  a) SCORE_REVERSAL : after min_hold_sec, close when score reverses past rev_thr
                      (LONG: score <= rev_thr; SHORT: score >= -rev_thr; default 0.0)
  b) MAX_DD_STOP    : catastrophe intrabar drawdown stop (optional; default 4.0% from entry)
                      — wide enough to avoid 2% noise stop-outs while capping tail risk.
  c) TIME_CAP       : hard fallback max hold (default 48h = 172,800s).

Data isolation:
  Uses its own SQLite file (e.g. data/shadow/roll3f_shadow.sqlite3).
  Never writes to hyperflow.sqlite3 or any live wallet.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

APPLIED_TO_LIVE = False  # Hard safety lock — do NOT flip until forward PAPER proves edge.

DEFAULT_RESEARCH_SYMBOLS: tuple[str, ...] = ("BTC", "ETH", "SOL")
DEFAULT_LIVE_SYMBOLS: tuple[str, ...] = ("ETH", "SOL")

EXIT_SCORE_REVERSAL = "SCORE_REVERSAL"
EXIT_MAX_DD_STOP = "MAX_DD_STOP"
EXIT_TIME_CAP = "TIME_CAP"
EXIT_FUNDING_AVOID = "FUNDING_AVOID"
EXIT_FUNDING_HARVEST = "FUNDING_HARVEST"

VALID_FUNDING_MODES: tuple[str, ...] = ("A_BASE", "B_AVOID", "C_HARVEST", "D_HYBRID")


@dataclass
class Roll3FShadowConfig:
    research_symbols: tuple[str, ...] = DEFAULT_RESEARCH_SYMBOLS
    live_symbols: tuple[str, ...] = DEFAULT_LIVE_SYMBOLS
    rolling_window_15m: int = 672          # 7 days of 15m bars (causal)
    smooth_bars_15m: int = 16              # 4h smoothing window
    entry_thr: float = 0.80
    rev_thr: float | None = 0.0            # (a) score reversal exit threshold
    max_dd_pct: float | None = 4.0         # (b) fallback fixed stop if sl_vol_k is None
    sl_vol_k: float | None = 3.0           # (b-preferred) universal volatility-scaled stop: k * causal 12h 1-sigma
    sl_vol_floor_pct: float = 2.0          # min catastrophe stop (%)
    sl_vol_cap_pct: float = 10.0           # max catastrophe stop (%)
    vol_lookback_15m: int = 96             # 24h window of 15m returns to estimate 12h 1-sigma
    dd_mode: str = "entry_sl"              # "entry_sl" | "floating_peak"
    funding_mode: str = "D_HYBRID"         # default winner per PM rule: "A_BASE" | "B_AVOID" | "C_HARVEST" | "D_HYBRID"
    funding_cycle_sec: float = 28800.0     # Bitunix 8h funding settlements: 00:00, 08:00, 16:00 UTC
    funding_avoid_lead_sec: float = 900.0  # exit 15m before settlement when paying funding
    funding_harvest_grace_sec: float = 3600.0  # hold through reversal if settlement is <= 1h away & collecting
    time_cap_sec: float = 12.0 * 3600.0    # (c) base 12h cap (extended up to harvest_cap_sec when harvesting)
    harvest_cap_sec: float = 24.0 * 3600.0 # max cap while waiting to harvest next 8h funding
    min_hold_sec: float = 3600.0           # 1h anti-whipsaw guard for SCORE_REVERSAL
    notional_usdt: float = 150.0
    rt_fee_bps: float = 8.0                # hybrid Maker/Taker round-trip fee assumption
    applied_to_live: bool = False          # enforced False
    mode_id: str = "D"                     # "C" (C_HARVEST) | "D" (D_HYBRID) | "2F" (2F_FR_TO)
    signal_mode: str = "3F"                # "3F" (-fr-basis-to)/3 | "2F_FR_TO" (-fr-to)/2 (no basis)


def _rolling_z(vals: list[float], min_n: int = 48) -> float | None:
    n = len(vals)
    if n < min_n:
        return None
    m = sum(vals) / n
    var = sum((x - m) ** 2 for x in vals) / n
    std = math.sqrt(max(var, 1e-12))
    return (vals[-1] - m) / std


class Roll3FShadowEngine:
    """Isolated Paper/Shadow engine for ROLL_3F_STRUCT with dynamic 3-condition exit."""

    def __init__(self, db_path: str | Path, config: Roll3FShadowConfig | None = None) -> None:
        self.config = config or Roll3FShadowConfig()
        # Enforce hard LIVE safety lock regardless of caller argument
        self.config.applied_to_live = False
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

        sw = max(1, int(self.config.smooth_bars_15m))
        rw = max(48, int(self.config.rolling_window_15m))
        self._raw_fr: dict[str, deque[float]] = {}
        self._raw_basis: dict[str, deque[float]] = {}
        self._raw_tod: dict[str, deque[float]] = {}
        self._raw_hvol: dict[str, deque[float]] = {}
        self._ma_fr: dict[str, deque[float]] = {}
        self._ma_basis: dict[str, deque[float]] = {}
        self._ma_to: dict[str, deque[float]] = {}
        self._last_close: dict[str, float] = {}
        self._ret15: dict[str, deque[float]] = {}
        self._sw = sw
        self._rw = rw
        self._vw = max(16, int(self.config.vol_lookback_15m))
        self._open_pos: dict[str, dict[str, Any]] = {}
        self._load_open_positions()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS roll3f_shadow_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS roll3f_shadow_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mode_id TEXT NOT NULL DEFAULT 'D',
                symbol TEXT NOT NULL,
                role TEXT NOT NULL,          -- 'PAPER_SHADOW' (live_symbols) | 'RESEARCH_SHADOW' (BTC etc.)
                side TEXT NOT NULL,          -- 'LONG' | 'SHORT'
                status TEXT NOT NULL,        -- 'OPEN' | 'CLOSED'
                entry_ts REAL NOT NULL,
                entry_price REAL NOT NULL,
                entry_score REAL NOT NULL,
                peak_price REAL NOT NULL,
                eff_sl_pct REAL,
                exit_ts REAL,
                exit_price REAL,
                exit_score REAL,
                exit_reason TEXT,
                notional_usdt REAL NOT NULL,
                gross_pct REAL,
                funding_pct REAL DEFAULT 0.0,
                fee_pct REAL,
                net_pct REAL,
                net_usdt REAL,
                applied_to_live INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        # Safe additive migration for pre-existing shadow DBs without mode_id
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(roll3f_shadow_trades)").fetchall()}
        if "mode_id" not in cols:
            self._conn.execute("ALTER TABLE roll3f_shadow_trades ADD COLUMN mode_id TEXT NOT NULL DEFAULT 'D'")
        self._conn.execute(
            "INSERT OR REPLACE INTO roll3f_shadow_meta(key, value) VALUES(?, ?)",
            ("config_json", json.dumps(asdict(self.config), ensure_ascii=False)),
        )
        self._conn.commit()

    def _load_open_positions(self) -> None:
        rows = self._conn.execute(
            "SELECT * FROM roll3f_shadow_trades WHERE status = 'OPEN'"
        ).fetchall()
        for r in rows:
            self._open_pos[str(r["symbol"])] = dict(r)

    def role_for_symbol(self, symbol: str) -> str | None:
        sym = symbol.upper()
        if sym in {s.upper() for s in self.config.live_symbols}:
            return "PAPER_SHADOW"
        if sym in {s.upper() for s in self.config.research_symbols}:
            return "RESEARCH_SHADOW"
        return None

    def on_bar_15m(
        self,
        symbol: str,
        ts: float,
        bx_high: float,
        bx_low: float,
        bx_close: float,
        hl_close: float,
        hl_volume: float,
        hl_taker_open_diff: float,
        funding_rate: float,
    ) -> dict[str, Any]:
        """Process one CLOSED 15m bar (causal). Never looks ahead."""
        sym = symbol.upper()
        role = self.role_for_symbol(sym)
        if role is None or bx_close <= 0:
            return {"action": "IGNORED", "symbol": sym}

        basis_bps = (hl_close / bx_close - 1.0) * 10000.0
        fr_bps = float(funding_rate) * 10000.0

        # Track causal 15m returns for universal volatility-scaled catastrophe stop
        prev_c = self._last_close.get(sym)
        ret_dq = self._ret15.setdefault(sym, deque(maxlen=self._vw))
        if prev_c is not None and prev_c > 0:
            ret_dq.append((bx_close / prev_c - 1.0) * 100.0)
        self._last_close[sym] = float(bx_close)

        r_fr = self._raw_fr.setdefault(sym, deque(maxlen=self._sw))
        r_ba = self._raw_basis.setdefault(sym, deque(maxlen=self._sw))
        r_td = self._raw_tod.setdefault(sym, deque(maxlen=self._sw))
        r_hv = self._raw_hvol.setdefault(sym, deque(maxlen=self._sw))
        r_fr.append(fr_bps)
        r_ba.append(basis_bps)
        r_td.append(float(hl_taker_open_diff))
        r_hv.append(max(0.0, float(hl_volume)))

        m_fr = self._ma_fr.setdefault(sym, deque(maxlen=self._rw))
        m_ba = self._ma_basis.setdefault(sym, deque(maxlen=self._rw))
        m_to = self._ma_to.setdefault(sym, deque(maxlen=self._rw))
        m_fr.append(sum(r_fr) / len(r_fr))
        m_ba.append(sum(r_ba) / len(r_ba))
        vol_sum = max(1e-9, sum(r_hv))
        m_to.append(sum(r_td) / vol_sum)

        zf = _rolling_z(list(m_fr), min_n=self._rw)
        zb = _rolling_z(list(m_ba), min_n=self._rw)
        zt = _rolling_z(list(m_to), min_n=self._rw)
        if zf is None or zb is None or zt is None:
            return {"action": "WARMUP", "symbol": sym, "bars": len(m_fr), "need": self._rw}

        if self.config.signal_mode == "2F_FR_TO":
            score = (-zf - zt) / 2.0
        else:
            score = (-zf - zb - zt) / 3.0

        # 1) Manage open position with dynamic exit + Funding-Avoid / Funding-Harvest
        pos = self._open_pos.get(sym)
        if pos is not None:
            side = pos["side"]
            sign = 1.0 if side == "LONG" else -1.0
            entry_px = float(pos["entry_price"])
            peak_px = float(pos["peak_price"])
            fund_pct = float(pos.get("funding_pct") or 0.0)
            cycle = max(3600.0, float(self.config.funding_cycle_sec))
            fmode = str(self.config.funding_mode).upper()
            avoid_on = fmode in ("B_AVOID", "D_HYBRID")
            harvest_on = fmode in ("C_HARVEST", "D_HYBRID")
            paying_now = (sign * float(funding_rate)) > 0.0
            collecting_now = (sign * float(funding_rate)) < 0.0
            rem_sec = cycle - (int(ts) % int(cycle))
            if int(ts) % int(cycle) == 0:
                rem_sec = 0.0

            exit_reason: str | None = None
            exit_px = bx_close
            elapsed_sec = ts - float(pos["entry_ts"])

            # Settle funding at cycle boundaries (Bitunix 8h = 00:00, 08:00, 16:00 UTC)
            if int(ts) % int(cycle) == 0:
                scale = cycle / 3600.0
                cf_pct = -sign * (float(funding_rate) * scale) * 100.0
                fund_pct += cf_pct
                if harvest_on and elapsed_sec >= float(self.config.time_cap_sec) and cf_pct > 0.0:
                    exit_reason = EXIT_FUNDING_HARVEST
                    exit_px = bx_close

            # (b) MAX_DD_STOP — catastrophe stop (per-trade volatility-scaled eff_sl_pct or fixed max_dd_pct)
            if exit_reason is None:
                eff_sl = pos.get("eff_sl_pct")
                if eff_sl is None:
                    eff_sl = self.config.max_dd_pct
                if eff_sl is not None and float(eff_sl) > 0:
                    dd_frac = float(eff_sl) / 100.0
                    ref_px = entry_px if self.config.dd_mode == "entry_sl" else peak_px
                    if side == "LONG" and bx_low <= ref_px * (1.0 - dd_frac):
                        exit_reason = EXIT_MAX_DD_STOP
                        exit_px = ref_px * (1.0 - dd_frac)
                    elif side == "SHORT" and bx_high >= ref_px * (1.0 + dd_frac):
                        exit_reason = EXIT_MAX_DD_STOP
                        exit_px = ref_px * (1.0 + dd_frac)

            # Update floating best price if still open
            if side == "LONG" and bx_high > peak_px:
                peak_px = bx_high
            elif side == "SHORT" and bx_low < peak_px:
                peak_px = bx_low

            # (f1) FUNDING_AVOID — exit before settlement if paying funding
            if exit_reason is None and avoid_on and paying_now and 0.0 < rem_sec <= float(self.config.funding_avoid_lead_sec):
                exit_reason = EXIT_FUNDING_AVOID
                exit_px = bx_close

            # (a) SCORE_REVERSAL — checked on closed 15m bar after min_hold_sec
            if exit_reason is None and self.config.rev_thr is not None:
                if elapsed_sec >= float(self.config.min_hold_sec):
                    rt = float(self.config.rev_thr)
                    if (side == "LONG" and score <= rt) or (side == "SHORT" and score >= -rt):
                        # Hold briefly through reversal only if collecting funding & settlement is imminent
                        if harvest_on and collecting_now and 0.0 < rem_sec <= float(self.config.funding_harvest_grace_sec):
                            pass
                        else:
                            exit_reason = EXIT_SCORE_REVERSAL
                            exit_px = bx_close

            # (c) TIME_CAP (or extend up to harvest_cap_sec while collecting funding in C/D)
            if exit_reason is None and elapsed_sec >= float(self.config.time_cap_sec):
                if harvest_on and collecting_now and elapsed_sec < float(self.config.harvest_cap_sec):
                    pass
                else:
                    exit_reason = EXIT_TIME_CAP
                    exit_px = bx_close

            if exit_reason is not None:
                gross_pct = ((exit_px / entry_px) - 1.0) * 100.0 * sign
                fee_pct = float(self.config.rt_fee_bps) / 100.0
                net_pct = gross_pct - fee_pct + fund_pct
                net_usdt = float(pos["notional_usdt"]) * net_pct / 100.0
                self._conn.execute(
                    """UPDATE roll3f_shadow_trades
                       SET status='CLOSED', peak_price=?, exit_ts=?, exit_price=?, exit_score=?,
                           exit_reason=?, gross_pct=?, funding_pct=?, fee_pct=?, net_pct=?, net_usdt=?
                       WHERE id=?""",
                    (peak_px, float(ts), float(exit_px), float(score), exit_reason,
                     gross_pct, fund_pct, fee_pct, net_pct, net_usdt, int(pos["id"])),
                )
                self._conn.commit()
                self._open_pos.pop(sym, None)
                return {
                    "action": "EXIT", "symbol": sym, "role": role, "side": side,
                    "exit_reason": exit_reason, "net_pct": round(net_pct, 4),
                    "net_usdt": round(net_usdt, 4), "score": round(score, 4),
                }

            # Keep peak_price and accrued funding persisted across restarts
            pos["peak_price"] = peak_px
            pos["funding_pct"] = fund_pct
            self._conn.execute(
                "UPDATE roll3f_shadow_trades SET peak_price=?, funding_pct=? WHERE id=?",
                (peak_px, fund_pct, int(pos["id"])),
            )
            self._conn.commit()
            return {"action": "HOLD", "symbol": sym, "role": role, "side": side, "score": round(score, 4)}

        # 2) Flat -> check entry threshold
        if abs(score) >= float(self.config.entry_thr):
            side = "LONG" if score > 0 else "SHORT"
            # Universal volatility-scaled catastrophe stop: k * causal 12h 1-sigma (clamped [floor, cap])
            eff_sl_pct: float | None = self.config.max_dd_pct
            if self.config.sl_vol_k is not None and len(ret_dq) >= 16:
                rm = sum(ret_dq) / len(ret_dq)
                rstd15 = math.sqrt(sum((x - rm) ** 2 for x in ret_dq) / len(ret_dq))
                vol12h = max(0.3, rstd15 * math.sqrt(48.0))
                raw_sl = float(self.config.sl_vol_k) * vol12h
                eff_sl_pct = max(float(self.config.sl_vol_floor_pct), min(float(self.config.sl_vol_cap_pct), raw_sl))
            cur = self._conn.execute(
                """INSERT INTO roll3f_shadow_trades
                   (mode_id, symbol, role, side, status, entry_ts, entry_price, entry_score, peak_price, eff_sl_pct, notional_usdt, applied_to_live)
                   VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, 0)""",
                (str(self.config.mode_id), sym, role, side, float(ts), float(bx_close), float(score), float(bx_close), eff_sl_pct, float(self.config.notional_usdt)),
            )
            self._conn.commit()
            self._open_pos[sym] = {
                "id": cur.lastrowid, "mode_id": str(self.config.mode_id), "symbol": sym, "role": role, "side": side, "status": "OPEN",
                "entry_ts": float(ts), "entry_price": float(bx_close), "entry_score": float(score),
                "peak_price": float(bx_close), "eff_sl_pct": eff_sl_pct,
                "notional_usdt": float(self.config.notional_usdt), "funding_pct": 0.0,
            }
            return {
                "action": "ENTRY", "mode_id": str(self.config.mode_id), "symbol": sym, "role": role, "side": side,
                "score": round(score, 4), "eff_sl_pct": round(eff_sl_pct, 2) if eff_sl_pct is not None else None,
            }

        return {"action": "FLAT", "symbol": sym, "role": role, "score": round(score, 4)}

    def summary(self) -> dict[str, Any]:
        rows = [dict(r) for r in self._conn.execute(
            "SELECT * FROM roll3f_shadow_trades WHERE status='CLOSED' ORDER BY exit_ts ASC"
        ).fetchall()]
        def _stats(sub: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(sub)
            if n == 0:
                return {"n": 0, "net_usdt": 0.0, "pf": 0.0, "exits": {}}
            pos = sum(r["net_pct"] for r in sub if r["net_pct"] > 0)
            neg = -sum(r["net_pct"] for r in sub if r["net_pct"] < 0)
            exits: dict[str, int] = {}
            for r in sub:
                k = str(r["exit_reason"])
                exits[k] = exits.get(k, 0) + 1
            return {
                "n": n,
                "net_usdt": round(sum(r["net_usdt"] for r in sub), 2),
                "pf": round(pos / neg, 3) if neg > 0 else 99.0,
                "exits": exits,
            }
        return {
            "mode_id": str(self.config.mode_id),
            "funding_mode": str(self.config.funding_mode),
            "applied_to_live": False,
            "research_symbols": list(self.config.research_symbols),
            "live_symbols": list(self.config.live_symbols),
            "paper_shadow_eth_sol": _stats([r for r in rows if r["role"] == "PAPER_SHADOW"]),
            "research_shadow_btc": _stats([r for r in rows if r["role"] == "RESEARCH_SHADOW"]),
            "by_symbol": {s: _stats([r for r in rows if r["symbol"] == s]) for s in self.config.research_symbols},
        }


class ParallelRoll3FShadow:
    """Simultaneous Paper/Shadow runner for C_HARVEST and D_HYBRID in 2 separate SQLite DBs.

    Decision rule (PM mandate):
      * Record EVERY trade in both isolated databases tagged with mode_id ('C' or 'D').
      * Do NOT pick a winner or touch LIVE until BOTH modes accumulate >= 50 closed real Paper trades
        (target window: 50-100 trades).
      * applied_to_live stays HARD-LOCKED False.
    """

    MIN_TRADES_FOR_DECISION = 50
    TARGET_TRADES_FOR_DECISION = 100
    MIN_TRADES_FOR_2F = 100  # Higher bar: Bonferroni alpha = 0.05/8 = 0.00625 vs raw p = 0.031

    def __init__(self, base_dir: str | Path = "data/shadow", **shared_cfg: Any) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        shared_cfg.pop("funding_mode", None)
        shared_cfg.pop("mode_id", None)
        shared_cfg.pop("signal_mode", None)
        shared_cfg.pop("live_symbols", None)
        shared_cfg["applied_to_live"] = False

        self.db_c_path = self.base_dir / "roll3f_shadow_C.sqlite3"
        self.db_d_path = self.base_dir / "roll3f_shadow_D.sqlite3"
        self.db_2f_path = self.base_dir / "roll3f_shadow_2F.sqlite3"
        self.mode_c = Roll3FShadowEngine(
            self.db_c_path,
            Roll3FShadowConfig(funding_mode="C_HARVEST", mode_id="C", signal_mode="3F", live_symbols=("ETH", "SOL"), **shared_cfg),
        )
        self.mode_d = Roll3FShadowEngine(
            self.db_d_path,
            Roll3FShadowConfig(funding_mode="D_HYBRID", mode_id="D", signal_mode="3F", live_symbols=("ETH", "SOL"), **shared_cfg),
        )
        # 2F_FR_TO (funding + taker_open_imb only, no basis): BTC/ETH/SOL enabled in PAPER ONLY (never LIVE)
        self.mode_2f = Roll3FShadowEngine(
            self.db_2f_path,
            Roll3FShadowConfig(funding_mode="A_BASE", mode_id="2F", signal_mode="2F_FR_TO", live_symbols=("BTC", "ETH", "SOL"), **shared_cfg),
        )

    def on_bar_15m(self, **bar_kwargs: Any) -> dict[str, dict[str, Any]]:
        return {
            "C": self.mode_c.on_bar_15m(**bar_kwargs),
            "D": self.mode_d.on_bar_15m(**bar_kwargs),
            "2F": self.mode_2f.on_bar_15m(**bar_kwargs),
        }

    def comparison_summary(self) -> dict[str, Any]:
        sc = self.mode_c.summary()
        sd = self.mode_d.summary()
        s2f = self.mode_2f.summary()
        nc = sc["paper_shadow_eth_sol"]["n"]
        nd = sd["paper_shadow_eth_sol"]["n"]
        n2f = s2f["paper_shadow_eth_sol"]["n"]
        ready_cd = (nc >= self.MIN_TRADES_FOR_DECISION) and (nd >= self.MIN_TRADES_FOR_DECISION)
        ready_2f = n2f >= self.MIN_TRADES_FOR_2F
        return {
            "applied_to_live": False,
            "decision_ready": ready_cd and ready_2f,
            "decision_ready_cd": ready_cd,
            "decision_ready_2f": ready_2f,
            "min_trades_required": self.MIN_TRADES_FOR_DECISION,
            "min_trades_required_2f": self.MIN_TRADES_FOR_2F,
            "target_trades": self.TARGET_TRADES_FOR_DECISION,
            "bonferroni_note": "2F_FR_TO selected from 8 tests -> Bonferroni alpha=0.00625 vs raw p=0.0306; requires n>=100 real Paper trades.",
            "winner": "PENDING_LIVE_PAPER_SAMPLES" if not (ready_cd and ready_2f) else max(
                [("C_HARVEST", sc["paper_shadow_eth_sol"]["pf"]),
                 ("D_HYBRID", sd["paper_shadow_eth_sol"]["pf"]),
                 ("2F_FR_TO", s2f["paper_shadow_eth_sol"]["pf"])],
                key=lambda x: x[1],
            )[0],
            "db_paths": {"C": str(self.db_c_path), "D": str(self.db_d_path), "2F": str(self.db_2f_path)},
            "C": sc,
            "D": sd,
            "2F": s2f,
        }

    def close(self) -> None:
        self.mode_c.close()
        self.mode_d.close()
        self.mode_2f.close()


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory(prefix="roll3f-parallel-test-") as tmp:
        par = ParallelRoll3FShadow(
            base_dir=Path(tmp),
            rolling_window_15m=60, smooth_bars_15m=4, min_hold_sec=900.0, max_dd_pct=4.0,
        )
        assert par.mode_c.config.applied_to_live is False
        assert par.mode_d.config.applied_to_live is False
        assert par.mode_2f.config.applied_to_live is False
        assert len({par.db_c_path, par.db_d_path, par.db_2f_path}) == 3
        assert par.mode_c.role_for_symbol("BTC") == "RESEARCH_SHADOW"
        assert par.mode_d.role_for_symbol("BTC") == "RESEARCH_SHADOW"
        assert par.mode_2f.role_for_symbol("BTC") == "PAPER_SHADOW"  # BTC Paper ONLY for 2F!
        for idx in range(120):
            ts = 1700000000.0 + idx * 900.0
            spike = 10.0 if 62 <= idx <= 66 else (-10.0 if 72 <= idx <= 76 else 0.0)
            for sym in ("BTC", "ETH", "SOL"):
                par.on_bar_15m(
                    symbol=sym, ts=ts,
                    bx_high=100.5, bx_low=99.5, bx_close=100.0,
                    hl_close=100.0 + spike * 0.05,
                    hl_volume=1000.0, hl_taker_open_diff=spike * 20.0,
                    funding_rate=0.0001 + spike * 0.0002,
                )
        cmp_s = par.comparison_summary()
        par.close()
        assert cmp_s["applied_to_live"] is False
        assert cmp_s["decision_ready"] is False
        assert cmp_s["C"]["mode_id"] == "C" and cmp_s["D"]["mode_id"] == "D" and cmp_s["2F"]["mode_id"] == "2F"
        assert cmp_s["C"]["paper_shadow_eth_sol"]["n"] >= 2
        assert cmp_s["D"]["paper_shadow_eth_sol"]["n"] >= 2
        assert cmp_s["2F"]["paper_shadow_eth_sol"]["n"] >= 3  # includes BTC, ETH, SOL in Paper!
        print("ROLL3F PARALLEL (C + D + 2F) SELFTEST OK ->", json.dumps({
            "applied_to_live": cmp_s["applied_to_live"],
            "C_n": cmp_s["C"]["paper_shadow_eth_sol"]["n"],
            "D_n": cmp_s["D"]["paper_shadow_eth_sol"]["n"],
            "2F_n_btc_eth_sol": cmp_s["2F"]["paper_shadow_eth_sol"]["n"],
        }))
