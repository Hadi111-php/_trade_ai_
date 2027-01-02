"""Bridge to the existing PAL formula engine (read-only import from the PAL app). No PAL file is changed."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from ..config import PAL_ROOT

if str(PAL_ROOT) not in sys.path:
    sys.path.insert(0, str(PAL_ROOT))


def validate(doc: dict[str, Any]) -> dict[str, Any]:
    from pal.formula.spec import validate_spec  # noqa: PLC0415
    return validate_spec(doc)


def labels(spec: dict[str, Any], series) -> list[str]:
    """Labels per bar (grid = input bars). Uses the PAL engine unchanged."""
    from pal.formula.engine import evaluate  # noqa: PLC0415
    bars = [{"bar_open_ts": t, "open": o, "high": h, "low": l, "close": c, "volume": v}
            for t, o, h, l, c, v in zip(series.ts, series.o, series.h, series.l, series.c, series.v)]
    res = evaluate(spec, bars)
    return res["labels"]
