"""اجرای دو کیف‌پول مستقل (مغز ۱ = Bybit، مغز ۲ = Bitunix) و تحلیل رابطه‌ی مغز ۳.

ورودی: فقط validated/ (کندل‌های پذیرفته‌شده‌ی داده‌ی واقعی؛ provenance = UNVERIFIED).
- کارمزد و سایر هزینه‌ها از configs/research.json → costs خوانده می‌شوند؛ مقدار ثابت در کد نیست.
- سیگنال‌ها فقط از کندل‌های بسته تا همان لحظه ساخته می‌شوند؛ ورود در open کندل بعد (بدون look-ahead).
- تقسیم زمانی: ۶۰٪ train / ۲۰٪ validation / ۲۰٪ OOS. هیچ پارامتری روی OOS تنظیم نشده است.
- یادگیری وزن هنوز پیاده‌سازی نشده؛ این اجرا فقط «اجرای قوانین ثابت» است.

خروجی: reports/brain_wallets_v1.json و reports/brain3_relationships_v1.json
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from shared.wallet import PaperWallet, WalletConfig  # noqa: E402

CONFIG_PATH = os.path.join(ROOT, "configs", "research.json")
HORIZON_BARS = 4
STOP_ATR_MULT = 1.5
TP_R = 2.0
SPLITS = (("train", 0.0, 0.6), ("validation", 0.6, 0.8), ("oos", 0.8, 1.0))


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def fee_rate_from_config(cfg: dict, exchange: str) -> float:
    """هزینه‌ی کل هر طرف برای یک صرافی = کارمزد taker همان صرافی + لغزش (هر دو از config)."""
    costs = cfg.get("costs") or {}
    fee_map = costs.get("taker_fee_bps") or {}
    slip_bps = costs.get("slippage_bps")
    if exchange not in fee_map or slip_bps is None:
        raise SystemExit(f"configs/research.json: taker_fee_bps[{exchange}] یا slippage_bps موجود نیست؛ اجرا متوقف شد")
    return (float(fee_map[exchange]) + float(slip_bps)) / 10000.0


def load_validated(path: str) -> List[dict]:
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = r.get("timestamp_ms") or r.get("timestamp")
            rows.append({"ts": int(float(ts)), "o": float(r["open"]), "h": float(r["high"]),
                         "l": float(r["low"]), "c": float(r["close"])})
    rows.sort(key=lambda x: x["ts"])
    return rows


def segments(rows: List[dict]) -> List[range]:
    """بازه‌های پیوستهٔ زمانی. شکاف = کندل‌های قرنطینه‌شده یا نبود داده؛ هیچ‌چیزی پر نمی‌شود."""
    out, start = [], 0
    for i in range(1, len(rows) + 1):
        if i == len(rows) or rows[i]["ts"] - rows[i - 1]["ts"] != 3600_000:
            out.append(range(start, i))
            start = i
    return out


def ema(values: List[float], period: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    k = 2.0 / (period + 1)
    prev = None
    for i, v in enumerate(values):
        prev = v if prev is None else prev + k * (v - prev)
        out[i] = prev if i >= period - 1 else None
    return out


def macd_hist(closes: List[float]) -> List[Optional[float]]:
    ef, es = ema(closes, 12), ema(closes, 26)
    line = [None if (a is None or b is None) else a - b for a, b in zip(ef, es)]
    idx = [i for i, v in enumerate(line) if v is not None]
    sig: List[Optional[float]] = [None] * len(closes)
    if len(idx) >= 9:
        vals = [line[i] for i in idx]
        s = ema(vals, 9)
        for j, i in enumerate(idx):
            sig[i] = s[j]
    return [None if (line[i] is None or sig[i] is None) else line[i] - sig[i] for i in range(len(closes))]


def atr(rows: List[dict], period: int = 14) -> List[Optional[float]]:
    tr = []
    for i, r in enumerate(rows):
        if i == 0:
            tr.append(r["h"] - r["l"])
        else:
            pc = rows[i - 1]["c"]
            tr.append(max(r["h"] - r["l"], abs(r["h"] - pc), abs(r["l"] - pc)))
    out: List[Optional[float]] = [None] * len(rows)
    for i in range(period - 1, len(rows)):
        out[i] = sum(tr[i - period + 1:i + 1]) / period
    return out


def macd_flip_signals(rows: List[dict]) -> List[Optional[str]]:
    """سیگنال در کندل i فقط از close های ≤ i ساخته می‌شود. هر بخش پیوسته جداگانه محاسبه می‌شود."""
    sigs: List[Optional[str]] = [None] * len(rows)
    for seg in segments(rows):
        sub = [rows[i] for i in seg]
        h = macd_hist([r["c"] for r in sub])
        for k in range(1, len(sub)):
            if h[k - 1] is None or h[k] is None:
                continue
            if h[k - 1] <= 0 < h[k]:
                sigs[seg.start + k] = "LONG"
            elif h[k - 1] >= 0 > h[k]:
                sigs[seg.start + k] = "SHORT"
    return sigs


def atr_arrays(rows: List[dict]) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(rows)
    for seg in segments(rows):
        sub = atr([rows[i] for i in seg])
        for k, v in enumerate(sub):
            out[seg.start + k] = v
    return out


def run_wallet(rows: List[dict], sigs: List[Optional[str]], wallet: PaperWallet, a: List[Optional[float]]) -> PaperWallet:
    """هر بخش پیوسته مستقل اجرا می‌شود؛ پوزیشن باز در انتهای هر بخش با TIME_EXIT بسته می‌شود."""
    for seg in segments(rows):
        pending: Optional[str] = None
        pending_stop: Optional[float] = None
        for i in seg:
            r = rows[i]
            wallet.on_bar(r["ts"], i, r["o"], r["h"], r["l"], r["c"], HORIZON_BARS)
            if pending is not None and wallet.position is None:
                wallet.open(r["ts"], i, pending, r["o"], pending_stop, TP_R)
            pending, pending_stop = None, None
            if sigs[i] is not None and a[i] is not None and wallet.position is None:
                pending = sigs[i]
                pending_stop = STOP_ATR_MULT * a[i]
        if wallet.position is not None:
            last_i = seg[-1]
            last = rows[last_i]
            wallet.on_bar(last["ts"], last_i, last["o"], last["h"], last["l"], last["c"], 1)
    return wallet


def split_bounds(n: int) -> Dict[str, range]:
    out = {}
    for name, lo, hi in SPLITS:
        out[name] = range(int(n * lo), int(n * hi))
    return out


def split_stats(trades, bounds: Dict[str, range], initial: float) -> dict:
    res = {}
    for name, rng in bounds.items():
        ts = [t for t in trades if t.entry_idx in rng]
        wins = sum(1 for t in ts if t.net_pnl > 0)
        net = sum(t.net_pnl for t in ts)
        res[name] = {
            "trades": len(ts),
            "win_rate": round(wins / len(ts), 4) if ts else None,
            "net_pnl_sum": round(net, 4),
            "net_pct_of_initial_sum": round(net / initial * 100, 4),
        }
    return res


def brain_wallets(cfg: dict, data: Dict[str, List[dict]]) -> dict:
    out = {"schema": "brain_wallets_v1", "provenance": "UNVERIFIED",
           "horizon_bars": HORIZON_BARS, "stop_atr_mult": STOP_ATR_MULT, "tp_r": TP_R,
           "splits": {k: [lo, hi] for k, lo, hi in SPLITS}, "brains": {}}
    brains = {"brain1_bybit": "bybit", "brain2_bitunix": "bitunix"}
    for bname, ex in brains.items():
        rows = data[ex]
        fee = fee_rate_from_config(cfg, ex)
        wcfg = WalletConfig.from_research_config(bname, cfg["wallet"], fee)
        wallet = PaperWallet(wcfg)
        run_wallet(rows, macd_flip_signals(rows), wallet, atr_arrays(rows))
        s = wallet.summary()
        s["splits"] = split_stats(wallet.trades, split_bounds(len(rows)), wcfg.initial_equity)
        s["exchange"] = ex
        s["fee_rate_all_in_per_side"] = fee
        s["bars"] = len(rows)
        s["segments"] = [[rows[seg.start]["ts"], rows[seg.stop - 1]["ts"], len(seg)] for seg in segments(rows)]
        s["first_ts"] = rows[0]["ts"]
        s["last_ts"] = rows[-1]["ts"]
        out["brains"][bname] = s
    return out


def brain3(data: Dict[str, List[dict]], cfg: dict) -> dict:
    """رابطه‌ی سیگنال مغز ۱ و ۲ با نتیجه‌ی خالص (بعد از کارمزد) — فقط احتمال خروجی می‌دهد و کنترلی ندارد."""
    fee = fee_rate_from_config(cfg, "bitunix")  # نتیجه‌ی مغز ۳ بر اساس خالص Bitunix (هدف)
    by = {r["ts"]: (i, r) for i, r in enumerate(data["bybit"])}
    bx_rows = data["bitunix"]
    sig_b = macd_flip_signals(data["bybit"])
    sig_x = macd_flip_signals(bx_rows)
    xi = {r["ts"]: i for i, r in enumerate(bx_rows)}
    common = sorted(set(by) & set(xi))

    # lead-lag روی بازده‌ی log کندل‌های مشترک (توصیفی)
    def ret(rows_map, ts):
        i, _ = rows_map[ts]
        return math.log(data["bybit"][i]["c"] / data["bybit"][i - 1]["c"]) if i > 0 else None

    def ret_x(ts):
        i = xi[ts]
        return math.log(bx_rows[i]["c"] / bx_rows[i - 1]["c"]) if i > 0 else None

    lead_lag = {}
    for lag in (-2, -1, 0, 1, 2):
        xs, ys = [], []
        for ts in common:
            ts2 = ts + lag * 3600_000
            if ts2 not in xi or ts not in by or by[ts][0] == 0:
                continue
            x = ret_x(ts2)
            y = ret(by, ts)
            if x is None or y is None:
                continue
            xs.append(y)
            ys.append(x)
        lead_lag[str(lag)] = _corr(xs, ys)

    # رابطه: دسته‌ی سیگنال × نتیجه‌ی خالص برای جهت سیگنال مغز ۲ (ورود open بعدی، خروج close t+H)
    rows_rel = []
    n = len(bx_rows)
    for ts in common:
        i = xi[ts]
        if i + 1 + HORIZON_BARS > n:
            continue
        if bx_rows[i + HORIZON_BARS]["ts"] - bx_rows[i]["ts"] != HORIZON_BARS * 3600_000:
            continue  # پنجره‌ی خروج شکاف دارد؛ حذف می‌شود
        sx = sig_x[i]
        if sx is None:
            continue
        sb = sig_b[by[ts][0]]
        if sb is None:
            cat = f"bitunix_{sx.lower()}_only"
        elif sb == sx:
            cat = f"agree_{sx.lower()}"
        else:
            cat = "conflict"
        d = 1 if sx == "LONG" else -1
        entry = bx_rows[i + 1]["o"]
        exitp = bx_rows[i + HORIZON_BARS]["c"]
        net = d * (exitp - entry) / entry - 2 * fee
        rows_rel.append((i, cat, 1 if net > 0 else 0, net))

    n_total = len(bx_rows)
    train_hi, oos_lo = int(n_total * 0.6), int(n_total * 0.8)
    train = [r for r in rows_rel if r[0] < train_hi]
    oos = [r for r in rows_rel if r[0] >= oos_lo]
    cats = sorted({r[1] for r in rows_rel})
    table = {}
    for c in cats:
        tr = [r for r in train if r[1] == c]
        oo = [r for r in oos if r[1] == c]
        p = (sum(r[2] for r in tr) + 1) / (len(tr) + 2)  # Laplace: احتمال پس از کارمزد
        table[c] = {
            "train_n": len(tr),
            "p_profit_after_fee_train": round(p, 4),
            "oos_n": len(oo),
            "oos_win_rate": round(sum(r[2] for r in oo) / len(oo), 4) if oo else None,
            "oos_mean_net_pct": round(sum(r[3] for r in oo) / len(oo) * 100, 4) if oo else None,
        }
    brier = None
    if oos:
        briers = [(table[r[1]]["p_profit_after_fee_train"] - r[2]) ** 2 for r in oos]
        brier = round(sum(briers) / len(briers), 4)
    return {
        "schema": "brain3_relationships_v1",
        "version": 1,
        "status": "PROPOSED",
        "controls_brain2": False,
        "note": "احتمال‌ها فقط توصیف‌اند؛ تصمیم یا وزن مغز ۲ را تغییر نمی‌دهند.",
        "common_bars": len(common),
        "lead_lag_corr_bybit_return_vs_bitunix_return": lead_lag,
        "relationship_table": table,
        "oos_brier_score": brier,
        "baseline_oos_win_rate": round(sum(r[2] for r in oos) / len(oos), 4) if oos else None,
    }


def _corr(xs, ys):
    n = len(xs)
    if n < 30:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return round(sxy / math.sqrt(sxx * syy), 4)


def main() -> int:
    cfg = load_config()
    base = os.path.join(ROOT, "validated")
    data = {
        "bybit": load_validated(os.path.join(base, "bybit", "BTCUSDT", "1htermux_20261219_tol.csv")),
        "bitunix": load_validated(os.path.join(base, "bitunix", "BTCUSDT", "1htermux_20261219_tol.csv")),
    }
    reports = os.path.join(ROOT, "reports")
    os.makedirs(reports, exist_ok=True)
    w = brain_wallets(cfg, data)
    r3 = brain3(data, cfg)
    with open(os.path.join(reports, "brain_wallets_v1.json"), "w", encoding="utf-8") as f:
        json.dump(w, f, ensure_ascii=False, indent=2)
    with open(os.path.join(reports, "brain3_relationships_v1.json"), "w", encoding="utf-8") as f:
        json.dump(r3, f, ensure_ascii=False, indent=2)
    for k, v in w["brains"].items():
        print(k, {x: v[x] for x in ("trades", "win_rate", "net_pnl", "return_pct", "profit_factor",
                                   "fees_total", "max_drawdown_pct", "rejected")})
        for sp, st in v["splits"].items():
            print("   ", sp, st)
    print("brain3 lead-lag:", r3["lead_lag_corr_bybit_return_vs_bitunix_return"])
    print("brain3 baseline OOS win:", r3["baseline_oos_win_rate"], "brier:", r3["oos_brier_score"])
    for c, t in r3["relationship_table"].items():
        print("   ", c, t)
    return 0


if __name__ == "__main__":
    sys.exit(main())
