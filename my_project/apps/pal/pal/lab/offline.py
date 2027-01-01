"""Read-only offline loader for historical REAL bars (1-minute OHLCV).

Scope (owner decision): offline historical files only. No network, no API, no WebSocket,
no live execution. Every file is opened read-only, and its sha256 must match the
manifest entry before it is parsed. A mismatch raises.

Time rule: a 1m bar stamped with open time T is final only at T + 60 s. Its
exchange_ts and receive_ts are both set to the close time, so it is available to a
decision only from its close onward. Using the open time would leak the bar's own
outcome into the decision.

Bad bars (non-positive price, high below open/close, low above open/close, high<low)
are dropped and counted. They are not repaired.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .dataset import Dataset


class OfflineDataError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifests(paths: Iterable[str | Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        for e in doc.get("files", []):
            e = dict(e)
            e["_manifest"] = str(p)
            out.append(e)
    return out


def select_entries(entries: list[dict[str, Any]], venues: list[str], symbol: str, period: str) -> list[dict[str, Any]]:
    sel = [e for e in entries if e.get("exchange") in venues and e.get("symbol") == symbol
           and e.get("period") == period and e.get("timeframe") == "1m"]
    got = {e["exchange"] for e in sel}
    missing = [v for v in venues if v not in got]
    if missing:
        raise OfflineDataError(f"no manifest entry for venues {missing} symbol {symbol} period {period}")
    return sel


def read_verified_rows(root: Path, entry: dict[str, Any]) -> list[list[str]]:
    path = (root / entry["path"]).resolve()
    if not path.exists():
        raise OfflineDataError(f"offline file missing: {entry['path']}")
    digest = sha256_file(path)
    if digest != entry["sha256"]:
        raise OfflineDataError(f"sha256 mismatch for {entry['path']}: manifest {entry['sha256'][:12]} got {digest[:12]}")
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    return rows


def parse_bars(rows: list[list[str]], unit: str) -> tuple[list[dict[str, float]], dict[str, int]]:
    """Return (bars sorted by open time, counters). unit: 's' or 'ms' (detected in manifest)."""
    counts = {"rows": 0, "malformed": 0, "bad_ohlc": 0, "non_positive": 0, "duplicate_identical": 0,
              "duplicate_conflicting": 0, "kept": 0}
    if not rows:
        return [], counts
    header = [h.strip().lower() for h in rows[0]]
    idx = {k: header.index(k) for k in ("ts", "open", "high", "low", "close", "volume") if k in header}
    if len(idx) < 6:
        raise OfflineDataError(f"unexpected header {header}")
    mult = 1000 if unit == "s" else 1
    seen: dict[int, dict[str, float]] = {}
    for r in rows[1:]:
        counts["rows"] += 1
        try:
            t = int(float(r[idx["ts"]]) * mult)
            o, h, l, c, v = (float(r[idx[k]]) for k in ("open", "high", "low", "close", "volume"))
        except (ValueError, IndexError):
            counts["malformed"] += 1
            continue
        bar = {"open_ms": t, "open": o, "high": h, "low": l, "close": c, "volume": v}
        if t in seen:
            if seen[t] == bar:
                counts["duplicate_identical"] += 1
            else:
                counts["duplicate_conflicting"] += 1
            continue
        seen[t] = bar
    out = []
    for t in sorted(seen):
        b = seen[t]
        if min(b["open"], b["high"], b["low"], b["close"]) <= 0:
            counts["non_positive"] += 1
            continue
        if b["high"] < max(b["open"], b["close"]) or b["low"] > min(b["open"], b["close"]) or b["high"] < b["low"]:
            counts["bad_ohlc"] += 1
            continue
        out.append(b)
    counts["kept"] = len(out)
    return out, counts


def expand_periods(spec: str) -> list[str]:
    """'2026-08..2026-11' -> ['2026-08','2026-09','2026-10','2026-11']; '2026-08,2026-10' -> as listed."""
    if ".." in spec:
        a, b = spec.split("..", 1)
        ay, am = map(int, a.split("-"))
        by, bm = map(int, b.split("-"))
        out, y, m = [], ay, am
        while (y, m) <= (by, bm):
            out.append(f"{y:04d}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out
    return [p.strip() for p in spec.split(",") if p.strip()]


def build_dataset(*, root: Path, manifests: list[dict[str, Any]], venues: list[str], symbol: str,
                  period: str, resolution_ms: int, name: str | None = None) -> Dataset:
    periods = expand_periods(period)
    entries = []
    for p_ in periods:
        entries.extend(select_entries(manifests, venues, symbol, p_))
    observations: list[dict[str, Any]] = []
    sources = []
    for e in sorted(entries, key=lambda x: (x["exchange"], x["period"])):
        unit = e.get("quality", {}).get("timestamp_unit_detected", "s")
        rows = read_verified_rows(root, e)
        bars, counts = parse_bars(rows, unit)
        for b in bars:
            close_ms = b["open_ms"] + resolution_ms
            observations.append({"venue": e["exchange"], "symbol": symbol,
                                 "exchange_ts_ms": close_ms, "receive_ts_ms": close_ms,
                                 "price": b["close"]})
        sources.append({"venue": e["exchange"], "period": e["period"], "path": e["path"], "sha256": e["sha256"],
                        "manifest": e["_manifest"], "counts": counts,
                        "manifest_quality_status": e.get("provenance", {}).get("status")})
    ds_name = name or f"offline_{'_'.join(venues)}_{symbol}_{periods[0]}_{periods[-1]}"
    meta = {
        "source": "offline historical files, read-only, sha256-verified",
        "periods": periods, "symbol": symbol, "resolution_ms": resolution_ms,
        "timestamp_rule": "bar available at open+resolution (close); exchange_ts=receive_ts=close",
        "sources": sources,
        "roles": {"A": {"venue": venues[0], "symbol": symbol},
                  "B": {"venue": venues[1], "symbol": symbol}} if len(venues) >= 2 else {},
        "provenance_note": "manifest provenance is UNVERIFIED (repository files; origin not attested)",
    }
    return Dataset("REAL", ds_name, observations, meta)


def write_dataset(ds: Dataset, path: Path) -> Path:
    import gzip as _gz
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"label": ds.label, "name": ds.name, "meta": ds.meta,
           "observations": [{"venue": v, "symbol": s, "exchange_ts_ms": ex, "receive_ts_ms": rc, "price": px}
                            for v in ds.venues() for s in ds.symbols()
                            for ex, rc, px in _iter_series(ds, v, s)]}
    # mtime=0 makes the gzip bytes deterministic, so the file sha256 is reproducible across rebuilds
    payload = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    with open(path, "wb") as raw, _gz.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
        f.write(payload)
    return path


def _iter_series(ds: Dataset, venue: str, symbol: str):
    ser = ds.series(venue, symbol)
    if ser is None:
        return
    for i in range(len(ser.avail)):
        yield ser.exch[i], ser.recv[i], ser.price[i]
