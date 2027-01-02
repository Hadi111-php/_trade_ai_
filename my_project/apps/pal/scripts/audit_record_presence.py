"""Audit: which experiment records named by committed pointers are present in this workspace.

Reads only committed pointer files (docs/repro/*) and checks the ignored experiments/ tree.
Writes docs/repro/record_presence_audit.json. Exit 0 always: this is a report, not a gate.
No network, no data rows, no holdout read.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPRO = ROOT / "docs" / "repro"
EXP_RE = re.compile(r"EXP-[0-9a-f]{16}")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    items = []
    # 1) offline-pair experiment IDs named in the committed manifest
    man = (REPRO / "offline_pair_manifest.json").read_text(encoding="utf-8")
    for exp_id in sorted(set(EXP_RE.findall(man))):
        p = ROOT / "experiments" / "lab" / f"{exp_id}.json"
        items.append({"pointer": "docs/repro/offline_pair_manifest.json", "id": exp_id,
                      "expected_path": str(p.relative_to(ROOT)), "status": "PRESENT" if p.exists() else "MISSING"})
    # 2) gen2 holdout records named in the committed summary (with their committed sha256)
    s2 = json.loads((REPRO / "gen2" / "gen2_summary.json").read_text(encoding="utf-8"))
    for rf in s2["record_files"]:
        p = ROOT / "experiments" / "lab" / "gen2" / s2["plan_id"] / rf["file"]
        status = "MISSING" if not p.exists() else ("PRESENT_HASH_MATCH" if _sha(p) == rf["record_sha256"] else "PRESENT_HASH_MISMATCH")
        items.append({"pointer": "docs/repro/gen2/gen2_summary.json", "id": rf["file"],
                      "expected_path": str(p.relative_to(ROOT)), "committed_sha256": rf["record_sha256"], "status": status})
    # 3) gen2 development records named in the committed dev summary
    sd = json.loads((REPRO / "gen2_dev" / "gen2_dev_summary.json").read_text(encoding="utf-8"))
    for rf in sd["record_files"]:
        p = ROOT / "experiments" / "lab" / "gen2_dev" / sd["plan_id"] / rf["file"]
        status = "MISSING" if not p.exists() else ("PRESENT_HASH_MATCH" if _sha(p) == rf["record_sha256"] else "PRESENT_HASH_MISMATCH")
        items.append({"pointer": "docs/repro/gen2_dev/gen2_dev_summary.json", "id": rf["file"],
                      "expected_path": str(p.relative_to(ROOT)), "committed_sha256": rf["record_sha256"], "status": status})
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    out = {"audit": "record_presence_v1", "checked_on": "2026-12-30",
           "note": "Experiment records are git-ignored. A MISSING status means the record cannot be re-checked from this workspace. "
                   "Committed pointers are kept as-is; nothing is deleted or re-run to recover them.",
           "counts": counts, "items": items}
    (REPRO / "record_presence_audit.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
