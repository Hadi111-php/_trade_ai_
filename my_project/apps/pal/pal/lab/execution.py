"""Sandboxed execution of an algorithm over a decision grid, plus a causal check.

Sandbox rules enforced here:
* The algorithm sees only a CausalView for each decision time.
* An exception in one decision is recorded and the run continues. Too many
  errors (MAX_ERRORS) marks the run FAILED. Failures are kept, never discarded.
* A malformed signal is recorded as invalid and dropped.

Causal check: the algorithm is run on the full dataset and again on copies
physically truncated at cut points. For every decision time t <= cut, the two
runs must produce identical signals. A mismatch means the algorithm used data
that was not available at t, and the run is marked CAUSAL_VIOLATION.
"""
from __future__ import annotations

from typing import Any

from .dataset import CausalView, Dataset, decision_grid
from .sdk import Algorithm, validate_signal

MAX_ERRORS = 50


def run(alg: Algorithm, record: dict[str, Any], dataset: Dataset, params: dict[str, Any],
        grid: list[int], roles: dict[str, dict[str, str]]) -> dict[str, Any]:
    signals: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    invalid = 0
    error_count = 0
    for t in grid:
        view = CausalView(dataset, t)
        try:
            out = alg.decide(view, params, roles)
        except Exception as exc:  # sandbox: one bad decision must not stop the run
            error_count += 1
            if len(errors) < 20:
                errors.append({"decision_ts_ms": t, "error": f"{type(exc).__name__}: {exc}"})
            if error_count > MAX_ERRORS:
                break
            continue
        if out is None:
            continue
        for sig in (out if isinstance(out, list) else [out]):
            problems = validate_signal(sig, record, t)
            if problems:
                invalid += 1
                if len(errors) < 20:
                    errors.append({"decision_ts_ms": t, "error": "invalid signal: " + "; ".join(problems)})
                continue
            signals.append(dict(sig))
    status = "FAILED" if error_count > MAX_ERRORS else "OK"
    return {"status": status, "decisions": len(grid), "signals": signals,
            "error_count": error_count, "invalid_signal_count": invalid, "errors": errors}


def causal_check(alg: Algorithm, record: dict[str, Any], dataset: Dataset, params: dict[str, Any],
                 grid: list[int], roles: dict[str, dict[str, str]],
                 fracs: tuple[float, ...] = (0.35, 0.7)) -> dict[str, Any]:
    full = run(alg, record, dataset, params, grid, roles)
    by_t_full: dict[int, list[dict[str, Any]]] = {}
    for s in full["signals"]:
        by_t_full.setdefault(s["decision_ts_ms"], []).append(s)
    checks = []
    violations = 0
    for frac in fracs:
        if not grid:
            break
        cut = grid[min(len(grid) - 1, int(len(grid) * frac))]
        sub_ds = dataset.truncate(cut)
        sub_grid = [t for t in grid if t <= cut]
        sub = run(alg, record, sub_ds, params, sub_grid, roles)
        by_t_sub: dict[int, list[dict[str, Any]]] = {}
        for s in sub["signals"]:
            by_t_sub.setdefault(s["decision_ts_ms"], []).append(s)
        mismatches = 0
        for t in sub_grid:
            if by_t_full.get(t, []) != by_t_sub.get(t, []):
                mismatches += 1
        violations += mismatches
        checks.append({"cut_ts_ms": cut, "decisions_compared": len(sub_grid), "mismatches": mismatches})
    return {"status": "CAUSAL_VIOLATION" if violations else "OK", "checks": checks}


def grid_for(dataset: Dataset, step_ms: int) -> list[int]:
    return decision_grid(dataset, step_ms)
