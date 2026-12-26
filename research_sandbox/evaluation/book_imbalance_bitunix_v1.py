"""Pre-registered test: Bitunix order-book imbalance (bx_imb_5) -> next-15-minute mid move.

Source: Bitunix-only L2 snapshot columns (bx_*) from the phone export. Hyperliquid (hl_*) columns are NOT read.
Pre-registered before running (no tuning):
  - signal: |bx_imb_5| >= 0.3 ; direction: sign(bx_imb_5) (H1 momentum) and its reverse (H2 mean-reversion)
  - horizon: 900 s; entry = snapshot mid at t; exit = first snapshot at >= t+900 s, reject if that is > 120 s late
  - cost: Bitunix taker 6 bps per side (both sides = 12 bps) + bx_spread_bps (taker crosses spread)
  - split: TRAIN = 2026-12-22..23, OOS = 2026-12-24..25 (OOS read once, pass rule fixed below)
  - pass rule: a hypothesis passes only if OOS mean net bps > 0 AND OOS n >= 100 AND train mean net bps > 0
  - applied_to_live: false
"""
import csv, glob, json, os, statistics as st, sys
from datetime import datetime, timezone

DATA = os.environ.get("PHONE_EXPORT", "/tmp/d2/research_sandbox/data/imported/phone_hyperflow_desk/20261226T091908Z/data/collected")
OUT = os.environ.get("OUT", "research_sandbox/reports/book_imbalance_bitunix_v1.json")
THR, HORIZON, MAX_LATE, COST_BPS = 0.3, 900.0, 120.0, 12.0
TRAIN_END = datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp()

def load(sym):
    rows = []
    for f in sorted(glob.glob(os.path.join(DATA, f"l2_snapshots_{sym}_*.csv"))):
        with open(f, newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    bid, ask = float(r["bx_best_bid"]), float(r["bx_best_ask"])
                    imb = float(r["bx_imb_5"]); spr = float(r["bx_spread_bps"])
                except (ValueError, KeyError):
                    continue
                if bid <= 0 or ask <= 0 or ask < bid:
                    continue
                rows.append((float(r["ts"]), (bid + ask) / 2, imb, spr))
    rows.sort()
    return rows

def trades(rows):
    ts = [r[0] for r in rows]
    out = []
    import bisect
    for i, (t, mid, imb, spr) in enumerate(rows):
        if abs(imb) < THR:
            continue
        j = bisect.bisect_left(ts, t + HORIZON)
        if j >= len(rows) or rows[j][0] - (t + HORIZON) > MAX_LATE:
            continue
        exit_mid = rows[j][1]
        raw_bps = (exit_mid - mid) / mid * 1e4          # price move, long-positive
        out.append({"t": t, "imb": imb, "raw_bps": raw_bps, "spread_bps": spr})
    return out

def main():
    report = {"applied_to_live": False, "thr": THR, "horizon_s": HORIZON, "cost_bps": COST_BPS,
              "train_end_utc": "2026-12-24T00:00:00Z", "symbols": {}}
    for sym in ("BTC", "ETH", "SOL"):
        rows = load(sym)
        tr_all = trades(rows)
        train = [x for x in tr_all if x["t"] < TRAIN_END]
        oos = [x for x in tr_all if x["t"] >= TRAIN_END]
        hyp = {}
        for name, sign in (("H1_momentum", 1), ("H2_reversal", -1)):
            d = {}
            # direction per trade = sign * sign(imb)
            for part, data in (("train", train), ("oos", oos)):
                s = [sign * (1 if x["imb"] > 0 else -1) * x["raw_bps"] for x in data]
                net = [v - COST_BPS - x["spread_bps"] for v, x in zip(s, data)]
                d[part] = {"n": len(net), "mean_net_bps": round(st.mean(net), 3) if net else None,
                           "hit_rate": round(sum(v > 0 for v in net) / len(net), 3) if net else None}
            d["pass"] = bool(d["oos"]["n"] >= 100 and (d["oos"]["mean_net_bps"] or -1) > 0
                             and (d["train"]["mean_net_bps"] or -1) > 0)
            hyp[name] = d
        report["symbols"][sym] = {"snapshots": len(rows), "signals_total": len(tr_all), "hypotheses": hyp}
    any_pass = any(h["pass"] for s in report["symbols"].values() for h in s["hypotheses"].values())
    report["decision"] = "CANDIDATE_FOR_FORWARD_TEST" if any_pass else "NOT_APPLIED"
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    sys.exit(main())
