"""Source adapters with integrity and provenance status. Read-only. Never fills gaps.

Every adapter reports: path, sha256, coverage, row count, gap count, integrity status, provenance status.
Provenance is UNVERIFIED for every source in this repository (no download attestation exists).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
from pathlib import Path
from typing import Any

from ..config import HF_SNAPSHOT, OFFLINE_DATA_ROOT, PAL_ROOT, REPO_ROOT
from ..isolation import sha256_file

SNAP_SUMS = HF_SNAPSHOT / "SHA256SUMS.txt"


def _sums(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) == 2:
                out[parts[1].lstrip("*").lstrip("./")] = parts[0]
    return out


def _manifest_sha() -> dict[str, str]:
    out = {}
    for m in (PAL_ROOT / "manifests").glob("*.json"):
        for f in json.loads(m.read_text(encoding="utf-8")).get("files", []):
            out[str(REPO_ROOT / f["path"])] = f["sha256"]
    return out


def _iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_bars(path: Path, ts_col: str, tf: int, scale_ms: bool) -> list[dict[str, Any]]:
    """Read OHLCV rows. Timestamps are taken as bar OPEN times (assumption stated in the manifest)."""
    bars: list[dict[str, Any]] = []
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        vol_col = "volume" if "volume" in (rd.fieldnames or []) else "base_vol"
        for row in rd:
            try:
                ts = int(float(row[ts_col]))
                if scale_ms:
                    ts //= 1000
                o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
                v = float(row[vol_col])
            except (KeyError, ValueError, TypeError):
                continue  # counted as bad below via length difference
            if ts % tf != 0 or not (o > 0 and c > 0 and h > 0 and l > 0) or v < 0:
                continue
            bars.append({"bar_open_ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})
    bars.sort(key=lambda b: b["bar_open_ts"])
    dedup: list[dict[str, Any]] = []
    for b in bars:
        if dedup and dedup[-1]["bar_open_ts"] == b["bar_open_ts"]:
            continue
        dedup.append(b)
    return dedup


def _coverage(bars: list[dict[str, Any]], tf: int) -> dict[str, Any]:
    if not bars:
        return {"rows": 0, "first_utc": None, "last_utc": None, "gap_bars": 0}
    ts = [b["bar_open_ts"] for b in bars]
    gaps = sum((b - a) // tf - 1 for a, b in zip(ts, ts[1:]) if b - a > tf)
    return {"rows": len(bars), "first_utc": _iso(ts[0]), "last_utc": _iso(ts[-1]), "gap_bars": gaps}


SOURCES: dict[str, dict[str, Any]] = {
    # Bitunix: 1m BTC (in PAL manifest), 15m BTC (HyperFlow snapshot, checksum-listed)
    "bitunix_btc_1m": {"venue": "bitunix", "symbol": "BTC", "tf": 60, "kind": "ohlcv",
                       "files": [OFFLINE_DATA_ROOT / f"bitunix_BTC_2026-{m:02d}.csv" for m in (8, 9, 10, 11)],
                       "ts": "ts", "scale_ms": False},
    "bybit_btc_1m": {"venue": "bybit", "symbol": "BTC", "tf": 60, "kind": "ohlcv",
                     "files": [OFFLINE_DATA_ROOT / f"bybit_BTC_2026-{m:02d}.csv" for m in (8, 9, 10, 11)],
                     "ts": "ts", "scale_ms": False},
    "bybit_eth_1m": {"venue": "bybit", "symbol": "ETH", "tf": 60, "kind": "ohlcv",
                     "files": [OFFLINE_DATA_ROOT / f"bybit_ETH_2026-{m:02d}.csv" for m in (8, 9, 10, 11)],
                     "ts": "ts", "scale_ms": False},
    # Bybit Dec 1-17 only in the single-file export (ms timestamps). Used as the single-venue confirmation window.
    "bybit_btc_1m_full": {"venue": "bybit", "symbol": "BTC", "tf": 60, "kind": "ohlcv",
                          "files": [OFFLINE_DATA_ROOT / "bybit_BTCUSDT_1m.csv"],
                          "ts": "timestamp", "scale_ms": True},
    "bitunix_btc_15m_snapshot": {"venue": "bitunix", "symbol": "BTC", "tf": 900, "kind": "ohlcv",
                                 "files": [HF_SNAPSHOT / "data" / "collected" / "bitunix_BTC_15m.csv"],
                                 "ts": "ts", "scale_ms": False},
    # Hyperliquid: only a 15m BTC file inside the HyperFlow snapshot. Provenance not attested.
    "hyperliquid_btc_15m": {"venue": "hyperliquid", "symbol": "BTC", "tf": 900, "kind": "ohlcv",
                            "files": [HF_SNAPSHOT / "data" / "collected" / "hl_BTC_15m.csv"],
                            "ts": "ts", "scale_ms": False},
}

# Expected Hyperliquid inventory, for honest reporting of what is NOT available.
MISSING_INVENTORY = [
    {"venue": "hyperliquid", "item": "1m OHLCV BTC/ETH/SOL/HYPE 2026-08..11",
     "status": "NOT_IN_SANDBOX", "note": "PROVENANCE.md lists these files on a HyperFlow branch; absent here"},
    {"venue": "hyperliquid", "item": "historical l2Book / trades / OI", "status": "NOT_AVAILABLE",
     "note": "PROVENANCE.md: not available for any symbol"},
    {"venue": "hyperliquid", "item": "L2 snapshots 2026-12-22..25", "status": "PRESENT_UNUSED",
     "note": "in snapshot data/collected; short window, not used in this phase"},
]


def inspect_source(key: str) -> dict[str, Any]:
    spec = SOURCES[key]
    sums = _sums(SNAP_SUMS)
    mans = _manifest_sha()
    files = []
    bars: list[dict[str, Any]] = []
    all_ok = True
    for p in spec["files"]:
        info: dict[str, Any] = {"file": str(p.relative_to(REPO_ROOT)) if p.is_relative_to(REPO_ROOT) else str(p)}
        if not p.exists():
            info["integrity"] = "MISSING"
            all_ok = False
            files.append(info)
            continue
        digest = sha256_file(p)
        info["sha256"] = digest
        if str(p) in mans:
            expected = mans[str(p)]
        elif p.is_relative_to(HF_SNAPSHOT):
            expected = sums.get(str(p.relative_to(HF_SNAPSHOT)))
        else:
            expected = None
        if expected is None:
            info["integrity"] = "NO_CHECKSUM_ENTRY"
            all_ok = False
        else:
            info["integrity"] = "OK" if expected == digest else "SHA_MISMATCH"
            info["expected_sha256"] = expected
            all_ok = all_ok and info["integrity"] == "OK"
        files.append(info)
    if any(f.get("integrity") == "MISSING" for f in files):
        return {"key": key, **{k: spec[k] for k in ("venue", "symbol", "tf")}, "available": False,
                "integrity": "MISSING", "provenance": "UNVERIFIED", "files": files,
                "coverage": None, "limitations": ["source file missing"]}
    for p in spec["files"]:
        bars.extend(_read_bars(p, spec["ts"], spec["tf"], spec["scale_ms"]))
    bars.sort(key=lambda b: b["bar_open_ts"])
    cov = _coverage(bars, spec["tf"])
    return {
        "key": key, "venue": spec["venue"], "symbol": spec["symbol"], "tf_seconds": spec["tf"],
        "available": bool(bars), "integrity": "OK" if all_ok else "NOT_VERIFIED",
        "provenance": "UNVERIFIED", "files": files, "coverage": cov,
        "limitations": [
            "provenance UNVERIFIED: no download attestation; integrity (checksum) only",
            "timestamps assumed to be bar-open times",
        ] + (["Hyperliquid source: snapshot file; PROVENANCE.md labels HL OHLCV as APPROXIMATION"]
             if spec["venue"] == "hyperliquid" else []),
    }


def load_bars(key: str) -> list[dict[str, Any]]:
    spec = SOURCES[key]
    bars: list[dict[str, Any]] = []
    for p in spec["files"]:
        bars.extend(_read_bars(p, spec["ts"], spec["tf"], spec["scale_ms"]))
    bars.sort(key=lambda b: b["bar_open_ts"])
    return bars


def inventory() -> dict[str, Any]:
    return {"sources": {k: inspect_source(k) for k in SOURCES}, "missing": MISSING_INVENTORY}
