"""Algorithm SDK.

To add an algorithm without changing the PAL core:
  1. Subclass Algorithm in pal/lab/builtin.py (or another reviewed module listed in
     the catalog) and implement decide(view, params).
  2. Write a record with the contract fields and register it (``lab register``).
  3. Run ``lab run`` / ``lab sweep``. Every run is stored, including failures.

decide() receives only a CausalView, so it can read no data after its decision time.
It returns None (no signal), one signal dict, or a list of signal dicts. Each
signal's keys match the record's output_schema.
"""
from __future__ import annotations

from typing import Any

from .dataset import CausalView

SDK_VERSION = "1.0.0"
SIDES = ("LONG", "SHORT")
OPTIONAL_OUTPUT_FIELDS = ("hedge_venue", "hedge_symbol")  # pair/triple trades: opposite-side leg


class Algorithm:
    """Base class. Subclasses set ``implementation_id`` and implement ``decide``."""

    implementation_id: str = ""
    REQUIRED_ROLES: tuple[str, ...] = ("A", "B")  # roles the dataset must provide; else NOT_TESTABLE_YET

    def decide(self, view: CausalView, params: dict[str, Any],
               roles: dict[str, dict[str, str]]) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Return None, one signal dict, or a list of signal dicts (e.g. one per horizon).

        ``roles`` maps role letters (A, B, C) to {"venue": ..., "symbol": ...}. It is
        configuration for this run, not market data.
        """
        raise NotImplementedError


def check_params(record: dict[str, Any], params: dict[str, Any]) -> dict[str, float]:
    spec = record["parameters"]
    ranges = record["parameter_ranges"]
    if set(params) != set(spec):
        raise ValueError(f"parameters must be exactly {sorted(spec)}; got {sorted(params)}")
    out: dict[str, float] = {}
    for k, v in params.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"parameter {k} must be numeric")
        lo, hi = ranges[k]
        if not (lo <= v <= hi):
            raise ValueError(f"parameter {k}={v} outside range [{lo}, {hi}]")
        out[k] = float(v)
    return out


def validate_signal(sig: Any, record: dict[str, Any], t_ms: int) -> list[str]:
    errs: list[str] = []
    if not isinstance(sig, dict):
        return ["signal must be an object"]
    for field in record["output_schema"]:
        if field not in sig and field not in OPTIONAL_OUTPUT_FIELDS:
            errs.append(f"missing output field {field}")
    has_h = ("hedge_venue" in sig) or ("hedge_symbol" in sig)
    if has_h and not (isinstance(sig.get("hedge_venue"), str) and isinstance(sig.get("hedge_symbol"), str)):
        errs.append("hedge_venue and hedge_symbol must both be strings")
    if has_h and "hedge_venue" in record["output_schema"] and not record["output_schema"].get("hedge_venue"):
        errs.append("hedge schema mismatch")
    if sig.get("side") not in SIDES:
        errs.append("side must be LONG or SHORT")
    if sig.get("horizon_s") not in record["evaluation_horizons_s"]:
        errs.append("horizon_s must be one of the record's evaluation_horizons_s")
    if sig.get("decision_ts_ms") != t_ms:
        errs.append("decision_ts_ms must equal the decision time")
    if not isinstance(sig.get("venue"), str) or not isinstance(sig.get("symbol"), str):
        errs.append("venue and symbol must be strings")
    return errs
