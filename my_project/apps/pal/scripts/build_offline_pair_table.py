"""Build docs/repro/offline_pair_results.md from the experiment records listed in the reproduction manifest.

Covers every algorithm in the manifest, both arms, and every horizon stored in each record
(NOT_TESTABLE_YET, NO_SIGNALS, REJECTED and FAILED rows are kept, not dropped).
"""
from __future__ import annotations

import json
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
MAN = APP / "docs/repro/offline_pair_manifest.json"
OUT = APP / "docs/repro/offline_pair_results.md"
EXP = APP / "experiments/lab"


def fmt(x, nd=2):
    return "—" if x is None else f"{x:.{nd}f}"


def main() -> int:
    man = json.loads(MAN.read_text(encoding="utf-8"))
    lines = ["# Offline BTC Bitunix ↔ Bybit: full results table (generated)", "",
             f"Dataset sha256 (built file): `{man['dataset']['sha256']}`  ",
             "Net = after costs (cm_v1: taker fees + 5 bps/side slippage; funding not modeled). "
             "Base cost ≈ 22 bps; hedged cost ≈ 43 bps. Horizons below 60 s are NOT_TESTABLE_YET (1-minute data).", "",
             "| algorithm | experiment_id | status | arm | horizon_s | n | net mean | net median | 95% CI | gross mean | cost mean | status note |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    summary = []
    for r in man["runs"]:
        eid = r.get("experiment_id")
        path = EXP / f"{eid}.json" if eid else None
        if not path or not path.exists():
            lines.append(f"| {r['algorithm']} | {eid} | {r.get('status')} | — | — | — | — | — | — | — | — | record file missing locally |")
            continue
        d = json.loads(path.read_text(encoding="utf-8"))
        note = "; ".join(d.get("problems") or [])
        if d["status"] != "OK":
            lines.append(f"| {r['algorithm']} | {eid} | {d['status']} | — | — | — | — | — | — | — | — | {note} |")
            summary.append((r["algorithm"], d["status"], note))
            continue
        evals = d.get("evaluations") or {}
        total_signals = (d.get("run") or {}).get("signal_count", 0)
        if total_signals == 0:
            lines.append(f"| {r['algorithm']} | {eid} | OK | both | — | 0 | — | — | — | — | — | NO_SIGNALS (no trades at these parameters) |")
            summary.append((r["algorithm"], "NO_SIGNALS", "0 signals"))
            continue
        for arm in ("base", "hedged"):
            for h in sorted(evals.get(arm, {}), key=int):
                b = evals[arm][h]
                if b.get("status") == "NOT_TESTABLE_YET":
                    lines.append(f"| {r['algorithm']} | {eid} | OK | {arm} | {h} | — | — | — | — | — | — | NOT_TESTABLE_YET: {b.get('reason','')} |")
                    continue
                m = b["metrics"]
                lines.append(f"| {r['algorithm']} | {eid} | OK | {arm} | {h} | {m['n']} | {fmt(m['mean'])} | "
                             f"{fmt(m['median'])} | [{fmt(m['ci95_low'])}, {fmt(m['ci95_high'])}] | "
                             f"{fmt(m['gross_mean_bps'])} | {fmt(m['cost_mean_bps'])} | |")
        summary.append((r["algorithm"], "OK", f"{total_signals} signals"))
    lines += ["", "## Status summary", "", "| algorithm | status | note |", "|---|---|---|"]
    lines += [f"| {a} | {s} | {n} |" for a, s, n in summary]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
