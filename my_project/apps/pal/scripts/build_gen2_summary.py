"""Build the committed, git-tracked summary of the Generation 2 plan run.

Reads the full write-once records in experiments/lab/gen2/<plan_id>/ (git-ignored) and writes:
  docs/repro/gen2/gen2_summary.json   (no raw trades; holding statistics and sha256 of each record)
  docs/repro/gen2/gen2_results.md     (human-readable tables, every algorithm, both arms, all horizons)

Also computes the no-signal baseline (buy-and-hold) on the same test interval from the SAME dataset file:
  long A, long B, and the A-minus-B log spread, as plain returns. This is descriptive, not a strategy.

Run from my_project/apps/pal:  python3 scripts/build_gen2_summary.py
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pal.lab.dataset import CausalView, Dataset  # noqa: E402

PLAN = ROOT / "config" / "gen2_research_run.json"
HORIZONS = [10, 30, 60, 180, 300, 900]


def _ms(s: str) -> int:
    return int(datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _holding(rec_ev: dict, arm: str, h: int, resolution_ms: int) -> dict:
    trades = rec_ev.get(arm, {}).get(str(h), {}).get("trades") or []
    if not trades:
        return {"n": 0}
    hold = [(t["exit_ts_ms"] - t["entry_ts_ms"]) / 1000 for t in trades]
    differs = [x for x in hold if abs(x - h) > resolution_ms / 1000]
    return {
        "n": len(hold),
        "holding_s_min": min(hold), "holding_s_median": sorted(hold)[len(hold) // 2], "holding_s_max": max(hold),
        "pct_holding_differs_from_horizon": 100.0 * len(differs) / len(hold),
    }


def _buy_hold(ds: Dataset, start: int, end: int, a: dict, b: dict) -> dict:
    v0, v1 = CausalView(ds, start), CausalView(ds, end)
    pa0 = v0.price_asof(a["venue"], a["symbol"])
    pa1 = v1.price_asof(a["venue"], a["symbol"])
    pb0 = v0.price_asof(b["venue"], b["symbol"])
    pb1 = v1.price_asof(b["venue"], b["symbol"])
    ra = math.log(pa1 / pa0) * 1e4
    rb = math.log(pb1 / pb0) * 1e4
    return {"long_A_return_bps": ra, "long_B_return_bps": rb, "A_minus_B_log_spread_bps": ra - rb,
            "note": "no-signal baseline on the same test interval; gross, before costs"}


def main() -> int:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    run_dir = ROOT / "experiments" / "lab" / "gen2" / plan["plan_id"]
    out_dir = ROOT / "docs" / "repro" / "gen2"
    out_dir.mkdir(parents=True, exist_ok=True)
    ds = Dataset.from_file(ROOT / "data" / "lab" / "offline" / plan["dataset"]["path"])
    res_ms = int(plan["dataset"]["resolution_ms"])
    test_start, test_end = (_ms(x) for x in plan["periods"]["test"])
    bh = _buy_hold(ds, test_start, test_end, plan["dataset"]["roles"]["A"], plan["dataset"]["roles"]["B"])

    rows = []
    records = []
    for path in sorted(run_dir.glob("*.json")):
        raw = path.read_bytes()
        doc = json.loads(raw)
        records.append({"file": path.name, "record_sha256": hashlib.sha256(raw).hexdigest()})
        tests_by_key = {(t["h"], t["arm"]): t for t in doc.get("tests", [])}
        ev = doc["test"].get("evaluations", {})
        for arm in ("base", "hedged"):
            for h in HORIZONS:
                if not ev.get(arm):  # evaluate() returns no horizon blocks only when there are zero signals
                    blk = {"status": "NO_SIGNALS"}
                else:
                    blk = ev[arm].get(str(h), {"status": "MISSING"})
                m = blk.get("metrics", {})
                t = tests_by_key.get((h, arm), {})
                rows.append({
                    "algorithm": doc["algorithm"], "role": doc.get("role", "candidate"), "arm": arm,
                    "horizon_s": h, "status": blk.get("status", "?"),
                    "causal": doc["test"].get("causal"), "n": m.get("n"),
                    "net_mean_bps": m.get("mean"), "gross_mean_bps": m.get("gross_mean_bps"),
                    "cost_mean_bps": m.get("cost_mean_bps"), "t_stat": m.get("t_stat"),
                    "ci95": [m.get("ci95_low"), m.get("ci95_high")], "p_holm": t.get("p_holm"),
                    "signals": m.get("signals"), "hedged_trades": m.get("hedged_trades"),
                    "holding": _holding(ev, arm, h, res_ms) if blk.get("status") == "OK" else None,
                })
    summary = {"plan_id": plan["plan_id"], "plan_file_sha256": hashlib.sha256(PLAN.read_bytes()).hexdigest(),
               "dataset_file_sha256": plan["dataset"]["file_sha256"], "dataset_fingerprint": ds.fingerprint(),
               "test_period": plan["periods"]["test"], "no_signal_baseline": bh,
               "record_files": records, "rows": rows}
    (out_dir / "gen2_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
                                               encoding="utf-8")
    write_md(out_dir / "gen2_results.md", summary, plan)
    print(f"wrote {len(rows)} rows from {len(records)} records")
    return 0


def _f(x, nd=2):
    return "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def write_md(path: Path, s: dict, plan: dict) -> None:
    lines = ["# Generation 2 plan run: results (test period only)", "",
             f"Plan `{s['plan_id']}`; plan file sha256 `{s['plan_file_sha256'][:16]}`; dataset sha256 `{s['dataset_file_sha256'][:16]}`.",
             f"Test period {s['test_period'][0]} to {s['test_period'][1]} (holdout, evaluated once). Net = after the lab cost model; funding not modeled.",
             "", "## No-signal baseline (same interval, gross)", "",
             f"- long A (bitunix BTC): {s['no_signal_baseline']['long_A_return_bps']:.1f} bps",
             f"- long B (bybit BTC): {s['no_signal_baseline']['long_B_return_bps']:.1f} bps",
             f"- A minus B log spread: {s['no_signal_baseline']['A_minus_B_log_spread_bps']:.1f} bps", "",
             "## Per algorithm, arm and horizon", "",
             "| algorithm | arm | h (s) | status | n | net mean (bps) | gross (bps) | cost (bps) | t | p_holm | CI95 net | % holding≠h | causal |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in s["rows"]:
        hold = r["holding"] or {}
        pct = hold.get("pct_holding_differs_from_horizon")
        ci = "-" if r["ci95"][0] is None else f"[{r['ci95'][0]:.1f}, {r['ci95'][1]:.1f}]"
        lines.append(f"| {r['algorithm']} | {r['arm']} | {r['horizon_s']} | {r['status']} | {_f(r['n'],0)} | "
                     f"{_f(r['net_mean_bps'])} | {_f(r['gross_mean_bps'])} | {_f(r['cost_mean_bps'])} | {_f(r['t_stat'])} | "
                     f"{_f(r['p_holm'],4)} | {ci} | {_f(pct,1)} | {r['causal'] or '-'} |")
    lines += ["", "## Same-horizon comparison against the null baseline (BASELINE-NULL-01, same arm, same horizon)", "",
              "Each candidate is compared with the random-side null at the SAME horizon and arm, on the same test interval and costs.",
              "Difference = candidate net mean minus null net mean, in bps. A candidate that does not beat the null after costs is not a relationship finding.",
              "", "| algorithm | arm | h (s) | candidate net (bps) | null net (bps) | difference (bps) | candidate n | null n |",
              "|---|---|---|---|---|---|---|---|"]
    null = {(r["arm"], r["horizon_s"]): r for r in s["rows"] if r["algorithm"].startswith("BASELINE-NULL-01")}
    for r in s["rows"]:
        if r["algorithm"].startswith("BASELINE-NULL-01") or r["status"] != "OK":
            continue
        nb = null.get((r["arm"], r["horizon_s"]))
        if not nb or nb["status"] != "OK" or r["net_mean_bps"] is None:
            continue
        diff = r["net_mean_bps"] - nb["net_mean_bps"]
        lines.append(f"| {r['algorithm']} | {r['arm']} | {r['horizon_s']} | {_f(r['net_mean_bps'])} | {_f(nb['net_mean_bps'])} | "
                     f"{diff:+.2f} | {_f(r['n'],0)} | {_f(nb['n'],0)} |")
    lines += ["", "Caveat on t-statistics: decisions are sampled at the bar resolution while each holding period spans the full horizon, so "
              "consecutive decisions overlap and are NOT independent. Reported t-statistics and p_holm are therefore overstated. Conclusions "
              "rely on the net sign, the CI and the same-horizon null comparison, not on t alone.",
              "", "Status NOT_TESTABLE_YET: horizon shorter than the 60 s bar resolution. Status NO_SIGNALS: zero signals on the test period at the preregistered settings. For ALG-G2-05 and ALG-G2-07 this is a parameter conflict (no decisions possible; NOT_TESTED), not a negative result. See docs/GEN2_REPORT.md section 4.",
              "Record files (sha256) are in gen2_summary.json; full records with trades stay in experiments/lab/gen2 (git-ignored)."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def render_from_summary(summary_path: Path = ROOT / "docs" / "repro" / "gen2" / "gen2_summary.json") -> Path:
    """Rebuild gen2_results.md from the COMMITTED summary only (no experiments/ directory needed)."""
    s = json.loads(summary_path.read_text(encoding="utf-8"))
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    out = summary_path.with_name("gen2_results.md")
    write_md(out, s, plan)
    return out


if __name__ == "__main__":
    if "--from-summary" in sys.argv:
        print(f"rendered {render_from_summary()}")
        raise SystemExit(0)
    raise SystemExit(main())
