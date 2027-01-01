"""Bar loading and timeframe resampling for historical CSV files (read-only)."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from ..formula.spec import TF_SECONDS


def load_csv_bars(path: str | Path) -> list[dict[str, Any]]:
    """Load a 1m CSV (ts|timestamp, open, high, low, close, volume). Unit auto-detected."""
    rows: list[dict[str, Any]] = []
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        tcol = (reader.fieldnames or [""])[0]
        if tcol not in ("ts", "timestamp"):
            raise ValueError(f"{path}: first column must be ts or timestamp")
        for r in reader:
            t = int(float(r[tcol]))
            t = t // 1000 if t > 10**11 else t
            rows.append({"bar_open_ts": t, "open": float(r["open"]), "high": float(r["high"]),
                         "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])})
    rows.sort(key=lambda b: b["bar_open_ts"])
    return rows


def resample(bars_1m: list[dict[str, Any]], tf: str) -> tuple[list[dict[str, Any]], int]:
    """Aggregate 1m bars to a higher timeframe. Returns (bars, incomplete_buckets_dropped).

    A bucket is kept only if all of its minutes exist; incomplete buckets are dropped
    and counted, never filled in.
    """
    if tf not in TF_SECONDS:
        raise ValueError(f"unsupported timeframe {tf}")
    step = TF_SECONDS[tf]
    if step == 60:
        return list(bars_1m), 0
    buckets: dict[int, list[dict[str, Any]]] = {}
    for b in bars_1m:
        key = b["bar_open_ts"] - b["bar_open_ts"] % step
        buckets.setdefault(key, []).append(b)
    out, dropped = [], 0
    need = step // 60
    for key in sorted(buckets):
        items = sorted(buckets[key], key=lambda b: b["bar_open_ts"])
        if len(items) != need or items[0]["bar_open_ts"] != key:
            dropped += 1
            continue
        out.append({
            "bar_open_ts": key,
            "open": items[0]["open"],
            "high": max(b["high"] for b in items),
            "low": min(b["low"] for b in items),
            "close": items[-1]["close"],
            "volume": sum(b["volume"] for b in items),
        })
    return out, dropped
