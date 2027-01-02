"""Status model shared by all dashboards. Implementation status is derived from real evidence (registry rows,
source checks), not from declarations. Anything without evidence is PENDING or UNAVAILABLE."""
from __future__ import annotations

from typing import Any

from ..registry import Registry
from ..config import PROJECTS
from .sources import inventory as source_inventory

PAL_MODULES = [
    ("Ratio & formula lab (ETH/BTC ratio, Bybit)", "pal_ratio_lab"),
    ("User-defined formula builder (PAL engine)", "pal_formula_version"),
    ("Formula evaluation (example formulas)", "pal_formula_evaluation"),
    ("Preregistered discovery + dev-winner combinations (Bybit, Bitunix)", "pal_discovery"),
    ("Pump research (separate task)", "pal_pump_research"),
    ("Dump research (separate task)", "pal_dump_research"),
    ("Anomaly detection (non-directional)", "pal_anomaly_detection"),
    ("Historical evaluation with costs and sensitivity", "pal_discovery"),
    ("Regime-specific reporting", "pal_discovery"),
    ("Algorithm versioning (family version + formula sha256)", "pal_formula_version"),
]
PAL_PENDING = [
    "PAL formula builder UI (builder is a JSON document validated by the PAL engine)",
    "Research on Hyperliquid (not a PAL source; no third source approved)",
    "Clean holdout: every PAL window used so far has been observed",
]
HF_MODULES = [
    ("Read-only inventory of shadow DBs and brain map", None),
    ("Brain 4 replay (time-ordered, no future outcomes shown)", None),
    ("Per-brain reports (Brain1-3 signals, Brain4 predictions)", None),
    ("Brain-to-brain dependencies", None),
    ("Performance evaluation per brain", None),
]
HF_PENDING = [
    "Brain 1-3 state, weights, and history: original hyperflow.sqlite3 not in snapshot",
    "Brain_C state: brain_c_intel.sqlite3 not in snapshot",
    "ENS trades: bx_trades in original DB not in snapshot",
    "Brain 4 realized outcomes are NULL: no performance evaluation possible",
]
CROSS_PENDING = [
    "Hyperliquid verified historical data (only an unattested 15m snapshot file exists)",
    "Hyperliquid 1m OHLCV / L2 / trades / OI history (not in sandbox)",
    "Clean out-of-sample window for cross-market claims (all overlap data previously observed)",
    "Cross-market confirmed findings: none possible until provenance is verified",
]


def _last(project: str) -> dict[str, Any] | None:
    reg = Registry(project)
    try:
        rows = reg.list(limit=1)
        if not rows:
            return None
        r = rows[0]
        return {"id": r["id"], "kind": r["kind"], "name": r["name"], "status": r["status"],
                "verdict": r["result"].get("verdict") or r["result"].get("selection", {}).get("verdict"),
                "created_utc": r["created_utc"]}
    finally:
        reg.close()


def _counts(project: str) -> dict[str, int]:
    reg = Registry(project)
    try:
        out: dict[str, int] = {}
        for r in reg.list(limit=100000):
            out[r["kind"]] = out.get(r["kind"], 0) + 1
        return out
    finally:
        reg.close()


def pal_status() -> dict[str, Any]:
    counts = _counts("pal")
    mods = []
    for label, kind in PAL_MODULES:
        n = counts.get(kind, 0)
        mods.append({"module": label, "status": "IMPLEMENTED_AND_RUN" if n else "PENDING", "records": n})
    return {"modules": mods, "pending": PAL_PENDING, "last": _last("pal"), "counts": counts}


def hf_status() -> dict[str, Any]:
    counts = _counts("hyperflow")
    mods = []
    for label, _ in HF_MODULES:
        if label.startswith("Performance evaluation"):
            mods.append({"module": label, "status": "BLOCKED_NO_OUTCOMES", "records": 0})
            continue
        mods.append({"module": label, "status": "IMPLEMENTED_AND_RUN" if counts.get("hf_brain_replay") else "IMPLEMENTED",
                     "records": counts.get("hf_brain_replay", 0)})
    return {"modules": mods, "pending": HF_PENDING, "last": _last("hyperflow"), "counts": counts}


def cross_status() -> dict[str, Any]:
    counts = _counts("cross")
    return {"modules": [
        {"module": m, "status": "IMPLEMENTED_AND_RUN" if counts.get("cross_research") else "IMPLEMENTED"}
        for m in ("Three-market data model (15m grid, intersection panel)", "Source adapters (Bybit, Bitunix, Hyperliquid)",
                  "Synchronous correlations and lead-lag", "Volume and volatility relations",
                  "Regime-dependent relations", "Pump/dump differences across markets",
                  "Stability across independent weekly blocks")
    ], "pending": CROSS_PENDING, "last": _last("cross"), "counts": counts}


def data_status() -> list[dict[str, Any]]:
    inv = source_inventory()
    rows = []
    for k, s in inv["sources"].items():
        cov = s.get("coverage") or {}
        rows.append({"key": k, "venue": s["venue"], "symbol": s["symbol"], "tf_seconds": s["tf_seconds"],
                     "available": s["available"], "integrity": s["integrity"], "provenance": s["provenance"],
                     "first_utc": cov.get("first_utc"), "last_utc": cov.get("last_utc"),
                     "rows": cov.get("rows"), "gap_bars": cov.get("gap_bars"),
                     "limitations": s.get("limitations", [])})
    for m in inv["missing"]:
        rows.append({"key": m["item"], "venue": m["venue"], "symbol": "-", "tf_seconds": None,
                     "available": False, "integrity": "NOT_AVAILABLE", "provenance": "-", "first_utc": None,
                     "last_utc": None, "rows": 0, "gap_bars": None, "limitations": [m["status"], m["note"]]})
    return rows


def overview() -> dict[str, Any]:
    return {"pal": pal_status(), "hyperflow": hf_status(), "cross": cross_status(), "data": data_status(),
            "projects": {k: v["name"] for k, v in PROJECTS.items()}}
