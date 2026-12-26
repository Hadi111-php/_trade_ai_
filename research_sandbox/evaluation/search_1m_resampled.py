"""جستجوی قانون ثابت روی داده‌ی 1m (Aug–Nov 2026) که به 1h تبدیل شده.

پروتکل (ثبت‌شده قبل از اجرا):
- داده: data/bitunix_bybit_1m/{bybit,bitunix}_{BTC,ETH,SOL}_2026-{08..11}.csv (gap=0 تأیید شد؛ UNVERIFIED provenance).
- تبدیل 1m→1h فقط برای ساعت‌های کامل (60 دقیقه)؛ timestamp = شروع ساعت.
- تقسیم زمانی: train 0–60٪، validation 60–80٪، OOS 80–100٪ (هیچ انتخابی روی OOS نیست).
- جستجو: همان ۸۰ ترکیب horizon/stop/tp از evaluation/search_rules.py. انتخاب فقط روی validation با حداقل ۳۰ معامله.
- OOS فقط یک بار برای برنده. معیار موفقیت: net OOS > 0 و net/fees > 1. در غیر این صورت NOT_APPLIED.
- applied_to_live = false.
- تعداد کل سری‌ها: ۶ (۳ دارایی × ۲ صرافی) × ۸۰ ترکیب = ۴۸۰؛ multiple testing در گزارش آمده است.
خروجی: reports/search_1m_resampled_v1.json
"""
from __future__ import annotations

import csv
import glob
import itertools
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import evaluation.run_brains as rb  # noqa: E402
import evaluation.search_rules as sr  # noqa: E402

DATA_DIR = os.path.join(ROOT, "..", "data", "bitunix_bybit_1m")
ASSETS = ["BTC", "ETH", "SOL"]
EXCHANGES = ["bybit", "bitunix"]
HORIZONS, STOPS, TPS = sr.HORIZONS, sr.STOPS, sr.TPS
MIN_VAL_TRADES = sr.MIN_VAL_TRADES


def load_1m(ex: str, asset: str) -> list[tuple]:
    rows = {}
    for p in sorted(glob.glob(os.path.join(DATA_DIR, f"{ex}_{asset}_2026-*.csv"))):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                t = int(float(r["ts"]))
                rows[t] = (float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
    return sorted((t, *v) for t, v in rows.items())


def to_1h(m1: list[tuple]) -> tuple[list[dict], int]:
    buckets = defaultdict(list)
    for t, o, h, l, c in m1:
        buckets[t - t % 3600].append((t, o, h, l, c))
    out, dropped = [], 0
    for hour in sorted(buckets):
        b = sorted(buckets[hour])
        if len(b) != 60:
            dropped += 1
            continue
        out.append({"ts": hour * 1000, "o": b[0][1], "h": max(x[2] for x in b),
                    "l": min(x[3] for x in b), "c": b[-1][4]})
    return out, dropped


def run_series(cfg, rows, ex, asset):
    n = len(rows)
    val_rng = range(int(n * 0.6), int(n * 0.8))
    oos_rng = range(int(n * 0.8), n)
    sigs = rb.macd_flip_signals(rows)
    atrs = rb.atr_arrays(rows)
    bname = f"brain_{ex}_{asset}"
    grid = []
    for h, s, tp in itertools.product(HORIZONS, STOPS, TPS):
        w, eq = sr.run_one(cfg, rows, sigs, atrs, bname, ex, h, s, tp)
        v = sr.net_in(w.trades, val_rng)
        grid.append({"horizon": h, "stop": s, "tp": tp, "val": v})
    eligible = [g for g in grid if g["val"]["trades"] >= MIN_VAL_TRADES]
    res = {"exchange": ex, "asset": asset, "bars_1h": n,
           "first": datetime.fromtimestamp(rows[0]["ts"] / 1000, tz=timezone.utc).isoformat(),
           "last": datetime.fromtimestamp(rows[-1]["ts"] / 1000, tz=timezone.utc).isoformat(),
           "eligible": len(eligible), "grid_size": len(grid)}
    if not eligible:
        res["decision"] = "NO_ELIGIBLE_COMBO"
        return res
    best = max(eligible, key=lambda g: g["val"]["net"])
    w, eq = sr.run_one(cfg, rows, sigs, atrs, bname, ex, best["horizon"], best["stop"], best["tp"])
    o = sr.net_in(w.trades, oos_rng)
    res["best_on_validation"] = {k: best[k] for k in ("horizon", "stop", "tp")} | {"val": best["val"]}
    res["oos_once"] = {"trades": o["trades"], "net_pnl": round(o["net"], 4),
                       "net_pct_of_1000": round(o["net"] / eq * 100, 3),
                       "net_over_fees": round(o["net"] / o["fees"], 3) if o["fees"] else None}
    met = bool(o["fees"] and o["net"] > 0 and o["net"] / o["fees"] > 1)
    res["criterion_met"] = met
    res["decision"] = "CANDIDATE_FOR_REVIEW" if met else "NOT_APPLIED"
    return res


def main() -> int:
    cfg = rb.load_config()
    out = {"schema": "search_1m_resampled_v1", "provenance": "UNVERIFIED (phone 1m, gap-free, user-downloaded)",
           "applied_to_live": False, "series": 0, "results": []}
    for asset in ASSETS:
        for ex in EXCHANGES:
            m1 = load_1m(ex, asset)
            if not m1:
                out["results"].append({"exchange": ex, "asset": asset, "decision": "NO_DATA"})
                continue
            rows, dropped = to_1h(m1)
            r = run_series(cfg, rows, ex, asset)
            r["partial_hours_dropped"] = dropped
            out["results"].append(r)
            out["series"] += 1
            print(ex, asset, r.get("bars_1h"), r.get("best_on_validation"), r.get("oos_once"), r["decision"])
    out["combinations_total"] = out["series"] * len(HORIZONS) * len(STOPS) * len(TPS)
    out["any_candidate"] = any(r.get("criterion_met") for r in out["results"])
    path = os.path.join(ROOT, "reports", "search_1m_resampled_v1.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("written", path, "any_candidate:", out["any_candidate"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
