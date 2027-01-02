"""Command line: inventory, cross-market run, dashboard server, status. Offline and read-only by design."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

from .config import HF_SNAPSHOT, OFFLINE_DATA_ROOT, PAL_ROOT, RUNTIME_ROOT
from .crossmarket import load_minute_closes, run_lead_lag
from .dashboard import make_server
from .inventory import full_inventory
from .isolation import sha256_file
from .registry import Registry

BTC_BITUNIX = [OFFLINE_DATA_ROOT / f"bitunix_BTC_2026-{m:02d}.csv" for m in (8, 9, 10, 11)]
BTC_BYBIT = [OFFLINE_DATA_ROOT / f"bybit_BTC_2026-{m:02d}.csv" for m in (8, 9, 10, 11)]


def cmd_inventory(_args) -> int:
    print(json.dumps(full_inventory(), ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_cross(args) -> int:
    for p in BTC_BITUNIX + BTC_BYBIT:
        if not p.exists():
            print(json.dumps({"cross": "MISSING_INPUT", "path": str(p)}), file=sys.stderr)
            return 2
    ca, sa = load_minute_closes(BTC_BITUNIX)
    cb, sb = load_minute_closes(BTC_BYBIT)
    result = run_lead_lag(ca, cb, label_a="bitunix:BTC", label_b="bybit:BTC", n_null=args.n_null, seed=args.seed)
    inputs = {
        "bitunix_BTC_1m": {"files": [p.name for p in BTC_BITUNIX],
                           "sha256": {p.name: sha256_file(p) for p in BTC_BITUNIX}, "load": sa,
                           "provenance": "UNVERIFIED (integrity only)"},
        "bybit_BTC_1m": {"files": [p.name for p in BTC_BYBIT],
                         "sha256": {p.name: sha256_file(p) for p in BTC_BYBIT}, "load": sb,
                         "provenance": "UNVERIFIED (integrity only)"},
        "excluded": {"hyperliquid": "integrity manifest incomplete; pending verification and approval"},
    }
    params = {"protocol": result.get("protocol"), "lags_minutes": result["lags_minutes"], "n_null": args.n_null, "seed": args.seed,
              "dev_window": result["dev_window"], "test_window": result["test_window"],
              "alpha": 0.05, "method": "pearson on minute log returns; Holm; circular-shift null"}
    status = "OK" if "selected_lag_k_star" in result else "INCONCLUSIVE"
    reg = Registry("cross")
    try:
        exp_id = reg.add("cross_market_lead_lag", "BTC bitunix vs bybit minute lead-lag",
                         params, inputs, status, result)
    finally:
        reg.close()
    print(json.dumps({"experiment_id": exp_id, "status": status, "verdict": result.get("verdict"),
                      "selected_lag_k_star": result.get("selected_lag_k_star"),
                      "test_r_selected": result.get("test_r_selected"),
                      "p_null_selected": result.get("p_null_selected"),
                      "synchronous_r_lag0": result.get("synchronous_r_lag0")}, ensure_ascii=False, indent=2))
    return 0


def cmd_serve(args) -> int:
    srv = make_server("127.0.0.1", args.port)
    print(f"URP dashboard: http://127.0.0.1:{args.port}  (read-only, 127.0.0.1 only)", flush=True)
    print(f"runtime: {RUNTIME_ROOT}", flush=True)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def cmd_status(_args) -> int:
    out = {"runtime": str(RUNTIME_ROOT), "pal_root": str(PAL_ROOT), "hyperflow_snapshot": str(HF_SNAPSHOT),
           "registries": {}}
    for proj in ("pal", "hyperflow", "cross"):
        reg = Registry(proj)
        try:
            out["registries"][proj] = reg.count()
        finally:
            reg.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_index(_args) -> int:
    from .index import write_index
    print(write_index())
    return 0


def _json(obj) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_sources(_args) -> int:
    from .lab.sources import inventory as src_inv
    return _json(src_inv())


def cmd_pal_run(_args) -> int:
    from .lab.runner import run_pal
    return _json(run_pal())


def cmd_formula_register(args) -> int:
    from .lab.pal_suite import register_formula
    doc = json.loads(pathlib.Path(args.file).read_text(encoding="utf-8"))
    return _json(register_formula(doc))


def cmd_formula_eval(args) -> int:
    from .lab.pal_suite import evaluate_formula, register_formula, record
    doc = json.loads(pathlib.Path(args.file).read_text(encoding="utf-8"))
    info = register_formula(doc)
    ev = evaluate_formula(doc, args.venue)
    eid = record("pal_formula_evaluation", f"{doc['formula_id']}@{doc['version']} on {args.venue} BTC",
                 {"formula_sha256": info["sha256"], "venue": args.venue}, {"source": f"bybit_btc_1m" if args.venue == "bybit" else "bitunix_btc_1m"}, ev, "OK")
    return _json({"experiment_id": eid, "result": ev})


def cmd_hf_report(_args) -> int:
    from .lab.runner import run_hf
    return _json(run_hf())


def cmd_cross_run(_args) -> int:
    from .lab.runner import run_cross
    return _json(run_cross())


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="urp", description="Unified Research Platform (offline, read-only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory", help="read-only inventory of PAL and HyperFlow resources").set_defaults(fn=cmd_inventory)
    c = sub.add_parser("run-cross", help="run the BTC Bitunix vs Bybit lead-lag experiment and record it")
    c.add_argument("--n-null", type=int, default=100)
    c.add_argument("--seed", type=int, default=20261230)
    c.set_defaults(fn=cmd_cross)
    s = sub.add_parser("serve", help="start the dashboards on 127.0.0.1")
    s.add_argument("--port", type=int, default=8090)
    s.set_defaults(fn=cmd_serve)
    sub.add_parser("status", help="registry counts and paths").set_defaults(fn=cmd_status)
    sub.add_parser("index", help="write runtime/experiment_index.json with registry hashes").set_defaults(fn=cmd_index)
    sub.add_parser("sources", help="source inventory: integrity, provenance, coverage").set_defaults(fn=cmd_sources)
    sub.add_parser("pal-run", help="full PAL suite (discovery, pump/dump, anomaly, ratio, example formulas)").set_defaults(fn=cmd_pal_run)
    fr = sub.add_parser("formula-register", help="validate and register a formula JSON (PAL engine)")
    fr.add_argument("file")
    fr.set_defaults(fn=cmd_formula_register)
    fe = sub.add_parser("formula-eval", help="register and evaluate a formula JSON on Bybit or Bitunix BTC 1m")
    fe.add_argument("file")
    fe.add_argument("--venue", choices=["bybit", "bitunix"], default="bybit")
    fe.set_defaults(fn=cmd_formula_eval)
    sub.add_parser("hf-report", help="HyperFlow brain replay report (read-only) into the hyperflow registry").set_defaults(fn=cmd_hf_report)
    sub.add_parser("cross-run", help="three-market exploratory research into the cross registry").set_defaults(fn=cmd_cross_run)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)
