"""CLI: python -m pal.research run ...  (PAPER / RESEARCH ONLY; no orders are ever sent)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import config as pal_config
from ..formula.spec import expand_grid
from ..manifest import quality, sha256_file
from ..registry import FormulaRegistry
from .bars import load_csv_bars, resample
from .experiment import run_experiment
from .wallet import WalletConfig


def _dataset(paths: list[Path], base: Path, tf: str) -> tuple[list[dict], dict]:
    bars: list[dict] = []
    files = []
    for p in paths:
        bars.extend(load_csv_bars(p))
        files.append({"path": p.resolve().relative_to(base).as_posix() if p.resolve().is_relative_to(base) else str(p),
                      "sha256": sha256_file(p), "quality": quality(p)})
    bars.sort(key=lambda b: b["bar_open_ts"])
    dropped = 0
    if tf != "1m":
        bars, dropped = resample(bars, tf)
    ts = [b["bar_open_ts"] for b in bars]
    if len(set(ts)) != len(ts):
        raise SystemExit("duplicate timestamps across input files; refusing to run")
    identity = {"files": [(f["path"], f["sha256"]) for f in files], "timeframe": tf, "incomplete_buckets_dropped": dropped}
    provenance = {"status": "UNVERIFIED", "verified": False,
                  "note": "repository CSV files; origin not attested (see manifests/)"}
    return bars, {"identity": identity, "provenance": provenance, "files": files, "bars": len(bars),
                  "incomplete_buckets_dropped": dropped}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pal.research")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a registered formula over historical CSV files")
    r.add_argument("--formula", required=True)
    r.add_argument("--version")
    r.add_argument("--csv", action="append", required=True, help="1m CSV (repeat for several months)")
    r.add_argument("--exchange", required=True)
    r.add_argument("--tf", default="1m")
    r.add_argument("--horizons", default="", help="comma list; default = formula horizons")
    r.add_argument("--split", type=float, default=None)
    r.add_argument("--min-trades", type=int, default=None)
    a = ap.parse_args(argv)

    cfg = pal_config.load()
    base = Path(pal_config.APP_ROOT).parents[2]
    cm = cfg["cost_model"]
    research = cfg["research"]
    wcfg = WalletConfig(**cfg["wallet"])
    reg = FormulaRegistry(cfg["resolved_paths"]["formula_registry"])
    spec = reg.load(a.formula, a.version)
    horizons = [int(x) for x in a.horizons.split(",")] if a.horizons else list(spec["horizons_bars"])
    bars, dataset = _dataset([Path(p) for p in a.csv], base, a.tf)
    out = cfg["resolved_paths"]["experiments_research"]
    trades_dir = cfg["resolved_paths"].get("experiments_trades_research") or out
    result = run_experiment(
        spec, bars, exchange=a.exchange, timeframe=a.tf, horizons=horizons, cost=cm, wallet=wcfg,
        split_fraction=a.split if a.split is not None else research["split_fraction"],
        min_trades=a.min_trades if a.min_trades is not None else research["min_trades"],
        dataset=dataset, out_dir=out, trades_dir=trades_dir,
    )
    rec = result.get("record", {})
    summary = {"status": result["status"], "experiment_id": result["experiment_id"], "path": result["path"],
               "bars": dataset["bars"], "param_sets": len(expand_grid(spec)), "horizons": horizons,
               "selection": rec.get("selection") if rec else None}
    if not rec:
        with open(result["path"], encoding="utf-8") as fh:
            summary["selection"] = json.load(fh)["selection"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
