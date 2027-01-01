"""Audit of the offline BTC Bitunix-vs-Bybit pair run. Read-only on data; writes docs/repro/audit_offline_pair.json.

Checks:
  1. Timing: bar availability = open + 60 s, verified against the raw CSV files (sampled exhaustively per file).
  2. Gap effects of dropping bad-OHLC bars: gaps in kept series, and effective holding time of h=60 trades.
  3. Latency sensitivity: the same signals, decisions delayed by L seconds (L = 0, 60, 120).
  4. Cost arithmetic: per-leg cost from cost_model cm_v1, counted legs and trades.
Funding is NOT modeled (cost_model.funding = UNAVAILABLE); that is recorded, not estimated.
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from pal import config  # noqa: E402
from pal.lab import builtin  # noqa: E402
from pal.lab.cli import _load_dataset, lab_settings, _cost  # noqa: E402
from pal.lab.dataset import decision_grid  # noqa: E402
from pal.lab.evaluate import evaluate  # noqa: E402
from pal.lab.execution import run  # noqa: E402
from pal.lab.registry import AlgorithmRegistry  # noqa: E402

DS = APP / "data/lab/offline/offline_btc_bitunix_bybit_2026_08_11.json.gz"
RAW = APP.parents[2] / "data/bitunix_bybit_1m"
OUT = APP / "docs/repro/audit_offline_pair.json"
MONTHS = ["2026-08", "2026-09", "2026-10", "2026-11"]
ALGS = [("SYN-ALG-01", "1.1.0"), ("SYN-ALG-02", "1.1.0"), ("SYN-ALG-05", "1.1.0"), ("SYN-ALG-06", "1.1.0")]


def timing_check(ds) -> dict:
    """Reconcile dataset availability times with raw files: avail must equal open_s*1000 + 60000 for every kept bar."""
    from pal.lab.offline import parse_bars
    out = {}
    for venue, prefix in [("bitunix", "bitunix_BTC"), ("bybit", "bybit_BTC")]:
        expected = set()
        raw_rows = 0
        dropped = 0
        for m in MONTHS:
            with open(RAW / f"{prefix}_{m}.csv", encoding="utf-8", newline="") as f:
                rows = list(csv.reader(f))
            raw_rows += len(rows) - 1
            bars, counts = parse_bars(rows, "s")
            dropped += counts["bad_ohlc"] + counts["non_positive"]
            expected |= {b["open_ms"] + 60000 for b in bars}
        got = set(ds.series(venue, "BTC").avail)
        out[venue] = {"raw_rows": raw_rows, "dropped_bad_ohlc_or_nonpositive": dropped,
                      "expected_avail_points": len(expected), "dataset_avail_points": len(got),
                      "rule": "avail_ms = ts_open_s*1000 + 60000 (bar close)",
                      "mismatches": len(expected ^ got)}
    return out


def gap_stats(ds) -> dict:
    out = {}
    for venue in ("bitunix", "bybit"):
        s = ds.series(venue, "BTC")
        d = [(s.avail[i + 1] - s.avail[i]) // 60000 for i in range(len(s.avail) - 1)]
        c = Counter(d)
        out[venue] = {"bars": len(s.avail), "consecutive_minute_steps": c.get(1, 0),
                      "steps_2min": c.get(2, 0), "steps_3plus_min": sum(v for k, v in c.items() if k >= 3),
                      "missing_minutes_total": sum(k - 1 for k in d if k > 1),
                      "max_gap_minutes": max(d) if d else 0}
    return out


def trade_duration(ev_trades) -> dict:
    dur = [(t["exit_ts_ms"] - t["entry_ts_ms"]) / 1000 for t in ev_trades]
    if not dur:
        return {"n": 0}
    exact = [t for t, d in zip(ev_trades, dur) if d == 60]
    over = [t for t, d in zip(ev_trades, dur) if d > 60]

    def mean_net(ts):
        return round(statistics.mean(t["net_bps"] for t in ts), 3) if ts else None

    def mean_gross(ts):
        return round(statistics.mean(t["gross_bps"] for t in ts), 3) if ts else None
    return {"n": len(dur), "mean_s": round(statistics.mean(dur), 2), "min_s": min(dur), "max_s": max(dur),
            "n_exact_60s": len(exact), "n_over_60s": len(over),
            "net_mean_exact60_bps": mean_net(exact), "net_mean_over60_bps": mean_net(over),
            "gross_mean_exact60_bps": mean_gross(exact), "gross_mean_over60_bps": mean_gross(over)}


def main() -> int:
    lab = lab_settings(config.load())
    cost = _cost(config.load())
    ds = _load_dataset(str(DS))
    reg = AlgorithmRegistry(APP / "algorithms/registry", set(builtin.catalog()))
    impl = builtin.catalog()
    roles = ds.meta["roles"]
    grid = decision_grid(ds, 60000)
    res = {"dataset_sha256_fingerprint": ds.fingerprint(), "timing": timing_check(ds),
           "gaps_in_kept_series": gap_stats(ds), "latency_sensitivity": {}, "cost_audit": {}}
    res["cost_audit"] = {
        "cost_model": cost["version"], "funding": cost["funding"], "slippage_bps_per_side": cost["slippage_bps_per_side"],
        "bitunix_round_trip_bps": round(2 * (cost["exchanges"]["bitunix"]["taker_fee"] * 1e4) + 2 * 5, 4),
        "bybit_round_trip_bps": round(2 * (cost["exchanges"]["bybit"]["taker_fee"] * 1e4) + 2 * 5, 4),
        "note": "base arm primary=Bitunix -> 22 bps; hedged = Bitunix + Bybit -> 43 bps; funding excluded",
    }
    for alg, ver in ALGS:
        rec = reg.load(alg, ver)
        # same parameter rule as scripts/reproduce_offline_pair.py
        import importlib.util
        spec = importlib.util.spec_from_file_location("rep", APP / "scripts/reproduce_offline_pair.py")
        rep = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rep)
        rec_params = rep.params_for(alg, ver)
        from pal.lab.sdk import check_params
        clean = check_params(rec, rec_params)
        sig = run(impl[rec["implementation"]](), rec, ds, clean, grid, roles)["signals"]
        per = {}
        for L_s in (0, 60, 120):
            shifted = [dict(s, decision_ts_ms=s["decision_ts_ms"] + L_s * 1000) for s in sig]
            ev = evaluate(ds, shifted, cost_model=cost, venue_fee_map=lab["venue_fee_map"],
                          boot_n=200, seed=17, min_horizon_s=60)
            row = {}
            for arm in ("base", "hedged"):
                b = ev[arm].get("60", {})
                if "metrics" in b:
                    row[arm] = {"n": b["metrics"]["n"], "net_mean_bps": round(b["metrics"]["mean"], 3),
                                "gross_mean_bps": round(b["metrics"]["gross_mean_bps"], 3)}
                    if L_s == 0:
                        row[arm]["holding"] = trade_duration(b["trades"])
                else:
                    row[arm] = {"status": b.get("status", "NO_SIGNALS")}
            per[f"latency_{L_s}s"] = row
        res["latency_sensitivity"][f"{alg}@{ver}"] = {"signals": len(sig), "params": clean, "h60": per}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res["timing"], indent=1))
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
