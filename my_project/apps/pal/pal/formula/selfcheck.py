"""SYNTHETIC structural fixtures for formula self-checks.

WARNING: every bar generated here is SYNTHETIC (seeded random walk). It is
used only to test structure, causality and error handling. It must never be
used as market data, and its results must never be mixed with real results.
"""
from __future__ import annotations

import random
from typing import Any

from .dsl import FormulaError

SYNTHETIC_LABEL = "SYNTHETIC_STRUCTURAL_FIXTURE"


def synthetic_bars(seed: int = 7, n: int = 1500, start_ts: int = 1_785_542_400,
                   tf: int = 60, gap_every: int = 400) -> list[dict[str, Any]]:
    """Seeded random-walk 1m bars with a few missing bars and one zero-volume bar."""
    rng = random.Random(seed)
    price = 100.0
    bars: list[dict[str, Any]] = []
    for i in range(n):
        if gap_every and i > 0 and i % gap_every == 0:
            # drop one bar to exercise missing-bar handling
            price *= 1 + rng.gauss(0, 0.001)
            continue
        ret = rng.gauss(0, 0.002)
        o = price
        c = o * (1 + ret)
        h = max(o, c) * (1 + abs(rng.gauss(0, 0.0005)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, 0.0005)))
        vol = 0.0 if i == 777 else abs(rng.gauss(10, 3)) + 0.1
        bars.append({"bar_open_ts": start_ts + i * tf, "open": o, "high": h, "low": lo,
                     "close": c, "volume": vol, "synthetic": True, "label": SYNTHETIC_LABEL})
        price = c
    return bars


def selfcheck_formula(spec: dict[str, Any], bars: list[dict[str, Any]] | None = None) -> tuple[bool, list[str]]:
    """Run a formula on synthetic bars: no exceptions, valid labels, and no lookahead."""
    from .engine import evaluate, prefix_consistency
    from .spec import LABELS_ALL

    bars = bars if bars is not None else synthetic_bars()
    problems: list[str] = []
    try:
        res = evaluate(spec, bars)
    except FormulaError as exc:
        return False, [f"evaluation failed: {exc}"]
    bad = sorted({lab for lab in res["labels"] if lab not in LABELS_ALL})
    if bad:
        problems.append(f"invalid labels produced: {bad}")
    first, last = bars[0]["bar_open_ts"], bars[-1]["bar_open_ts"]
    span = last - first
    cuts = [first + int(span * f) for f in (0.3, 0.6, 0.9)]
    ok, details = prefix_consistency(spec, bars, cuts)
    if not ok:
        problems.extend(details)
    return (not problems), problems
