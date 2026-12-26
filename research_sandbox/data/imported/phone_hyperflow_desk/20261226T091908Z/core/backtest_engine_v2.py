"""Phase 2A Backtest Integrity Engine — accounting, execution audit, provenance & portfolio risk.

Zero-dependency, pure-stdlib research engine designed to sit **alongside** the
baseline ``6f556ec`` code without altering LIVE trading, live databases, or
frozen strategy parameters.

Key guarantees:
* ``applied_to_live`` is **ALWAYS** ``False``.
* Strict source provenance identifiers (never label Hyperliquid flow as Bitunix):
    - ``HYPERLIQUID_SIGNALS_AND_FLOW``
    - ``BITUNIX_EXECUTION_PRICES``
    - ``BITUNIX_OHLCV``
    - ``BITUNIX_FUNDING``
* Exact UTC funding settlement accounting on remaining open notional across
  ``(entry_ts, exit_ts]`` with correct directional sign (positive rate: LONG pays,
  SHORT receives; negative rate: LONG receives, SHORT pays).
* Explicit Optimistic / Base / Conservative maker execution approximations
  (penetration, deterministic queue-position miss, partial fills, expiry/cancel,
  spread, adverse selection, SL slippage, conservative same-candle handling).
* Strict notional conservation assertion across every closed leg.
"""
from __future__ import annotations

import bisect
import collections
import dataclasses
import datetime as dt
import hashlib
import math
from typing import Any

from .historical_warmup import _f, _utc_iso, build_1h_trend_events, resample_bars

DAY = 86_400.0
EXIT_TP = "EXIT_TP"
EXIT_SL = "EXIT_SL"
EXIT_TIME_LIMIT = "EXIT_TIME_LIMIT"

# Strict data provenance identifiers (Task 3)
SRC_HL_SIGNALS = "HYPERLIQUID_SIGNALS_AND_FLOW"
SRC_BX_EXEC = "BITUNIX_EXECUTION_PRICES"
SRC_BX_OHLCV = "BITUNIX_OHLCV"
SRC_BX_FUNDING = "BITUNIX_FUNDING"
SRC_HL_OHLCV_PROXY = "HYPERLIQUID_OHLCV_APPROXIMATION"
SRC_HL_FUNDING_PROXY = "HYPERLIQUID_FUNDING_APPROXIMATION"
APPROX_L2_LABEL = "APPROXIMATION_NO_HISTORICAL_L2_TRADES"


# ----------------------------------------------------------- execution profiles

@dataclasses.dataclass(frozen=True)
class ExecutionProfile:
    name: str
    maker_entry_fee_bps: float = 4.0       # 0.04%
    taker_entry_fee_bps: float = 10.0      # 0.10%
    maker_tp_fee_bps: float = 4.0          # 0.04%
    taker_exit_fee_bps: float = 10.0       # 0.10%
    use_maker_entry: bool = True
    maker_offset_pct: float = 0.05
    maker_wait_bars: int = 3
    penetration_bps: float = 0.0           # extra move through limit_px needed to confirm fill
    queue_fill_prob: float = 1.0           # deterministic probability of clearing queue on shallow touch
    partial_fill_threshold_bps: float = 0.0
    partial_fill_ratio: float = 1.0        # fraction filled on shallow touch (<= threshold)
    spread_bps: float = 0.0                # half-spread applied adversely on taker fills
    adverse_selection_bps: float = 0.0     # extra adverse cost on maker fills (approx.)
    sl_slippage_bps: float = 0.0           # unfavorable slippage on SL / market exits
    forbid_same_candle_tp: bool = False    # cannot claim TP on the same 5m bar where maker filled
    check_same_candle_sl: bool = True      # conservative SL check on entry bar
    funding_interval_sec: int = 3600       # 3600 for HL CSV funding; 28800 for Bitunix 8h funding
    execution_fidelity: str = APPROX_L2_LABEL


EXECUTION_PROFILES: dict[str, ExecutionProfile] = {
    "optimistic": ExecutionProfile(
        name="optimistic",
        penetration_bps=0.0,
        queue_fill_prob=1.0,
        partial_fill_threshold_bps=0.0,
        partial_fill_ratio=1.0,
        spread_bps=0.0,
        adverse_selection_bps=0.0,
        sl_slippage_bps=0.0,
        forbid_same_candle_tp=False,
        check_same_candle_sl=True,
    ),
    "base": ExecutionProfile(
        name="base",
        penetration_bps=2.0,
        queue_fill_prob=0.70,
        partial_fill_threshold_bps=5.0,
        partial_fill_ratio=0.65,
        spread_bps=2.0,
        adverse_selection_bps=2.0,
        sl_slippage_bps=5.0,
        forbid_same_candle_tp=True,
        check_same_candle_sl=True,
    ),
    "conservative": ExecutionProfile(
        name="conservative",
        penetration_bps=5.0,
        queue_fill_prob=0.50,
        partial_fill_threshold_bps=10.0,
        partial_fill_ratio=0.50,
        spread_bps=4.0,
        adverse_selection_bps=5.0,
        sl_slippage_bps=12.0,
        forbid_same_candle_tp=True,
        check_same_candle_sl=True,
    ),
}


# ----------------------------------------------------------- accounting helpers

def deterministic_queue_score(symbol: str, ts: float, side: str) -> float:
    """Stable pseudo-uniform score in [0, 1) — zero hidden RNG across runs."""
    digest = hashlib.sha256(f"{symbol}|{int(ts)}|{side}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / float(2**32)


def funding_timestamps_between(entry_ts: float, exit_ts: float, interval_sec: int = 3600) -> list[float]:
    """Return exact UTC funding settlement timestamps strictly inside ``(entry_ts, exit_ts]``."""
    step = max(60, int(interval_sec))
    if exit_ts <= entry_ts:
        return []
    first = (math.floor(float(entry_ts) / step) + 1) * step
    out: list[float] = []
    cur = float(first)
    while cur <= float(exit_ts) + 1e-9:
        out.append(cur)
        cur += step
    return out


def compute_funding_settlements(
    *,
    side: str,
    notional_usdt: float,
    entry_ts: float,
    exit_ts: float,
    rate_lookup: dict[int, float] | list[tuple[float, float]],
    interval_sec: int = 3600,
) -> tuple[float, list[dict[str, Any]]]:
    """Calculate exact funding PnL (positive = received, negative = paid).

    Convention (standard perpetual futures):
    * ``rate > 0``: LONG pays ``notional * rate``, SHORT receives ``notional * rate``.
    * ``rate < 0``: LONG receives ``notional * abs(rate)``, SHORT pays ``notional * abs(rate)``.
    """
    side_u = str(side).upper()
    sign = -1.0 if side_u == "LONG" else 1.0
    events: list[dict[str, Any]] = []
    total = 0.0
    settle_ts_list = funding_timestamps_between(entry_ts, exit_ts, interval_sec=interval_sec)
    if not settle_ts_list:
        return 0.0, events

    if isinstance(rate_lookup, dict):
        keys = sorted(rate_lookup.keys())
        sorted_pairs = [(float(k), float(rate_lookup[k])) for k in keys]
    else:
        sorted_pairs = sorted((float(t), float(r)) for t, r in rate_lookup)

    pair_ts = [p[0] for p in sorted_pairs]
    for sts in settle_ts_list:
        pos = bisect.bisect_right(pair_ts, sts + 1e-9) - 1
        if pos < 0:
            continue
        latest_rate = sorted_pairs[pos][1]
        cash = sign * float(notional_usdt) * float(latest_rate)
        total += cash
        events.append({
            "ts": sts, "utc": _utc_iso(sts), "side": side_u,
            "notional_usdt": round(float(notional_usdt), 6),
            "funding_rate": float(latest_rate),
            "cash_pnl_usdt": round(cash, 8),
        })
    return total, events


def apply_adverse_slippage(price: float, side: str, bps: float, *, is_entry: bool) -> float:
    """Apply unfavorable execution slippage (never improves fill price)."""
    if bps <= 0 or price <= 0:
        return float(price)
    frac = float(bps) / 10_000.0
    side_u = str(side).upper()
    # LONG entry pays higher; LONG exit sells lower. SHORT entry sells lower; SHORT exit buys higher.
    if (side_u == "LONG" and is_entry) or (side_u == "SHORT" and not is_entry):
        return float(price) * (1.0 + frac)
    return float(price) * (1.0 - frac)


def _summarize_trades(trades: list[dict[str, Any]], initial_balance: float = 1000.0) -> dict[str, Any]:
    if not trades:
        return {
            "n_trades": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0,
            "profit_factor": 0.0, "gross_pnl_usdt": 0.0,
            "entry_fee_usdt": 0.0, "exit_fee_usdt": 0.0, "total_fee_usdt": 0.0,
            "funding_pnl_usdt": 0.0, "net_pnl_usdt": 0.0, "max_drawdown_pct": 0.0,
            "by_exit_reason": {}, "funding_events": 0,
        }
    gw = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gl = abs(sum(t["net_pnl"] for t in trades if t["net_pnl"] < 0))
    pf = (gw / gl) if gl > 1e-12 else (99.0 if gw > 0 else 0.0)
    wins = sum(1 for t in trades if t["net_pnl"] > 0)
    eq = float(initial_balance)
    pk = eq
    mdd = 0.0
    by_exit: dict[str, int] = {}
    for t in trades:
        eq += t["net_pnl"]
        if eq > pk:
            pk = eq
        if pk > 0:
            mdd = max(mdd, (pk - eq) / pk * 100.0)
        er = str(t["exit_reason"])
        by_exit[er] = by_exit.get(er, 0) + 1
    return {
        "n_trades": len(trades),
        "wins": wins,
        "losses": len(trades) - wins,
        "win_rate_pct": round(wins / len(trades) * 100.0, 2),
        "profit_factor": round(pf, 3),
        "gross_pnl_usdt": round(sum(t["gross_pnl"] for t in trades), 4),
        "entry_fee_usdt": round(sum(t["entry_fee"] for t in trades), 4),
        "exit_fee_usdt": round(sum(t["exit_fee"] for t in trades), 4),
        "total_fee_usdt": round(sum(t["total_fee"] for t in trades), 4),
        "funding_pnl_usdt": round(sum(t["funding_pnl"] for t in trades), 4),
        "net_pnl_usdt": round(sum(t["net_pnl"] for t in trades), 4),
        "max_drawdown_pct": round(mdd, 2),
        "by_exit_reason": dict(sorted(by_exit.items())),
        "funding_events": sum(int(t.get("funding_events_count", 0)) for t in trades),
    }


# ----------------------------------------------------------- audited 5m runner

def run_frozen_5m_audited(
    bars_raw: list[dict[str, Any]],
    *,
    symbol: str,
    profile: ExecutionProfile,
    provenance: dict[str, str] | None = None,
    funding_series: list[tuple[float, float]] | None = None,
    # Frozen baseline parameters from commit 6f556ec (DO NOT optimize here)
    tp_pct: float = 3.0,
    sl_pct: float = 1.5,
    thr_mult: float = 3.0,
    fire_gap_sec: float = 3_600.0,
    max_hold_sec: float = 28_800.0,
    leverage: float = 3.0,
    position_usdt: float = 50.0,
    pattern_mode: str = "mom",
    forward_start_ts: float = 1_796_083_200.0,  # 2026-12-01 00:00:00 UTC
) -> dict[str, Any]:
    """Run the frozen TP 3.0% / SL 1.5% 5m strategy with Phase 2A accounting & execution audit."""
    sym = symbol.upper()
    sym_bars = sorted(
        (b for b in bars_raw if str(b.get("symbol") or sym).upper() == sym),
        key=lambda b: float(b["ts"]),
    )
    dedup: list[dict[str, Any]] = []
    prev_ts = -1.0
    for b in sym_bars:
        t = float(b["ts"])
        if t != prev_ts:
            dedup.append(b)
            prev_ts = t
    if not dedup:
        raise ValueError(f"No bars available for {sym}")

    median_step = float(dedup[min(1, len(dedup) - 1)]["ts"]) - float(dedup[0]["ts"])
    bars_5m = resample_bars(dedup, 300) if median_step < 240 else dedup
    bars_1h = resample_bars(dedup, 3600)
    trend_events = build_1h_trend_events(bars_1h)

    # Funding rate series: explicit argument takes priority (e.g. Bitunix funding),
    # otherwise extract from bar metadata if present (clearly tagged in provenance).
    if funding_series is not None:
        fund_pairs = sorted((float(t), float(r)) for t, r in funding_series)
        funding_src = (provenance or {}).get("funding_source", SRC_BX_FUNDING)
    else:
        # Use 1h bar funding snapshots (already exact UTC hourly; avoids scanning 175k 1m rows)
        fund_pairs = [
            (float(b["ts"]), float(b["funding_rate"]))
            for b in bars_1h
            if b.get("funding_rate") is not None
        ]
        funding_src = (
            (provenance or {}).get("funding_source", SRC_HL_FUNDING_PROXY)
            if fund_pairs else "UNAVAILABLE_NO_FUNDING_DATA"
        )

    prov = {
        "signal_flow_source": (provenance or {}).get("signal_flow_source", SRC_HL_SIGNALS),
        "execution_price_source": (provenance or {}).get("execution_price_source", SRC_HL_OHLCV_PROXY),
        "ohlcv_source": (provenance or {}).get("ohlcv_source", SRC_HL_OHLCV_PROXY),
        "funding_source": funding_src,
        "execution_fidelity": profile.execution_fidelity,
        "funding_interval_sec": profile.funding_interval_sec,
        "note": "Hyperliquid CVD/aggressor_delta is NEVER labeled as Bitunix data.",
    }

    has_flow_cols = any(b.get("aggressor_delta") is not None and b.get("cvd") is not None for b in bars_5m)
    target_notional = float(position_usdt) * max(1.0, min(5.0, float(leverage)))
    n = len(bars_5m)
    val_start = float(bars_5m[int(n * 0.60)]["ts"])
    test_start = float(bars_5m[int(n * 0.80)]["ts"])

    win_c: collections.deque[float] = collections.deque(maxlen=40)
    win_cvd: collections.deque[float] = collections.deque(maxlen=10)
    t_idx = 0
    cur_trend = "FLAT"
    last_fire: dict[str, float] = {}
    pending: dict[str, Any] | None = None
    pos: dict[str, Any] | None = None
    trades: list[dict[str, Any]] = []

    order_stats = {
        "orders_placed": 0,
        "full_fills": 0,
        "partial_fills": 0,
        "queue_misses": 0,
        "expired_cancels": 0,
    }
    total_filled_notional = 0.0
    total_closed_notional = 0.0
    last_funding_check_count = 0

    def _close_pos(exit_px_raw: float, ts: float, reason: str, is_maker_exit: bool) -> None:
        nonlocal pos, total_closed_notional, last_funding_check_count
        assert pos is not None
        side = str(pos["side"])
        notional = float(pos["filled_notional"])
        entry_px = float(pos["entry_px"])

        # Realistic adverse slippage on non-limit exits (SL / Time limit)
        if is_maker_exit:
            exec_exit_px = float(exit_px_raw)
            exit_fee_bps = profile.maker_tp_fee_bps
        else:
            slip = profile.sl_slippage_bps + profile.spread_bps * 0.5
            exec_exit_px = apply_adverse_slippage(float(exit_px_raw), side, slip, is_entry=False)
            exit_fee_bps = profile.taker_exit_fee_bps

        ret = (exec_exit_px / entry_px - 1.0) if side == "LONG" else (entry_px / exec_exit_px - 1.0)
        gross_pnl = notional * ret
        entry_fee = notional * (float(pos["entry_fee_bps"]) / 10_000.0)
        exit_fee = notional * (exit_fee_bps / 10_000.0)
        total_fee = entry_fee + exit_fee

        funding_pnl, f_events = compute_funding_settlements(
            side=side,
            notional_usdt=notional,
            entry_ts=float(pos["entry_ts"]),
            exit_ts=float(ts),
            rate_lookup=fund_pairs,
            interval_sec=profile.funding_interval_sec,
        )
        last_funding_check_count += len(f_events)
        net_pnl = gross_pnl - total_fee + funding_pnl
        ets = float(pos["entry_ts"])

        if ets >= forward_start_ts:
            split = "forward_unseen"
        elif ets > test_start:
            split = "historical_test"
        elif ets > val_start:
            split = "historical_validation"
        else:
            split = "historical_train"

        total_closed_notional += notional
        trades.append({
            "symbol": sym,
            "entry_ts": ets,
            "exit_ts": float(ts),
            "side": side,
            "pattern": pos["pattern"],
            "exit_reason": reason,
            "entry_px": round(entry_px, 6),
            "exit_px": round(exec_exit_px, 6),
            "fill_type": pos["fill_type"],
            "fill_ratio": round(float(pos["fill_ratio"]), 4),
            "notional": round(notional, 6),
            "gross_pnl": gross_pnl,
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "total_fee": total_fee,
            "funding_pnl": funding_pnl,
            "funding_events_count": len(f_events),
            "net_pnl": net_pnl,
            "split": split,
        })
        pos = None

    for b in bars_5m:
        ts = float(b["ts"])
        hi, lo, cl = float(b["high"]), float(b["low"]), float(b["close"])
        while t_idx < len(trend_events) and trend_events[t_idx][0] <= ts:
            cur_trend = trend_events[t_idx][1]
            t_idx += 1

        filled_this_bar = False
        # 1) Pending post-only maker order check
        if pending is not None and pos is None:
            if ts > float(pending["expires_ts"]):
                pending = None
                order_stats["expired_cancels"] += 1
            else:
                lp = float(pending["limit_px"])
                side = str(pending["side"])
                if side == "LONG":
                    pen_bps = ((lp - lo) / lp) * 10_000.0 if lp > 0 else -1.0
                else:
                    pen_bps = ((hi - lp) / lp) * 10_000.0 if lp > 0 else -1.0

                if pen_bps >= profile.penetration_bps:
                    # Queue uncertainty on shallow touches (<= threshold)
                    shallow = pen_bps <= max(profile.penetration_bps, profile.partial_fill_threshold_bps)
                    if shallow and profile.queue_fill_prob < 1.0:
                        if deterministic_queue_score(sym, ts, side) > profile.queue_fill_prob:
                            order_stats["queue_misses"] += 1
                            # Order remains resting until expiry (realistic resting limit)
                            shallow_skip = True
                        else:
                            shallow_skip = False
                    else:
                        shallow_skip = False

                    if not shallow_skip:
                        fill_ratio = profile.partial_fill_ratio if (shallow and profile.partial_fill_ratio < 1.0) else 1.0
                        filled_not = target_notional * fill_ratio
                        exec_entry_px = apply_adverse_slippage(lp, side, profile.adverse_selection_bps, is_entry=True)
                        pos = {
                            "entry_ts": ts,
                            "entry_px": exec_entry_px,
                            "side": side,
                            "pattern": pending["pattern"],
                            "filled_notional": filled_not,
                            "fill_ratio": fill_ratio,
                            "fill_type": "PARTIAL_MAKER" if fill_ratio < 0.999 else "FULL_MAKER",
                            "entry_fee_bps": profile.maker_entry_fee_bps,
                            "tp_px": exec_entry_px * (1.0 + tp_pct / 100.0) if side == "LONG" else exec_entry_px * (1.0 - tp_pct / 100.0),
                            "sl_px": exec_entry_px * (1.0 - sl_pct / 100.0) if side == "LONG" else exec_entry_px * (1.0 + sl_pct / 100.0),
                        }
                        total_filled_notional += filled_not
                        if fill_ratio < 0.999:
                            order_stats["partial_fills"] += 1
                        else:
                            order_stats["full_fills"] += 1
                        filled_this_bar = True
                        pending = None

        # 2) Position management (conservative SL-first + optional same-candle TP prohibition)
        if pos is not None:
            side = str(pos["side"])
            sl_hit = (lo <= pos["sl_px"]) if side == "LONG" else (hi >= pos["sl_px"])
            tp_hit = (hi >= pos["tp_px"]) if side == "LONG" else (lo <= pos["tp_px"])
            if filled_this_bar:
                if profile.check_same_candle_sl and sl_hit:
                    _close_pos(float(pos["sl_px"]), ts, EXIT_SL, is_maker_exit=False)
                elif (not profile.forbid_same_candle_tp) and tp_hit:
                    _close_pos(float(pos["tp_px"]), ts, EXIT_TP, is_maker_exit=True)
            else:
                if sl_hit:
                    _close_pos(float(pos["sl_px"]), ts, EXIT_SL, is_maker_exit=False)
                elif tp_hit:
                    _close_pos(float(pos["tp_px"]), ts, EXIT_TP, is_maker_exit=True)
                elif (ts - float(pos["entry_ts"])) >= max_hold_sec:
                    _close_pos(cl, ts, EXIT_TIME_LIMIT, is_maker_exit=False)

        prior_c = list(win_c)
        prior_cvd = list(win_cvd)
        win_c.append(cl)
        if b.get("cvd") is not None:
            win_cvd.append(float(b["cvd"]))

        # 3) Frozen signal rule (TP 3.0 / SL 1.5, MOM-only, 1h trend + flow confirm)
        if pos is None and pending is None and len(prior_c) >= 30 and (not has_flow_cols or len(prior_cvd) >= 6):
            sig_side: str | None = None
            pat: str | None = None
            if pattern_mode in ("both", "mom"):
                ref = prior_c[-10]
                if ref > 0:
                    chg = (cl / ref - 1.0) * 100.0
                    thr = 0.12 * thr_mult
                    if chg >= thr and (ts - last_fire.get("MOM", 0.0)) >= fire_gap_sec:
                        sig_side, pat = "LONG", "BX_MOMENTUM_BURST"
                    elif chg <= -thr and (ts - last_fire.get("MOM", 0.0)) >= fire_gap_sec:
                        sig_side, pat = "SHORT", "BX_MOMENTUM_BURST"
            if sig_side is None and pattern_mode in ("both", "stretch"):
                mean30 = sum(prior_c[-30:]) / 30.0
                dev = (cl / mean30 - 1.0) * 100.0
                thr = 0.25 * thr_mult
                if dev <= -thr and (ts - last_fire.get("STR", 0.0)) >= fire_gap_sec:
                    sig_side, pat = "LONG", "BX_STRETCH_REVERT"
                elif dev >= thr and (ts - last_fire.get("STR", 0.0)) >= fire_gap_sec:
                    sig_side, pat = "SHORT", "BX_STRETCH_REVERT"

            if sig_side is not None:
                if (sig_side == "LONG" and cur_trend != "UP") or (sig_side == "SHORT" and cur_trend != "DOWN"):
                    sig_side = None
            if sig_side is not None and has_flow_cols:
                ad = _f(b.get("aggressor_delta"), 0.0) or 0.0
                cvd_delta = float(b["cvd"]) - prior_cvd[-6]
                if (sig_side == "LONG" and not (ad > 0 and cvd_delta > 0)) or (
                    sig_side == "SHORT" and not (ad < 0 and cvd_delta < 0)
                ):
                    sig_side = None
            if sig_side is not None and pat is not None:
                last_fire["MOM" if pat == "BX_MOMENTUM_BURST" else "STR"] = ts
                if profile.use_maker_entry:
                    lp = cl * (1.0 - profile.maker_offset_pct / 100.0) if sig_side == "LONG" else cl * (1.0 + profile.maker_offset_pct / 100.0)
                    pending = {
                        "limit_px": lp, "side": sig_side, "pattern": pat,
                        "expires_ts": ts + profile.maker_wait_bars * 300.0,
                    }
                    order_stats["orders_placed"] += 1
                else:
                    entry_px = apply_adverse_slippage(cl, sig_side, profile.spread_bps * 0.5, is_entry=True)
                    pos = {
                        "entry_ts": ts, "entry_px": entry_px, "side": sig_side,
                        "pattern": pat, "filled_notional": target_notional,
                        "fill_ratio": 1.0, "fill_type": "TAKER",
                        "entry_fee_bps": profile.taker_entry_fee_bps,
                        "tp_px": entry_px * (1.0 + tp_pct / 100.0) if sig_side == "LONG" else entry_px * (1.0 - tp_pct / 100.0),
                        "sl_px": entry_px * (1.0 - sl_pct / 100.0) if sig_side == "LONG" else entry_px * (1.0 + sl_pct / 100.0),
                    }
                    total_filled_notional += target_notional
                    order_stats["orders_placed"] += 1
                    order_stats["full_fills"] += 1

    if pos is not None:
        _close_pos(float(bars_5m[-1]["close"]), float(bars_5m[-1]["ts"]), EXIT_TIME_LIMIT, is_maker_exit=False)

    notional_diff = abs(total_filled_notional - total_closed_notional)
    assert notional_diff < 1e-6, f"Notional conservation violated for {sym}: {notional_diff}"

    placed = order_stats["orders_placed"]
    filled_orders = order_stats["full_fills"] + order_stats["partial_fills"]
    fwd_trades = [t for t in trades if t["split"] == "forward_unseen"]
    return {
        "symbol": sym,
        "profile": profile.name,
        "applied_to_live": False,
        "provenance": prov,
        "bars_5m": n,
        "earliest_utc": _utc_iso(bars_5m[0]["ts"]),
        "latest_utc": _utc_iso(bars_5m[-1]["ts"]),
        "has_flow_columns": has_flow_cols,
        "notional_conservation_diff_usdt": round(notional_diff, 10),
        "order_stats": {
            **order_stats,
            "fill_rate_pct": round((filled_orders / placed * 100.0) if placed else 0.0, 2),
        },
        "historical_robustness": {
            "all": _summarize_trades([t for t in trades if t["split"] != "forward_unseen"]),
            "train": _summarize_trades([t for t in trades if t["split"] == "historical_train"]),
            "validation": _summarize_trades([t for t in trades if t["split"] == "historical_validation"]),
            "historical_test_previously_inspected": _summarize_trades([t for t in trades if t["split"] == "historical_test"]),
        },
        "forward_unseen": {
            "status": "OK" if fwd_trades else "PENDING_FORWARD_DATA_GE_2026_12_01",
            "metrics": _summarize_trades(fwd_trades),
        },
        "trades": trades,
    }


# ----------------------------------------------------------- portfolio risk

def evaluate_portfolio_risk(
    trades_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    initial_balance: float = 1000.0,
    max_open: int | None = None,
    correlated_cluster: frozenset[str] = frozenset({"BTC", "ETH", "SOL"}),
    correlated_limit: int | None = None,
    max_same_direction: int | None = None,
) -> dict[str, Any]:
    """Simulate a shared portfolio with explicit simultaneous & correlated exposure caps."""
    flat = sorted(
        (dict(t) for trs in trades_by_symbol.values() for t in trs),
        key=lambda t: (float(t["entry_ts"]), str(t["symbol"])),
    )
    active: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    skipped_max_open = 0
    skipped_corr = 0
    skipped_dir = 0
    peak_simultaneous = 0
    peak_net_directional_notional = 0.0
    peak_gross_notional = 0.0

    for t in flat:
        ets = float(t["entry_ts"])
        sym = str(t["symbol"]).upper()
        side = str(t["side"]).upper()
        active = [a for a in active if float(a["exit_ts"]) > ets]

        if max_open is not None and len(active) >= int(max_open):
            skipped_max_open += 1
            continue
        if correlated_limit is not None and sym in correlated_cluster:
            corr_open = sum(1 for a in active if str(a["symbol"]).upper() in correlated_cluster)
            if corr_open >= int(correlated_limit):
                skipped_corr += 1
                continue
        if max_same_direction is not None:
            same_dir_open = sum(1 for a in active if str(a["side"]).upper() == side)
            if same_dir_open >= int(max_same_direction):
                skipped_dir += 1
                continue

        active.append(t)
        kept.append(t)
        peak_simultaneous = max(peak_simultaneous, len(active))
        gross_n = sum(float(a["notional"]) for a in active)
        net_n = abs(sum(float(a["notional"]) * (1.0 if str(a["side"]).upper() == "LONG" else -1.0) for a in active))
        peak_gross_notional = max(peak_gross_notional, gross_n)
        peak_net_directional_notional = max(peak_net_directional_notional, net_n)

    kept_sorted = sorted(kept, key=lambda t: (float(t["exit_ts"]), float(t["entry_ts"])))
    summary = _summarize_trades(kept_sorted, initial_balance=initial_balance)
    return {
        "policy": {
            "max_open": max_open,
            "correlated_cluster": sorted(correlated_cluster) if correlated_limit is not None else [],
            "correlated_limit": correlated_limit,
            "max_same_direction": max_same_direction,
        },
        "kept_trades": len(kept),
        "skipped_max_open": skipped_max_open,
        "skipped_correlated_cluster": skipped_corr,
        "skipped_directional_cap": skipped_dir,
        "peak_simultaneous_positions": peak_simultaneous,
        "peak_gross_notional_usdt": round(peak_gross_notional, 2),
        "peak_net_directional_notional_usdt": round(peak_net_directional_notional, 2),
        "metrics": summary,
    }
