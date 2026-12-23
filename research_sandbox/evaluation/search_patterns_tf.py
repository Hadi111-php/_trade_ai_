"""آزمون الگوهای scalplab (۶ مدل) روی 1m تبدیل‌شده به 5m / 15m / 1h.

پروتکل (ثبت‌شده قبل از اجرا):
- داده: data/bitunix_bybit_1m (Aug–Nov 2026، gap=0؛ UNVERIFIED provenance). فقط کندل‌های کامل.
- شاخص‌ها: scalplab.indicators.build_snapshot با DEFAULT_PARAMS؛ مدل‌ها: scalplab.models.build_models (seed ثابت).
- سیگنال در بستن کندل i، ورود در open کندل i+1 (run_wallet؛ بدون look-ahead).
- شبکه‌ی خروج: horizon ∈ {2,4,8,12,24} کندل همان TF، stop ∈ {1,1.5,2,3}×ATR، TP ∈ {1,1.5,2,3}R.
  توجه: horizon بر حسب کندل است، پس معنای زمانی آن در 5m و 15m با 1h فرق دارد.
- تقسیم: train 0–60٪، validation 60–80٪، OOS 80–100٪. انتخاب فقط روی validation با ≥30 معامله. OOS یک‌بار.
- معیار موفقیت (ثابت): net OOS > 0 و net/fees > 1. applied_to_live = false.
- multiple testing: هر سری = ۶ مدل × ۸۰ ترکیب؛ تعداد کل در گزارش ثبت می‌شود.
خروجی: reports/search_patterns_tf_v1.json
"""
from __future__ import annotations

import itertools
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
SL = os.path.abspath(os.path.join(ROOT, "..", "my_project", "apps", "futures-scalp-lab"))
if SL not in sys.path:
    sys.path.insert(0, SL)

import evaluation.run_brains as rb  # noqa: E402
import evaluation.search_rules as sr  # noqa: E402
import evaluation.search_1m_resampled as s1  # noqa: E402
from scalplab.data import Candle  # noqa: E402
from scalplab.indicators import build_snapshot  # noqa: E402
from scalplab.models import build_models  # noqa: E402
from scalplab.runner import DEFAULT_PARAMS  # noqa: E402

TFS = {"5m": 5, "15m": 15, "1h": 60}
ASSETS, EXCHANGES = s1.ASSETS, s1.EXCHANGES
HORIZONS, STOPS, TPS = sr.HORIZONS, sr.STOPS, sr.TPS
MIN_VAL = sr.MIN_VAL_TRADES


def load_1m_v(ex, asset):
    import csv, glob
    rows = {}
    for p in sorted(glob.glob(os.path.join(s1.DATA_DIR, f"{ex}_{asset}_2026-*.csv"))):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                rows[int(float(r["ts"]))] = (float(r["open"]), float(r["high"]), float(r["low"]),
                                             float(r["close"]), float(r["volume"]))
    return sorted((t, *v) for t, v in rows.items())


def resample(m1, minutes):
    from collections import defaultdict
    b = defaultdict(list)
    for t, o, h, l, c, v in m1:
        b[t - t % (minutes * 60)].append((t, o, h, l, c, v))
    out = []
    for k in sorted(b):
        g = sorted(b[k])
        if len(g) != minutes:
            continue
        out.append({"ts": k * 1000, "o": g[0][1], "h": max(x[2] for x in g),
                    "l": min(x[3] for x in g), "c": g[-1][4], "v": sum(x[5] for x in g)})
    return out


def model_sigs(rows):
    candles = [Candle(ts=r["ts"], o=r["o"], h=r["h"], l=r["l"], c=r["c"], v=r["v"]) for r in rows]
    snaps = build_snapshot(candles, DEFAULT_PARAMS)
    models = build_models(DEFAULT_PARAMS, seed=42)
    res = {}
    for m in models:
        sigs = [None] * len(rows)
        for i in range(1, len(rows)):
            s = snaps[i]
            if s is None or snaps[i - 1] is None:
                continue
            got = m.maybe_signal(i, rows[i]["ts"], s, snaps[i - 1], rows[i]["c"])
            if got:
                d = got[0]
                sigs[i] = "LONG" if d > 0 else "SHORT"
        res[m.id] = sigs
    return res


def _segments_step(step_ms):
    def segs(rows):
        out, start = [], 0
        for i in range(1, len(rows) + 1):
            if i == len(rows) or rows[i]["ts"] - rows[i - 1]["ts"] != step_ms:
                out.append(range(start, i))
                start = i
        return out
    return segs


def run_series(cfg, rows, ex, asset, tf):
    # rb.segments فقط برای 1h ساخته شده بود؛ برای TF دیگر گام زمانی را تنظیم می‌کنیم.
    rb.segments = _segments_step(TFS[tf] * 60_000)
    n = len(rows)
    val_rng = range(int(n * 0.6), int(n * 0.8))
    oos_rng = range(int(n * 0.8), n)
    atrs = rb.atr_arrays(rows)
    all_sigs = model_sigs(rows)
    out = []
    for mid, sigs in all_sigs.items():
        bname = f"{mid}_{ex}_{asset}_{tf}"
        grid = []
        for h, s, tp in itertools.product(HORIZONS, STOPS, TPS):
            w, eq = sr.run_one(cfg, rows, sigs, atrs, bname, ex, h, s, tp)
            grid.append({"horizon": h, "stop": s, "tp": tp, "val": sr.net_in(w.trades, val_rng)})
        el = [g for g in grid if g["val"]["trades"] >= MIN_VAL]
        rec = {"model": mid, "exchange": ex, "asset": asset, "tf": tf, "bars": n,
               "signals": sum(1 for x in sigs if x), "eligible": len(el)}
        if not el:
            rec["decision"] = "NO_ELIGIBLE_COMBO"
            out.append(rec)
            continue
        best = max(el, key=lambda g: g["val"]["net"])
        w, eq = sr.run_one(cfg, rows, sigs, atrs, bname, ex, best["horizon"], best["stop"], best["tp"])
        o = sr.net_in(w.trades, oos_rng)
        met = bool(o["fees"] and o["net"] > 0 and o["net"] / o["fees"] > 1)
        rec.update({"best_on_validation": {k: best[k] for k in ("horizon", "stop", "tp")},
                    "val_net": round(best["val"]["net"], 3), "val_trades": best["val"]["trades"],
                    "oos_trades": o["trades"], "oos_net_pct_of_1000": round(o["net"] / eq * 100, 3),
                    "oos_net_over_fees": round(o["net"] / o["fees"], 3) if o["fees"] else None,
                    "criterion_met": met,
                    "decision": "CANDIDATE_FOR_REVIEW" if met else "NOT_APPLIED"})
        out.append(rec)
    return out


def main() -> int:
    cfg = rb.load_config()
    results, series = [], 0
    for tf, mins in TFS.items():
        for asset in ASSETS:
            for ex in EXCHANGES:
                m1 = load_1m_v(ex, asset)
                rows = resample(m1, mins)
                if len(rows) < 500:
                    continue
                series += 1
                recs = run_series(cfg, rows, ex, asset, tf)
                results.extend(recs)
                best = max((r for r in recs if "oos_net_pct_of_1000" in r), key=lambda r: r["oos_net_pct_of_1000"], default=None)
                print(tf, ex, asset, len(rows), "best OOS:", best and (best["model"], best["oos_net_pct_of_1000"], best["oos_net_over_fees"], best["decision"]))
    met = [r for r in results if r.get("criterion_met")]
    out = {"schema": "search_patterns_tf_v1", "provenance": "UNVERIFIED (phone 1m, gap-free)", "applied_to_live": False,
           "timeframes": list(TFS), "series": series, "combinations_total": len(results) * len(HORIZONS) * len(STOPS) * len(TPS),
           "criterion": "OOS net>0 and net/fees>1", "candidates": met, "results": results}
    path = os.path.join(ROOT, "reports", "search_patterns_tf_v1.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("candidates:", len(met), "written", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
