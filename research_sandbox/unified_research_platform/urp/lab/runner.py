"""Run a lab and write its full result to the project's own registry (append-only)."""
from __future__ import annotations

import json
from typing import Any

from ..registry import Registry
from . import cross_lab, hf_lab, pal_suite
from .sources import inventory as source_inventory
from .stats import COST_BASE_BPS


def _record(project: str, kind: str, name: str, params: dict, inputs: dict, result: dict, status: str) -> str:
    reg = Registry(project)
    try:
        return reg.add(kind, name, params, inputs, status, result)
    finally:
        reg.close()


def run_cross() -> dict[str, Any]:
    res = cross_lab.run_all()
    inv = source_inventory()["sources"]
    inputs = {k: {"integrity": inv[k]["integrity"], "provenance": inv[k]["provenance"],
                  "coverage": inv[k]["coverage"],
                  "files": [{"file": f["file"], "sha256": f.get("sha256")} for f in inv[k]["files"]]}
              for k in ("bybit_btc_1m", "bitunix_btc_1m", "hyperliquid_btc_15m", "bitunix_btc_15m_snapshot")}
    eid = _record("cross", "cross_research", "three-market 15m research (exploratory)",
                  {"blocks": {k: list(v) for k, v in cross_lab.BLOCKS.items()}, "tf_seconds": cross_lab.TF,
                   "status_rule": "EXPLORATORY: provenance unverified and no clean holdout"},
                  inputs, res, "OK")
    return {"experiment_id": eid, "status": res["status"], "panel_bars": res["panel"]["bars"]}


def run_hf() -> dict[str, Any]:
    res = hf_lab.run_replay_report()
    inputs = {"shadow_dir": res["inventory"]["shadow_dir"],
              "dbs": [{"db": d["db"], "tables": d["tables"]} for d in res["inventory"]["dbs"]]}
    eid = _record("hyperflow", "hf_brain_replay", "brain replay report (Brain4 snapshot, read-only)",
                  {"read_only": True, "source": "research_sandbox snapshot shadow DBs"}, inputs,
                  {k: res[k] for k in ("observations", "time_range_utc", "per_brain", "dependencies", "limitations")},
                  "OK")
    return {"experiment_id": eid, "observations": res["observations"]}


def run_pal() -> dict[str, Any]:
    return pal_suite.run_all()


def json_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
