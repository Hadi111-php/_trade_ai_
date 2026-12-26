"""PHASE 2B — Brain4Meta Combination Experiment (isolated, read-only w.r.t. LIVE).

Tests whether combining V1, V2, Brain_C (condition/quality gate — NEVER an
independent LONG/SHORT signal), and Brain3Independent adds genuine net value
over the best standalone brain across:
  1. V1 alone                      (V1_FLOW_PROXY — no historical l2Book/OI)
  2. V2 alone                      (V2_SWEEP_PROXY — no historical SPOOF_TRAP)
  3. Brain3Independent alone       (BX_MOMENTUM_BURST price momentum)
  4. V1 + V2                       (directional agreement)
  5. V1 + Brain_C                  (V1 gated by TREND/RANGE & liquidity quality)
  6. V1 + V2 + Brain_C             (V1+V2 gated by Brain_C quality)
  7. All 4 sources                 (V1+V2+B3 agreement gated by Brain_C)
  8. Adaptive Brain4Meta           (online causal weight learning ONLY from closed
                                    trades inside Train 0-60%; frozen on Val & Test)

Honest data limitations (explicitly labeled in every output):
* Historical l2Book, OI, raw tick trades, and Bitunix execution stream are NOT
  available for the 4-month 2026-08..11 window.
* V1, V2, and Brain_C run causal proxies from the real Hyperliquid 1m flow CSVs
  (``aggressor_delta``, ``cvd``, ``volume``, ``unique_takers``, ``vwap``,
  ``funding_rate``).
* Real cross-venue HL <-> Bitunix Lead-Lag is measured ONLY on ETH
  ``2026-11-11..2026-11-30`` (28,800 aligned 1m bars); BTC/SOL/HYPE report
  ``UNAVAILABLE_NO_ALIGNED_BITUNIX_SERIES``.
* All execution prices & maker fills use Phase 2A's Optimistic/Base/Conservative
  approximations (``APPROXIMATION_NO_HISTORICAL_L2_TRADES``).
* ``applied_to_live`` is ALWAYS ``False``.
"""
from __future__ import annotations

import collections
import csv
import datetime as dt
import io
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "hyperflow-desk"))

from core.backtest_engine_v2 import (  # noqa: E402
    APPROX_L2_LABEL,
    EXECUTION_PROFILES,
    ExecutionProfile,
    SRC_HL_FUNDING_PROXY,
    SRC_HL_OHLCV_PROXY,
    SRC_HL_SIGNALS,
    _summarize_trades,
    apply_adverse_slippage,
    compute_funding_settlements,
    deterministic_queue_score,
)
from core.historical_warmup import _f, build_1h_trend_events, resample_bars  # noqa: E402

SYMS = ("BTC", "ETH", "SOL", "HYPE")
BITUNIX_ETH_GAP_CSV = Path("/tmp/arena-coding-uploads/bitunix_futures_ETHUSDT_1m_2026-11-11_to_2026-11-30.csv")

SCENARIO_NAMES = (
    "1_V1_PROXY_ONLY",
    "2_V2_PROXY_ONLY",
    "3_B3_ONLY",
    "4_V1_PLUS_V2",
    "5_V1_PLUS_BC",
    "6_V1_V2_PLUS_BC",
    "7_ALL_FOUR",
    "8_BRAIN4_ADAPTIVE",
)

# Frozen Phase 2A execution/risk parameters (zero tuning)
TP_PCT = 3.0
SL_PCT = 1.5
MAX_HOLD_SEC = 28_800.0
FIRE_GAP_SEC = 3_600.0
TARGET_NOTIONAL = 150.0   # 50 USDT * 3x leverage


# --------------------------------------------------------------- data loading

def load_hl_1m_from_git(sym: str) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    for m in ("08", "09", "10", "11"):
        raw = subprocess.check_output(
            ["git", "show", f"origin/main:hyperflow-desk/data/ohlcv_1m_{sym}_2026-{m}.csv"],
            cwd=str(REPO_ROOT), text=True,
        )
        for r in csv.DictReader(io.StringIO(raw)):
            p = dt.datetime.fromisoformat(r["time"].strip()).replace(tzinfo=dt.timezone.utc)
            bv = _f(r.get("buy_vol"))
            sv = _f(r.get("sell_vol"))
            ad = _f(r.get("aggressor_delta"))
            if ad is None and bv is not None and sv is not None:
                ad = bv - sv
            bars.append({
                "symbol": sym,
                "ts": p.timestamp(),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r.get("volume") or 0.0),
                "buy_vol": bv,
                "sell_vol": sv,
                "aggressor_delta": ad,
                "cvd": _f(r.get("cvd")),
                "unique_takers": _f(r.get("unique_takers")),
                "vwap": _f(r.get("vwap")),
                "funding_rate": _f(r.get("funding_rate")),
            })
    bars.sort(key=lambda b: b["ts"])
    ded: list[dict[str, Any]] = []
    prev = -1.0
    for b in bars:
        if b["ts"] != prev:
            ded.append(b)
            prev = b["ts"]
    return ded


def resample_5m_rich(bars_1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    base = resample_bars(bars_1m, 300)
    # Attach aggregated unique_takers & last vwap (causal within closed 5m bucket)
    extra: dict[int, tuple[float, float | None]] = {}
    for b in bars_1m:
        k = int(b["ts"] // 300) * 300
        ut = float(b.get("unique_takers") or 0.0)
        vw = _f(b.get("vwap"))
        if k not in extra:
            extra[k] = (ut, vw)
        else:
            extra[k] = (extra[k][0] + ut, vw if vw is not None else extra[k][1])
    for b in base:
        ut, vw = extra.get(int(b["ts"]), (0.0, None))
        b["unique_takers"] = ut
        b["vwap"] = vw
    return base


def pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-18 or vy <= 1e-18:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(vx * vy)


# --------------------------------------------------------------- lead-lag audit

def measure_real_eth_lead_lag(hl_eth_1m: list[dict[str, Any]]) -> dict[str, Any]:
    """Measure real 1m HL <-> Bitunix Lead-Lag on ETH (2026-11-11..2026-11-30)."""
    if not BITUNIX_ETH_GAP_CSV.exists():
        return {"status": "UNAVAILABLE_MISSING_BITUNIX_ETH_CSV"}
    bx: dict[int, float] = {}
    with BITUNIX_ETH_GAP_CSV.open("r", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            t = int(float(r["ts"]))
            bx[t] = float(r["close"])
    hl = {int(b["ts"]): float(b["close"]) for b in hl_eth_1m if int(b["ts"]) in bx}
    common = sorted(hl.keys())
    if len(common) < 100:
        return {"status": "INSUFFICIENT_OVERLAP", "overlap_bars": len(common)}

    r_hl = [(hl[common[i]] / hl[common[i - 1]] - 1.0) for i in range(1, len(common))]
    r_bx = [(bx[common[i]] / bx[common[i - 1]] - 1.0) for i in range(1, len(common))]
    lags = {}
    for lag in (-3, -2, -1, 0, 1, 2, 3):
        # lag > 0: HL at t predicts Bitunix at t + lag (HL leads)
        if lag > 0:
            c = pearson(r_hl[:-lag], r_bx[lag:])
        elif lag < 0:
            k = -lag
            c = pearson(r_hl[k:], r_bx[:-k])
        else:
            c = pearson(r_hl, r_bx)
        lags[str(lag)] = round(c, 4)

    # Check basis (HL - BX) in bps
    basis_bps = [((hl[t] - bx[t]) / bx[t]) * 10_000.0 for t in common]
    mean_basis = sum(basis_bps) / len(basis_bps)
    std_basis = math.sqrt(sum((x - mean_basis) ** 2 for x in basis_bps) / len(basis_bps))
    return {
        "status": "MEASURED_REAL_ALIGNED_1M",
        "symbol": "ETH",
        "window_utc": "2026-11-11 00:00:00 -> 2026-11-30 23:59:00",
        "aligned_1m_bars": len(common),
        "return_corr_hl_t_vs_bx_t_plus_lag": lags,
        "interpretation": (
            "lag=+1 > lag=-1 implies HL leads Bitunix at 1m resolution; "
            "lag=0 dominance implies near-simultaneous price discovery."
        ),
        "mean_basis_hl_minus_bx_bps": round(mean_basis, 3),
        "std_basis_hl_minus_bx_bps": round(std_basis, 3),
        "other_symbols": {
            "BTC": "UNAVAILABLE_NO_ALIGNED_BITUNIX_SERIES_IN_SANDBOX",
            "SOL": "UNAVAILABLE_NO_ALIGNED_BITUNIX_SERIES_IN_SANDBOX",
            "HYPE": "UNAVAILABLE_NO_ALIGNED_BITUNIX_SERIES_IN_SANDBOX",
        },
    }


# ----------------------------------------------------------- signal generation

def precompute_signals_5m(
    bars_5m: list[dict[str, Any]],
    bars_1h: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Precompute strictly causal per-bar signals for V1_PROXY, V2_PROXY, B3 & Brain_C."""
    trend_events = build_1h_trend_events(bars_1h)
    t_idx = 0
    cur_trend = "FLAT"

    win_c: collections.deque[float] = collections.deque(maxlen=40)
    win_v: collections.deque[float] = collections.deque(maxlen=65)
    win_hl: collections.deque[tuple[float, float]] = collections.deque(maxlen=25)
    win_cvd: collections.deque[float] = collections.deque(maxlen=10)
    win_ad: collections.deque[float] = collections.deque(maxlen=20)
    win_ut: collections.deque[float] = collections.deque(maxlen=65)

    rows: list[dict[str, Any]] = []
    v1_vec: list[float] = []
    v2_vec: list[float] = []
    b3_vec: list[float] = []

    for b in bars_5m:
        ts = float(b["ts"])
        hi, lo, cl, vol = float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume") or 0.0)
        ad = float(b.get("aggressor_delta") or 0.0)
        cvd = float(b.get("cvd") or 0.0)
        ut = float(b.get("unique_takers") or 0.0)
        vw = _f(b.get("vwap"))
        fr = float(b.get("funding_rate") or 0.0)

        while t_idx < len(trend_events) and trend_events[t_idx][0] <= ts:
            cur_trend = trend_events[t_idx][1]
            t_idx += 1

        prior_c = list(win_c)
        prior_v = list(win_v)
        prior_hl = list(win_hl)
        prior_cvd = list(win_cvd)
        prior_ad = list(win_ad)
        prior_ut = list(win_ut)

        v1_sig = 0   # +1 LONG, -1 SHORT, 0 NONE
        v2_sig = 0
        b3_sig = 0
        regime = "RANGE" if cur_trend == "FLAT" else "TREND"
        liq_bucket = "NORMAL"
        bc_quality_ok = False

        if len(prior_c) >= 30 and len(prior_v) >= 20 and len(prior_hl) >= 20 and len(prior_cvd) >= 6:
            # --- Brain_C condition & quality assessment (NEVER outputs LONG/SHORT) ---
            pvols = prior_v[-60:]
            mv = sum(pvols) / len(pvols)
            sd = math.sqrt(sum((x - mv) ** 2 for x in pvols) / len(pvols))
            vz = ((vol - mv) / sd) if sd > 1e-12 else 0.0
            vol_ratio = (vol / mv) if mv > 1e-12 else 1.0
            if vol_ratio >= 1.5:
                liq_bucket = "HIGH_LIQ"
            elif vol_ratio <= 0.65:
                liq_bucket = "LOW_LIQ"
            else:
                liq_bucket = "NORMAL"

            # Healthy liquidity + non-extreme funding crowding (< 5 bps/h)
            put_mean = (sum(prior_ut[-60:]) / len(prior_ut[-60:])) if len(prior_ut) >= 10 else 0.0
            taker_ok = (ut >= 0.75 * put_mean) if put_mean > 0 else True
            bc_quality_ok = bool(taker_ok and liq_bucket != "LOW_LIQ" and abs(fr) <= 0.0005)

            # --- V1_FLOW_PROXY (aggressor_delta Z + 30m CVD + VWAP alignment) ---
            ad_mean = sum(prior_ad[-20:]) / len(prior_ad[-20:]) if prior_ad else 0.0
            ad_sd = math.sqrt(sum((x - ad_mean) ** 2 for x in prior_ad[-20:]) / max(1, len(prior_ad[-20:])))
            ad_z = ((ad - ad_mean) / ad_sd) if ad_sd > 1e-12 else 0.0
            cvd_delta = cvd - prior_cvd[-6]
            vw_ok_l = (cl >= vw) if vw is not None else True
            vw_ok_s = (cl <= vw) if vw is not None else True
            if ad_z >= 1.5 and cvd_delta > 0 and vw_ok_l:
                v1_sig = 1
            elif ad_z <= -1.5 and cvd_delta < 0 and vw_ok_s:
                v1_sig = -1

            # --- V2_SWEEP_PROXY (volume spike Z>=2.0 + wick sweep/reclaim) ---
            prev_hi = max(x[0] for x in prior_hl[-20:])
            prev_lo = min(x[1] for x in prior_hl[-20:])
            if vz >= 2.0:
                if lo < prev_lo and cl > prev_lo:
                    v2_sig = 1   # swept lows & reclaimed -> LONG reversion
                elif hi > prev_hi and cl < prev_hi:
                    v2_sig = -1  # swept highs & rejected -> SHORT reversion

            # --- Brain3Independent frozen BX_MOMENTUM_BURST (thr_mult=3.0 => 0.36% over 10 bars) ---
            ref = prior_c[-10]
            if ref > 0:
                chg = (cl / ref - 1.0) * 100.0
                if chg >= 0.36:
                    b3_sig = 1
                elif chg <= -0.36:
                    b3_sig = -1

            v1_vec.append(float(v1_sig))
            v2_vec.append(float(v2_sig))
            b3_vec.append(float(b3_sig))

        rows.append({
            "bar": b,
            "ts": ts,
            "v1": v1_sig,
            "v2": v2_sig,
            "b3": b3_sig,
            "trend_1h": cur_trend,
            "regime": regime,
            "liq_bucket": liq_bucket,
            "bc_quality_ok": bc_quality_ok,
        })

        win_c.append(cl)
        win_v.append(vol)
        win_hl.append((hi, lo))
        win_cvd.append(cvd)
        win_ad.append(ad)
        win_ut.append(ut)

    corr = {
        "V1_vs_V2": round(pearson(v1_vec, v2_vec), 4),
        "V1_vs_B3": round(pearson(v1_vec, b3_vec), 4),
        "V2_vs_B3": round(pearson(v2_vec, b3_vec), 4),
        "signal_counts": {
            "V1": sum(1 for x in v1_vec if x != 0),
            "V2": sum(1 for x in v2_vec if x != 0),
            "B3": sum(1 for x in b3_vec if x != 0),
            "V1_agree_V2": sum(1 for a, b in zip(v1_vec, v2_vec) if a != 0 and a == b),
            "V1_agree_B3": sum(1 for a, c in zip(v1_vec, b3_vec) if a != 0 and a == c),
            "V1_agree_V2_B3": sum(1 for a, b, c in zip(v1_vec, v2_vec, b3_vec) if a != 0 and a == b == c),
        },
    }
    return rows, corr


# ----------------------------------------------------------- scenario decision

def decide_signal(scenario: str, row: dict[str, Any], adaptive_state: dict[str, Any] | None) -> tuple[str | None, str | None, str]:
    """Return (side, reject_reason, combo_key)."""
    v1, v2, b3 = row["v1"], row["v2"], row["b3"]
    bc_ok = bool(row["bc_quality_ok"])
    trend = row["trend_1h"]
    regime = row["regime"]
    liq = row["liq_bucket"]

    def _side(x: int) -> str | None:
        return "LONG" if x > 0 else ("SHORT" if x < 0 else None)

    def _trend_ok(s: str) -> bool:
        return (s == "LONG" and trend == "UP") or (s == "SHORT" and trend == "DOWN")

    if scenario == "1_V1_PROXY_ONLY":
        return _side(v1), None, "V1"
    if scenario == "2_V2_PROXY_ONLY":
        return _side(v2), None, "V2"
    if scenario == "3_B3_ONLY":
        return _side(b3), None, "B3"
    if scenario == "4_V1_PLUS_V2":
        if v1 != 0 and v1 == v2:
            return _side(v1), None, "V1+V2"
        return None, ("V1_V2_DISAGREE" if (v1 != 0 or v2 != 0) else None), "V1+V2"
    if scenario == "5_V1_PLUS_BC":
        if v1 == 0:
            return None, None, "V1+BC"
        s = _side(v1)
        if not bc_ok:
            return None, "BC_QUALITY_REJECT", "V1+BC"
        if not _trend_ok(s):  # type: ignore[arg-type]
            return None, "BC_TREND_REJECT", "V1+BC"
        return s, None, "V1+BC"
    if scenario == "6_V1_V2_PLUS_BC":
        if not (v1 != 0 and v1 == v2):
            return None, ("V1_V2_DISAGREE" if (v1 != 0 or v2 != 0) else None), "V1+V2+BC"
        s = _side(v1)
        if not bc_ok:
            return None, "BC_QUALITY_REJECT", "V1+V2+BC"
        if not _trend_ok(s):  # type: ignore[arg-type]
            return None, "BC_TREND_REJECT", "V1+V2+BC"
        return s, None, "V1+V2+BC"
    if scenario == "7_ALL_FOUR":
        if not (v1 != 0 and v1 == v2 == b3):
            return None, ("NOT_UNANIMOUS_4" if (v1 != 0 or v2 != 0 or b3 != 0) else None), "ALL4"
        s = _side(v1)
        if not bc_ok or not _trend_ok(s):  # type: ignore[arg-type]
            return None, "BC_GATE_REJECT", "ALL4"
        return s, None, "ALL4"
    if scenario == "8_BRAIN4_ADAPTIVE":
        assert adaptive_state is not None
        # Collect active directional votes & compute regime-conditioned score strictly from PAST closed outcomes
        votes = []
        if v1 != 0:
            votes.append(("V1", v1))
        if v2 != 0:
            votes.append(("V2", v2))
        if b3 != 0:
            votes.append(("B3", b3))
        if not votes:
            return None, None, "B4_NONE"
        raw_sum = sum(d for _, d in votes)
        if raw_sum == 0:
            return None, "B4_CONFLICT", "B4_CONFLICT"
        cand = "LONG" if raw_sum > 0 else "SHORT"
        sources_tag = "+".join(sorted(name for name, d in votes if (d > 0) == (cand == "LONG")))
        ctx_key = f"{regime}|{liq}|{sources_tag}"
        # Learned prior: average net expectancy per trade (shrunk toward 0.0 with k=10 pseudo-trades)
        st = adaptive_state["ctx"].get(ctx_key)
        n_obs = st["n"] if st else 0
        sum_pnl = st["sum_net"] if st else 0.0
        # Before enough observations (warm-up inside Train), require BC quality + >=2 agreeing sources
        if n_obs < 8:
            if len(sources_tag.split("+")) >= 2 and bc_ok and _trend_ok(cand):
                return cand, None, ctx_key
            return None, "B4_WARMUP_REJECT", ctx_key
        shrunk_exp = sum_pnl / (n_obs + 10.0)
        if shrunk_exp > 0.0 and bc_ok:
            return cand, None, ctx_key
        return None, "B4_NEG_EXPECTANCY_REJECT", ctx_key
    raise ValueError(scenario)


# ----------------------------------------------------------- simulation engine

def simulate_scenario(
    symbol: str,
    rows: list[dict[str, Any]],
    fund_pairs: list[tuple[float, float]],
    scenario: str,
    profile: ExecutionProfile,
    *,
    capture_rejected: bool = True,
) -> dict[str, Any]:
    """Causal execution using Phase 2A maker/funding/slippage accounting."""
    n = len(rows)
    val_start = float(rows[int(n * 0.60)]["ts"])
    test_start = float(rows[int(n * 0.80)]["ts"])
    train_end = val_start

    pending: dict[str, Any] | None = None
    pos: dict[str, Any] | None = None
    last_fire = -1e18
    trades: list[dict[str, Any]] = []
    rejected_events: list[dict[str, Any]] = []
    last_rej_ts = -1e18
    adaptive_state: dict[str, Any] = {"ctx": {}}
    order_stats = {"orders_placed": 0, "full_fills": 0, "partial_fills": 0, "queue_misses": 0, "expired_cancels": 0}

    def _split(ts: float) -> str:
        return "test" if ts > test_start else ("validation" if ts > val_start else "train")

    def _close(exit_px_raw: float, ts: float, reason: str, is_maker_exit: bool) -> None:
        nonlocal pos
        assert pos is not None
        side = pos["side"]
        notional = pos["filled_notional"]
        entry_px = pos["entry_px"]
        if is_maker_exit:
            exec_exit_px = exit_px_raw
            exit_fee_bps = profile.maker_tp_fee_bps
        else:
            slip = profile.sl_slippage_bps + profile.spread_bps * 0.5
            exec_exit_px = apply_adverse_slippage(exit_px_raw, side, slip, is_entry=False)
            exit_fee_bps = profile.taker_exit_fee_bps
        ret = (exec_exit_px / entry_px - 1.0) if side == "LONG" else (entry_px / exec_exit_px - 1.0)
        gross = notional * ret
        ef = notional * (pos["entry_fee_bps"] / 10_000.0)
        xf = notional * (exit_fee_bps / 10_000.0)
        tfee = ef + xf
        fpnl, fevs = compute_funding_settlements(
            side=side, notional_usdt=notional, entry_ts=pos["entry_ts"], exit_ts=ts,
            rate_lookup=fund_pairs, interval_sec=profile.funding_interval_sec,
        )
        net = gross - tfee + fpnl
        ets = pos["entry_ts"]
        tr = {
            "symbol": symbol, "entry_ts": ets, "exit_ts": ts, "side": side,
            "exit_reason": reason, "regime": pos["regime"], "liq_bucket": pos["liq_bucket"],
            "combo_key": pos["combo_key"], "notional": notional,
            "gross_pnl": gross, "entry_fee": ef, "exit_fee": xf, "total_fee": tfee,
            "funding_pnl": fpnl, "funding_events_count": len(fevs), "net_pnl": net,
            "split": _split(ets),
        }
        trades.append(tr)
        # Strict causal learning ONLY inside Train split using closed outcome available AT exit_ts
        if scenario == "8_BRAIN4_ADAPTIVE" and ts <= train_end:
            st = adaptive_state["ctx"].setdefault(pos["combo_key"], {"n": 0, "sum_net": 0.0})
            st["n"] += 1
            st["sum_net"] += net
        pos = None

    for idx, row in enumerate(rows):
        b = row["bar"]
        ts = float(row["ts"])
        hi, lo, cl = float(b["high"]), float(b["low"]), float(b["close"])
        filled_this_bar = False

        if pending is not None and pos is None:
            if ts > pending["expires_ts"]:
                pending = None
                order_stats["expired_cancels"] += 1
            else:
                lp = pending["limit_px"]
                side = pending["side"]
                pen_bps = ((lp - lo) / lp * 10_000.0) if side == "LONG" else ((hi - lp) / lp * 10_000.0)
                if pen_bps >= profile.penetration_bps:
                    shallow = pen_bps <= max(profile.penetration_bps, profile.partial_fill_threshold_bps)
                    if shallow and profile.queue_fill_prob < 1.0 and deterministic_queue_score(symbol, ts, side) > profile.queue_fill_prob:
                        order_stats["queue_misses"] += 1
                    else:
                        fr = profile.partial_fill_ratio if (shallow and profile.partial_fill_ratio < 1.0) else 1.0
                        fnot = TARGET_NOTIONAL * fr
                        ep = apply_adverse_slippage(lp, side, profile.adverse_selection_bps, is_entry=True)
                        pos = {
                            "entry_ts": ts, "entry_px": ep, "side": side,
                            "filled_notional": fnot, "entry_fee_bps": profile.maker_entry_fee_bps,
                            "regime": pending["regime"], "liq_bucket": pending["liq_bucket"],
                            "combo_key": pending["combo_key"],
                            "tp_px": ep * (1.0 + TP_PCT / 100.0) if side == "LONG" else ep * (1.0 - TP_PCT / 100.0),
                            "sl_px": ep * (1.0 - SL_PCT / 100.0) if side == "LONG" else ep * (1.0 + SL_PCT / 100.0),
                        }
                        order_stats["partial_fills" if fr < 0.999 else "full_fills"] += 1
                        filled_this_bar = True
                        pending = None

        if pos is not None:
            s = pos["side"]
            sl_hit = (lo <= pos["sl_px"]) if s == "LONG" else (hi >= pos["sl_px"])
            tp_hit = (hi >= pos["tp_px"]) if s == "LONG" else (lo <= pos["tp_px"])
            if filled_this_bar:
                if profile.check_same_candle_sl and sl_hit:
                    _close(pos["sl_px"], ts, "EXIT_SL", is_maker_exit=False)
                elif (not profile.forbid_same_candle_tp) and tp_hit:
                    _close(pos["tp_px"], ts, "EXIT_TP", is_maker_exit=True)
            else:
                if sl_hit:
                    _close(pos["sl_px"], ts, "EXIT_SL", is_maker_exit=False)
                elif tp_hit:
                    _close(pos["tp_px"], ts, "EXIT_TP", is_maker_exit=True)
                elif (ts - pos["entry_ts"]) >= MAX_HOLD_SEC:
                    _close(cl, ts, "EXIT_TIME_LIMIT", is_maker_exit=False)

        if pos is None and pending is None and (ts - last_fire) >= FIRE_GAP_SEC:
            side, rej_reason, combo_key = decide_signal(scenario, row, adaptive_state if scenario == "8_BRAIN4_ADAPTIVE" else None)
            if side is not None:
                last_fire = ts
                lp = cl * (1.0 - profile.maker_offset_pct / 100.0) if side == "LONG" else cl * (1.0 + profile.maker_offset_pct / 100.0)
                pending = {
                    "limit_px": lp, "side": side, "expires_ts": ts + profile.maker_wait_bars * 300.0,
                    "regime": row["regime"], "liq_bucket": row["liq_bucket"], "combo_key": combo_key,
                }
                order_stats["orders_placed"] += 1
            elif capture_rejected and rej_reason is not None and rej_reason.endswith("REJECT") and (ts - last_rej_ts) >= FIRE_GAP_SEC:
                # Counterfactual evaluation of rejected directional signal (reporting only, rate-limited to 1/fire_gap!)
                cand = "LONG" if (row["v1"] + row["v2"] + row["b3"]) > 0 else ("SHORT" if (row["v1"] + row["v2"] + row["b3"]) < 0 else None)
                if cand is not None:
                    last_rej_ts = ts
                    cf_net = _eval_counterfactual(rows, idx, cand, profile, fund_pairs)
                    rejected_events.append({"split": _split(ts), "reason": rej_reason, "net_pnl": cf_net})

    if pos is not None:
        _close(float(rows[-1]["bar"]["close"]), float(rows[-1]["ts"]), "EXIT_TIME_LIMIT", is_maker_exit=False)

    # Regime & liquidity breakdown
    by_regime = {
        rg: _summarize_trades([t for t in trades if t["regime"] == rg])
        for rg in ("TREND", "RANGE")
    }
    by_liq = {
        lq: _summarize_trades([t for t in trades if t["liq_bucket"] == lq])
        for lq in ("HIGH_LIQ", "NORMAL", "LOW_LIQ")
    }
    rej_all = rejected_events
    rej_summary = {
        "count": len(rej_all),
        "avg_cf_net_usdt": round(sum(r["net_pnl"] for r in rej_all) / len(rej_all), 4) if rej_all else 0.0,
        "sum_cf_net_usdt": round(sum(r["net_pnl"] for r in rej_all), 4),
        "saved_usdt": round(-sum(r["net_pnl"] for r in rej_all), 4),
        "by_reason": {
            k: {
                "count": len([r for r in rej_all if r["reason"] == k]),
                "sum_cf_net_usdt": round(sum(r["net_pnl"] for r in rej_all if r["reason"] == k), 4),
            }
            for k in sorted({r["reason"] for r in rej_all})
        },
    }
    return {
        "all": _summarize_trades(trades),
        "train": _summarize_trades([t for t in trades if t["split"] == "train"]),
        "validation": _summarize_trades([t for t in trades if t["split"] == "validation"]),
        "test": _summarize_trades([t for t in trades if t["split"] == "test"]),
        "by_regime": by_regime,
        "by_liquidity": by_liq,
        "order_stats": order_stats,
        "rejected_counterfactual": rej_summary,
        "learned_contexts_count": len(adaptive_state["ctx"]) if scenario == "8_BRAIN4_ADAPTIVE" else 0,
        "_trades": trades,
    }


def _eval_counterfactual(
    rows: list[dict[str, Any]],
    start_idx: int,
    side: str,
    profile: ExecutionProfile,
    fund_pairs: list[tuple[float, float]],
) -> float:
    b0 = rows[start_idx]["bar"]
    ep = float(b0["close"])
    ets = float(b0["ts"])
    tp = ep * (1.0 + TP_PCT / 100.0) if side == "LONG" else ep * (1.0 - TP_PCT / 100.0)
    sl = ep * (1.0 - SL_PCT / 100.0) if side == "LONG" else ep * (1.0 + SL_PCT / 100.0)
    exit_px = ep
    exit_ts = ets
    is_tp = False
    for j in range(start_idx + 1, min(len(rows), start_idx + 97)):  # up to 8h
        bj = rows[j]["bar"]
        hj, lj, cj, tj = float(bj["high"]), float(bj["low"]), float(bj["close"]), float(bj["ts"])
        if (lj <= sl) if side == "LONG" else (hj >= sl):
            exit_px = apply_adverse_slippage(sl, side, profile.sl_slippage_bps + profile.spread_bps * 0.5, is_entry=False)
            exit_ts = tj
            break
        if (hj >= tp) if side == "LONG" else (lj <= tp):
            exit_px = tp
            exit_ts = tj
            is_tp = True
            break
        exit_px = cj
        exit_ts = tj
    ret = (exit_px / ep - 1.0) if side == "LONG" else (ep / exit_px - 1.0)
    gross = TARGET_NOTIONAL * ret
    fee = TARGET_NOTIONAL * ((profile.maker_entry_fee_bps + (profile.maker_tp_fee_bps if is_tp else profile.taker_exit_fee_bps)) / 10_000.0)
    fpnl, _ = compute_funding_settlements(
        side=side, notional_usdt=TARGET_NOTIONAL, entry_ts=ets, exit_ts=exit_ts,
        rate_lookup=fund_pairs, interval_sec=profile.funding_interval_sec,
    )
    return gross - fee + fpnl


def main() -> int:
    hl_1m: dict[str, list[dict[str, Any]]] = {}
    rows_5m: dict[str, list[dict[str, Any]]] = {}
    fund_map: dict[str, list[tuple[float, float]]] = {}
    signal_corrs: dict[str, Any] = {}
    print("Loading 4-month HL datasets...", flush=True)
    for sym in SYMS:
        b1 = load_hl_1m_from_git(sym)
        hl_1m[sym] = b1
        b5 = resample_5m_rich(b1)
        b1h = resample_bars(b1, 3600)
        fund_map[sym] = [(float(b["ts"]), float(b["funding_rate"])) for b in b1h if b.get("funding_rate") is not None]
        rows_5m[sym], signal_corrs[sym] = precompute_signals_5m(b5, b1h)
        print(f"  {sym}: {len(b5)} 5m bars", flush=True)

    lead_lag = measure_real_eth_lead_lag(hl_1m["ETH"])

    report: dict[str, Any] = {
        "schema_version": "2B.1",
        "baseline_commits_preserved": ["6f556ec", "5dd91db"],
        "applied_to_live": False,
        "provenance": {
            "signal_flow_source": SRC_HL_SIGNALS,
            "ohlcv_exec_source": SRC_HL_OHLCV_PROXY,
            "funding_source": SRC_HL_FUNDING_PROXY,
            "execution_fidelity": APPROX_L2_LABEL,
            "brain_proxies": {
                "V1": "V1_FLOW_PROXY (aggressor_delta Z + 30m CVD + VWAP; NO historical l2Book/OI)",
                "V2": "V2_SWEEP_PROXY (vol Z>=2.0 + wick sweep/reclaim; NO historical SPOOF_TRAP)",
                "Brain_C": "BRAIN_C_CONDITION_GATE (TREND/RANGE + volume/taker liquidity + funding crowding; NEVER outputs LONG/SHORT)",
                "Brain3Independent": "BX_MOMENTUM_BURST (frozen price momentum)",
            },
        },
        "lead_lag_analysis": lead_lag,
        "signal_correlations": signal_corrs,
        "scenarios": {},
    }

    for pname in ("optimistic", "base", "conservative"):
        prof = EXECUTION_PROFILES[pname]
        report["scenarios"][pname] = {}
        for sc in SCENARIO_NAMES:
            per_sym: dict[str, Any] = {}
            all_tr: list[dict[str, Any]] = []
            oos_tr: list[dict[str, Any]] = []
            tot_rej = {"count": 0, "sum_cf_net_usdt": 0.0, "saved_usdt": 0.0}
            for sym in SYMS:
                r = simulate_scenario(sym, rows_5m[sym], fund_map[sym], sc, prof)
                tr_list = r.pop("_trades")
                all_tr.extend(tr_list)
                oos_tr.extend(t for t in tr_list if t["split"] == "test")
                per_sym[sym] = r
                tot_rej["count"] += r["rejected_counterfactual"]["count"]
                tot_rej["sum_cf_net_usdt"] += r["rejected_counterfactual"]["sum_cf_net_usdt"]
                tot_rej["saved_usdt"] += r["rejected_counterfactual"]["saved_usdt"]
            all_tr_s = sorted(all_tr, key=lambda t: (t["exit_ts"], t["entry_ts"]))
            oos_tr_s = sorted(oos_tr, key=lambda t: (t["exit_ts"], t["entry_ts"]))
            report["scenarios"][pname][sc] = {
                "portfolio_all": _summarize_trades(all_tr_s),
                "portfolio_test_oos": _summarize_trades(oos_tr_s),
                "rejected_portfolio": {k: round(v, 4) if isinstance(v, float) else v for k, v in tot_rej.items()},
                "symbols": per_sym,
            }

    # Compute value-add deltas vs best standalone brain (scenarios 1..3)
    summary_deltas: dict[str, Any] = {}
    for pname in ("optimistic", "base", "conservative"):
        standalone = ("1_V1_PROXY_ONLY", "2_V2_PROXY_ONLY", "3_B3_ONLY")
        best_all_sc = max(standalone, key=lambda s: report["scenarios"][pname][s]["portfolio_all"]["net_pnl_usdt"])
        best_oos_sc = max(standalone, key=lambda s: report["scenarios"][pname][s]["portfolio_test_oos"]["net_pnl_usdt"])
        best_all_net = report["scenarios"][pname][best_all_sc]["portfolio_all"]["net_pnl_usdt"]
        best_oos_net = report["scenarios"][pname][best_oos_sc]["portfolio_test_oos"]["net_pnl_usdt"]
        deltas = {}
        for sc in SCENARIO_NAMES:
            d_all = round(report["scenarios"][pname][sc]["portfolio_all"]["net_pnl_usdt"] - best_all_net, 2)
            d_oos = round(report["scenarios"][pname][sc]["portfolio_test_oos"]["net_pnl_usdt"] - best_oos_net, 2)
            deltas[sc] = {"delta_vs_best_standalone_all": d_all, "delta_vs_best_standalone_oos": d_oos}
        summary_deltas[pname] = {
            "best_standalone_all": best_all_sc,
            "best_standalone_all_net": best_all_net,
            "best_standalone_oos": best_oos_sc,
            "best_standalone_oos_net": best_oos_net,
            "deltas": deltas,
        }
    report["comparison_vs_best_standalone"] = summary_deltas

    out_json = REPO_ROOT / "analysis" / "phase2b-brain4meta-report.json"
    out_md = REPO_ROOT / "analysis" / "phase2b-brain4meta-report.md"
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    # Build Markdown report
    lines = [
        "# PHASE 2B — Brain4Meta Combination Experiment Report",
        "",
        f"- **Baseline commits preserved:** `6f556ec`, `5dd91db` | **`applied_to_live`:** `false`",
        "- **Frozen params:** `5m | TP 3.0% / SL 1.5% | max_hold=8h | fire_gap=3600s | notional=150 USDT (50×3x)`",
        "- **Important disclosure:** Historical `l2Book`, `OI`, raw `trades`, and Bitunix tick streams are **unavailable**. `V1`, `V2`, and `Brain_C` run causal proxies on real Hyperliquid 4-month (`2026-08..11`) flow CSVs (`aggressor_delta`, `cvd`, `unique_takers`, `vwap`, `funding_rate`). Maker execution uses `APPROXIMATION_NO_HISTORICAL_L2_TRADES`.",
        "",
        "## 1. Cross-Venue Lead-Lag (`ETH`, Real Aligned `1m` Data)",
        f"- Status: `{lead_lag.get('status')}` | Bars: `{lead_lag.get('aligned_1m_bars')}` (`{lead_lag.get('window_utc')}`)",
        f"- Return corr `HL(t) vs Bitunix(t+lag)`: `{json.dumps(lead_lag.get('return_corr_hl_t_vs_bx_t_plus_lag'))}`",
        f"- Mean basis `HL - Bitunix`: `{lead_lag.get('mean_basis_hl_minus_bx_bps')} bps` (std: `{lead_lag.get('std_basis_hl_minus_bx_bps')} bps`)",
        "- `BTC`, `SOL`, `HYPE`: `UNAVAILABLE_NO_ALIGNED_BITUNIX_SERIES_IN_SANDBOX`",
        "",
        "## 2. Signal Correlation Matrix (Causal `5m` Bars)",
        "| Symbol | V1 vs V2 | V1 vs B3 | V2 vs B3 | Counts (V1/V2/B3) | Agree (V1=V2 / V1=B3 / All3) |",
        "|---|---:|---:|---:|---|---|",
    ]
    for sym in SYMS:
        sc_ = signal_corrs[sym]
        cnt = sc_["signal_counts"]
        lines.append(
            f"| **{sym}** | {sc_['V1_vs_V2']} | {sc_['V1_vs_B3']} | {sc_['V2_vs_B3']} | {cnt['V1']}/{cnt['V2']}/{cnt['B3']} | {cnt['V1_agree_V2']} / {cnt['V1_agree_B3']} / {cnt['V1_agree_V2_B3']} |"
        )

    for pname in ("base", "optimistic", "conservative"):
        sd = summary_deltas[pname]
        lines += [
            "",
            f"## 3. Scenario Comparison — **`{pname.upper()}`** (Best Standalone: ALL=`{sd['best_standalone_all']}` `{sd['best_standalone_all_net']:+.2f}`, OOS=`{sd['best_standalone_oos']}` `{sd['best_standalone_oos_net']:+.2f}`)",
            "| Scenario | ALL n | WR% | Gross | Fee | Fund | **ALL Net** | PF | DD% | OOS n | **OOS Net** | OOS PF | Δ vs Best (ALL / OOS) | Rej n / Saved |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ]
        for sc in SCENARIO_NAMES:
            d = report["scenarios"][pname][sc]
            a, o, rj = d["portfolio_all"], d["portfolio_test_oos"], d["rejected_portfolio"]
            dl = sd["deltas"][sc]
            lines.append(
                f"| `{sc}` | {a['n_trades']} | {a['win_rate_pct']}% | {a['gross_pnl_usdt']:+.2f} | {a['total_fee_usdt']:.2f} | {a['funding_pnl_usdt']:+.2f} | **{a['net_pnl_usdt']:+.2f}** | {a['profit_factor']} | {a['max_drawdown_pct']}% | {o['n_trades']} | **{o['net_pnl_usdt']:+.2f}** | {o['profit_factor']} | {dl['delta_vs_best_standalone_all']:+.2f} / {dl['delta_vs_best_standalone_oos']:+.2f} | {rj['count']} / {rj['saved_usdt']:+.2f} |"
            )

    lines += [
        "",
        "## 4. Per-Symbol Breakdown (`BASE` Scenario — ALL 4 Months & OOS Test 20%)",
        "| Scenario | BTC (Net/PF/OOS) | ETH (Net/PF/OOS) | SOL (Net/PF/OOS) | HYPE (Net/PF/OOS) |",
        "|---|---|---|---|---|",
    ]
    for sc in SCENARIO_NAMES:
        cells = []
        for sym in SYMS:
            sr = report["scenarios"]["base"][sc]["symbols"][sym]
            cells.append(f"{sr['all']['net_pnl_usdt']:+.2f} / {sr['all']['profit_factor']} / {sr['test']['net_pnl_usdt']:+.2f}")
        lines.append(f"| `{sc}` | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## 5. Regime (`TREND` vs `RANGE`) & Liquidity Breakdown (`BASE` — Key Scenarios)",
        "| Scenario | TREND (n / Net / PF) | RANGE (n / Net / PF) | HIGH_LIQ (n / Net) | NORMAL (n / Net) | LOW_LIQ (n / Net) |",
        "|---|---|---|---|---|---|",
    ]
    for sc in ("1_V1_PROXY_ONLY", "2_V2_PROXY_ONLY", "3_B3_ONLY", "5_V1_PLUS_BC", "7_ALL_FOUR", "8_BRAIN4_ADAPTIVE"):
        syms_d = report["scenarios"]["base"][sc]["symbols"]
        def _agg(cat, key):
            n_ = sum(syms_d[s][cat][key]["n_trades"] for s in SYMS)
            net_ = sum(syms_d[s][cat][key]["net_pnl_usdt"] for s in SYMS)
            return n_, net_
        tn, tnet = _agg("by_regime", "TREND")
        rn, rnet = _agg("by_regime", "RANGE")
        hn, hnet = _agg("by_liquidity", "HIGH_LIQ")
        nn, nnet = _agg("by_liquidity", "NORMAL")
        ln, lnet = _agg("by_liquidity", "LOW_LIQ")
        lines.append(f"| `{sc}` | {tn} / {tnet:+.2f} | {rn} / {rnet:+.2f} | {hn} / {hnet:+.2f} | {nn} / {nnet:+.2f} | {ln} / {lnet:+.2f} |")

    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
