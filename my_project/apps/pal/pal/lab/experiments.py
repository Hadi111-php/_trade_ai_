"""Experiment runner and write-once experiment store.

Every run produces one record, including FAILED, CAUSAL_VIOLATION, and REJECTED runs.
Records are never overwritten or deleted. Each experiment_id is a fresh UUID.
An index.jsonl file gives the list.

Data policy: only datasets labeled SYNTHETIC are accepted while
lab.real_data_enabled is false. Real data needs an explicit owner authorization and
a config change. It is not enabled in this stage.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contract import content_sha256
from .dataset import Dataset
from .evaluate import EVALUATION_VERSION, evaluate
from .execution import causal_check, grid_for, run
from .registry import AlgorithmRegistry
from .sdk import Algorithm, check_params

SDK_RECORD_VERSION = "lab_experiment_v1"


class PolicyError(PermissionError):
    pass


class ExperimentStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def write(self, record: dict[str, Any]) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        eid = record["experiment_id"]
        path = self.root / f"{eid}.json"
        with open(path, "x", encoding="utf-8") as f:  # exclusive create: never overwrite
            json.dump(record, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        with open(self.root / "index.jsonl", "a", encoding="utf-8") as idx:
            idx.write(json.dumps({"experiment_id": eid, "status": record["status"],
                                  "algorithm": record["algorithm"], "dataset": record["dataset"]["name"],
                                  "created_utc": record["created_utc"]}, ensure_ascii=False) + "\n")
        return path

    def load_all(self) -> list[dict[str, Any]]:
        out = []
        if not self.root.exists():
            return out
        for p in sorted(self.root.glob("EXP-*.json")):
            with open(p, encoding="utf-8") as f:
                out.append(json.load(f))
        return out


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _param_set_id(params: dict[str, float]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]


def run_experiment(*, registry: AlgorithmRegistry, algorithm_id: str, version: str,
                   implementations: dict[str, type], dataset: Dataset, params: dict[str, Any],
                   roles: dict[str, dict[str, str]], lab_cfg: dict[str, Any], cost_model: dict[str, Any],
                   store: ExperimentStore, causal: bool = True, notes: str = "") -> dict[str, Any]:
    if dataset.label != "SYNTHETIC" and not lab_cfg.get("real_data_enabled", False):
        raise PolicyError(
            f"dataset {dataset.name!r} is labeled {dataset.label}; real data is not authorized "
            "(lab.real_data_enabled=false). Only SYNTHETIC fixtures may run now."
        )
    record_doc = registry.load(algorithm_id, version)
    alg_cls = implementations[record_doc["implementation"]]
    alg: Algorithm = alg_cls()
    status = "OK"
    problems: list[str] = []
    try:
        clean = check_params(record_doc, params)
    except ValueError as exc:
        return _store(store, status="REJECTED", problems=[str(exc)], record_doc=record_doc,
                      dataset=dataset, params=params, clean=None, roles=roles, lab_cfg=lab_cfg,
                      cost_model=cost_model, run_res=None, causal_res=None, horizons={}, notes=notes)

    step = int(lab_cfg["decision_step_ms"])
    grid = grid_for(dataset, step)
    res = run(alg, record_doc, dataset, clean, grid, roles)
    if res["status"] == "FAILED":
        status = "FAILED"
        problems.append(f"too many errors ({res['error_count']})")

    causal_res = None
    if causal and status == "OK":
        causal_res = causal_check(alg, record_doc, dataset, clean, grid, roles,
                                  fracs=tuple(lab_cfg.get("causal_cut_fractions", [0.35, 0.7])))
        if causal_res["status"] != "OK":
            status = "CAUSAL_VIOLATION"
            problems.append("decisions differ on truncated data: look-ahead suspected")

    horizons: dict[str, Any] = {}
    if status == "OK":
        ev = evaluate(dataset, res["signals"], cost_model=cost_model,
                      venue_fee_map=lab_cfg["venue_fee_map"],
                      boot_n=int(lab_cfg["bootstrap_resamples"]), seed=int(lab_cfg["bootstrap_seed"]))
        horizons = ev

    return _store(store, status=status, problems=problems, record_doc=record_doc, dataset=dataset,
                  params=params, clean=clean, roles=roles, lab_cfg=lab_cfg, cost_model=cost_model,
                  run_res=res, causal_res=causal_res, horizons=horizons, notes=notes)


def _store(store: ExperimentStore, *, status: str, problems: list[str], record_doc: dict[str, Any],
           dataset: Dataset, params: dict[str, Any], clean: dict[str, float] | None,
           roles: dict[str, dict[str, str]], lab_cfg: dict[str, Any], cost_model: dict[str, Any],
           run_res: dict[str, Any] | None, causal_res: dict[str, Any] | None,
           horizons: dict[str, Any], notes: str) -> dict[str, Any]:
    rng = dataset.time_range()
    rec = {
        "experiment_id": "EXP-" + uuid.uuid4().hex[:16],
        "schema": SDK_RECORD_VERSION,
        "evaluation_version": EVALUATION_VERSION,
        "created_utc": _now(),
        "status": status,
        "problems": problems,
        "algorithm": f"{record_doc['algorithm_id']}@{record_doc['version']}",
        "algorithm_content_sha256": record_doc["content_sha256"],
        "params_requested": params,
        "params_used": clean,
        "param_set_id": _param_set_id(clean) if clean else None,
        "roles": roles,
        "dataset": {"name": dataset.name, "label": dataset.label, "fingerprint": dataset.fingerprint(),
                    "n_obs": dataset.n_obs(), "venues": dataset.venues(), "symbols": dataset.symbols(),
                    "time_range_ms": list(rng) if rng else None, "meta": dataset.meta},
        "cost_model": {"version": cost_model["version"], "slippage_bps_per_side": cost_model["slippage_bps_per_side"],
                       "funding": cost_model["funding"], "venue_fee_map": lab_cfg["venue_fee_map"],
                       "default_fill": cost_model["default_fill"]},
        "run": None if run_res is None else {k: v for k, v in run_res.items() if k != "signals"}
        | {"signal_count": len(run_res["signals"])},
        "causal_check": causal_res,
        "horizons": horizons,
        "notes": notes,
        "ranking_rule": "net_mean_bps after costs; n >= min_trades; win rate is never used",
    }
    rec["record_sha256"] = content_sha256({k: v for k, v in rec.items() if k != "record_sha256"})
    store.write(rec)
    return rec
