"""Experiment runner and write-once experiment store.

One run = one algorithm record + one parameter set + one dataset + one cost model.
Signals are generated once. They are then evaluated under two arms:
  base   - primary leg only
  hedged - primary leg + opposite equal-notional leg (HYP-HEDGE-01)
Both arms are stored, with a paired comparison on the same signals.

Every run is stored, including FAILED, CAUSAL_VIOLATION, REJECTED, and
NOT_TESTABLE_YET. Records are never overwritten or deleted.

Data policy:
* SYNTHETIC datasets: always allowed.
* REAL datasets: read offline only (lab.real_data_enabled=true). Online feeds and live
  execution are separate config flags, fail-closed false.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contract import content_sha256
from .dataset import Dataset, decision_grid
from .evaluate import EVALUATION_VERSION, LEG_MODES, evaluate
from .execution import causal_check, run
from .registry import AlgorithmRegistry
from .sdk import Algorithm, check_params

SDK_RECORD_VERSION = "lab_experiment_v2"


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


def roles_for(dataset: Dataset, lab_cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Roles come from the dataset meta (REAL offline) or from the synthetic mapping (SYNTHETIC)."""
    r = dataset.meta.get("roles")
    if r:
        return r
    return lab_cfg["roles_synthetic"]


def run_experiment(*, registry: AlgorithmRegistry, algorithm_id: str, version: str,
                   implementations: dict[str, type], dataset: Dataset, params: dict[str, Any],
                   lab_cfg: dict[str, Any], cost_model: dict[str, Any],
                   store: ExperimentStore, causal: bool = True, notes: str = "",
                   hypothesis: str | None = None) -> dict[str, Any]:
    if dataset.label == "REAL" and not lab_cfg.get("real_data_enabled", False):
        raise PolicyError("REAL data is not enabled (lab.real_data_enabled=false)")
    if dataset.label not in ("SYNTHETIC", "REAL"):
        raise PolicyError(f"unknown dataset label {dataset.label!r}")
    record_doc = registry.load(algorithm_id, version)
    alg_cls = implementations[record_doc["implementation"]]
    alg: Algorithm = alg_cls()
    roles = roles_for(dataset, lab_cfg)
    resolution = int(dataset.meta.get("resolution_ms", lab_cfg["decision_step_ms"]))
    min_h = max(1, resolution // 1000) if dataset.label == "REAL" else 1

    missing = [r for r in alg_cls.REQUIRED_ROLES
               if r not in roles or dataset.series(roles[r]["venue"], roles[r]["symbol"]) is None]
    if missing:
        return _store(store, status="NOT_TESTABLE_YET", problems=[
            f"roles {missing} not available in dataset {dataset.name!r}; needs {list(alg_cls.REQUIRED_ROLES)}"],
            record_doc=record_doc, dataset=dataset, params=params, clean=None, roles=roles,
            lab_cfg=lab_cfg, cost_model=cost_model, run_res=None, causal_res=None, evaluations=None,
            notes=notes, hypothesis=hypothesis, resolution=resolution)
    try:
        clean = check_params(record_doc, params)
    except ValueError as exc:
        return _store(store, status="REJECTED", problems=[str(exc)], record_doc=record_doc,
                      dataset=dataset, params=params, clean=None, roles=roles, lab_cfg=lab_cfg,
                      cost_model=cost_model, run_res=None, causal_res=None, evaluations=None,
                      notes=notes, hypothesis=hypothesis, resolution=resolution)

    step = resolution if dataset.label == "REAL" else int(lab_cfg["decision_step_ms"])
    grid = decision_grid(dataset, step)
    res = run(alg, record_doc, dataset, clean, grid, roles)
    status = "OK"
    problems: list[str] = []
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

    evaluations = None
    if status == "OK":
        evaluations = evaluate(dataset, res["signals"], cost_model=cost_model,
                               venue_fee_map=lab_cfg["venue_fee_map"],
                               boot_n=int(lab_cfg["bootstrap_resamples"]), seed=int(lab_cfg["bootstrap_seed"]),
                               min_horizon_s=min_h)
    return _store(store, status=status, problems=problems, record_doc=record_doc, dataset=dataset,
                  params=params, clean=clean, roles=roles, lab_cfg=lab_cfg, cost_model=cost_model,
                  run_res=res, causal_res=causal_res, evaluations=evaluations, notes=notes,
                  hypothesis=hypothesis, resolution=resolution)


def _paired(evals: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for h in sorted({k for m in LEG_MODES for k in evals[m]}, key=int):
        b = evals["base"].get(h, {})
        d = evals["hedged"].get(h, {})
        if b.get("status") != "OK" or d.get("status") != "OK":
            out[h] = {"status": "NOT_TESTABLE_YET"}
            continue
        bm, dm = b["metrics"], d["metrics"]
        out[h] = {"n_base": bm["n"], "n_hedged": dm["n"],
                  "net_mean_base_bps": bm.get("mean"), "net_mean_hedged_bps": dm.get("mean"),
                  "delta_hedged_minus_base_bps": (dm["mean"] - bm["mean"]) if (bm.get("mean") is not None and dm.get("mean") is not None) else None,
                  "gross_mean_base_bps": bm.get("gross_mean_bps"), "gross_mean_hedged_bps": dm.get("gross_mean_bps"),
                  "cost_mean_base_bps": bm.get("cost_mean_bps"), "cost_mean_hedged_bps": dm.get("cost_mean_bps")}
    return out


def _store(store: ExperimentStore, *, status: str, problems: list[str], record_doc: dict[str, Any],
           dataset: Dataset, params: dict[str, Any], clean: dict[str, float] | None,
           roles: dict[str, dict[str, str]], lab_cfg: dict[str, Any], cost_model: dict[str, Any],
           run_res: dict[str, Any] | None, causal_res: dict[str, Any] | None,
           evaluations: dict[str, Any] | None, notes: str, hypothesis: str | None,
           resolution: int) -> dict[str, Any]:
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
        "hypothesis": hypothesis,
        "dataset": {"name": dataset.name, "label": dataset.label, "fingerprint": dataset.fingerprint(),
                    "n_obs": dataset.n_obs(), "venues": dataset.venues(), "symbols": dataset.symbols(),
                    "time_range_ms": list(rng) if rng else None, "resolution_ms": resolution,
                    "meta": dataset.meta},
        "cost_model": {"version": cost_model["version"], "slippage_bps_per_side": cost_model["slippage_bps_per_side"],
                       "funding": cost_model["funding"], "venue_fee_map": lab_cfg["venue_fee_map"],
                       "default_fill": cost_model["default_fill"]},
        "run": None if run_res is None else {k: v for k, v in run_res.items() if k != "signals"}
        | {"signal_count": len(run_res["signals"])},
        "causal_check": causal_res,
        "evaluations": evaluations,
        "paired_comparison": None if evaluations is None else _paired(evaluations),
        "notes": notes,
        "ranking_rule": "net_mean_bps after costs; n >= min_trades; win rate is never used",
    }
    rec["record_sha256"] = content_sha256({k: v for k, v in rec.items() if k != "record_sha256"})
    store.write(rec)
    return rec
