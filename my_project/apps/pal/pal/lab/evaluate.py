"""Historical evaluation of signals: entries, exits, costs, metrics.

Fill rules (fixed):
* Entry: the first observation on the signal's venue whose available_ts is
  strictly after the decision time. Never the price at decision time and never
  the open of the candle that produced the signal.
* Exit: the first observation on the same venue at or after entry_ts + horizon.
  If no such observation exists, the trade is dropped and counted as open_dropped.
* Side: LONG profits when price rises; SHORT profits when it falls.
* Costs: round-trip taker fee (exact schedule from config cost_model) plus
  slippage on both sides. Funding is UNAVAILABLE in this config and is not modeled.
* Overlap: while a trade is open on (venue, symbol, horizon), later signals on the
  same key are skipped. The skipped count is recorded.

Ranking uses net return after costs. Hit rate is reported for information only
and is never used to rank.
"""
from __future__ import annotations

import math
import random
from typing import Any

from .dataset import Dataset
from .timeline import first_index_after, first_index_at_or_after
from ..research.costs import round_trip_cost_fraction


class EvaluationError(ValueError):
    pass


def _summary(values: list[float], boot_n: int, seed: int) -> dict[str, Any]:
    n = len(values)
    if n == 0:
        return {"n": 0}
    m = sum(values) / n
    out: dict[str, Any] = {"n": n, "mean": m}
    srt = sorted(values)
    out["median"] = srt[n // 2] if n % 2 else (srt[n // 2 - 1] + srt[n // 2]) / 2
    if n >= 2:
        sd = math.sqrt(sum((x - m) ** 2 for x in values) / (n - 1))
        out["std"] = sd
        out["t_stat"] = m / (sd / math.sqrt(n)) if sd > 0 else None
        rng = random.Random(seed)
        boots = []
        for _ in range(boot_n):
            boots.append(sum(values[rng.randrange(n)] for _ in range(n)) / n)
        boots.sort()
        out["ci95_low"] = boots[int(0.025 * (boot_n - 1))]
        out["ci95_high"] = boots[int(0.975 * (boot_n - 1))]
    return out


def _max_drawdown(values: list[float]) -> float:
    peak = 0.0
    cum = 0.0
    worst = 0.0
    for v in values:
        cum += v
        peak = max(peak, cum)
        worst = min(worst, cum - peak)
    return worst


EVALUATION_VERSION = "lab_eval_v3_two_arm"
LEG_MODES = ("base", "hedged")
# v1 = single leg only (first demo, no hedge field). v2 = hedged only. v3 = both arms on the same signals.


def _leg(dataset: Dataset, venue: str, symbol: str, t: int, h: int) -> tuple[int, float, int, float] | None:
    ser = dataset.series(venue, symbol)
    if ser is None:
        raise EvaluationError(f"no series for {(venue, symbol)}")
    ei = first_index_after(ser.avail, t)
    if ei >= len(ser.avail):
        return None
    xi = first_index_at_or_after(ser.avail, ser.avail[ei] + h * 1000)
    if xi >= len(ser.avail):
        return None
    return ser.avail[ei], ser.price[ei], ser.avail[xi], ser.price[xi]


def _evaluate_arm(dataset: Dataset, sigs: list[dict[str, Any]], h: int, mode: str, *, cost_model: dict[str, Any],
                  venue_fee_map: dict[str, str]) -> dict[str, Any]:
    trades: list[dict[str, Any]] = []
    skipped_overlap = 0
    dropped_open = 0
    busy_until: dict[tuple, int] = {}
    for s in sorted(sigs, key=lambda x: (x["decision_ts_ms"], x["venue"], x["symbol"])):
        t = int(s["decision_ts_ms"])
        direction = 1.0 if s["side"] == "LONG" else -1.0
        legs_spec = [(s["venue"], s["symbol"], direction)]
        if mode == "hedged" and s.get("hedge_venue"):
            legs_spec.append((s["hedge_venue"], s["hedge_symbol"], -direction))
        key = tuple((v, sym) for v, sym, _ in legs_spec)
        if key in busy_until and t < busy_until[key]:
            skipped_overlap += 1
            continue
        legs = []
        for v, sym, d in legs_spec:
            lg = _leg(dataset, v, sym, t, h)
            if lg is None:
                legs = None
                break
            legs.append((v, sym, d, lg))
        if legs is None:
            dropped_open += 1
            continue
        gross = 0.0
        cost = 0.0
        leg_out = []
        for v, sym, d, (ent_ts, ent_px, ex_ts, ex_px) in legs:
            fee_ex = venue_fee_map.get(v)
            if fee_ex is None:
                raise EvaluationError(f"no fee mapping for venue {v!r}")
            g = d * (ex_px / ent_px - 1.0)
            gross += g
            cost += round_trip_cost_fraction(cost_model, fee_ex)
            leg_out.append({"venue": v, "symbol": sym, "direction": int(d), "entry_ts_ms": ent_ts,
                            "entry_px": ent_px, "exit_ts_ms": ex_ts, "exit_px": ex_px,
                            "leg_gross_bps": g * 1e4})
        entry_ts = min(x["entry_ts_ms"] for x in leg_out)
        exit_ts = max(x["exit_ts_ms"] for x in leg_out)
        trades.append({"decision_ts_ms": t, "entry_ts_ms": entry_ts, "exit_ts_ms": exit_ts,
                       "side": s["side"], "legs": leg_out, "hedged": len(leg_out) == 2,
                       "gross_bps": gross * 1e4, "cost_bps": cost * 1e4, "net_bps": (gross - cost) * 1e4})
        busy_until[key] = exit_ts
    return {"trades": trades, "skipped_overlap": skipped_overlap, "dropped_open": dropped_open}


def evaluate(dataset: Dataset, signals: list[dict[str, Any]], *, cost_model: dict[str, Any],
             venue_fee_map: dict[str, str], boot_n: int = 1000, seed: int = 17,
             min_horizon_s: int = 1) -> dict[str, Any]:
    """Return {mode: {horizon: {"metrics", "trades"} or {"status": "NOT_TESTABLE_YET"}}} for both arms.

    Both arms see the same signals, fills, and cost model. Only the legs differ:
    base = primary leg only (one round trip); hedged = primary + opposite equal-notional leg.
    A horizon shorter than the data resolution (min_horizon_s) is NOT_TESTABLE_YET.
    """
    by_h: dict[int, list[dict[str, Any]]] = {}
    for s in signals:
        by_h.setdefault(int(s["horizon_s"]), []).append(s)
    out: dict[str, Any] = {m: {} for m in LEG_MODES}
    for h in sorted(by_h):
        for mode in LEG_MODES:
            if h < min_horizon_s:
                out[mode][str(h)] = {"status": "NOT_TESTABLE_YET",
                                     "reason": f"horizon {h}s is below data resolution {min_horizon_s}s"}
                continue
            arm = _evaluate_arm(dataset, by_h[h], h, mode, cost_model=cost_model, venue_fee_map=venue_fee_map)
            trades = arm["trades"]
            gross_v = [t["gross_bps"] for t in trades]
            net_v = [t["net_bps"] for t in trades]
            metrics = _summary(net_v, boot_n, seed)
            metrics["gross_mean_bps"] = (sum(gross_v) / len(gross_v)) if gross_v else None
            metrics["cost_mean_bps"] = (sum(t["cost_bps"] for t in trades) / len(trades)) if trades else None
            metrics["max_drawdown_bps"] = _max_drawdown(net_v) if net_v else None
            metrics["hit_rate_informational_not_ranked"] = (sum(1 for v in net_v if v > 0) / len(net_v)) if net_v else None
            metrics["signals"] = len(by_h[h])
            metrics["hedged_trades"] = sum(1 for t in trades if t["hedged"])
            metrics["skipped_overlap"] = arm["skipped_overlap"]
            metrics["dropped_open"] = arm["dropped_open"]
            out[mode][str(h)] = {"status": "OK", "metrics": metrics, "trades": trades}
    return out
