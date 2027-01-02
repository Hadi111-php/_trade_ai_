"""Command line for the algorithmic lab: ``python3 -m pal lab <command>``.

All commands here work on SYNTHETIC fixtures. Real data is refused while
lab.real_data_enabled is false. No command connects to an exchange or writes to
raw market databases, brains, or the dashboard.

list                       registered algorithm versions
register-builtins          write builtin records into the registry (existing versions are kept)
validate-record FILE       validate a record file against the contract
synth --seed N --duration-s S --mode planted|null --name NAME
                           write a labeled SYNTHETIC dataset
run --algorithm ID --version V --dataset FILE [--params JSON] [--no-causal]
sweep --algorithm ID --version V --dataset FILE [--max-combos K]
report [--dataset NAME] [--out FILE]
replicate --algorithm ID --version V [--seeds 21,22,23] [--duration-s 3600]
                           same algorithm over seeds, planted vs null, summary report
demo                       synth planted+null, run every builtin at default parameters, write report
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from ..research.costs import validate_cost_model
from . import builtin, gen2, gen2_run, synthetic
from .. import config as pal_config
from .contract import ContractError, validate_record
from .dataset import Dataset
from .experiments import ExperimentStore, PolicyError, run_experiment
from .registry import AlgorithmRegistry, VersionConflict
from .report import arms, markdown, write_report
from .evaluate import LEG_MODES
from . import offline

LAB_KEYS = {
    "real_data_enabled": bool, "decision_step_ms": int, "min_trades": int,
    "bootstrap_resamples": int, "bootstrap_seed": int, "causal_cut_fractions": list,
    "venue_fee_map": dict, "roles_synthetic": dict, "online_feeds_enabled": bool,
    "live_execution_enabled": bool, "offline_manifests": list, "roles_offline": dict,
    "offline_data_root": str, "offline_resolution_ms": int,
}


class LabConfigError(ValueError):
    pass


def lab_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    lab = cfg.get("lab")
    if not isinstance(lab, dict):
        raise LabConfigError("config.lab section is required")
    for k, typ in LAB_KEYS.items():
        if k not in lab:
            raise LabConfigError(f"lab.{k} is required")
        if typ is int and (not isinstance(lab[k], int) or isinstance(lab[k], bool) or lab[k] <= 0):
            raise LabConfigError(f"lab.{k} must be a positive integer")
        if typ is bool and not isinstance(lab[k], bool):
            raise LabConfigError(f"lab.{k} must be true or false")
        if typ in (list, dict) and not isinstance(lab[k], typ):
            raise LabConfigError(f"lab.{k} must be a {typ.__name__}")
    if lab["online_feeds_enabled"] or lab["live_execution_enabled"]:
        raise LabConfigError("online_feeds_enabled and live_execution_enabled must stay false (owner decision)")
    return lab


def _paths(cfg: dict[str, Any]) -> dict[str, str]:
    return cfg["resolved_paths"]


def _catalog() -> dict[str, type]:
    """All runnable implementations: builtin SYN-ALG classes plus Generation 2 classes (no overlap)."""
    merged = dict(builtin.catalog())
    clash = set(merged) & set(gen2.catalog())
    if clash:
        raise RuntimeError(f"implementation name clash: {sorted(clash)}")
    merged.update(gen2.catalog())
    return merged


def _registry(cfg: dict[str, Any]) -> AlgorithmRegistry:
    return AlgorithmRegistry(_paths(cfg)["algorithm_registry"], set(_catalog()))


def _store(cfg: dict[str, Any]) -> ExperimentStore:
    return ExperimentStore(_paths(cfg)["lab_experiments"])


def _cost(cfg: dict[str, Any]) -> dict[str, Any]:
    return validate_cost_model(cfg["cost_model"])


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _cmd_list(cfg, args) -> int:
    reg = _registry(cfg)
    _print({"registered": reg.list_all(), "builtin_specs": sorted(builtin.SPECS)})
    return 0


def _register_builtins(reg: AlgorithmRegistry, version: str = "1.0.0") -> dict[str, list[str]]:
    done, kept = [], []
    for rec in builtin.all_records(version):
        try:
            path = reg.register(rec)
            done.append(str(path))
        except VersionConflict:
            kept.append(f"{rec['algorithm_id']}@{rec['version']}")
    return {"written": done, "already_registered_kept": kept}


def _cmd_register_builtins(cfg, args) -> int:
    _print(_register_builtins(_registry(cfg), args.version))
    return 0


def _cmd_validate_record(cfg, args) -> int:
    with open(args.file, encoding="utf-8") as f:
        doc = json.load(f)
    try:
        validate_record(doc, set(_catalog()))
    except ContractError as exc:
        _print({"valid": False, "error": str(exc)})
        return 2
    _print({"valid": True})
    return 0


def _cmd_synth(cfg, args) -> int:
    doc = synthetic.generate(args.seed, args.duration_s, args.mode)
    name = args.name or doc["name"]
    doc["name"] = name
    out = Path(args.out) if args.out else Path(_paths(cfg)["lab_synthetic_data"]) / f"{name}.json.gz"
    synthetic.write(doc, out)
    _print({"written": str(out), "label": doc["label"], "n_obs": len(doc["observations"])})
    return 0


def _load_dataset(path: str) -> Dataset:
    return Dataset.from_file(path)


def _cmd_run(cfg, args) -> int:
    lab = lab_settings(cfg)
    ds = _load_dataset(args.dataset)
    params = json.loads(args.params) if args.params else None
    reg = _registry(cfg)
    rec_doc = reg.load(args.algorithm, args.version)
    if params is None:
        params = dict(rec_doc["parameters"])
    try:
        rec = run_experiment(registry=reg, algorithm_id=args.algorithm, version=args.version,
                             implementations=_catalog(), dataset=ds, params=params,
                             lab_cfg=lab, cost_model=_cost(cfg),
                             store=_store(cfg), causal=not args.no_causal, notes=args.notes or "")
    except PolicyError as exc:
        print(json.dumps({"refused": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3
    _print({"experiment_id": rec["experiment_id"], "status": rec["status"], "problems": rec["problems"],
            "arms": {arm: {h: (b.get("metrics") or b) for h, b in hz.items()}
                     for arm, hz in (rec["evaluations"] or {}).items()}})
    return 0


def _sweep_values(spec: dict[str, Any]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for k, (lo, hi) in spec["parameter_ranges"].items():
        mid = (lo + hi) / 2
        if isinstance(spec["parameters"][k], int) and float(spec["parameters"][k]).is_integer() and k in ("max_lag",):
            vals = sorted({int(lo), int(round(mid)), int(hi)})
        else:
            vals = sorted({round(float(lo), 4), round(float(mid), 4), round(float(hi), 4)})
        out[k] = vals
    return out


def _cmd_sweep(cfg, args) -> int:
    lab = lab_settings(cfg)
    ds = _load_dataset(args.dataset)
    reg = _registry(cfg)
    rec_doc = reg.load(args.algorithm, args.version)
    values = _sweep_values(rec_doc)
    keys = sorted(values)
    combos = list(itertools.product(*(values[k] for k in keys)))[: args.max_combos]
    store = _store(cfg)
    results = []
    for combo in combos:
        params = dict(zip(keys, combo))
        rec = run_experiment(registry=reg, algorithm_id=args.algorithm, version=args.version,
                             implementations=_catalog(), dataset=ds, params=params,
                             lab_cfg=lab, cost_model=_cost(cfg),
                             store=store, causal=not args.no_causal, notes="sweep")
        results.append({"experiment_id": rec["experiment_id"], "params": params, "status": rec["status"]})
    _print({"sweep_runs": len(results), "results": results})
    return 0


def _cmd_report(cfg, args) -> int:
    lab = lab_settings(cfg)
    recs = _store(cfg).load_all()
    if args.dataset:
        recs = [r for r in recs if r["dataset"]["name"] == args.dataset]
    if not recs:
        _print({"records": 0})
        return 1
    out = Path(args.out) if args.out else Path(_paths(cfg)["lab_reports"]) / "lab_comparison.md"
    text = markdown(recs, int(lab["min_trades"]), "PAL lab comparison (SYNTHETIC only)")
    write_report(out, text)
    _print({"report": str(out), "experiments": len(recs)})
    return 0


def _cmd_demo(cfg, args) -> int:
    lab = lab_settings(cfg)
    reg = _registry(cfg)
    reg_result = _register_builtins(reg)
    builtin_ids = sorted(builtin.SPECS)
    store = _store(cfg)
    cost = _cost(cfg)
    summary = []
    demo_tag = "demo-" + uuid.uuid4().hex[:8]
    data_dir = Path(_paths(cfg)["lab_synthetic_data"])
    for mode in ("planted", "null"):
        doc = synthetic.generate(seed=11, duration_s=args.duration_s, mode=mode)
        path = synthetic.write(doc, data_dir / f"{doc['name']}.json.gz")
        ds = Dataset.from_file(path)
        for aid in builtin_ids:
            rdoc = reg.load(aid, "1.0.0")
            rec = run_experiment(registry=reg, algorithm_id=aid, version="1.0.0",
                                 implementations=_catalog(), dataset=ds,
                                 params=dict(rdoc["parameters"]), 
                                 lab_cfg=lab, cost_model=cost, store=store, causal=True,
                                 notes=f"{demo_tag} default parameters")
            summary.append({"experiment_id": rec["experiment_id"], "dataset": ds.name, "algorithm": aid,
                            "status": rec["status"]})
    recs = store.load_all()
    out = Path(_paths(cfg)["lab_reports"]) / "lab_demo_synthetic.md"
    write_report(out, markdown([r for r in recs if r["notes"].startswith(demo_tag)],
                               int(lab["min_trades"]), "PAL lab demo (SYNTHETIC only)"))
    _print({"registration": reg_result, "runs": summary, "report": str(out)})
    return 0


def _cmd_replicate(cfg, args) -> int:
    """Same algorithm and parameters over several seeds, for planted and null SYNTHETIC data.

    Every run is kept. The summary reports, per horizon, how many seeds had a positive net mean,
    and the mean gross and net over seeds. One seed is never read as evidence.
    """
    lab = lab_settings(cfg)
    reg = _registry(cfg)
    rec_doc = reg.load(args.algorithm, args.version)
    params = json.loads(args.params) if args.params else dict(rec_doc["parameters"])
    seeds = [int(x) for x in args.seeds.split(",") if x.strip()]
    store = _store(cfg)
    cost = _cost(cfg)
    data_dir = Path(_paths(cfg)["lab_synthetic_data"])
    tag = "rep-" + uuid.uuid4().hex[:8]
    per: dict[str, dict[int, dict[str, Any]]] = {"planted": {}, "null": {}}
    for mode in ("planted", "null"):
        for seed in seeds:
            doc = synthetic.generate(seed=seed, duration_s=args.duration_s, mode=mode)
            path = synthetic.write(doc, data_dir / f"{doc['name']}.json.gz")
            ds = Dataset.from_file(path)
            rec = run_experiment(registry=reg, algorithm_id=args.algorithm, version=args.version,
                                 implementations=_catalog(), dataset=ds, params=params,
                                 lab_cfg=lab, cost_model=cost,
                                 store=store, causal=True, notes=f"{tag} replicate seed={seed}")
            per[mode][seed] = rec
    lines = [f"# Replication: {args.algorithm}@{args.version} (SYNTHETIC only)", "",
             f"tag: `{tag}`  seeds: {seeds}  duration_s: {args.duration_s}  params: `{json.dumps(params, sort_keys=True)}`",
             "Not market evidence. Only a pipeline and structure check.", "",
             "| horizon_s | arm | mode | seeds with net>0 | mean gross bps | mean net bps | n total |",
             "|---|---|---|---|---|---|---|"]
    horizons = sorted({int(k) for r in per["planted"].values() for arm in arms(r).values() for k in arm})
    for h in horizons:
        for arm_name in LEG_MODES:
            for mode in ("planted", "null"):
                nets, grosses, ns, pos = [], [], 0, 0
                for seed, rec in per[mode].items():
                    block = arms(rec).get(arm_name, {}).get(str(h))
                    if not block or block.get("status", "OK") != "OK" or rec["status"] != "OK":
                        continue
                    m = block["metrics"]
                    ns += m.get("n", 0)
                    if m.get("mean") is not None:
                        nets.append(m["mean"])
                        grosses.append(m["gross_mean_bps"])
                        pos += 1 if m["mean"] > 0 else 0
                mg = f"{sum(grosses) / len(grosses):.2f}" if grosses else "-"
                mn = f"{sum(nets) / len(nets):.2f}" if nets else "-"
                lines.append(f"| {h} | {arm_name} | {mode} | {pos}/{len(seeds)} | {mg} | {mn} | {ns} |")
    lines += ["", "Statuses: " + ", ".join(f"{m}:{seed}={rec['status']}" for m in per for seed, rec in per[m].items())]
    out = Path(_paths(cfg)["lab_reports"]) / f"replication_{args.algorithm}_{args.version}_{tag}.md"
    write_report(out, "\n".join(lines) + "\n")
    _print({"report": str(out), "tag": tag, "runs": sum(len(v) for v in per.values())})
    return 0


def _cmd_offline_build(cfg, args) -> int:
    """Build a REAL offline dataset from sha256-verified manifest files. Read-only. No network."""
    lab = lab_settings(cfg)
    root = pal_config.resolve_path(lab["offline_data_root"])
    manifests = offline.load_manifests([pal_config.resolve_path(m) for m in lab["offline_manifests"]])
    venues = [v.strip() for v in args.venues.split(",") if v.strip()]
    ds = offline.build_dataset(root=root, manifests=manifests, venues=venues, symbol=args.symbol,
                               period=args.period, resolution_ms=int(lab["offline_resolution_ms"]),
                               name=args.name)
    out = Path(args.out) if args.out else Path(_paths(cfg)["lab_offline_data"]) / f"{ds.name}.json.gz"
    offline.write_dataset(ds, out)
    _print({"written": str(out), "label": ds.label, "n_obs": ds.n_obs(), "fingerprint": ds.fingerprint(),
            "sources": [{k: v for k, v in s_.items() if k != "manifest"} for s_ in ds.meta["sources"]]})
    return 0


GEN2_PLAN = "config/gen2_research_run.json"


def _cmd_gen2(cfg, args) -> int:
    reg = _registry(cfg)
    plan = gen2_run.load_plan(Path(args.plan))
    data = Path(_paths(cfg)["lab_offline_data"]) / Path(plan["dataset"]["path"]).name
    if args.action == "register":
        out = []
        for rec in gen2.versioned_records():
            try:
                path = reg.register(rec)
                out.append({"algorithm": rec["algorithm_id"], "registered": str(path)})
            except VersionConflict as exc:
                out.append({"algorithm": rec["algorithm_id"], "registered": "EXISTS_UNCHANGED", "detail": str(exc)})
        _print(out)
        return 0
    if args.action == "check":
        rep = gen2_run.check_plan(plan, reg, data)
        _print(rep)
        return 0 if not rep["plan_errors"] else 1
    if args.action == "dev":
        if not args.execute:
            print(json.dumps({"dev": "REFUSED", "reason": "pass --execute to read offline historical data (train, validation only)"}))
            return 2
        lab = lab_settings(cfg)
        res = gen2_run.execute_dev(plan, reg=reg, dataset_path=data, lab_cfg=lab, cost_model=_cost(cfg),
                                   out_dir=Path(_paths(cfg)["lab_experiments"]) / "gen2_dev" / plan["plan_id"],
                                   impl=_catalog())
        _print(res)
        return 0
    if args.action == "run":
        if not args.execute:
            print(json.dumps({"run": "REFUSED", "reason": "pass --execute to read offline historical data"}))
            return 2
        lab = lab_settings(cfg)
        res = gen2_run.execute_plan(plan, reg=reg, dataset_path=data, lab_cfg=lab, cost_model=_cost(cfg),
                                    out_dir=Path(_paths(cfg)["lab_experiments"]) / "gen2" / plan["plan_id"],
                                    impl=_catalog())
        _print(res)
        return 0
    return 2


def main(cfg: dict[str, Any], argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="pal lab", description="algorithmic lab (synthetic only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    rb = sub.add_parser("register-builtins")
    rb.add_argument("--version", default="1.0.0")
    v = sub.add_parser("validate-record")
    v.add_argument("file")
    s = sub.add_parser("synth")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--duration-s", type=int, default=1800)
    s.add_argument("--mode", choices=["planted", "null"], required=True)
    s.add_argument("--name", default=None)
    s.add_argument("--out", default=None)
    r = sub.add_parser("run")
    r.add_argument("--algorithm", required=True)
    r.add_argument("--version", required=True)
    r.add_argument("--dataset", required=True)
    r.add_argument("--params", default=None)
    r.add_argument("--no-causal", action="store_true")
    r.add_argument("--notes", default="")
    sw = sub.add_parser("sweep")
    sw.add_argument("--algorithm", required=True)
    sw.add_argument("--version", required=True)
    sw.add_argument("--dataset", required=True)
    sw.add_argument("--max-combos", type=int, default=9)
    sw.add_argument("--no-causal", action="store_true")
    rp = sub.add_parser("report")
    rp.add_argument("--dataset", default=None)
    rp.add_argument("--out", default=None)
    ob = sub.add_parser("offline-build", help="build REAL offline dataset from verified 1m manifests (read-only)")
    ob.add_argument("--venues", default="bitunix,bybit")
    ob.add_argument("--symbol", default="BTC")
    ob.add_argument("--period", required=True, help="e.g. 2026-08 or 2026-08..2026-11")
    ob.add_argument("--name", default=None)
    ob.add_argument("--out", default=None)
    rpl = sub.add_parser("replicate", help="same algorithm over seeds, planted vs null SYNTHETIC")
    rpl.add_argument("--algorithm", required=True)
    rpl.add_argument("--version", required=True)
    rpl.add_argument("--seeds", default="21,22,23")
    rpl.add_argument("--duration-s", type=int, default=3600)
    rpl.add_argument("--params", default=None)
    g2 = sub.add_parser("gen2", help="Generation 2: register, check, or run the preregistered plan")
    g2.add_argument("action", choices=["register", "check", "run", "dev"])
    g2.add_argument("--plan", default=GEN2_PLAN)
    g2.add_argument("--execute", action="store_true", help="required for run: reads offline historical data")
    d = sub.add_parser("demo")
    d.add_argument("--duration-s", type=int, default=1800)
    args = p.parse_args(argv)
    try:
        lab_settings(cfg)
    except LabConfigError as exc:
        print(json.dumps({"lab_config": "INVALID", "error": str(exc)}), file=sys.stderr)
        return 1
    handlers = {"list": _cmd_list, "register-builtins": _cmd_register_builtins,
                "validate-record": _cmd_validate_record, "synth": _cmd_synth, "run": _cmd_run,
                "sweep": _cmd_sweep, "report": _cmd_report, "demo": _cmd_demo,
                "replicate": _cmd_replicate, "offline-build": _cmd_offline_build, "gen2": _cmd_gen2}
    return handlers[args.cmd](cfg, args)
