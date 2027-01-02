"""Read-only inventory of existing PAL and HyperFlow resources. Never writes to the sources."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import HF_LIVE_ROOT, HF_SNAPSHOT, PAL_ROOT, REPO_ROOT
from .isolation import readonly_connect, sha256_file

# Brain roles as documented in the HyperFlow user guide (observation of naming only; no code executed).
HYPERFLOW_BRAINS = [
    {"brain": "V1", "role": "order-flow signals on Hyperliquid", "independent_state": "yes (original DB)"},
    {"brain": "V2", "role": "break/push signals on Hyperliquid", "independent_state": "yes (original DB)"},
    {"brain": "ENS", "role": "evaluates V1/V2 on Bitunix price (virtual wallet 2)", "independent_state": "yes"},
    {"brain": "B3", "role": "independent patterns on Bitunix; learns from closed trades", "independent_state": "yes"},
    {"brain": "B4", "role": "meta/relationship advisor for future B3 signals", "independent_state": "yes (depends on ENS outcomes)"},
    {"brain": "Brain_C", "role": "Bitunix market observer (OBSERVE only)", "independent_state": "yes"},
]


def pal_algorithms() -> list[dict[str, Any]]:
    reg = PAL_ROOT / "algorithms" / "registry"
    rows = []
    for p in sorted(reg.glob("*/*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            rows.append({"id": p.parent.name, "version": p.stem, "error": str(exc)})
            continue
        rows.append({
            "id": doc.get("algorithm_id", p.parent.name),
            "version": doc.get("version", p.stem),
            "name": doc.get("name", ""),
            "family": doc.get("family", ""),
            "path": str(p.relative_to(PAL_ROOT)),
        })
    return rows


def pal_datasets() -> list[dict[str, Any]]:
    """Check each PAL manifest entry: the file exists and its sha256 matches the manifest (integrity only)."""
    out = []
    for m in sorted((PAL_ROOT / "manifests").glob("*.json")):
        doc = json.loads(m.read_text(encoding="utf-8"))
        for f in doc.get("files", []):
            path = REPO_ROOT / f["path"]
            row = {"manifest": m.name, "file": f["file"], "exchange": f.get("exchange"),
                   "symbol": f.get("symbol"), "period": f.get("period"),
                   "provenance": "UNVERIFIED (integrity only)"}
            if not path.exists():
                row["integrity"] = "MISSING"
            else:
                row["integrity"] = "OK" if sha256_file(path) == f["sha256"] else "SHA_MISMATCH"
                row["sha256"] = f["sha256"]
            out.append(row)
    return out


def hyperflow_shadow_dbs() -> list[dict[str, Any]]:
    """Table names and row counts of the HyperFlow shadow copies, opened read-only."""
    out = []
    for db in sorted((HF_SNAPSHOT / "data" / "shadow").glob("*.sqlite3")):
        row: dict[str, Any] = {"file": db.name, "tables": {}}
        try:
            conn = readonly_connect(db)
            try:
                names = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                for t in names:
                    row["tables"][t] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            finally:
                conn.close()
        except Exception as exc:  # report, never hide
            row["error"] = f"{type(exc).__name__}: {exc}"
        out.append(row)
    return out


def hyperflow_live_status() -> dict[str, Any]:
    """Whether the original HyperFlow installation exists in this environment (it does not in the sandbox)."""
    db = HF_LIVE_ROOT / "data" / "hyperflow.sqlite3"
    return {"live_root": str(HF_LIVE_ROOT), "live_root_exists": HF_LIVE_ROOT.exists(),
            "original_db_exists": db.exists(),
            "note": "platform never opens or writes the original database"}


def hyperflow_snapshot_status() -> dict[str, Any]:
    manifest = HF_SNAPSHOT / "SHA256SUMS.txt"
    missing = 0
    total = 0
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) != 2:
                continue
            total += 1
            if not (HF_SNAPSHOT / parts[1].lstrip("*").lstrip("./")).exists():
                missing += 1
    return {"snapshot": str(HF_SNAPSHOT), "exists": HF_SNAPSHOT.exists(),
            "manifest_entries": total, "manifest_missing_files": missing,
            "note": "manifest is incomplete (includes ignored __pycache__ and absent DBs)"}


def full_inventory() -> dict[str, Any]:
    return {
        "pal": {"algorithms": pal_algorithms(), "datasets": pal_datasets()},
        "hyperflow": {"brains": HYPERFLOW_BRAINS, "shadow_dbs": hyperflow_shadow_dbs(),
                      "live": hyperflow_live_status(), "snapshot": hyperflow_snapshot_status()},
    }
