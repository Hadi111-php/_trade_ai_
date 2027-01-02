"""Shared statistics and cost conventions for the labs. All costs are declared assumptions, not claims."""
from __future__ import annotations

import datetime as dt
import math
from typing import Sequence

COST_BASE_BPS = 10.0            # ASSUMPTION: round-trip cost per single-leg trade (fee + slippage), base case
COST_SENSITIVITY_BPS = (0.0, 10.0, 20.0)
ALPHA = 0.05
MIN_N = 100                     # minimum non-overlapping trades for a config to be selectable

EPOCH = lambda s: int(dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp())  # noqa: E731


def mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def sd(xs: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def tstat(xs: Sequence[float]) -> float | None:
    s = sd(xs)
    if s is None or s == 0:
        return None
    return (sum(xs) / len(xs)) / (s / math.sqrt(len(xs)))


def p_two_sided(t: float | None) -> float:
    if t is None:
        return 1.0
    return math.erfc(abs(t) / math.sqrt(2))


def holm(pvals: dict[str, float]) -> dict[str, float]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    out: dict[str, float] = {}
    run = 0.0
    for i, (k, p) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def summarize(gross_log: Sequence[float], cost_bps: float) -> dict:
    """gross_log: per-trade signed log returns. Returns bps statistics."""
    n = len(gross_log)
    if n == 0:
        return {"n": 0, "mean_gross_bps": None, "mean_net_bps": None, "t_net": None, "hit_rate": None}
    gross_bps = [x * 1e4 for x in gross_log]
    net_bps = [g - cost_bps for g in gross_bps]
    return {
        "n": n,
        "mean_gross_bps": round(mean(gross_bps), 4),
        "mean_net_bps": round(mean(net_bps), 4),
        "t_net": None if tstat(net_bps) is None else round(tstat(net_bps), 4),
        "hit_rate": round(sum(1 for x in net_bps if x > 0) / n, 4),
        "cost_bps": cost_bps,
    }
