"""Timestamp normalization to UTC, preserving the original value.

Accepted inputs: epoch seconds / milliseconds / microseconds (int, float or numeric
string) and ISO-8601 strings. The unit is inferred from magnitude and reported
per value so that wrong inference is visible in the output.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def _from_number(value: float) -> tuple[datetime, str]:
    magnitude = abs(value)
    if magnitude >= 1e14:
        secs, unit = value / 1e6, "us"
    elif magnitude >= 1e11:
        secs, unit = value / 1e3, "ms"
    elif magnitude >= 1e8:
        secs, unit = value, "s"
    else:
        raise ValueError("timestamp magnitude out of range")
    return datetime.fromtimestamp(secs, tz=timezone.utc), unit


def normalize_ts(value: Any) -> tuple[datetime | None, str | None, str | None]:
    """Return (utc_datetime, inferred_unit, error_code). Never guesses on failure."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None, "NULL"
    if isinstance(value, bool):
        return None, None, "BOOL"
    if isinstance(value, (int, float)):
        f = float(value)
        if not math.isfinite(f):
            return None, None, "NONFINITE"
        try:
            dt, unit = _from_number(f)
        except (ValueError, OverflowError, OSError):
            return None, None, "OUT_OF_RANGE"
        return dt, unit, None
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None, None, "BAD_STRING"
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc), "iso8601_naive_assumed_utc", None
        return dt.astimezone(timezone.utc), "iso8601", None
    return normalize_ts(number)


def to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now_iso() -> str:
    return to_iso_utc(datetime.now(timezone.utc))
