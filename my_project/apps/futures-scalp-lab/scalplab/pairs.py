"""Pure-stdlib, causal ETH/BTC pairs-trading baseline and matched controls.

Signals are calculated at hourly closes from information available through t-1
(for beta and the spread reference distribution) plus the current close. Orders
are filled at the next candle's open to avoid same-close execution lookahead.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .data import Candle, csv_candles
from .config import LabConfig

HOUR_MS = 60 * 60 * 1000


@dataclass(frozen=True)
class PairPoint:
    ts: int
    beta: Optional[float]
    spread: Optional[float]
    zscore: Optional[float]


@dataclass(frozen=True)
class TradeWindow:
    """A baseline trade's causal signal/exit times; fills use subsequent opens."""
    signal_i: int
    entry_i: int
    exit_signal_i: int
    exit_i: int
    direction: int       # +1 long spread; -1 short spread
    beta: float
    entry_zscore: float
    exit_reason: str


def align_pair(eth: Sequence[Candle], btc: Sequence[Candle],
               expected_interval_ms: int = HOUR_MS) -> Tuple[List[Candle], List[Candle]]:
    """Align by timestamp; reject duplicate/out-of-order/non-hourly shared data."""
    def index(rows, label):
        out = {}
        previous = None
        for candle in rows:
            if candle.ts in out:
                raise ValueError(f"duplicate {label} timestamp: {candle.ts}")
            if previous is not None and candle.ts <= previous:
                raise ValueError(f"{label} timestamps are not strictly increasing")
            out[candle.ts] = candle
            previous = candle.ts
        return out

    eth_by_ts, btc_by_ts = index(eth, "ETH"), index(btc, "BTC")
    common = sorted(eth_by_ts.keys() & btc_by_ts.keys())
    if len(common) < 2:
        raise ValueError("ETH/BTC CSVs have fewer than two common timestamps")
    if expected_interval_ms and any(
            b - a != expected_interval_ms for a, b in zip(common, common[1:])):
        raise ValueError("aligned pair data must be continuous hourly candles")
    return ([eth_by_ts[ts] for ts in common],
            [btc_by_ts[ts] for ts in common])


def _ols_beta(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    """OLS slope of log(ETH) on log(BTC), with intercept, finite inputs only."""
    n = len(x)
    if n < 2:
        return None
    mx, my = sum(x) / n, sum(y) / n
    var_x = sum((value - mx) ** 2 for value in x)
    if not math.isfinite(var_x) or var_x <= 1e-18:
        return None
    beta = sum((a - mx) * (b - my) for a, b in zip(x, y)) / var_x
    return beta if math.isfinite(beta) else None


def build_pair_points(eth: Sequence[Candle], btc: Sequence[Candle],
                      window: int = 168) -> Tuple[List[Candle], List[Candle], List[PairPoint]]:
    """Create rolling beta and z-score with strictly prior 168-hour windows.

    At t, beta is the OLS slope from [t-window, t). The current spread uses
    current closes and beta_t. Its z-score is standardized against the previous
    window's log-spreads computed with that same beta_t; current spread is not
    included in its own mean/std. Sample standard deviation (ddof=1) is used.
    """
    if window < 2:
        raise ValueError("rolling window must be at least two candles")
    eth_aligned, btc_aligned = align_pair(eth, btc)
    log_eth, log_btc = [], []
    for i, (e, b) in enumerate(zip(eth_aligned, btc_aligned)):
        if e.c <= 0 or b.c <= 0 or not math.isfinite(e.c + b.c):
            raise ValueError(f"non-positive/non-finite close at aligned index {i}")
        log_eth.append(math.log(e.c))
        log_btc.append(math.log(b.c))

    points: List[PairPoint] = []
    for i in range(len(eth_aligned)):
        if i < window:
            points.append(PairPoint(eth_aligned[i].ts, None, None, None))
            continue
        start = i - window
        beta = _ols_beta(log_btc[start:i], log_eth[start:i])
        if beta is None or beta <= 0:
            points.append(PairPoint(eth_aligned[i].ts, beta, None, None))
            continue
        historical_spreads = [log_eth[j] - beta * log_btc[j]
                              for j in range(start, i)]
        mean = sum(historical_spreads) / window
        variance = sum((value - mean) ** 2 for value in historical_spreads) / (window - 1)
        std = math.sqrt(max(variance, 0.0))
        spread = log_eth[i] - beta * log_btc[i]
        if std <= 1e-12 or not math.isfinite(std):
            points.append(PairPoint(eth_aligned[i].ts, beta, spread, None))
            continue
        zscore = (spread - mean) / std
        points.append(PairPoint(eth_aligned[i].ts, beta, spread,
                                zscore if math.isfinite(zscore) else None))
    return eth_aligned, btc_aligned, points


def make_baseline_trade_windows(points: Sequence[PairPoint], test_start: int,
                                entry_z: float = 2.0, exit_z: float = 0.3,
                                stop_z: float = 3.8, max_hold_hours: int = 48,
                                interval_ms: int = HOUR_MS) -> List[TradeWindow]:
    """Generate single-pair-position trade windows using close->next-open fills.

    While flat, any close with |z|>=entry_z creates an entry signal (literal
    level rule); exits are triggered at close by mean-reversion, structural stop,
    or elapsed max hold. All fills occur at the next hourly open. After a close,
    the next decision is not made until the following candle, so there is no
    same-close re-entry. The fixed beta and direction are set at the signal.
    """
    if not (0 < exit_z < entry_z < stop_z):
        raise ValueError("require 0 < exit_z < entry_z < stop_z")
    if max_hold_hours <= 0 or interval_ms <= 0:
        raise ValueError("max holding time and interval must be positive")

    windows: List[TradeWindow] = []
    position = None
    n = len(points)
    for i in range(max(test_start, 0), n - 1):
        point = points[i]
        if position is None:
            if (point.zscore is None or abs(point.zscore) < entry_z or
                    point.beta is None or point.beta <= 0):
                continue
            # Leave enough future bars to execute the 48-hour time exit at next open.
            entry_i = i + 1
            if points[-1].ts - points[entry_i].ts < max_hold_hours * HOUR_MS:
                continue
            position = {
                "signal_i": i,
                "entry_i": entry_i,
                "direction": -1 if point.zscore >= entry_z else 1,
                "beta": point.beta,
                "entry_zscore": point.zscore,
            }
            continue

        entry_ts = points[position["entry_i"]].ts
        held_at_close_ms = point.ts + interval_ms - entry_ts
        reason = None
        if point.zscore is not None and abs(point.zscore) >= stop_z:
            reason = "zscore_stop"
        elif point.zscore is not None and abs(point.zscore) <= exit_z:
            reason = "mean_reversion"
        elif held_at_close_ms >= max_hold_hours * HOUR_MS:
            reason = "max_hold"
        if reason is None:
            continue
        exit_i = i + 1
        if exit_i >= n:
            continue
        windows.append(TradeWindow(
            signal_i=position["signal_i"], entry_i=position["entry_i"],
            exit_signal_i=i, exit_i=exit_i,
            direction=position["direction"], beta=position["beta"],
            entry_zscore=position["entry_zscore"], exit_reason=reason))
        position = None
    return windows


def _random_control_candidates(points: Sequence[PairPoint], test_start: int, *,
                               exit_z: float, stop_z: float,
                               max_hold_hours: int,
                               interval_ms: int = HOUR_MS) -> List[TradeWindow]:
    """Precompute every causal random-entry candidate and its rule-based exit."""
    n = len(points)
    candidates = []
    last_signal_i = n - (max_hold_hours + 1) - 1
    for signal_i in range(max(test_start, 1), last_signal_i + 1):
        point = points[signal_i]
        if point.zscore is None or point.beta is None or point.beta <= 0:
            continue
        entry_i = signal_i + 1
        entry_ts = points[entry_i].ts
        for i in range(entry_i, n - 1):
            current = points[i]
            held_at_close_ms = current.ts + interval_ms - entry_ts
            if current.zscore is not None and abs(current.zscore) >= stop_z:
                reason = "zscore_stop"
            elif current.zscore is not None and abs(current.zscore) <= exit_z:
                reason = "mean_reversion"
            elif held_at_close_ms >= max_hold_hours * HOUR_MS:
                reason = "max_hold"
            else:
                continue
            candidates.append(TradeWindow(
                signal_i=signal_i, entry_i=entry_i,
                exit_signal_i=i, exit_i=i + 1,
                direction=1, beta=point.beta,
                entry_zscore=point.zscore, exit_reason=reason))
            break
    return candidates


def make_random_control_windows(points: Sequence[PairPoint], test_start: int,
                                n_trades: int, seed: int, *,
                                exit_z: float = 0.3, stop_z: float = 3.8,
                                max_hold_hours: int = 48,
                                interval_ms: int = HOUR_MS,
                                candidates: Optional[Sequence[TradeWindow]] = None
                                ) -> List[TradeWindow]:
    """Random non-overlapping entry times/directions, with an exact trade quota.

    Candidate entry times are sampled without conditioning on z-score. Each has
    the same close->next-open fill and z-score/time exit logic. Random-priority
    interval scheduling rejects overlapping positions, until exactly the
    baseline OOS trade quota is met. This quota-matched control is a statistical
    experiment, not a deployable policy.
    """
    if n_trades < 0:
        raise ValueError("n_trades cannot be negative")
    if n_trades == 0:
        return []
    if not (0 < exit_z < stop_z) or max_hold_hours <= 0 or interval_ms <= 0:
        raise ValueError("invalid random-control parameters")
    candidate_rows = list(candidates) if candidates is not None else _random_control_candidates(
        points, test_start, exit_z=exit_z, stop_z=stop_z,
        max_hold_hours=max_hold_hours, interval_ms=interval_ms)
    if len(candidate_rows) < n_trades:
        raise ValueError("not enough random-entry candidates for exact trade quota")
    rng = random.Random(seed)
    n = len(points)
    for _attempt in range(30):
        order = rng.sample(candidate_rows, len(candidate_rows))
        occupied = bytearray(n)
        selected = []
        for candidate in order:
            # Include both execution opens; a new trade cannot reuse a candle
            # on which another position is being exited.
            if any(occupied[i] for i in range(candidate.entry_i,
                                               candidate.exit_i + 1)):
                continue
            direction = rng.choice((-1, 1))
            selected.append(TradeWindow(
                signal_i=candidate.signal_i, entry_i=candidate.entry_i,
                exit_signal_i=candidate.exit_signal_i, exit_i=candidate.exit_i,
                direction=direction, beta=candidate.beta,
                entry_zscore=candidate.entry_zscore,
                exit_reason=candidate.exit_reason))
            for i in range(candidate.entry_i, candidate.exit_i + 1):
                occupied[i] = 1
            if len(selected) == n_trades:
                return sorted(selected, key=lambda item: item.signal_i)
    raise ValueError("could not schedule the exact non-overlapping random trade quota")


def _trade_return(window: TradeWindow, eth: Sequence[Candle], btc: Sequence[Candle],
                  direction: int) -> float:
    eth_entry, eth_exit = eth[window.entry_i].o, eth[window.exit_i].o
    btc_entry, btc_exit = btc[window.entry_i].o, btc[window.exit_i].o
    if min(eth_entry, eth_exit, btc_entry, btc_exit) <= 0:
        raise ValueError("trade execution prices must be positive")
    eth_return = eth_exit / eth_entry - 1.0
    btc_return = btc_exit / btc_entry - 1.0
    beta = window.beta
    # Unit gross notional in ETH plus beta units of gross notional in BTC.
    return direction * (eth_return - beta * btc_return) / (1.0 + beta)


def _metrics(returns: Sequence[float], cost_bps: float) -> dict:
    n = len(returns)
    if not n:
        return {"n": 0, "hit_rate": None, "avg_net_bps": None,
                "median_net_bps": None, "total_net_bps": 0.0,
                "profit_factor": None}
    net = [value * 10_000.0 - cost_bps for value in returns]
    wins = sum(value for value in net if value > 0)
    losses = -sum(value for value in net if value < 0)
    return {"n": n,
            "hit_rate": sum(value > 0 for value in net) / n,
            "avg_net_bps": statistics.mean(net),
            "median_net_bps": statistics.median(net),
            "total_net_bps": sum(net),
            "profit_factor": wins / losses if losses > 0 else None,
            "profit_factor_unbounded": bool(wins > 0 and losses == 0)}


def _mean_std(values: Sequence[float]) -> Tuple[Optional[float], Optional[float]]:
    if not values:
        return None, None
    return statistics.mean(values), (statistics.stdev(values) if len(values) > 1 else 0.0)


def _exit_counts(windows: Sequence[TradeWindow]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for window in windows:
        counts[window.exit_reason] = counts.get(window.exit_reason, 0) + 1
    return counts


def _control_summary(seed_rows: Sequence[dict]) -> dict:
    keys = ("hit_rate", "avg_net_bps", "median_net_bps", "total_net_bps", "profit_factor")
    summary = {"n_seeds": len(seed_rows), "trades_per_seed":
               seed_rows[0]["metrics"]["n"] if seed_rows else 0,
               "positive_seed_fraction": None}
    for key in keys:
        values = [row["metrics"][key] for row in seed_rows
                  if row["metrics"].get(key) is not None and
                  math.isfinite(row["metrics"][key])]
        mean, std = _mean_std(values)
        summary[key] = {"mean": mean, "std": std}
    pnl = [row["metrics"]["avg_net_bps"] for row in seed_rows
           if row["metrics"]["avg_net_bps"] is not None]
    summary["positive_seed_fraction"] = (
        sum(value > 0 for value in pnl) / len(pnl) if pnl else None)
    return summary


def run_pairs_baseline(eth: Sequence[Candle], btc: Sequence[Candle], *,
                       window: int = 168, warmup_ratio: float = 0.30,
                       entry_z: float = 2.0, exit_z: float = 0.3,
                       stop_z: float = 3.8, max_hold_hours: int = 48,
                       fee_scenarios_bps: Sequence[float] = (10.0, 16.0),
                       control_seeds: Sequence[int] = tuple(range(20))) -> dict:
    """Run 30/70 chronological OOS and two 20-seed matched controls."""
    if not 0.0 < warmup_ratio < 1.0:
        raise ValueError("warmup_ratio must be between zero and one")
    fees = tuple(float(value) for value in fee_scenarios_bps)
    if not fees or any(value < 0 or not math.isfinite(value) for value in fees):
        raise ValueError("fee scenarios must be finite and non-negative")
    seeds = tuple(int(seed) for seed in control_seeds)
    if len(seeds) != 20:
        raise ValueError("the specified matched-random protocol requires exactly 20 seeds")

    eth_aligned, btc_aligned, points = build_pair_points(eth, btc, window)
    n = len(points)
    test_start = int(n * warmup_ratio)
    if n - test_start <= max_hold_hours + 1:
        raise ValueError("OOS segment is too short for the requested holding limit")
    windows = make_baseline_trade_windows(points, test_start, entry_z, exit_z,
                                          stop_z, max_hold_hours)
    baseline_raw = [_trade_return(item, eth_aligned, btc_aligned, item.direction)
                    for item in windows]

    # Primary controls: random, non-overlapping entry times and directions, with
    # the exact baseline trade quota and the same z-score/time exits. A second
    # control randomizes direction only at the baseline's exact timestamps, to
    # isolate side-selection from entry timing.
    random_candidates = _random_control_candidates(
        points, test_start, exit_z=exit_z, stop_z=stop_z,
        max_hold_hours=max_hold_hours)
    random_control_windows = {}
    random_control_raw = {}
    direction_shuffle_raw = {}
    for seed in seeds:
        random_control_windows[seed] = make_random_control_windows(
            points, test_start, len(windows), seed, exit_z=exit_z,
            stop_z=stop_z, max_hold_hours=max_hold_hours,
            candidates=random_candidates)
        random_control_raw[seed] = [
            _trade_return(item, eth_aligned, btc_aligned, item.direction)
            for item in random_control_windows[seed]]
        rng = random.Random(seed ^ 0x5EED5EED)
        shuffled_directions = [rng.choice((-1, 1)) for _ in windows]
        direction_shuffle_raw[seed] = [
            _trade_return(item, eth_aligned, btc_aligned, direction)
            for item, direction in zip(windows, shuffled_directions)]

    by_fee = {}
    for fee in fees:
        baseline_metrics = _metrics(baseline_raw, fee)
        random_seed_rows = [{"seed": seed,
                             "metrics": _metrics(random_control_raw[seed], fee),
                             "exit_counts": _exit_counts(random_control_windows[seed])}
                            for seed in seeds]
        direction_seed_rows = [{"seed": seed,
                                "metrics": _metrics(direction_shuffle_raw[seed], fee)}
                               for seed in seeds]
        by_fee[str(int(fee)) if fee.is_integer() else str(fee)] = {
            "round_trip_cost_bps_on_gross_capital": fee,
            "PairsBaseline": baseline_metrics,
            "MatchedRandomControl": _control_summary(random_seed_rows),
            "DirectionShuffleControl": _control_summary(direction_seed_rows),
            "random_seed_results": random_seed_rows,
            "direction_shuffle_seed_results": direction_seed_rows,
        }

    exit_counts: Dict[str, int] = {}
    for item in windows:
        exit_counts[item.exit_reason] = exit_counts.get(item.exit_reason, 0) + 1
    return {
        "strategy": "PairsBaseline ETH/BTC rolling log-price hedge ratio",
        "methodology": {
            "window_hours": window,
            "warmup_ratio": warmup_ratio,
            "warmup_candles": test_start,
            "oos_candles": n - test_start,
            "rolling_beta": "OLS slope(log ETH ~ log BTC with intercept), prior window only",
            "spread": "log(ETH_close_t) - beta_t * log(BTC_close_t)",
            "zscore_reference": "prior window spreads computed with beta_t; current point excluded; sample std",
            "entry": f"while flat, enter whenever |z| >= {entry_z}; direction opposite spread sign; first fill next open",
            "exit": {"mean_reversion_abs_z_lte": exit_z,
                     "structural_stop_abs_z_gte": stop_z,
                     "max_hold_hours": max_hold_hours,
                     "priority": ["zscore_stop", "mean_reversion", "max_hold"]},
            "execution": "signal at close t; both legs fill at open t+1",
            "hedge_weight": "gross notional ETH:BTC = 1:beta frozen at entry",
            "return_denominator": "gross capital engaged = 1 + beta",
            "matched_control": "20 seeded controls with random non-overlapping entry times and directions, exact baseline trade quota and identical z-score/time exit rules; a second 20-seed direction-shuffle control uses baseline entry/exit timestamps to isolate side selection",
            "cost_scenarios_bps_round_trip": list(fees),
            "ml_used": False,
        },
        "data": {
            "symbol_pair": "ETHUSDT/BTCUSDT",
            "timeframe": "1h",
            "source": "same Bybit CSV source",
            "common_candles": n,
            "start_utc": _iso(eth_aligned[0].ts),
            "end_utc": _iso(eth_aligned[-1].ts),
            "oos_start_utc": _iso(eth_aligned[test_start].ts),
            "oos_end_utc": _iso(eth_aligned[-1].ts),
        },
        "trades": {
            "n": len(windows),
            "exit_counts": exit_counts,
            "baseline": [trade_to_dict(item, baseline_raw[j], eth_aligned, btc_aligned)
                         for j, item in enumerate(windows)],
        },
        "results_by_cost": by_fee,
    }


def _iso(ts: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts / 1000.0, timezone.utc).isoformat()


def trade_to_dict(window: TradeWindow, raw_return: float,
                  eth: Sequence[Candle], btc: Sequence[Candle]) -> dict:
    return {
        "signal_time_utc": _iso(eth[window.signal_i].ts),
        "entry_time_utc": _iso(eth[window.entry_i].ts),
        "exit_signal_time_utc": _iso(eth[window.exit_signal_i].ts),
        "exit_time_utc": _iso(eth[window.exit_i].ts),
        "direction": "long_spread" if window.direction > 0 else "short_spread",
        "legs": "long ETH / short BTC" if window.direction > 0 else "short ETH / long BTC",
        "beta": window.beta,
        "entry_zscore": window.entry_zscore,
        "exit_reason": window.exit_reason,
        "gross_capital_weight": 1.0 + window.beta,
        "gross_return_bps": raw_return * 10_000.0,
    }


def load_bybit_pair(eth_csv: str, btc_csv: str) -> Tuple[List[Candle], List[Candle]]:
    eth = csv_candles(LabConfig(data_mode="csv", csv_path=eth_csv))
    btc = csv_candles(LabConfig(data_mode="csv", csv_path=btc_csv))
    return align_pair(eth, btc)


def _pairs_cli(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scalplab pairs")
    parser.add_argument("--eth-csv", default="data/ethusdt_1h_bybit.csv")
    parser.add_argument("--btc-csv", default="data/btcusdt_1h_bybit.csv")
    parser.add_argument("--window", type=int, default=168)
    parser.add_argument("--warmup-ratio", type=float, default=0.30)
    parser.add_argument("--entry-z", type=float, default=2.0)
    parser.add_argument("--exit-z", type=float, default=0.3)
    parser.add_argument("--stop-z", type=float, default=3.8)
    parser.add_argument("--max-hold-hours", type=int, default=48)
    parser.add_argument("--out", default="results/pairs-eth-btc-baseline.json")
    args = parser.parse_args(argv)
    eth, btc = load_bybit_pair(args.eth_csv, args.btc_csv)
    report = run_pairs_baseline(eth, btc, window=args.window,
                                warmup_ratio=args.warmup_ratio,
                                entry_z=args.entry_z, exit_z=args.exit_z,
                                stop_z=args.stop_z,
                                max_hold_hours=args.max_hold_hours)
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                 allow_nan=False) + "\n", encoding="utf-8")
    print(f"Pair data: {report['data']['common_candles']} aligned 1h bars; "
          f"warm-up={report['methodology']['warmup_candles']}; "
          f"OOS={report['methodology']['oos_candles']} "
          f"({report['data']['oos_start_utc']} .. {report['data']['oos_end_utc']})")
    print(f"Trades: {report['trades']['n']} | exits: {report['trades']['exit_counts']}")
    print(f"{'Strategy':<23} {'Cost':>5} {'N':>6} {'Hit':>8} {'Avg net bps':>13} {'PF':>8}")
    for fee, result in report["results_by_cost"].items():
        baseline = result["PairsBaseline"]
        control = result["MatchedRandomControl"]
        pf_base = baseline["profit_factor"]
        pf_control = control["profit_factor"]["mean"]
        print(f"{'PairsBaseline':<23} {fee:>5} {baseline['n']:>6} "
              f"{(baseline['hit_rate'] or 0):>8.3f} "
              f"{(baseline['avg_net_bps'] or 0):>13.2f} "
              f"{(pf_base or 0):>8.2f}")
        print(f"{'MatchedRandom (20)':<23} {fee:>5} "
              f"{control['trades_per_seed']:>6} "
              f"{(control['hit_rate']['mean'] or 0):>8.3f} "
              f"{(control['avg_net_bps']['mean'] or 0):>10.2f} "
              f"±{(control['avg_net_bps']['std'] or 0):.2f} "
              f"{(pf_control or 0):>8.2f}")
        direction_shuffle = result["DirectionShuffleControl"]
        print(f"{'DirectionShuffle (20)':<23} {fee:>5} "
              f"{direction_shuffle['trades_per_seed']:>6} "
              f"{(direction_shuffle['hit_rate']['mean'] or 0):>8.3f} "
              f"{(direction_shuffle['avg_net_bps']['mean'] or 0):>10.2f} "
              f"±{(direction_shuffle['avg_net_bps']['std'] or 0):.2f} "
              f"{(direction_shuffle['profit_factor']['mean'] or 0):>8.2f}")
    print("report:", target)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    return _pairs_cli(argv)
