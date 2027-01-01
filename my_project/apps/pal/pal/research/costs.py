"""Cost model: exchange fee schedules, slippage, funding status. Read from config, never hardcoded."""
from __future__ import annotations

from typing import Any

REQUIRED_EXCHANGE_KEYS = ("maker_fee", "taker_fee", "tier", "source")


class CostError(ValueError):
    pass


def validate_cost_model(cm: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(cm, dict):
        raise CostError("cost_model must be an object")
    for k in ("version", "slippage_bps_per_side", "exchanges", "funding", "default_fill"):
        if k not in cm:
            raise CostError(f"cost_model.{k} is required")
    slip = cm["slippage_bps_per_side"]
    if not isinstance(slip, (int, float)) or isinstance(slip, bool) or not (0 <= slip <= 100):
        raise CostError("slippage_bps_per_side must be in [0, 100]")
    if cm["default_fill"] != "TAKER":
        raise CostError("default_fill must be TAKER (market fill at next open)")
    if cm["funding"] not in ("UNAVAILABLE", "MODELED"):
        raise CostError("funding must be UNAVAILABLE or MODELED")
    for name, body in cm["exchanges"].items():
        for k in REQUIRED_EXCHANGE_KEYS:
            if k not in body:
                raise CostError(f"cost_model.exchanges.{name}.{k} is required")
        for k in ("maker_fee", "taker_fee"):
            if not (isinstance(body[k], (int, float)) and 0 <= body[k] < 0.01):
                raise CostError(f"{name}.{k} must be a fraction in [0, 0.01)")
    return cm


def taker_fee(cm: dict[str, Any], exchange: str) -> float:
    if exchange not in cm["exchanges"]:
        raise CostError(f"no fee schedule for exchange {exchange!r}")
    return float(cm["exchanges"][exchange]["taker_fee"])


def round_trip_cost_fraction(cm: dict[str, Any], exchange: str) -> float:
    """Fees on entry and exit (taker) plus slippage on both sides, as a fraction of notional."""
    slip = cm["slippage_bps_per_side"] / 10_000.0
    return 2 * taker_fee(cm, exchange) + 2 * slip
