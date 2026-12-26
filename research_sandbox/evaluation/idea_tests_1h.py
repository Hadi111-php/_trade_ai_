"""آزمون دو ایده‌ی قابل‌اجرا با داده‌ی موجود (1m از main، 1h ساخته‌شده؛ Aug–Nov 2026):
A) lead-lag: بازدهٔ BTC در کندل بسته‌ی قبلی > آستانه → ورود ETH/SOL در همان جهت در open بعدی، نگه‌داری H کندل.
B) stat-arb: z-score اسپرد ln(alt) − β·ln(BTC) با پنجرهٔ ۲۴۰ کندل؛ |z|>2 ورود، |z|<0.5 یا ۹۶ کندل خروج.

پروتکل (ثبت‌شده قبل از اجرا):
- هزینه: taker 6 bps + slip 2 bps هر طرف = 16 bps به ازای هر پای معامله. در B دو پا = 32 bps.
- تقسیم: train = اوت–سپتامبر، validation = اکتبر، OOS = نوامبر (فقط یک بار برای برنده).
- انتخاب فقط روی train (با ≥ 30 معامله)، معیار: میانگین net > 0 در validation و OOS.
- random control: همان N و همان H، جهت و ورود تصادفی، 500 بار؛ p = سهم تکرارهایی با میانگین ≥ استراتژی.
- معیار پاس: net OOS > 0، gross/cost ≥ 3، p ≤ 0.05. در غیر این صورت REJECT.
- فاندینگ: اعمال نشده. applied_to_live = false.
"""
from __future__ import annotations

import json
import math
import os
import random
import statistics
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import evaluation.search_patterns_tf as sp  # noqa: E402

COST = 16.0
REPS = 500
SEED = 2026
MONTH = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m")  # noqa: E731


def hourly(ex, asset):
    return sp.resample(sp.load_1m_v(ex, asset), 60)


def split_of(ms):
    m = MONTH(ms)
    return "train" if m in ("2026-08", "2026-09") else ("validation" if m == "2026-10" else "oos")


def stats(gross, holds):
    if not gross:
        return {"trades": 0}
    net = [g - COST for g in gross]
    return {"trades": len(gross), "avg_gross_bps": round(statistics.mean(gross), 2),
            "avg_net_bps": round(statistics.mean(net), 2),
            "gross_over_cost": round(statistics.mean(gross) / COST, 3),
            "avg_hold": round(statistics.mean(holds), 2)}


def lead_lag(btc, alt, thr, H):
    trades = []
    n = min(len(btc), len(alt))
    for i in range(1, n - H - 1):
        rb = btc[i]["c"] / btc[i - 1]["c"] - 1
        if abs(rb) < thr:
            continue
        d = 1 if rb > 0 else -1
        ei = i + 1
        ex = ei + H - 1
        g = d * (alt[ex]["c"] / alt[ei]["o"] - 1) * 1e4
        trades.append({"i": ei, "d": d, "h": H, "gross": g, "split": split_of(alt[ei]["ts"])})
    return trades


def pair_z(btc, alt, win=240, entry=2.0, exit_=0.5, tmax=96):
    n = min(len(btc), len(alt))
    la = [math.log(alt[i]["c"]) for i in range(n)]
    lb = [math.log(btc[i]["c"]) for i in range(n)]
    tr = [i for i in range(n) if split_of(alt[i]["ts"]) == "train"]
    mb = statistics.mean(lb[i] for i in tr)
    ma = statistics.mean(la[i] for i in tr)
    cov = sum((lb[i] - mb) * (la[i] - ma) for i in tr)
    var = sum((lb[i] - mb) ** 2 for i in tr)
    beta = cov / var
    sp_ = [la[i] - beta * lb[i] for i in range(n)]
    trades, pos = [], None
    for i in range(win, n - 1):
        w = sp_[i - win:i]
        mu, sd = statistics.mean(w), statistics.pstdev(w)
        if sd == 0:
            continue
        z = (sp_[i] - mu) / sd
        if pos is None:
            if abs(z) > entry:
                pos = {"d": -1 if z > 0 else 1, "ei": i + 1, "z_entry": z}
        else:
            if abs(z) < exit_ or (i + 1 - pos["ei"]) >= tmax:
                ei, xi = pos["ei"], i + 1
                d = pos["d"]
                dl = (la[xi] - la[ei + 0 - 0] if False else 0)
                ra = (alt[xi]["c"] / alt[ei]["o"] - 1)
                rb_ = (btc[xi]["c"] / btc[ei]["o"] - 1)
                gross = d * (ra - beta * rb_) * 1e4
                trades.append({"i": ei, "d": d, "h": xi - ei + 1, "gross": gross, "split": split_of(alt[ei]["ts"])})
                pos = None
    return trades, beta


def random_p(trades, n, rng, rows_alt, rows_btc=None, pair=False):
    holds = [t["h"] for t in trades]
    s_mean = statistics.mean(t["gross"] - COST for t in trades)
    valid = list(range(2, n - 100))
    means = []
    for _ in range(REPS):
        vals = []
        for h in holds:
            i = rng.choice(valid)
            d = rng.choice([1, -1])
            ei, xi = i + 1, min(i + h, n - 1)
            if pair and rows_btc is not None:
                ra = rows_alt[xi]["c"] / rows_alt[ei]["o"] - 1
                rb_ = rows_btc[xi]["c"] / rows_btc[ei]["o"] - 1
                g = d * (ra - rb_) * 1e4
            else:
                g = d * (rows_alt[xi]["c"] / rows_alt[ei]["o"] - 1) * 1e4
            vals.append(g - COST)
        means.append(statistics.mean(vals))
    return sum(1 for m in means if m >= s_mean) / len(means)


def evaluate(name, trades_by_cfg, rows_alt, rows_btc, pair=False):
    rng = random.Random(SEED)
    n = min(len(rows_alt), len(rows_btc))
    res = []
    for cfg, trs in trades_by_cfg.items():
        seg = {}
        for s in ("train", "validation", "oos"):
            t = [x for x in trs if x["split"] == s]
            st = stats([x["gross"] for x in t], [x["h"] for x in t])
            seg[s] = st
        res.append({"cfg": cfg, "segments": seg})
    # انتخاب فقط روی train
    ok = [r for r in res if r["segments"]["train"].get("trades", 0) >= 30]
    if not ok:
        return {"name": name, "verdict": "NO_ELIGIBLE_CONFIG", "configs": res}
    best = max(ok, key=lambda r: r["segments"]["train"]["avg_net_bps"])
    t_oos = [x for x in trades_by_cfg[best["cfg"]] if x["split"] == "oos"]
    if t_oos:
        p = random_p(t_oos, n, rng, rows_alt, rows_btc, pair)
        best["oos_random_p"] = round(p, 4)
    o = best["segments"]["oos"]
    v = best["segments"]["validation"]
    if o.get("trades", 0) == 0:
        verdict = "INCONCLUSIVE: no OOS trades"
    elif o["avg_net_bps"] <= 0 or v.get("avg_net_bps", -1) <= 0:
        verdict = "REJECT: net<=0 in validation or OOS"
    elif o["gross_over_cost"] < 3:
        verdict = "REJECT: gross/cost < 3 OOS"
    elif best.get("oos_random_p", 1) > 0.05:
        verdict = "REJECT: not better than random (p>0.05)"
    else:
        verdict = "PROVISIONAL: passes gates (too few months; fees only, no funding)"
    return {"name": name, "selected_on_train": best["cfg"], "best": best, "verdict": verdict, "configs": res}


def main() -> int:
    out = {"schema": "idea_tests_1h_v1", "data": "phone 1m (main), Aug-Nov 2026, 1h built; UNVERIFIED", "applied_to_live": False,
           "cost_rt_bps_per_leg": COST, "results": []}
    for ex in ("bybit", "bitunix"):
        btc = hourly(ex, "BTC")
        for alt_name in ("ETH", "SOL"):
            alt = hourly(ex, alt_name)
            cfgs = {}
            for thr in (0.005, 0.01):
                for H in (1, 4):
                    cfgs[f"thr{thr}_H{H}"] = lead_lag(btc, alt, thr, H)
            out["results"].append(evaluate(f"lead_lag_{ex}_BTC_to_{alt_name}", cfgs, alt, btc))
            n = min(len(alt), len(btc))
            trs, beta = pair_z(btc, alt)
            out["results"].append(evaluate(f"pair_z_{ex}_{alt_name}_vs_BTC", {f"beta={beta:.3f}": trs},
                                           alt, btc, pair=True))
            print(ex, alt_name, "done")
    path = os.path.join(ROOT, "reports", "idea_tests_1h_v1.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    for r in out["results"]:
        b = r.get("best", {}).get("segments", {})
        print(r["name"], r.get("selected_on_train"), {k: (v.get("trades"), v.get("avg_net_bps"), v.get("gross_over_cost")) for k, v in b.items()}, r["verdict"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
