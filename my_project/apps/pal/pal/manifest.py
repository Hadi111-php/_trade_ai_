"""Data manifest for historical files: SHA256, path, range, quality, provenance.

Provenance is recorded as UNVERIFIED unless an operator attests otherwise.
Files are read only; nothing is copied or modified.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^(?P<exchange>bybit|bitunix)_(?P<symbol>[A-Z]+?)(?:USDT)?_(?P<period>\d{4}-\d{2}|1m)\.csv$")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _unit(ts: int) -> str:
    return "ms" if ts > 10**11 else "s"


def quality(path: Path) -> dict[str, Any]:
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        cols = reader.fieldnames or []
        tcol = cols[0] if cols else None
        rows = list(reader)
    if not rows or tcol not in ("ts", "timestamp"):
        return {"rows": len(rows), "error": "unexpected header", "columns": cols}
    raw = []
    bad_num = 0
    for r in rows:
        try:
            raw.append(int(float(r[tcol])))
        except ValueError:
            bad_num += 1
    unit = _unit(raw[0]) if raw else "s"
    ts = [t // 1000 if unit == "ms" else t for t in raw]
    uniq = sorted(set(ts))
    gaps = [(b - a) // 60 - 1 for a, b in zip(uniq, uniq[1:]) if b - a > 60]
    bad_ohlc = nonpos = zero_vol = neg_vol = 0
    for r in rows:
        try:
            o, h, lo, c, v = (float(r[k]) for k in ("open", "high", "low", "close", "volume"))
        except (ValueError, KeyError):
            bad_num += 1
            continue
        if h < max(o, c) or lo > min(o, c) or h < lo:
            bad_ohlc += 1
        if min(o, h, lo, c) <= 0:
            nonpos += 1
        if v == 0:
            zero_vol += 1
        if v < 0:
            neg_vol += 1
    iso = lambda s: datetime.fromtimestamp(s, tz=timezone.utc).isoformat(timespec="seconds") if uniq else None
    return {
        "timestamp_column": tcol,
        "timestamp_unit_detected": unit,
        "rows": len(rows),
        "unique_timestamps": len(uniq),
        "duplicate_rows": len(rows) - len(uniq),
        "out_of_order_rows": sum(1 for a, b in zip(ts, ts[1:]) if a > b),
        "aligned_to_minute": sum(1 for t in uniq if t % 60 == 0),
        "first_utc": iso(uniq[0]) if uniq else None,
        "last_utc": iso(uniq[-1]) if uniq else None,
        "gap_events": len(gaps),
        "missing_minutes": sum(gaps),
        "bad_ohlc": bad_ohlc,
        "non_positive_price": nonpos,
        "zero_volume_bars": zero_vol,
        "negative_volume": neg_vol,
        "non_numeric_cells": bad_num,
    }


def entry_for(path: Path, base: Path) -> dict[str, Any]:
    m = NAME_RE.match(path.name)
    meta = {"exchange": m.group("exchange"), "symbol": m.group("symbol"), "period": m.group("period")} if m else {}
    return {
        "file": path.name,
        "path": path.relative_to(base).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "timeframe": "1m",
        **meta,
        "quality": quality(path),
        "provenance": {
            "status": "UNVERIFIED",
            "verified": False,
            "claimed_source": "repository file; origin not attested",
            "usable_for": "historical research only; not equivalent to verified exchange data",
            "needed_for_verification": [
                "download method (API endpoint or export tool)",
                "download date and operator",
                "raw response or export checksum from the source",
            ],
        },
    }


def build(files: list[Path], base: Path, out: Path) -> dict[str, Any]:
    entries = [entry_for(f, base) for f in sorted(files)]
    manifest = {
        "schema": "pal_data_manifest_v1",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base": "repository root (paths are relative to it)",
        "count": len(entries),
        "files": entries,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build a SHA256 manifest for historical CSV files (read-only).")
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--glob", default="*_*.csv")
    ap.add_argument("--base", required=True, help="directory that paths are relative to")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    files = [p for p in Path(a.data_dir).glob(a.glob) if p.is_file()]
    if not files:
        raise SystemExit("no files matched")
    m = build(files, Path(a.base).resolve(), Path(a.out))
    print(json.dumps({"files": m["count"], "out": a.out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
