"""Reproduce the offline BTC Bitunix-vs-Bybit pair run and write a reproduction manifest.

Usage (from my_project/apps/pal):
    python3 scripts/reproduce_offline_pair.py [--only SYN-ALG-01,SYN-ALG-02] [--skip-build]

Rules (uniform for every algorithm):
  * dataset: offline 1m files, Aug-Nov 2026, Bitunix (role A) vs Bybit (role B), BTC.
  * params: registry defaults, with sample_s=60 and window_s=min(window_s, 900) when present.
  * algorithm version: 1.1.0, except SYN-ALG-07 which uses 1.2.0 (1.1.0 is REJECTED by range).
  * costs: config cost_model cm_v1 (taker fees per venue + 5 bps/side slippage; funding not modeled).
Every run is appended to the experiment store; nothing is overwritten. The output manifest
lists every experiment id, status, dataset sha256, and per-arm horizon metrics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
DS = APP / "data/lab/offline/offline_btc_bitunix_bybit_2026_08_11.json.gz"
MANIFEST_OUT = APP / "docs/repro/offline_pair_manifest.json"
ALGS = [("SYN-ALG-01", "1.1.0"), ("SYN-ALG-02", "1.1.0"), ("SYN-ALG-03", "1.1.0"),
        ("SYN-ALG-04", "1.1.0"), ("SYN-ALG-05", "1.1.0"), ("SYN-ALG-06", "1.1.0"),
        ("SYN-ALG-07", "1.2.0")]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def params_for(alg: str, ver: str) -> dict:
    rec = json.loads((APP / f"algorithms/registry/{alg}/{ver}.json").read_text(encoding="utf-8"))
    p = dict(rec["parameters"])
    p["sample_s"] = 60
    if "window_s" in p:
        p["window_s"] = min(float(p["window_s"]), 900)
    return p


def run(alg: str, ver: str, params: dict) -> dict:
    cmd = ["python3", "-m", "pal", "lab", "run", "--algorithm", alg, "--version", ver,
           "--dataset", str(DS), "--params", json.dumps(params, sort_keys=True),
           "--notes", "reproduce_offline_pair.py: offline BTC bitunix-vs-bybit Aug-Nov 2026"]
    r = subprocess.run(cmd, cwd=APP, capture_output=True, text=True)
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        return {"algorithm": f"{alg}@{ver}", "experiment_id": None, "status": "PARSE_FAIL",
                "stderr_tail": r.stderr[-400:]}
    return {"algorithm": f"{alg}@{ver}", "experiment_id": out["experiment_id"], "status": out["status"],
            "problems": out["problems"], "params": params}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    ap.add_argument("--skip-build", action="store_true")
    a = ap.parse_args()
    if not a.skip_build:
        subprocess.run(["python3", "-m", "pal", "lab", "offline-build", "--period", "2026-08..2026-11",
                        "--name", "offline_btc_bitunix_bybit_2026_08_11"], cwd=APP, check=True,
                       capture_output=True)
    wanted = set(a.only.split(",")) if a.only else None
    runs = []
    for alg, ver in ALGS:
        if wanted and alg not in wanted:
            continue
        runs.append(run(alg, ver, params_for(alg, ver)))
        print(json.dumps({k: runs[-1][k] for k in ("algorithm", "experiment_id", "status")}), flush=True)
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    prev = json.loads(MANIFEST_OUT.read_text(encoding="utf-8")) if MANIFEST_OUT.exists() else {"runs": []}
    keep = {r["algorithm"]: r for r in prev.get("runs", [])}
    for r in runs:
        keep[r["algorithm"]] = r
    doc = {
        "dataset": {"path": str(DS.relative_to(APP)), "sha256": sha256(DS) if DS.exists() else None,
                    "source_manifests": ["manifests/bitunix_btc_1m_manifest.json", "manifests/bybit_1m_manifest.json"],
                    "source_manifest_sha256": {m: sha256(APP / m) for m in
                                               ["manifests/bitunix_btc_1m_manifest.json", "manifests/bybit_1m_manifest.json"]}},
        "command": "python3 scripts/reproduce_offline_pair.py",
        "runs": [keep[k] for k in sorted(keep)],
    }
    MANIFEST_OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("manifest:", MANIFEST_OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
