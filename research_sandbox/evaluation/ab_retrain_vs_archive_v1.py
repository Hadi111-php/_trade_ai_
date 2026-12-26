"""آزمایش A/B پیش‌ثبت‌شده: بازآموزی پرواکنشی در برابر بایگانی بر اساس رژیم (Bitunix BTC 15m).

فرضیه‌ها (قبل از اجرا ثبت شد):
  H1: بازآموزی پرواکنشی (بازو B) نسبت به وزن ثابت (بازو A) بدتر است.
  H2: جداسازی بر اساس رژیم + بایگانی (بازو A) نسبت به وزن ثابت سراسری (بازو C) بهتر است.
  H3 (مطلق): هر بازو که میانگین خالص > 0 و CI پایین ۹۵٪ > 0 داشته باشد، کاندیدای آزمون پیشرو است.

داده: Bitunix BTC 15m، 2025-12-21..2026-12-22، بدون گپ (UNVERIFIED؛ فایل فاز گوشی).
تقسیم:
  TRAIN (فقط برای مقداردهی اولیه‌ی بازو A و C): 2025-12-21..2026-06-30
  TEST : 2026-07-01..2026-12-22 (Aug–Nov قبلاً در آزمون‌های دیگر دیده شده؛ Dec2026 تمیزترین بخش است و جداگانه گزارش می‌شود)
سیگنال‌ها (پول کوچک، همه فقط از گذشته):
  momentum L ∈ {4,16,48} ; meanrev W ∈ {20,50,100} با |z|≥2 ؛ جمعاً ۶ «الگو».
  رژیم: علامت بازده ۹۶ کندل گذشته × بالا/پایین بودن نوسان (میانه‌ی نوسان TRAIN) → ۴ رژیم.
تصمیم: S = Σ w_c v_c؛ اگر |S|>0 ورود با جهت sign(S)، نگه‌داری H=16 کندل، بدون هم‌پوشانی. هزینه 12 bps.
بازوها:
  A (پیشنهادی): وزن به‌تفکیک رژیم از TRAIN؛ الگوی زیان‌ده در یک رژیم «بایگانی» (وزن 0) و حذف نمی‌شود؛ بعد از TRAIN ثابت.
  B (پرواکنشی): وزن‌ها از ابتدا (۱) شروع؛ بعد از بسته شدن هر معامله، w_c ← max(0, w_c + η·pnl_c/100)، η=0.1؛ بدون هیچ تفکیک رژیم.
  C (مرجع): وزن سراسری ثابت از TRAIN (بدون تفکیک رژیم).
معیارها: میانگین خالص bps هر معامله، تعداد، مجموع، بیشترین افت تجمعی (bps)، و bootstrap (2000 بار، seed=42) برای CI ۹۵٪ میانگین و اختلاف.
"""
import csv, json, os, random, statistics as st
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "data", "imported", "phone_hyperflow_desk", "20261226T091908Z", "data", "collected", "bitunix_BTC_15m.csv")
OUT = os.path.join(ROOT, "reports", "ab_retrain_vs_archive_v1.json")
COST, H, ETA, REG_LB = 12.0, 16, 0.1, 96
def U(y, m, d): return datetime(y, m, d, tzinfo=timezone.utc).timestamp()
TR_END, TEST_START, DEC_START = U(2026, 7, 1), U(2026, 7, 1), U(2026, 12, 1)
CONFIGS = [("mom", L, None) for L in (4, 16, 48)] + [("mr", W, 2.0) for W in (20, 50, 100)]

def load():
    ts, c = [], []
    with open(SRC, newline="") as f:
        for r in csv.DictReader(f):
            ts.append(float(r["ts"])); c.append(float(r["close"]))
    return ts, c

def vote(kind, p, z_w, c, i):
    if kind == "mom":
        if i < p: return 0
        r = c[i] - c[i - p]
        return 0 if r == 0 else (1 if r > 0 else -1)
    if i < p: return 0
    w = c[i - p:i]; sd = st.pstdev(w)
    if sd == 0: return 0
    z = (c[i] - st.mean(w)) / sd
    return 0 if abs(z) < 2.0 else (-1 if z > 0 else 1)

def regime(c, i, vol_med, vols):
    if i < REG_LB + 1: return None
    trend = 1 if c[i] > c[i - REG_LB] else 0
    return (trend, 1 if vols[i] > vol_med else 0)

def prep(ts, c):
    rets = [0.0] + [(c[i] - c[i - 1]) / c[i - 1] for i in range(1, len(c))]
    vols = [0.0] * len(c)
    for i in range(REG_LB, len(c)):
        vols[i] = st.pstdev(rets[i - REG_LB + 1:i + 1])
    votes = [[vote(k, p, None, c, i) for (k, p, _) in CONFIGS] for i in range(len(c))]
    return rets, vols, votes

def run_arm(ts, c, votes, weight_fn, update=None, reg_of=None):
    """weight_fn(i, regime) → list of weights; update(trade info) mutates weights for B."""
    trades, i, n = [], 0, len(c)
    while i < n - H:
        w = weight_fn(i)
        S = sum(wi * v for wi, v in zip(w, votes[i]))
        if S == 0:
            i += 1; continue
        d = 1 if S > 0 else -1
        ret = d * (c[i + H] - c[i]) / c[i] * 1e4 - COST
        trades.append({"t": ts[i], "net": ret, "entry": i, "exit": i + H, "votes": votes[i], "d": d})
        if update:
            pnl_cfg = [v * d * (c[i + H] - c[i]) / c[i] * 1e4 - COST for v in votes[i]]
            update(pnl_cfg, votes[i])
        i += H
    return trades

def summarize(tr):
    if not tr: return {"n": 0}
    net = [x["net"] for x in tr]
    cum, peak, dd = 0.0, 0.0, 0.0
    for v in net:
        cum += v; peak = max(peak, cum); dd = min(dd, cum - peak)
    return {"n": len(net), "mean_net_bps": round(st.mean(net), 2), "total_bps": round(sum(net), 1),
            "max_dd_bps": round(dd, 1), "hit": round(sum(x > 0 for x in net) / len(net), 3)}

def boot_ci(vals, B=2000, seed=42):
    rng = random.Random(seed); n = len(vals)
    if n == 0: return None
    means = sorted(st.mean(rng.choice(vals) for _ in range(n)) for _ in range(B))
    return [round(means[int(0.025 * B)], 2), round(means[int(0.975 * B)], 2)]

def boot_diff(a, b, B=2000, seed=42):
    if not a or not b: return None
    rng = random.Random(seed)
    d = sorted(st.mean(rng.choice(a) for _ in range(len(a))) - st.mean(rng.choice(b) for _ in range(len(b))) for _ in range(B))
    return [round(d[int(0.025 * B)], 2), round(d[int(0.975 * B)], 2)]

def main():
    ts, c = load()
    rets, vols, votes = prep(ts, c)
    tr_idx = [i for i in range(len(c)) if ts[i] < TR_END]
    vol_med = st.median([vols[i] for i in tr_idx if vols[i] > 0])
    # TRAIN statistics per (regime, config) and global, using only TRAIN bars
    stats = {}  # key (regime, cfg_index) → list of pnl
    glob = {k: [] for k in range(len(CONFIGS))}
    for i in tr_idx:
        if i + H >= len(c): continue
        rg = regime(c, i, vol_med, vols)
        for k, v in enumerate(votes[i]):
            if v == 0 or rg is None: continue
            pnl = v * (c[i + H] - c[i]) / c[i] * 1e4 - COST
            stats.setdefault((rg, k), []).append(pnl)
            glob[k].append(pnl)
    # A: وزن به‌تفکیک رژیم؛ زیان‌ده = بایگانی (0)
    archive = {}
    for key, pn in stats.items():
        m = st.mean(pn) if len(pn) >= 30 else None
        archive[key] = max(0.0, m) if m is not None else 0.0
    gw = [max(0.0, st.mean(glob[k])) if len(glob[k]) >= 30 else 0.0 for k in range(len(CONFIGS))]

    def wA(i):
        rg = regime(c, i, vol_med, vols)
        if rg is None: return [0.0] * len(CONFIGS)
        return [archive.get((rg, k), 0.0) for k in range(len(CONFIGS))]
    def wC(i): return gw
    Bw = [1.0] * len(CONFIGS)
    def upd(pnl_cfg, v):
        for k, p in enumerate(pnl_cfg):
            if v[k] != 0:
                Bw[k] = max(0.0, Bw[k] + ETA * p / 100.0)
    def wB(i): return list(Bw)

    # اجرا: A و C فقط در TEST؛ B از ابتدای کل داده شروع می‌کند (پرواکنشی) و فقط نتایج TEST گزارش می‌شود
    def arm(run_all, weight_fn, update=None):
        tr = run_arm(ts, c, votes, weight_fn, update)
        return [t for t in tr if t["t"] >= TEST_START]
    tA = arm(None, wA)
    tC = arm(None, wC)
    tB = arm(None, wB, upd)
    res = {"A_regime_archive_frozen": tA, "B_reactive_retrain": tB, "C_global_frozen": tC}
    out = {"applied_to_live": False, "source": "bitunix_BTC_15m (UNVERIFIED phone export)", "cost_bps": COST, "hold_bars": H,
           "train_end": "2026-06-30", "test": "2026-07-01..2026-12-22", "arms": {}, "hypotheses": {}}
    for name, tr in res.items():
        dec = [t for t in tr if t["t"] >= DEC_START]
        net = [t["net"] for t in tr]
        out["arms"][name] = {**summarize(tr), "ci95_mean": boot_ci(net), "dec2026_only": summarize(dec),
                             "archived_cells_or_zero_weights": (sum(1 for v in archive.values() if v == 0) if name.startswith("A") else None)}
    a = [t["net"] for t in tA]; b = [t["net"] for t in tB]; cc = [t["net"] for t in tC]
    d_ab = boot_diff(a, b); d_ac = boot_diff(a, cc)
    out["hypotheses"]["H1_reactive_worse_than_frozen"] = {"diff_A_minus_B_ci95": d_ab,
        "supported": bool(d_ab and d_ab[0] > 0)}
    out["hypotheses"]["H2_regime_archive_better_than_global"] = {"diff_A_minus_C_ci95": d_ac,
        "supported": bool(d_ac and d_ac[0] > 0)}
    out["hypotheses"]["H3_any_arm_positive_with_ci"] = {
        k: bool(v.get("mean_net_bps") is not None and v["mean_net_bps"] > 0 and v.get("ci95_mean") and v["ci95_mean"][0] > 0)
        for k, v in out["arms"].items()}
    out["regime_definition"] = {"lookback_bars": REG_LB, "vol_median_train": vol_med}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
