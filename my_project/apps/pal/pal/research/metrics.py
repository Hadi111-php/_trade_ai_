"""Trade-level metrics. Every number here is computed from recorded trades only."""
from __future__ import annotations

import math
import statistics
from typing import Any


def summarize(trades: list[dict[str, Any]], initial_balance: float) -> dict[str, Any]:
    closed = [t for t in trades if t.get("status") == "CLOSED"]
    voided = [t for t in trades if t.get("status") == "VOID"]
    n = len(closed)
    out: dict[str, Any] = {
        "n_trades": n,
        "n_void": len(voided),
        "void_reasons": _count([t["reason"] for t in voided]),
    }
    if n == 0:
        out.update({"win_rate": None, "mean_net_return": None, "median_net_return": None,
                    "stdev_net_return": None, "t_stat": None, "profit_factor": None,
                    "gross_pnl": 0.0, "slippage_cost": 0.0, "fees": 0.0, "funding": 0.0,
                    "net_pnl": 0.0, "fee_share_of_gross": None, "no_followthrough_rate": None,
                    "mean_mfe": None, "mean_mae": None, "max_drawdown": 0.0})
        return out
    rets = [t["net_return"] for t in closed]
    nets = [t["net_pnl"] for t in closed]
    wins = sum(1 for r in rets if r > 0)
    pos = sum(v for v in nets if v > 0)
    neg = -sum(v for v in nets if v < 0)
    mean = statistics.fmean(rets)
    sd = statistics.stdev(rets) if n > 1 else 0.0
    gross = sum(t["gross_pnl"] for t in closed)
    fees = sum(t["fees"] for t in closed)
    equity, peak, worst = initial_balance, initial_balance, 0.0
    for t in closed:
        equity = t["equity_after"]
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1)
    out.update({
        "win_rate": wins / n,
        "mean_net_return": mean,
        "median_net_return": statistics.median(rets),
        "stdev_net_return": sd,
        "t_stat": (mean / (sd / math.sqrt(n))) if sd > 0 and n > 1 else None,
        "profit_factor": (pos / neg) if neg > 0 else None,
        "gross_pnl": gross,
        "slippage_cost": sum(t["slippage_cost"] for t in closed),
        "fees": fees,
        "funding": sum(t["funding"] for t in closed),
        "net_pnl": sum(nets),
        "fee_share_of_gross": (fees / gross) if gross > 0 else None,
        "no_followthrough_rate": sum(1 for t in closed if t["no_followthrough"]) / n,
        "mean_mfe": statistics.fmean(t["mfe"] for t in closed),
        "mean_mae": statistics.fmean(t["mae"] for t in closed),
        "max_drawdown": worst,
        "funding_status": "UNAVAILABLE",
    })
    return out


def _count(items: list[str]) -> dict[str, int]:
    c: dict[str, int] = {}
    for x in items:
        c[x] = c.get(x, 0) + 1
    return c
