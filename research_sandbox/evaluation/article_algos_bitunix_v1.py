"""الگوریتم‌های مقاله (پیشنهادهای قابل‌تست) روی Bitunix 1m → 15m. فقط Bitunix؛ بدون Hyperliquid.

پروتکل (پیش‌ثبت‌شده قبل از اجرا):
- داده: data/bitunix_bybit_1m/bitunix_{BTC,ETH,SOL}_2026-*.csv (1m، بسته، ts بر حسب ثانیه؛ UNVERIFIED provenance).
- 15m: فقط دقیقه‌های کامل (۱۵ کندل). سیگنال روی کندل بسته‌شده‌ی i؛ ورود با close همان کندل؛ خروج با close کندل بعد.
- بدون look-ahead: هر پارامتر (میانگین، انحراف، σ) فقط از کندل‌های < i محاسبه می‌شود.
- تقسیم زمانی (بر اساس زمان ورود): TRAIN = آگوست+سپتامبر، VALIDATION = اکتبر، OOS = نوامبر.
- انتخاب کانفیگ فقط روی TRAIN (حداقل ۳۰ معامله)؛ VALIDATION گزارش؛ OOS فقط یک بار برای کانفیگ منتخب.
- هزینه: Bitunix taker = 6 bps هر طرف. تک‌دارایی: 12 bps هر معامله. جفت (دو پا): 24 bps.
- معیار قبول: VALIDATION > 0 و OOS > 0 و n_oos ≥ 30 و n_train ≥ 30 (میانگین خالص bps). در غیر این صورت NOT_APPLIED.
- خط مبنا: buy&hold همان دارایی در OOS (با یک بار هزینه ۱۲ bps).
- applied_to_live = false.
"""
import csv, glob, json, math, os, statistics as st
from collections import defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "..", "data", "bitunix_bybit_1m")
OUT = os.path.join(ROOT, "reports", "article_algos_bitunix_v1.json")
ASSETS = ["BTC", "ETH", "SOL"]
COST_SINGLE, COST_PAIR = 12.0, 24.0
MIN_N = 30
T_OCT = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
T_NOV = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()


def load15(asset):
    rows = {}
    for p in sorted(glob.glob(os.path.join(DATA, f"bitunix_{asset}_2026-*.csv"))):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                rows[int(float(r["ts"]))] = float(r["close"])
    buckets = defaultdict(list)
    for t, c in rows.items():
        buckets[t - t % 900].append((t, c))
    out = {}
    for b, items in buckets.items():
        if len(items) == 15:
            out[b] = max(items)[1]  # کلوز آخرین دقیقه
    return out


def align(*series):
    common = sorted(set.intersection(*[set(s) for s in series]))
    return common, [[s[t] for t in common] for s in series]


def period(ts):
    return "train" if ts < T_OCT else ("val" if ts < T_NOV else "oos")


def pair_trades(ts, a, b, W, H, zin=2.0, zout=0.5, zstop=4.0):
    s = [math.log(x) - math.log(y) for x, y in zip(a, b)]
    trades, pos, ei, es = [], 0, None, None
    for i in range(W, len(s)):
        w = s[i - W:i]
        sd = st.pstdev(w)
        if sd == 0:
            continue
        z = (s[i] - st.mean(w)) / sd
        if pos == 0:
            if abs(z) >= zin:
                pos, ei, es = (-1 if z > 0 else 1), i, s[i]
        else:
            if abs(z) <= zout or abs(z) >= zstop or i - ei >= H:
                trades.append((ts[ei], pos * (s[i] - es) * 1e4 - COST_PAIR))
                pos = 0
    return trades


def single_trades(ts, c, signal, H, cost=COST_SINGLE):
    trades, i, n = [], 0, len(c)
    while i < n:
        d = signal(c, i)
        if d != 0 and i + H < n:
            trades.append((ts[i], d * (c[i + H] - c[i]) / c[i] * 1e4 - cost))
            i += H
        else:
            i += 1
    return trades


def sig_meanrev(W):
    def f(c, i):
        if i < W:
            return 0
        w = c[i - W:i]; sd = st.pstdev(w)
        if sd == 0:
            return 0
        z = (c[i] - st.mean(w)) / sd
        return 0 if abs(z) < 2.0 else (-1 if z > 0 else 1)
    return f


def sig_mom(L):
    def f(c, i):
        if i < L:
            return 0
        r = c[i] - c[i - L]
        return 0 if r == 0 else (1 if r > 0 else -1)
    return f


def sig_leadlag(btc, W, k):
    def f(c, i):  # c = کلوز آلت؛ سیگنال از BTC (کلوز تا i)
        if i < W + 1:
            return 0
        r = (btc[i] - btc[i - 1]) / btc[i - 1]
        rets = [(btc[j] - btc[j - 1]) / btc[j - 1] for j in range(i - W, i)]
        sd = st.pstdev(rets)
        if sd == 0 or abs(r) < k * sd:
            return 0
        return 1 if r > 0 else -1
    return f


def stats(tr):
    v = [p for _, p in tr]
    if not v:
        return {"n": 0, "mean_net_bps": None, "hit": None}
    return {"n": len(v), "mean_net_bps": round(st.mean(v), 3), "hit": round(sum(x > 0 for x in v) / len(v), 3)}


def run_series(name, make_trades, grid):
    res = {}
    for cfg in grid:
        tr = make_trades(cfg)
        d = defaultdict(list)
        for t, p in tr:
            d[period(t)].append((t, p))
        res[json.dumps(cfg)] = {k: stats(d[k]) for k in ("train", "val", "oos")}
    eligible = {k: v for k, v in res.items() if v["train"]["n"] >= MIN_N and v["train"]["mean_net_bps"] is not None}
    if not eligible:
        return {"config_count": len(grid), "decision": "NO_ELIGIBLE_CONFIG"}
    best = max(eligible, key=lambda k: eligible[k]["train"]["mean_net_bps"])
    b = eligible[best]
    ok = (b["val"]["mean_net_bps"] or -1) > 0 and (b["oos"]["mean_net_bps"] or -1) > 0 and b["oos"]["n"] >= MIN_N
    return {"config_count": len(grid), "selected_on_train": json.loads(best), "selected": b,
            "decision": "CANDIDATE" if ok else "NOT_APPLIED"}


def bh(ts, c):
    i0 = next(i for i, t in enumerate(ts) if t >= T_NOV)
    return round((c[-1] - c[i0]) / c[i0] * 1e4 - COST_SINGLE, 2)


def main():
    px = {a: load15(a) for a in ASSETS}
    series = {}
    ts_all, (btc, eth, sol) = align(px["BTC"], px["ETH"], px["SOL"])
    tsd = {a: sorted(px[a]) for a in ASSETS}
    report = {"applied_to_live": False, "bars_15m_aligned": len(ts_all), "period_split": "train Aug-Sep, val Oct, oos Nov",
              "series": {}, "buy_hold_oos_bps": {}}
    # جفت‌ها (stat-arb)
    for x_name, x in (("ETH", eth), ("SOL", sol)):
        grid = [{"W": W, "H": H} for W in (96, 192) for H in (16, 48)]
        report["series"][f"pairz_{x_name}_vs_BTC"] = run_series(
            "pair", lambda cfg, x=x: pair_trades(ts_all, x, btc, cfg["W"], cfg["H"]), grid)
    # lead-lag (BTC→آلت) روی کندل‌های هم‌تراز
    for x_name, x in (("ETH", eth), ("SOL", sol)):
        grid = [{"W": 96, "k": k, "H": H} for k in (1.0, 2.0) for H in (1, 2, 4)]
        report["series"][f"leadlag_BTC_to_{x_name}"] = run_series(
            "ll", lambda cfg, x=x: single_trades(ts_all, x, sig_leadlag(btc, cfg["W"], cfg["k"]), cfg["H"]), grid)
    # تک‌دارایی: میانگین‌برگشت و مومنتوم
    for a in ASSETS:
        c_ts = tsd[a]; c = [px[a][t] for t in c_ts]
        grid = [{"W": W, "H": H} for W in (20, 50) for H in (4, 8)]
        report["series"][f"meanrev_{a}"] = run_series(
            "mr", lambda cfg, c=c, c_ts=c_ts: single_trades(c_ts, c, sig_meanrev(cfg["W"]), cfg["H"]), grid)
        grid = [{"L": L, "H": H} for L in (4, 16) for H in (4, 16)]
        report["series"][f"momentum_{a}"] = run_series(
            "mo", lambda cfg, c=c, c_ts=c_ts: single_trades(c_ts, c, sig_mom(cfg["L"]), cfg["H"]), grid)
        i0 = next(i for i, t in enumerate(c_ts) if t >= T_NOV)
        report["buy_hold_oos_bps"][a] = bh(c_ts, c)
    decisions = [v["decision"] for v in report["series"].values()]
    report["summary"] = {"series_tested": len(decisions), "candidates": sum(d == "CANDIDATE" for d in decisions),
                         "overall": "CANDIDATE_FOR_FORWARD_TEST" if "CANDIDATE" in decisions else "NOT_APPLIED"}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=1)[:6000])


if __name__ == "__main__":
    main()
