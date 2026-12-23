"""اعتبارسنجی Priority 1 (روند با فیلتر رژیم) روی 4h Bybit linear BTCUSDT.

پروتکل (قبل از اجرا ثبت شد):
- داده: research_sandbox/data/raw/bybit/github_mirror/BTCUSDT_LINEAR_4H_from_2021-12-02.csv
  (منبع third-party، UNVERIFIED؛ فقط برای تحقیق). بازه‌ی 2021-12-02 تا 2026-12-02.
- سیگنال روی کندل بسته‌ی i؛ ورود در open کندل i+1. یک پوزیشن در هر زمان.
- شرط ورود (از ۴ شرط، حداقل k): LONG: close>EMA50، EMA50>EMA200، RSI14>55، ADX14>20.
  SHORT: close<EMA50، EMA50<EMA200، RSI14<45، ADX14>20. k ∈ {2,3}.
- خروج: stop = s×ATR14، TP = t×ATR14، یا خروج زمانی بعد از ۳۰ کندل. اگر stop و TP در یک کندل بخورند، stop فرض می‌شود (محافظه‌کارانه).
- شبکه: s ∈ {2,3}، t ∈ {4,6}، k ∈ {2,3} = ۸ ترکیب. انتخاب فقط روی train.
- هزینه: taker 6 bps هر طرف (بیشترین نرخ مستند Bybit/Bitunix؛ کاربر ۵ bps گفته، سخت‌گیرانه‌تر انتخاب شد) + slippage 2 bps هر طرف = ۱۶ bps round-trip.
- فاندینگ: اعمال نشده. دسترسی به API فاندینگ در sandbox وجود ندارد؛ بنابراین نتیجه حداکثر PROVISIONAL است.
- بودجه‌ی هزینه: میانگین gross per trade باید > 3×۱۶ = ۴۸ bps باشد؛ اگر < 2×۱۶ = ۳۲ bps، رد.
- Random control: همان تعداد معامله، همان توزیع مدت نگهداری (جابه‌جا شده)، جهت تصادفی، ورود تصادفی، ۵۰۰ بار. p-value = سهم تکرارهایی که میانگین net آن‌ها ≥ استراتژی است.
- تقسیم: train 2021-12-02→2023-12-31، validation 2024-01-01→2025-06-17، OOS 2025-06-18→2026-12-02 (همپوشانی با بازه‌ی Bitunix).
- معیار پاس (PROVISIONAL): ratio ≥ 3، OOS mean net > 0، p ≤ 0.05 در OOS.
خروجی: reports/strategy_validation_p1_v1.json
"""
from __future__ import annotations

import csv
import json
import os
import random
import statistics
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "raw", "bybit", "github_mirror", "BTCUSDT_LINEAR_4H_from_2021-12-02.csv")
FEE_BPS, SLIP_BPS = 6.0, 2.0
RT_COST_BPS = 2 * (FEE_BPS + SLIP_BPS)
MAX_HOLD = 30
REPS = 500
SEED = 20261224


def load():
    rows = []
    with open(DATA, newline="") as f:
        for r in csv.DictReader(f):
            rows.append({"ts": int(r["timestamp_ms"]), "o": float(r["open"]), "h": float(r["high"]),
                         "l": float(r["low"]), "c": float(r["close"])})
    rows.sort(key=lambda x: x["ts"])
    return rows


def ema(vals, p):
    k = 2 / (p + 1)
    out, e = [None] * len(vals), None
    for i, v in enumerate(vals):
        e = v if e is None else e + k * (v - e)
        out[i] = e if i >= p - 1 else None
    return out


def rsi(c, p=14):
    out = [None] * len(c)
    g = [0.0] * len(c)
    l = [0.0] * len(c)
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        g[i], l[i] = max(d, 0), max(-d, 0)
    ag = sum(g[1:p + 1]) / p
    al = sum(l[1:p + 1]) / p
    for i in range(p, len(c)):
        if i > p:
            ag = (ag * (p - 1) + g[i]) / p
            al = (al * (p - 1) + l[i]) / p
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr_adx(rows, p=14):
    n = len(rows)
    tr = [0.0] * n
    pdm = [0.0] * n
    ndm = [0.0] * n
    for i in range(1, n):
        h, l, pc, ph, pl = rows[i]["h"], rows[i]["l"], rows[i - 1]["c"], rows[i - 1]["h"], rows[i - 1]["l"]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up, dn = h - ph, pl - l
        pdm[i] = up if up > dn and up > 0 else 0.0
        ndm[i] = dn if dn > up and dn > 0 else 0.0
    atr = [None] * n
    adx = [None] * n
    if n <= 2 * p:
        return atr, adx
    st = sum(tr[1:p + 1]); sp = sum(pdm[1:p + 1]); sn = sum(ndm[1:p + 1])
    dx_hist = []
    for i in range(p, n):
        if i > p:
            st = st - st / p + tr[i]
            sp = sp - sp / p + pdm[i]
            sn = sn - sn / p + ndm[i]
        atr[i] = st / p
        pdi = 100 * sp / st if st else 0
        ndi = 100 * sn / st if st else 0
        dx = 100 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) else 0
        dx_hist.append((i, dx))
    a = sum(d for _, d in dx_hist[:p]) / p
    for j, (i, d) in enumerate(dx_hist):
        if j < p - 1:
            continue
        if j == p - 1:
            adx[i] = a
        else:
            a = (a * (p - 1) + d) / p
            adx[i] = a
    return atr, adx


def signals(rows, ind, k):
    c = [r["c"] for r in rows]
    e50, e200 = ind["e50"], ind["e200"]
    rs, atr, adx = ind["rsi"], ind["atr"], ind["adx"]
    sig = [None] * len(rows)
    for i in range(200, len(rows)):
        if None in (e50[i], e200[i], rs[i], atr[i], adx[i]):
            continue
        strong = adx[i] > 20
        lo = [c[i] > e50[i], e50[i] > e200[i], rs[i] > 55, strong]
        sh = [c[i] < e50[i], e50[i] < e200[i], rs[i] < 45, strong]
        if sum(lo) >= k and sum(lo) > sum(sh):
            sig[i] = 1
        elif sum(sh) >= k and sum(sh) > sum(lo):
            sig[i] = -1
    return sig


def trades_from(rows, ind, sig, s, t):
    out = []
    i = 0
    n = len(rows)
    while i < n - 1:
        if sig[i] is None or ind["atr"][i] is None:
            i += 1
            continue
        d = sig[i]
        ei = i + 1
        entry = rows[ei]["o"]
        a = ind["atr"][i]
        stop = entry - d * s * a
        tp = entry + d * t * a
        exit_px, exit_i, reason = None, None, "TIME"
        for j in range(ei, min(ei + MAX_HOLD, n)):
            hit_stop = (rows[j]["l"] <= stop) if d == 1 else (rows[j]["h"] >= stop)
            hit_tp = (rows[j]["h"] >= tp) if d == 1 else (rows[j]["l"] <= tp)
            if hit_stop:
                exit_px, exit_i, reason = stop, j, "STOP"
                break
            if hit_tp:
                exit_px, exit_i, reason = tp, j, "TP"
                break
        if exit_px is None:
            exit_i = min(ei + MAX_HOLD, n) - 1
            exit_px = rows[exit_i]["c"]
        gross = d * (exit_px - entry) / entry * 1e4
        out.append({"entry_i": ei, "exit_i": exit_i, "dir": d, "gross_bps": gross,
                    "net_bps": gross - RT_COST_BPS, "hold": exit_i - ei + 1, "reason": reason})
        i = exit_i + 1
    return out


def stats(tr):
    if not tr:
        return {"trades": 0}
    g = [x["gross_bps"] for x in tr]
    n_ = [x["net_bps"] for x in tr]
    return {"trades": len(tr), "avg_gross_bps": round(statistics.mean(g), 2),
            "avg_net_bps": round(statistics.mean(n_), 2),
            "cost_ratio_gross_over_cost": round(statistics.mean(g) / RT_COST_BPS, 3),
            "win_rate": round(sum(1 for x in n_ if x > 0) / len(n_), 3),
            "avg_hold_bars": round(statistics.mean(x["hold"] for x in tr), 2),
            "reasons": {r: sum(1 for x in tr if x["reason"] == r) for r in ("STOP", "TP", "TIME")}}


def random_p(rows, tr_all, nets_strategy, lo, hi, rng):
    """Random control با همان N و توزیع مدت نگهداری در همان بازه."""
    valid = [i for i in range(lo, hi - MAX_HOLD) if i > 200]
    holds = [x["hold"] for x in tr_all]
    if not valid or not holds:
        return None, None
    means = []
    for _ in range(REPS):
        hs = holds[:]
        rng.shuffle(hs)
        vals = []
        for h in hs:
            i = rng.choice(valid)
            d = rng.choice([1, -1])
            ei = i + 1
            xi = min(ei + h - 1, len(rows) - 1)
            entry, exit_px = rows[ei]["o"], rows[xi]["c"]
            vals.append(d * (exit_px - entry) / entry * 1e4 - RT_COST_BPS)
        means.append(statistics.mean(vals))
    s_mean = statistics.mean(nets_strategy)
    p = sum(1 for m in means if m >= s_mean) / len(means)
    return p, statistics.mean(means)


def ts_of(rows, i):
    return datetime.fromtimestamp(rows[i]["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def main() -> int:
    rows = load()
    ind = {}
    c = [r["c"] for r in rows]
    ind["e50"], ind["e200"] = ema(c, 50), ema(c, 200)
    ind["rsi"] = rsi(c)
    ind["atr"], ind["adx"] = atr_adx(rows)
    ts = [r["ts"] for r in rows]

    def idx(date):
        t = int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
        return next(i for i, v in enumerate(ts) if v >= t)

    tr_idx = (idx("2021-12-02"), idx("2024-01-01"))
    va_idx = (idx("2024-01-01"), idx("2025-06-18"))
    oo_idx = (idx("2025-06-18"), len(rows))

    grid = []
    rng = random.Random(SEED)
    for s, t, k in [(s, t, k) for s in (2, 3) for t in (4, 6) for k in (2, 3)]:
        sig = signals(rows, ind, k)
        all_tr = trades_from(rows, ind, sig, s, t)
        tr = [x for x in all_tr if tr_idx[0] <= x["entry_i"] < tr_idx[1]]
        grid.append({"s": s, "t": t, "k": k, "train": stats(tr), "_tr": tr})
    grid_ok = [g for g in grid if g["train"].get("trades", 0) >= 30]
    best = max(grid_ok, key=lambda g: g["train"]["avg_net_bps"])

    sig = signals(rows, ind, best["k"])
    all_tr = trades_from(rows, ind, sig, best["s"], best["t"])
    seg = {}
    for name, (a, b) in {"train": tr_idx, "validation": va_idx, "oos": oo_idx}.items():
        tr = [x for x in all_tr if a <= x["entry_i"] < b]
        st = stats(tr)
        if tr:
            p, rnd_mean = random_p(rows, tr, [x["net_bps"] for x in tr], a, b, rng)
            st["random_control_p_value"] = round(p, 4) if p is not None else None
            st["random_control_mean_net_bps"] = round(rnd_mean, 2) if rnd_mean is not None else None
        seg[name] = st
    ratio = seg["train"].get("cost_ratio_gross_over_cost")
    oos = seg["oos"]
    if ratio is not None and ratio < 2:
        verdict = "REJECT: gross/cost < 2 (train)"
    elif oos.get("trades", 0) == 0:
        verdict = "INCONCLUSIVE: no OOS trades"
    elif oos.get("avg_net_bps", -1) <= 0:
        verdict = "REJECT: OOS mean net <= 0"
    elif (oos.get("random_control_p_value") or 1) > 0.05:
        verdict = "REJECT: does not beat random control (p>0.05)"
    else:
        verdict = "PROVISIONAL (funding not applied; cannot be PASS)"

    out = {"schema": "strategy_validation_p1_v1", "strategy": "4h trend + regime filter (>=k of 4)",
           "data": "bybit linear 4h github_mirror (third-party, UNVERIFIED)", "fee_bps_per_side": FEE_BPS,
           "slippage_bps_per_side": SLIP_BPS, "round_trip_cost_bps": RT_COST_BPS, "funding": "NOT APPLIED (no API access in sandbox)",
           "splits": {"train": [ts_of(rows, tr_idx[0]), ts_of(rows, tr_idx[1] - 1)],
                      "validation": [ts_of(rows, va_idx[0]), ts_of(rows, va_idx[1] - 1)],
                      "oos": [ts_of(rows, oo_idx[0]), ts_of(rows, oo_idx[1] - 1)]},
           "grid": [{k2: v for k2, v in g.items() if k2 != "_tr"} for g in grid],
           "selected_on_train": {"s": best["s"], "t": best["t"], "k": best["k"]},
           "segments": seg, "verdict": verdict, "applied_to_live": False}
    path = os.path.join(ROOT, "reports", "strategy_validation_p1_v1.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({"selected": out["selected_on_train"], "segments": seg, "verdict": verdict}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
