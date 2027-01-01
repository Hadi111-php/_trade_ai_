"""Results comparison and reporting.

Ranking: status OK and n >= min_trades first, then net_mean_bps (after costs) descending,
then ci95_low descending. Win rate is shown only as information and never ranks.
Failed, invalid, and rejected experiments are listed in their own section and are
kept, not hidden.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def _fmt(x: Any, nd: int = 2) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def arms(rec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return {arm: {horizon: block}} for both record shapes.

    v3 records carry 'evaluations' with both arms. Older records (v1 single-leg, v2 hedged)
    carry a flat 'horizons' block; their arm is named from evaluation_version.
    """
    if rec.get("evaluations"):
        return rec["evaluations"]
    if rec.get("horizons") is None:
        return {}
    ev = rec.get("evaluation_version", "lab_eval_v1_single_leg")
    arm = "hedged" if ev == "lab_eval_v2_hedged" else "single_leg"
    return {arm: rec["horizons"]}


def rank_rows(records: list[dict[str, Any]], min_trades: int) -> list[dict[str, Any]]:
    rows = []
    for rec in records:
        if rec["status"] != "OK":
            continue
        for arm, hz in arms(rec).items():
            for h, block in hz.items():
                if block.get("status", "OK") != "OK":
                    continue
                m = block["metrics"]
                rows.append({
                    "arm": arm,
                    "experiment_id": rec["experiment_id"], "algorithm": rec["algorithm"],
                    "dataset": (rec.get("dataset") or {}).get("name", "?"),
                    "label": (rec.get("dataset") or {}).get("label", "?"),
                    "params": rec["param_set_id"], "horizon_s": int(h), "n": m.get("n", 0),
                    "net_mean": m.get("mean"), "net_median": m.get("median"),
                    "ci_low": m.get("ci95_low"), "ci_high": m.get("ci95_high"),
                    "gross_mean": m.get("gross_mean_bps"), "cost_mean": m.get("cost_mean_bps"),
                    "t_stat": m.get("t_stat"), "max_dd": m.get("max_drawdown_bps"),
                    "hit_info": m.get("hit_rate_informational_not_ranked"),
                    "eligible": (m.get("n", 0) >= min_trades and m.get("mean") is not None),
            })
    rows.sort(key=lambda r: (not r["eligible"], -(r["net_mean"] if r["net_mean"] is not None else -1e18),
                             -(r["ci_low"] if r["ci_low"] is not None else -1e18)))
    return rows


def markdown(records: list[dict[str, Any]], min_trades: int, title: str) -> str:
    lines = [f"# {title}", "",
             "Status: SYNTHETIC fixtures only. Structural and pipeline check. Not market results.",
             "Ranking: net mean after costs (bps), n >= min_trades. Win rate is informational and never ranks.",
             ""]
    by_ds: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        by_ds.setdefault(r["dataset"]["name"], []).append(r)
    for ds_name, recs in sorted(by_ds.items()):
        label = recs[0]["dataset"]["label"]
        evals = sorted({r.get("evaluation_version", "lab_eval_v1_single_leg") for r in recs})
        lines += [f"## Dataset {ds_name} ({label})", f"fingerprint: `{recs[0]['dataset']['fingerprint']}`",
                  f"evaluation versions present: {', '.join(evals)}", ""]
        rows = rank_rows(recs, min_trades)
        lines += ["| rank | algorithm | arm | horizon_s | n | net mean bps | net median | 95% CI | gross mean | cost mean | t | max DD | hit (info) | experiment |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        rank = 0
        for r in rows:
            if r["eligible"]:
                rank += 1
                rk = str(rank)
            else:
                rk = "not ranked"
            ci = f"[{_fmt(r['ci_low'])}, {_fmt(r['ci_high'])}]" if r["ci_low"] is not None else "-"
            lines.append(f"| {rk} | {r['algorithm']} | {r['arm']} | {r['horizon_s']} | {r['n']} | {_fmt(r['net_mean'])} | "
                         f"{_fmt(r['net_median'])} | {ci} | {_fmt(r['gross_mean'])} | {_fmt(r['cost_mean'])} | "
                         f"{_fmt(r['t_stat'])} | {_fmt(r['max_dd'], 1)} | {_fmt(r['hit_info'], 3)} | {r['experiment_id']} |")
        lines.append("")
        bad = [r for r in recs if r["status"] != "OK"]
        lines.append(f"Failed / invalid / rejected experiments kept: {len(bad)}")
        for r in bad:
            lines.append(f"- {r['experiment_id']} {r['algorithm']} status={r['status']} problems={r['problems']}")
        lines.append("")
    return "\n".join(lines) + "\n"


def write_report(path: str | Path, text: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p
