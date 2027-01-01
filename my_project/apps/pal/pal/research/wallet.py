"""Virtual wallet: one open position at a time, next-bar-open fills, explicit costs.

Timing (no lookahead):
  * signal label of bar i is known at close of i (= grid_ts[i] + tf);
  * entry fills at OPEN of bar i+1 (= that same instant);
  * exit fills at OPEN of bar i+1+h;
  * a trade whose bars contain a missing bar is VOID (recorded, not dropped).

Every trade records gross PnL, slippage, fees, funding (UNAVAILABLE -> 0 and flagged), net PnL,
and excursions (MFE/MAE) measured only on bars the position was held.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any

from .costs import round_trip_cost_fraction, taker_fee


@dataclass(frozen=True)
class WalletConfig:
    initial_balance: float = 10_000.0
    position_fraction: float = 0.10      # share of current equity used as notional (leverage 1)

    def __post_init__(self) -> None:
        if self.initial_balance <= 0:
            raise ValueError("initial_balance must be positive")
        if not (0 < self.position_fraction <= 1):
            raise ValueError("position_fraction must be in (0, 1]")


def simulate(labels: list[str], grid_ts: list[int], series: dict[str, list[float]], missing: list[bool],
             horizon: int, tf: int, exchange: str, cost: dict[str, Any], wallet: WalletConfig) -> dict[str, Any]:
    n = len(labels)
    slip = cost["slippage_bps_per_side"] / 10_000.0
    fee = taker_fee(cost, exchange)
    rt_cost = round_trip_cost_fraction(cost, exchange)
    opens, highs, lows = series["open"], series["high"], series["low"]
    equity = wallet.initial_balance
    trades: list[dict[str, Any]] = []
    equity_points: list[dict[str, Any]] = [{"ts": grid_ts[0] if grid_ts else None, "equity": equity}]
    locked_until = -1
    skipped_in_position = 0
    no_exit_bar = 0

    for i, lab in enumerate(labels):
        if lab not in ("BUY", "SELL"):
            continue
        if i <= locked_until:
            skipped_in_position += 1
            continue
        e, x = i + 1, i + 1 + horizon
        if x >= n:
            no_exit_bar += 1
            continue
        side = 1 if lab == "BUY" else -1
        base = {"signal": lab, "signal_index": i, "signal_ts": grid_ts[i], "decision_ts": grid_ts[i] + tf,
                "entry_index": e, "exit_index": x, "entry_ts": grid_ts[e], "exit_ts": grid_ts[x],
                "horizon_bars": horizon, "exchange": exchange}
        if any(missing[k] for k in range(e, x + 1)):
            trades.append({**base, "status": "VOID", "reason": "MISSING_BAR_IN_HOLD"})
            continue
        o_e, o_x = opens[e], opens[x]
        if any(v != v for v in (o_e, o_x)):
            trades.append({**base, "status": "VOID", "reason": "NAN_PRICE"})
            continue
        entry_px = o_e * (1 + side * slip)
        exit_px = o_x * (1 - side * slip)
        notional = equity * wallet.position_fraction
        qty = notional / o_e
        gross = qty * side * (o_x - o_e)
        slip_cost = qty * side * (entry_px - o_e) + qty * side * (o_x - exit_px)
        fees = fee * (qty * entry_px + qty * exit_px)
        funding = 0.0  # funding series unavailable in the historical CSVs
        net = gross - slip_cost - fees - funding
        hold_hi = max(highs[e:x])
        hold_lo = min(lows[e:x])
        if side == 1:
            mfe = hold_hi / o_e - 1
            mae = hold_lo / o_e - 1
        else:
            mfe = 1 - hold_lo / o_e
            mae = 1 - hold_hi / o_e
        equity += net
        locked_until = x
        trades.append({**base, "status": "CLOSED", "reason": "HORIZON",
                       "side": side, "entry_px": entry_px, "exit_px": exit_px,
                       "qty": qty, "notional": notional,
                       "gross_pnl": gross, "slippage_cost": slip_cost, "fees": fees,
                       "funding": funding, "funding_status": "UNAVAILABLE", "net_pnl": net,
                       "net_return": net / notional,
                       "mfe": mfe, "mae": mae,
                       "no_followthrough": bool(mfe < rt_cost),
                       "equity_after": equity})
        equity_points.append({"ts": grid_ts[x], "equity": equity})

    closed = [t for t in trades if t["status"] == "CLOSED"]
    return {
        "trades": trades,
        "closed": closed,
        "equity_points": equity_points,
        "final_equity": equity,
        "skipped_in_position": skipped_in_position,
        "no_exit_bar": no_exit_bar,
        "round_trip_cost_fraction": rt_cost,
        "wallet": asdict(wallet),
    }


def max_drawdown(equity_values: list[float]) -> float:
    peak = -math.inf
    worst = 0.0
    for v in equity_values:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1)
    return worst
