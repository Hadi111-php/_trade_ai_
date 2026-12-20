"""فاز ۲A — آزمایش کنترل‌شده: آستانه‌ی ورود بر پایه‌ی حاشیه‌ی بیش از کارمزد.

پیش‌ثبت (قبل از اجرا، قفل‌شده در این فایل):
- سیگنال پایه: تقاطع صفر هیستوگرام MACD (همان قاعده‌ی ثابت run_brains)، بدون تغییر.
- فیلتر حاشیه: ورود فقط وقتی |EMA20−EMA50|/close  ≥  k × هزینه‌ی رفت‌وبرگشت (2 × هزینه‌ی یک‌طرفه).
  هزینه‌ی یک‌طرفه = کارمزد taker صرافی + لغزش، از configs/research.json.
- شبکه‌ی k: {0, 0.5, 1.0, 1.5, 2.0}.
- انتخاب k: فقط روی train، با بیشترین میانگین خالص هر معامله (حداقل ۳۰ معامله).
- validation: گزارش؛ OOS: یک‌بار، فقط برای k انتخاب‌شده.
- کیف‌پول هر بخش (train/validation/OOS) جداگانه و تازه شروع می‌شود؛ شاخص‌ها فقط از گذشته.
- معیار موفقیت OOS (همه باید برقرار باشند):
    C1: net_pnl / fees_total > 1.0          (نسبت سود خالص به کارمزد)
    C2: net_pnl > 0
    C3: max_drawdown_pct(فیلتر‌شده) < max_drawdown_pct(پایه بدون فیلتر، k=0)
    C4: net_pnl(validation) > 0 برای k انتخاب‌شده
- حتی با موفقیت همه‌ی معیارها: applied_to_live = false و decision = NOT_APPLIED.
  نتیجه فقط «کاندید برای آزمون کاغذی بعدی» است؛ اعمال روی زنده ممنوع است.
- باقی‌ماندن هر کدام از C1..C4 به معنی رد است و پارامتری اعمال نمی‌شود.

داده: فقط فایل‌های validated با manifest؛ نماد/صرافی بدون داده‌ی تأییدشده، BLOCKED گزارش می‌شود.
خروجی: reports/edge_filter_experiment_v1.json
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from evaluation import run_brains as rb  # noqa: E402
from evaluation import learn_brains as lb  # noqa: E402
from shared.wallet import PaperWallet  # noqa: E402

K_GRID = [0.0, 0.5, 1.0, 1.5, 2.0]
MIN_TRADES_TRAIN = 30
OUT = os.path.join(ROOT, "reports", "edge_filter_experiment_v1.json")

# داده‌های مجاز: (نماد، صرافی، برچسب مغز، فایل)
DATASETS = [
    ("BTCUSDT", "bybit", "brain1_bybit", "validated/bybit/BTCUSDT/1htermux_20261219_tol.csv"),
    ("BTCUSDT", "bitunix", "brain2_bitunix", "validated/bitunix/BTCUSDT/1htermux_20261219_tol.csv"),
    ("ETHUSDT", "bybit", "brain1_bybit", None),     # BLOCKED: داده‌ی ETH تأییدشده وجود ندارد
    ("ETHUSDT", "bitunix", "brain2_bitunix", None),  # BLOCKED
]


def ema_gap_norm(rows):
    out = [None] * len(rows)
    for seg in rb.segments(rows):
        sub = [rows[i] for i in seg]
        closes = [r["c"] for r in sub]
        e20, e50 = rb.ema(closes, 20), rb.ema(closes, 50)
        for k in range(len(sub)):
            if e20[k] is not None and e50[k] is not None and closes[k] > 0:
                out[seg.start + k] = abs(e20[k] - e50[k]) / closes[k]
    return out


def split_run(rows, sigs, atr, lo, hi, wcfg):
    """کیف‌پول تازه روی یک بخش زمانی؛ ATR و سیگنال از کل سری (علّی) گرفته می‌شود."""
    sub_rows = rows[lo:hi]
    wallet = PaperWallet(wcfg)
    rb.run_wallet(sub_rows, sigs[lo:hi], wallet, atr[lo:hi])
    s = wallet.summary()
    fees = s["fees_total"]
    s["net_over_fees"] = round(s["net_pnl"] / fees, 4) if fees > 0 else None
    s["mean_net_per_trade_pct_of_equity"] = (round(s["net_pnl"] / s["trades"] / wcfg.initial_equity * 100, 4)
                                   if s["trades"] else None)
    return s


def filtered_signals(base, margin, k, rt):
    return [s if (s is not None and margin[i] is not None and margin[i] >= k * rt) else None
            for i, s in enumerate(base)]


def run_dataset(symbol, ex, brain, rel_path, cfg):
    if rel_path is None:
        return {"symbol": symbol, "exchange": ex, "brain": brain, "status": "BLOCKED_NO_VERIFIED_DATA",
                "applied_to_live": False,
                "needed": f"Termux: python3 -m scalplab.fetch_futures --exchange {ex} --symbol {symbol} "
                          f"--interval 1h --start 2025-06-18T00:00:00Z --end 2026-12-17T23:00:00Z "
                          f"--out <dir>، سپس shared.ingest"}
    path = os.path.join(ROOT, rel_path)
    rows = lb.load_rows(path)
    fee = rb.fee_rate_from_config(cfg, ex)
    rt = 2 * fee
    n = len(rows)
    b_train, b_val = int(n * 0.6), int(n * 0.8)
    wcfg = rb.WalletConfig.from_research_config(brain, cfg["wallet"], fee)
    base = rb.macd_flip_signals(rows)
    atr = rb.atr_arrays(rows)
    margin = ema_gap_norm(rows)
    bounds = {"train": (0, b_train), "validation": (b_train, b_val), "oos": (b_val, n)}

    # انتخاب k فقط روی train
    grid = []
    for k in K_GRID:
        sigs = filtered_signals(base, margin, k, rt)
        s = split_run(rows, sigs, atr, *bounds["train"], wcfg)
        grid.append({"k": k, "train_trades": s["trades"], "train_mean_net_pct": s["mean_net_per_trade_pct_of_equity"],
                     "train_net_pnl": s["net_pnl"]})
    eligible = [g for g in grid if g["train_trades"] >= MIN_TRADES_TRAIN and g["train_mean_net_pct"] is not None]
    chosen = max(eligible, key=lambda g: g["train_mean_net_pct"]) if eligible else None
    if chosen is None:
        return {"symbol": symbol, "exchange": ex, "brain": brain, "status": "NO_ELIGIBLE_K",
                "train_grid": grid, "applied_to_live": False, "decision": "NOT_APPLIED"}

    k = chosen["k"]
    final_sigs = filtered_signals(base, margin, k, rt)
    res = {}
    for name, (lo, hi) in bounds.items():
        res[name] = {
            "filtered": split_run(rows, final_sigs, atr, lo, hi, wcfg),
            "unfiltered_macd": split_run(rows, base, atr, lo, hi, wcfg),
            "always_long": split_run(rows, ["LONG"] * n, atr, lo, hi, wcfg),
        }
    # فقط برای گزارش: ساده‌ترین‌ها از OOS
    oos = res["oos"]
    f, u = oos["filtered"], oos["unfiltered_macd"]
    checks = {
        "C1_net_over_fees_gt_1": f["net_over_fees"] is not None and f["net_over_fees"] > 1.0,
        "C2_oos_net_pnl_gt_0": f["net_pnl"] > 0,
        "C3_drawdown_lower_than_unfiltered": f["max_drawdown_pct"] < u["max_drawdown_pct"],
        "C4_validation_net_pnl_gt_0": res["validation"]["filtered"]["net_pnl"] > 0,
    }
    passed = all(checks.values())
    return {
        "symbol": symbol, "exchange": ex, "brain": brain, "status": "OK",
        "data": {"file": rel_path, "bars": n, "first_iso": datetime.fromtimestamp(rows[0]["ts"] / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                 "last_iso": datetime.fromtimestamp(rows[-1]["ts"] / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                 "provenance": "UNVERIFIED (Termux official API, see manifest)"},
        "fee_rate_all_in_per_side": fee, "round_trip_cost_pct": round(rt * 100, 4),
        "train_grid": grid, "chosen_k": k,
        "splits": res,
        "oos_success_checks": checks,
        "oos_success": passed,
        "applied_to_live": False,
        "decision": "NOT_APPLIED",
        "recommendation": ("candidate for paper trial only" if passed else "reject; report only"),
    }


def _eth_paths(argv):
    """مسیر فایل‌های validated ETH را از خط فرمان می‌گیرد (پیش‌ثبت تغییر نمی‌کند)."""
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--eth-bybit", default=None, help="مسیر validated ETHUSDT بای‌بیت (نسبی به research_sandbox)")
    p.add_argument("--eth-bitunix", default=None, help="مسیر validated ETHUSDT بیت‌یونیکس")
    return p.parse_args(argv)


def main(argv=None) -> int:
    cfg = rb.load_config()
    ea = _eth_paths(argv if argv is not None else sys.argv[1:])
    datasets = []
    for sym, ex, brain, rel in DATASETS:
        if sym == "ETHUSDT":
            rel = ea.eth_bybit if ex == "bybit" else ea.eth_bitunix
        datasets.append((sym, ex, brain, rel))
    results = [run_dataset(*d, cfg) for d in datasets]
    report = {
        "schema": "edge_filter_experiment_v1",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "live_trading": False,
        "applied_to_live": False,
        "pre_registration": __doc__.split("داده:")[0].strip(),
        "results": results,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    for r in results:
        if r["status"] != "OK":
            print(r["symbol"], r["exchange"], r["status"])
            continue
        o = r["splits"]["oos"]
        print(r["symbol"], r["exchange"], "k=", r["chosen_k"], "OOS filtered:",
              {x: o["filtered"][x] for x in ("trades", "net_pnl", "fees_total", "net_over_fees", "max_drawdown_pct")},
              "| unfiltered:", {x: o["unfiltered_macd"][x] for x in ("trades", "net_pnl", "max_drawdown_pct")},
              "| success:", r["oos_success"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
