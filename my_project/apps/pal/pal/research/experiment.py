"""Walk-forward experiment runner. Results are write-once; every run is kept.

Selection rule (fixed, stated in every record): for each horizon, the parameter set with the
highest IN-SAMPLE mean net return among those with at least ``min_trades`` in-sample trades.
Out-of-sample data is never used for selection. Gross PnL is never used for ranking.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..formula.engine import build_grid, evaluate
from ..formula.spec import expand_grid, param_set_id
from .costs import validate_cost_model
from .metrics import summarize
from .wallet import WalletConfig, simulate

SELECTION_RULE = "max IN-SAMPLE mean_net_return with n_in_sample >= min_trades; OOS never used"


class ExperimentError(ValueError):
    pass


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def run_experiment(spec: dict[str, Any], bars: list[dict[str, Any]], *, exchange: str, timeframe: str,
                   horizons: list[int], cost: dict[str, Any], wallet: WalletConfig, split_fraction: float,
                   min_trades: int, dataset: dict[str, Any], out_dir: str | Path,
                   param_sets: list[dict[str, Any]] | None = None,
                   trades_dir: str | Path | None = None) -> dict[str, Any]:
    if exchange not in spec["data"]["exchanges"]:
        raise ExperimentError(f"formula {spec['formula_id']} is not declared for exchange {exchange}")
    if timeframe != spec["data"]["timeframe"]:
        raise ExperimentError(f"formula timeframe is {spec['data']['timeframe']}, got {timeframe}")
    if not (0.3 <= split_fraction <= 0.9):
        raise ExperimentError("split_fraction must be in [0.3, 0.9]")
    for h in horizons:
        if h not in spec["horizons_bars"]:
            raise ExperimentError(f"horizon {h} is not declared in the formula")
    validate_cost_model(cost)
    from ..formula.engine import TF_SECONDS
    tf = TF_SECONDS[timeframe]
    psets = param_sets if param_sets is not None else expand_grid(spec)
    _, series, _ = build_grid(bars, tf)

    runs: list[dict[str, Any]] = []
    all_trades: list[dict[str, Any]] = []
    split_ts = None
    for params in psets:
        res = evaluate(spec, bars, params)
        if split_ts is None:
            split_ts = res["grid_ts"][int(len(res["grid_ts"]) * split_fraction)]
        pid = param_set_id(spec, res["params"])
        for h in horizons:
            sim = simulate(res["labels"], res["grid_ts"], series, res["missing"], h, tf, exchange, cost, wallet)
            is_trades = [t for t in sim["trades"] if t["entry_ts"] < split_ts]
            oos_trades = [t for t in sim["trades"] if t["entry_ts"] >= split_ts]
            for t in sim["trades"]:
                all_trades.append({**t, "param_set_id": pid, "params": res["params"],
                                   "block": "IN_SAMPLE" if t["entry_ts"] < split_ts else "OUT_OF_SAMPLE"})
            runs.append({
                "param_set_id": pid,
                "params": res["params"],
                "horizon_bars": h,
                "label_counts": _counts(res["labels"]),
                "missing_bars": res["stats"]["missing_bars"],
                "division_by_zero": res["stats"]["division_by_zero"],
                "skipped_in_position": sim["skipped_in_position"],
                "no_exit_bar": sim["no_exit_bar"],
                "in_sample": summarize(is_trades, wallet.initial_balance),
                "out_of_sample": summarize(oos_trades, wallet.initial_balance),
            })

    selection = {}
    for h in horizons:
        cands = [r for r in runs if r["horizon_bars"] == h
                 and r["in_sample"]["n_trades"] >= min_trades
                 and r["in_sample"]["mean_net_return"] is not None]
        if cands:
            best = max(cands, key=lambda r: r["in_sample"]["mean_net_return"])
            selection[str(h)] = {
                "param_set_id": best["param_set_id"], "params": best["params"],
                "in_sample_mean_net_return": best["in_sample"]["mean_net_return"],
                "out_of_sample_mean_net_return": best["out_of_sample"]["mean_net_return"],
                "out_of_sample_n_trades": best["out_of_sample"]["n_trades"],
                "candidates": len(cands),
            }
        else:
            selection[str(h)] = {"status": "NO_CANDIDATE", "min_trades": min_trades}

    identity = {
        "formula_id": spec["formula_id"], "version": spec["version"], "sha256": spec["sha256"],
        "param_sets": [param_set_id(spec, p) for p in psets], "horizons": sorted(horizons),
        "exchange": exchange, "timeframe": timeframe, "split_fraction": split_fraction,
        "split_ts": split_ts, "cost": cost, "wallet": {"initial_balance": wallet.initial_balance,
                                                        "position_fraction": wallet.position_fraction},
        "dataset": dataset["identity"], "min_trades": min_trades, "selection_rule": SELECTION_RULE,
    }
    exp_id = hashlib.sha256(_canon(identity)).hexdigest()[:24]
    out = Path(out_dir)
    tdir = Path(trades_dir) if trades_dir is not None else out
    record = {
        "experiment_id": exp_id,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "identity": identity,
        "provenance": dataset["provenance"],
        "data_status": "REAL_HISTORICAL_UNVERIFIED" if dataset["provenance"]["status"] == "UNVERIFIED" else "REAL_HISTORICAL",
        "funding_status": "UNAVAILABLE",
        "runs": runs,
        "selection": selection,
        "trades_file": f"{exp_id}.trades.jsonl",
        "trades_dir_is_external": tdir.resolve() != out.resolve(),
        "trades_count": len(all_trades),
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary_path = out / f"{exp_id}.json"
    trades_path = tdir / f"{exp_id}.trades.jsonl"
    if summary_path.exists():
        with open(summary_path, encoding="utf-8") as fh:
            old = json.load(fh)
        if old["identity"] == identity:
            return {"status": "UNCHANGED", "experiment_id": exp_id, "path": str(summary_path)}
        raise ExperimentError("experiment id collision with different identity")  # pragma: no cover
    if trades_path.exists():
        raise ExperimentError("trades file exists for this experiment id; refusing to overwrite")
    with open(trades_path, "x", encoding="utf-8") as fh:
        for t in all_trades:
            fh.write(json.dumps(t, ensure_ascii=False, sort_keys=True) + "\n")
    with open(summary_path, "x", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2, sort_keys=True)
    with open(out / "index.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"experiment_id": exp_id, "formula": spec["formula_id"],
                             "version": spec["version"], "created_utc": record["created_utc"]},
                            ensure_ascii=False) + "\n")
    return {"status": "CREATED", "experiment_id": exp_id, "path": str(summary_path), "record": record}


def _counts(labels: list[str]) -> dict[str, int]:
    c: dict[str, int] = {}
    for x in labels:
        c[x] = c.get(x, 0) + 1
    return c
