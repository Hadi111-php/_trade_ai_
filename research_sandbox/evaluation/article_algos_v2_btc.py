"""نسخه‌ی ۲: تحلیل علت شکست + اصلاح پارامترها، با داده‌ی بلندتر Bitunix BTC 15m.

داده: research_sandbox/data/imported/.../bitunix_BTC_15m.csv (2025-12-21 تا 2026-12-22، ۰ گپ؛ Bitunix؛ UNVERIFIED).

پروتکل (قبل از اجرا ثبت شد):
- سری‌های «دیده‌شده»: اجرای نسخه‌ی ۱ از Aug تا Nov 2026 را دیده بود (OOS آن هم مصرف شد). پس برای تصمیم، فقط بازه‌های زیر مجازند:
    TRAIN   = 2025-12-21 .. 2026-06-30   (انتخاب کانفیگ)
    VAL     = 2026-07-01 .. 2026-07-31   (تأیید)
    HOLDOUT = 2026-12-01 .. 2026-12-22   (تست نهایی، یک‌بار، برای کانفیگ منتخب train)
  Aug–Nov فقط برای گزارش مرجع است و در تصمیم نقشی ندارد.
- شبکه: meanrev (W,zin,H)، momentum (L,H)؛ هزینه‌ی taker = 12 bps.
- تحلیل علت: هر سری gross، هزینه، hit، میانگین نگهداری، و تعداد را گزارش می‌کند.
- قبولی: train>0 با n≥30، val>0 با n≥15، holdout>0 با n≥15. تعداد کل کانفیگ‌ها برای multiple testing ثبت می‌شود.
- applied_to_live=false.
"""
import csv, json, math, os, statistics as st, sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import evaluation.article_algos_bitunix_v1 as v1  # noqa: E402

SRC = os.path.join(ROOT, "data", "imported", "phone_hyperflow_desk", "20261226T091908Z", "data", "collected", "bitunix_BTC_15m.csv")
OUT = os.path.join(ROOT, "reports", "article_algos_v2_btc.json")
COST = 12.0
def ts_(y, m, d): return datetime(y, m, d, tzinfo=timezone.utc).timestamp()
TR_END, VA_END, HO_START = ts_(2026, 7, 1), ts_(2026, 8, 1), ts_(2026, 12, 1)
MIN_TR, MIN_VA, MIN_HO = 30, 15, 15

def load():
    ts, c = [], []
    with open(SRC, newline="") as f:
        for r in csv.DictReader(f):
            ts.append(float(r["ts"])); c.append(float(r["close"]))
    return ts, c

def per(t):
    if t < TR_END: return "train"
    if t < VA_END: return "val"
    if t >= HO_START: return "holdout"
    return "seen_aug_nov"

def summ(tr):
    if not tr: return {"n": 0, "net": None}
    net = [p for _, p in tr]
    return {"n": len(net), "net": round(st.mean(net), 2), "gross": round(st.mean(net) + COST, 2),
            "hit": round(sum(x > 0 for x in net) / len(net), 3),
            "total_bps": round(sum(net), 1)}

def sweep(name, make, grid, ts, c):
    rows = []
    for cfg in grid:
        tr = make(cfg, ts, c)
        d = {"train": [], "val": [], "holdout": [], "seen_aug_nov": []}
        for t, p in tr: d[per(t)].append((t, p))
        rows.append({"cfg": cfg, **{k: summ(v) for k, v in d.items()}, "avg_hold_bars": None})
    el = [r for r in rows if r["train"]["n"] >= MIN_TR and r["train"]["net"] is not None]
    if not el:
        return {"configs": len(grid), "decision": "NO_ELIGIBLE"}
    best = max(el, key=lambda r: r["train"]["net"])
    va_ok = best["val"]["n"] >= MIN_VA and (best["val"]["net"] or -1) > 0
    ho = best["holdout"]
    ho_ok = ho["n"] >= MIN_HO and (ho["net"] or -1) > 0
    return {"configs": len(grid), "selected_on_train": best["cfg"], "selected": best,
            "validation_pass": va_ok, "holdout_pass": ho_ok,
            "decision": "CANDIDATE" if (va_ok and ho_ok) else "NOT_APPLIED",
            "top5_by_train": [{"cfg": r["cfg"], "train": r["train"]["net"], "val": r["val"]["net"], "n_tr": r["train"]["n"]} for r in sorted(el, key=lambda r: -r["train"]["net"])[:5]]}

def mk_meanrev(cfg, ts, c):
    return v1.single_trades(ts, c, v1.sig_meanrev(cfg["W"]) if cfg.get("zin", 2.0) == 2.0 else _mr(cfg), cfg["H"], COST)

def _mr(cfg):
    W, zin = cfg["W"], cfg["zin"]
    def f(cc, i):
        if i < W: return 0
        w = cc[i - W:i]; sd = st.pstdev(w)
        if sd == 0: return 0
        z = (cc[i] - st.mean(w)) / sd
        return 0 if abs(z) < zin else (-1 if z > 0 else 1)
    return f

def mk_mom(cfg, ts, c):
    return v1.single_trades(ts, c, v1.sig_mom(cfg["L"]), cfg["H"], COST)

def main():
    ts, c = load()
    rep = {"applied_to_live": False, "source": "bitunix_BTC_15m (phone export, UNVERIFIED)", "bars": len(ts),
           "split": {"train": "2025-12-21..2026-06-30", "val": "2026-07", "holdout": "2026-12-01..12-22", "seen_aug_nov": "reference only"},
           "strategies": {}}
    rep["strategies"]["meanrev_BTC"] = sweep("mr", mk_meanrev,
        [{"W": W, "zin": z, "H": H} for W in (20, 50, 100) for z in (2.0, 2.5, 3.0) for H in (4, 8, 16, 32)], ts, c)
    rep["strategies"]["momentum_BTC"] = sweep("mo", mk_mom,
        [{"L": L, "H": H} for L in (4, 16, 48) for H in (4, 16, 32, 64)], ts, c)
    rep["total_configs_tested"] = sum(v["configs"] for v in rep["strategies"].values())
    rep["overall"] = "CANDIDATE_FOR_FORWARD_TEST" if any(v["decision"] == "CANDIDATE" for v in rep["strategies"].values()) else "NOT_APPLIED"
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(rep, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(rep, ensure_ascii=False, indent=1)[:5000])

if __name__ == "__main__":
    main()
