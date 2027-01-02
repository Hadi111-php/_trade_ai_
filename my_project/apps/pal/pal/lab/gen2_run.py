"""Generation 2 research run: preregistered plan, validation, and (when explicitly launched) execution.

The plan (config/gen2_research_run.json) is fixed before any result is seen:
  * candidate algorithms, versions, and the parameter grid;
  * train / validation / test periods in chronological order (test is untouched until the end);
  * purge (>= longest evaluation horizon) and embargo at every period boundary;
  * selection rule: parameters chosen on min(train, validation) net mean, with n >= min_trades on both;
  * baselines: SYN-ALG-01..07 at their registered versions, plus BASELINE-NULL-01;
  * multiple testing: Holm step-down over (algorithm, horizon) tests on the untouched test period.

``check_plan`` is non-executing: it validates the plan, the registry, the parameters, and the
dataset file hash. ``execute_plan`` reads the historical data and is called ONLY by an explicit
command (``pal lab gen2 --run``). Nothing in this module runs at import time.

Missing inputs are never repaired. An algorithm whose inputs are unavailable is recorded as
NOT_TESTABLE_YET with the reason.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from . import builtin, gen2
from .dataset import Dataset, decision_grid
from .evaluate import evaluate
from .execution import causal_check, run
from .registry import AlgorithmRegistry
from .sdk import check_params

PLAN_VERSION = "gen2_plan_v1"
MS = 1000


def _progress(msg: str) -> None:
    import sys
    print(msg, file=sys.stderr, flush=True)


class PlanError(ValueError):
    pass


def load_plan(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("plan_version") != PLAN_VERSION:
        raise PlanError(f"plan_version must be {PLAN_VERSION}")
    return plan


def _iso_ms(s: str) -> int:
    from datetime import datetime, timezone
    return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_plan(plan: dict[str, Any], reg: AlgorithmRegistry) -> list[str]:
    errs: list[str] = []
    if plan.get("execution", {}).get("historical_run") != "NOT_EXECUTED_UNTIL_LAUNCHED":
        errs.append("execution.historical_run must be NOT_EXECUTED_UNTIL_LAUNCHED in the committed plan")
    if plan["execution"].get("online") is not False or plan["execution"].get("live") is not False:
        errs.append("online and live must be false")
    periods = plan["periods"]
    order = ["train", "validation", "test"]
    spans = [(_iso_ms(periods[k][0]), _iso_ms(periods[k][1])) for k in order]
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        if not (a0 < a1 <= b0 < b1):
            errs.append("periods must be chronological and non-overlapping: train < validation < test")
    max_h = max(builtin.HORIZONS) * MS
    purge = int(plan["purge_s"]) * MS
    if purge < max_h:
        errs.append(f"purge_s must be >= longest horizon ({max(builtin.HORIZONS)} s)")
    if int(plan["embargo_s"]) < 0:
        errs.append("embargo_s must be >= 0")
    ids_seen = []
    for entry in plan["algorithms"]:
        aid, ver = entry["algorithm_id"], entry["version"]
        ids_seen.append(aid)
        try:
            rec = reg.load(aid, ver)
        except Exception as exc:  # registry refuses unknown or tampered records
            errs.append(f"{aid}@{ver}: {exc}")
            continue
        if not entry.get("param_grid"):
            errs.append(f"{aid}@{ver}: param_grid is empty")
        for combo in _combos(entry["param_grid"]):
            try:
                check_params(rec, {**rec["parameters"], **combo})
            except ValueError as exc:
                errs.append(f"{aid}@{ver} {combo}: {exc}")
    for b in plan["baselines"]:
        try:
            reg.load(b["algorithm_id"], b["version"])
        except Exception as exc:
            errs.append(f"baseline {b['algorithm_id']}@{b['version']}: {exc}")
    declared = plan["multiple_testing"]["declared_trials"]
    actual = sum(len(_combos(e["param_grid"])) for e in plan["algorithms"])
    if declared != actual:
        errs.append(f"declared_trials={declared} but the grid contains {actual} parameter sets")
    for aid in gen2.gen2_ids():
        if aid not in ids_seen:
            errs.append(f"{aid} is not in the plan")
    return errs


def _combos(grid: dict[str, list[float]]) -> list[dict[str, float]]:
    keys = sorted(grid)
    out: list[dict[str, float]] = [{}]
    for k in keys:
        out = [dict(o, **{k: v}) for o in out for v in grid[k]]
    return out


def decision_times(grid: list[int], start_ms: int, end_ms: int, *, horizon_ms: int,
                   purge_ms: int, embargo_ms: int, first_period: bool) -> list[int]:
    """Decision times usable for one period.

    Starts after an embargo (except the first period). Ends so that the longest evaluation
    horizon plus the purge fits inside the period, so no label crosses into the next period.
    """
    lo = start_ms if first_period else start_ms + embargo_ms
    hi = end_ms - horizon_ms - purge_ms
    return [t for t in grid if lo <= t <= hi]


def holm(pvals: list[float]) -> list[float]:
    """Holm step-down adjusted p-values (same order as the input)."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        val = min(1.0, (m - rank) * pvals[i])
        running = max(running, val)
        adj[i] = running
    return adj


def p_from_t(t: float | None) -> float | None:
    if t is None or not math.isfinite(t):
        return None
    return math.erfc(abs(t) / math.sqrt(2))


def _metrics_at(evals: dict[str, Any], arm: str, h: int) -> dict[str, Any] | None:
    block = evals.get(arm, {}).get(str(h))
    if not block or "metrics" not in block:
        return None
    return block["metrics"]


def _score(train_m, val_m, min_trades: int) -> float | None:
    if train_m is None or val_m is None:
        return None
    if train_m["n"] < min_trades or val_m["n"] < min_trades:
        return None
    if train_m.get("mean") is None or val_m.get("mean") is None:
        return None
    return min(train_m["mean"], val_m["mean"])


def _roles(plan: dict[str, Any]) -> dict[str, dict[str, str]]:
    return plan["dataset"]["roles"]


def execute_plan(plan: dict[str, Any], *, reg: AlgorithmRegistry, dataset_path: Path,
                 lab_cfg: dict[str, Any], cost_model: dict[str, Any], out_dir: Path,
                 impl: dict[str, type]) -> dict[str, Any]:
    """Run the plan. Only called by an explicit launch. Writes one write-once JSON per algorithm."""
    ds = Dataset.from_file(dataset_path)
    res = ds.meta.get("resolution_ms", plan["dataset"]["resolution_ms"])
    grid = decision_grid(ds, int(res))
    roles = _roles(plan)
    min_h_s = max(1, int(res) // MS)
    periods = {k: (_iso_ms(v[0]), _iso_ms(v[1])) for k, v in plan["periods"].items()}
    purge_ms = int(plan["purge_s"]) * MS
    embargo_ms = int(plan["embargo_s"]) * MS
    sel_h = int(plan["selection"]["horizon_s"])
    min_trades = int(plan["selection"]["min_trades"])
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"plan_id": plan["plan_id"], "results": []}

    def grid_for(name: str, h_ms: int) -> list[int]:
        s, e = periods[name]
        return decision_times(grid, s, e, horizon_ms=h_ms, purge_ms=purge_ms, embargo_ms=embargo_ms,
                              first_period=(name == "train"))

    h_max_ms = max(builtin.HORIZONS) * MS
    test_grid = grid_for("test", h_max_ms)
    candidates = []
    for entry in plan["algorithms"]:
        rec = reg.load(entry["algorithm_id"], entry["version"])
        alg_cls = impl[rec["implementation"]]
        combos = _combos(entry["param_grid"])
        if len(combos) == 1:  # single preregistered parameter set: nothing to select, no train/validation passes
            params = check_params(rec, {**rec["parameters"], **combos[0]})
            candidates.append({"entry": entry, "rec": rec, "alg_cls": alg_cls, "table": [],
                               "chosen": {"params": params, "selection": "fixed (single preregistered set)"}})
            continue
        table = []
        for combo in _combos(entry["param_grid"]):
            params = check_params(rec, {**rec["parameters"], **combo})
            row = {"params": params}
            for name in ("train", "validation"):
                g = grid_for(name, h_max_ms)
                out = run(alg_cls(), rec, ds, params, g, roles)
                ev = evaluate(ds, out["signals"], cost_model=cost_model, venue_fee_map=lab_cfg["venue_fee_map"],
                              boot_n=int(lab_cfg["bootstrap_resamples"]), seed=int(lab_cfg["bootstrap_seed"]),
                              min_horizon_s=min_h_s)
                row[name] = _metrics_at(ev, "base", sel_h)
            row["score"] = _score(row.get("train"), row.get("validation"), min_trades)
            table.append(row)  # every parameter set is kept, including negative and None scores
        scored = [r for r in table if r["score"] is not None]
        chosen = max(scored, key=lambda r: r["score"]) if scored else None
        candidates.append({"entry": entry, "rec": rec, "alg_cls": alg_cls, "table": table, "chosen": chosen})

    for b in plan["baselines"]:  # fixed parameters, no selection, same test period and costs
        rec = reg.load(b["algorithm_id"], b["version"])
        params = check_params(rec, {**rec["parameters"], **b.get("params", {})})
        candidates.append({"entry": b, "rec": rec, "alg_cls": impl[rec["implementation"]], "table": [],
                           "chosen": {"params": params, "fixed": True}, "baseline": True})

    tests: list[dict[str, Any]] = []
    for c in candidates:
        if c["chosen"] is None:
            c["test"] = {"status": "NOT_TESTABLE_YET", "reason": "no parameter set with n >= min_trades in train and validation"}
            continue
        params = c["chosen"]["params"]
        _progress(f"test {c['rec']['algorithm_id']}@{c['rec']['version']}: {len(test_grid)} decisions")
        out = run(c["alg_cls"](), c["rec"], ds, params, test_grid, roles)
        _progress(f"  signals={len(out['signals'])} errors={out['error_count']}; evaluating")
        ev = evaluate(ds, out["signals"], cost_model=cost_model, venue_fee_map=lab_cfg["venue_fee_map"],
                      boot_n=int(lab_cfg["bootstrap_resamples"]), seed=int(lab_cfg["bootstrap_seed"]),
                      min_horizon_s=min_h_s)
        cc = causal_check(c["alg_cls"](), c["rec"], ds, params, test_grid, roles)
        _progress(f"  causal={cc['status']}")
        c["test"] = {"status": "OK" if out["status"] == "OK" else out["status"], "causal": cc["status"], "evaluations": ev}
        for h in sorted(ev.get("base", {}), key=int):
            for arm in ("base", "hedged"):
                m = _metrics_at(ev, arm, int(h))
                if m is not None:
                    tests.append({"alg": c["rec"]["algorithm_id"], "h": int(h), "arm": arm, "t": m.get("t_stat")})
    pvals = [p_from_t(t["t"]) for t in tests]
    valid = [i for i, p in enumerate(pvals) if p is not None]
    adj = holm([pvals[i] for i in valid]) if valid else []
    for j, i in enumerate(valid):
        tests[i]["p_holm"] = adj[j]
    for c in candidates:
        rec_doc = {
            "plan_id": plan["plan_id"], "plan_version": PLAN_VERSION,
            "algorithm": f"{c['rec']['algorithm_id']}@{c['rec']['version']}",
            "content_sha256": c["rec"]["content_sha256"], "implementation": c["rec"]["implementation"],
            "dataset": {"path": str(dataset_path), "fingerprint": ds.fingerprint(),
                        "file_sha256": sha256_file(dataset_path)},
            "cost_model": cost_model, "selection_table": c["table"], "chosen": c["chosen"], "test": c["test"],
            "role": "baseline" if c.get("baseline") else "candidate",
            "holm_family": "gen2 candidates x horizons, base and hedged arms, untouched test period",
            "tests": [t for t in tests if t["alg"] == c["rec"]["algorithm_id"]],
            "status_note": "historical run executed by explicit launch; negative and inconclusive results kept",
        }
        p = out_dir / f"{c['rec']['algorithm_id']}@{c['rec']['version']}.json"
        with open(p, "x", encoding="utf-8") as f:  # write-once
            json.dump(rec_doc, f, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        summary["results"].append({"algorithm": rec_doc["algorithm"], "status": c["test"].get("status"),
                                   "path": str(p)})
    return summary



def execute_dev(plan: dict[str, Any], *, reg: AlgorithmRegistry, dataset_path: Path,
                lab_cfg: dict[str, Any], cost_model: dict[str, Any], out_dir: Path,
                impl: dict[str, type]) -> dict[str, Any]:
    """DEVELOPMENT-ONLY run on train and validation. Never reads the plan's test (holdout) period.

    Results are labelled DEVELOPMENT_ONLY_NOT_HOLDOUT and carry no holdout claim. The plan must not
    contain a 'test' period. Write-once per algorithm.
    """
    from .holdout_guard import assert_dev_only
    if "test" in plan.get("periods", {}):
        raise ValueError("development plan must not define a test period")
    if plan.get("label") != "DEVELOPMENT_ONLY_NOT_HOLDOUT":
        raise ValueError("development plan must carry label DEVELOPMENT_ONLY_NOT_HOLDOUT")
    for name in plan["periods"]:
        assert_dev_only("dev run", name)
    ds = Dataset.from_file(dataset_path)
    res = ds.meta.get("resolution_ms", plan["dataset"]["resolution_ms"])
    grid = decision_grid(ds, int(res))
    roles = _roles(plan)
    min_h_s = max(1, int(res) // MS)
    periods = {k: (_iso_ms(v[0]), _iso_ms(v[1])) for k, v in plan["periods"].items()}
    purge_ms = int(plan["purge_s"]) * MS
    embargo_ms = int(plan["embargo_s"]) * MS
    sel_h = int(plan["selection"]["horizon_s"])
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for entry in plan["algorithms"]:
        rec = reg.load(entry["algorithm_id"], entry["version"])
        alg_cls = impl[rec["implementation"]]
        params = check_params(rec, {**rec["parameters"], **_combos(entry["param_grid"])[0]})
        per_period = {}
        for name in ("train", "validation"):
            s_, e_ = periods[name]
            g = decision_times(grid, s_, e_, horizon_ms=max(builtin.HORIZONS) * MS, purge_ms=purge_ms,
                               embargo_ms=embargo_ms, first_period=(name == "train"))
            out = run(alg_cls(), rec, ds, params, g, roles)
            ev = evaluate(ds, out["signals"], cost_model=cost_model, venue_fee_map=lab_cfg["venue_fee_map"],
                          boot_n=int(lab_cfg["bootstrap_resamples"]), seed=int(lab_cfg["bootstrap_seed"]),
                          min_horizon_s=min_h_s)
            per_period[name] = {"status": out["status"], "signals": len(out["signals"]),
                                "metrics_base_sel_h": _metrics_at(ev, "base", sel_h)}
        doc = {"label": "DEVELOPMENT_ONLY_NOT_HOLDOUT", "plan_id": plan["plan_id"],
               "algorithm": f"{rec['algorithm_id']}@{rec['version']}", "content_sha256": rec["content_sha256"],
               "parameters": params, "periods": per_period,
               "note": "Development evidence only. Not a holdout result. The November holdout was not read."}
        path = out_dir / f"{rec['algorithm_id']}@{rec['version']}.dev.json"
        if path.exists():
            raise FileExistsError(f"{path} exists; write-once")
        path.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
        results.append({"algorithm": doc["algorithm"], "file": path.name})
    return {"plan_id": plan["plan_id"], "label": "DEVELOPMENT_ONLY_NOT_HOLDOUT", "results": results}


def check_plan(plan: dict[str, Any], reg: AlgorithmRegistry, dataset_path: Path) -> dict[str, Any]:
    """Non-executing check. Reads the dataset file hash only, never its rows."""
    errs = validate_plan(plan, reg)
    report: dict[str, Any] = {"plan_id": plan["plan_id"], "plan_errors": errs,
                              "registry_discovery": sorted(
                                  f"{r['algorithm_id']}@{r['version']}" for r in reg.list_all()
                                  if r["algorithm_id"] in gen2.gen2_ids()),
                              "candidates": [f"{e['algorithm_id']}@{e['version']}" for e in plan["algorithms"]],
                              "declared_trials": plan["multiple_testing"]["declared_trials"]}
    report["implementations_loadable"] = all(
        reg.load(e["algorithm_id"], e["version"])["implementation"] in gen2.catalog() for e in plan["algorithms"])
    ds = plan["dataset"]
    p = dataset_path
    if not p.exists():
        report["dataset"] = {"status": "NOT_AVAILABLE", "path": str(p),
                             "effect": "all candidates NOT_TESTABLE_YET until the file is present"}
    else:
        digest = sha256_file(p)
        ok = digest == ds["file_sha256"]
        report["dataset"] = {"status": "OK" if ok else "HASH_MISMATCH", "path": str(p), "file_sha256": digest,
                             "expected": ds["file_sha256"]}
        if not ok:
            report["plan_errors"].append("dataset file sha256 does not match the plan")
    return report
