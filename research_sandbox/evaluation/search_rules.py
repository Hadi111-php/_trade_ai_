"""جستجوی پارامتر قانون ثابت (horizon / stop ATR / TP R) روی مغز ۱ و ۲ با پروتکل قفل‌شده.

پروتکل (قبل از اجرا ثبت شد):
- داده: validated/*/BTCUSDT/1htermux_20261219_tol.csv (UNVERIFIED، Termux، 1h).
- تقسیم زمانی: train 0–60٪، validation 60–80٪، OOS 80–100٪.
- انتخاب: فقط روی validation، با حداقل ۳۰ معامله در validation. OOS فقط یک بار برای برنده‌ی validation.
- هیچ پارامتری روی OOS انتخاب نمی‌شود. تعداد ترکیب‌ها گزارش می‌شود (multiple testing).
- معیار موفقیت OOS (قبل از اجرا): net_pnl_OOS > 0 و net/fees > 1. در غیر این صورت applied_to_live=false و گزارش فقط.
- applied_to_live همیشه false است.
خروجی: reports/search_rules_v1.json
"""
from __future__ import annotations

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
from shared.wallet import PaperWallet, WalletConfig  # noqa: E402

HORIZONS = [2, 4, 8, 12, 24]
STOPS = [1.0, 1.5, 2.0, 3.0]
TPS = [1.0, 1.5, 2.0, 3.0]
BRAINS = {"brain1_bybit": "bybit", "brain2_bitunix": "bitunix"}
MIN_VAL_TRADES = 30
SPLIT_TRAIN_VAL_END = 0.8


def run_one(cfg, rows, sigs, atrs, bname, ex, horizon, stop, tp):
    rb.HORIZON_BARS, rb.STOP_ATR_MULT, rb.TP_R = horizon, stop, tp
    fee = rb.fee_rate_from_config(cfg, ex)
    wcfg = WalletConfig.from_research_config(bname, cfg["wallet"], fee)
    w = PaperWallet(wcfg)
    rb.run_wallet(rows, sigs, w, atrs)
    return w, wcfg.initial_equity


def net_in(trades, rng):
    ts = [t for t in trades if t.entry_idx in rng]
    return {"trades": len(ts), "net": sum(t.net_pnl for t in ts),
            "fees": sum(t.fees for t in ts),
            "wins": sum(1 for t in ts if t.net_pnl > 0)}


def monthly(trades, rows_ts):
    agg = defaultdict(float)
    for t in trades:
        m = datetime.fromtimestamp(t.entry_ts / 1000, tz=timezone.utc).strftime("%Y-%m")
        agg[m] += t.net_pnl
    return {k: round(v, 2) for k, v in sorted(agg.items())}


def main() -> int:
    cfg = rb.load_config()
    base = os.path.join(ROOT, "validated")
    out = {"schema": "search_rules_v1", "provenance": "UNVERIFIED", "applied_to_live": False,
           "protocol": __doc__.split("پروتکل (قبل از اجرا ثبت شد):")[1].split("خروجی:")[0].strip(),
           "grid": {"horizon_bars": HORIZONS, "stop_atr_mult": STOPS, "tp_r": TPS},
           "combinations": len(HORIZONS) * len(STOPS) * len(TPS), "brains": {}}
    for bname, ex in BRAINS.items():
        rows = rb.load_validated(os.path.join(base, ex, "BTCUSDT", "1htermux_20261219_tol.csv"))
        n = len(rows)
        val_rng = range(int(n * 0.6), int(n * SPLIT_TRAIN_VAL_END))
        oos_rng = range(int(n * SPLIT_TRAIN_VAL_END), n)
        sigs = rb.macd_flip_signals(rows)
        atrs = rb.atr_arrays(rows)
        grid = []
        for h, s, tp in itertools.product(HORIZONS, STOPS, TPS):
            w, eq = run_one(cfg, rows, sigs, atrs, bname, ex, h, s, tp)
            v = net_in(w.trades, val_rng)
            grid.append({"horizon": h, "stop": s, "tp": tp, "val": v,
                         "val_net_pct": round(v["net"] / eq * 100, 3)})
        eligible = [g for g in grid if g["val"]["trades"] >= MIN_VAL_TRADES]
        best = max(eligible, key=lambda g: g["val"]["net"]) if eligible else None
        res = {"exchange": ex, "bars": n, "grid_size": len(grid), "best_on_validation": best}
        if best:
            w, eq = run_one(cfg, rows, sigs, atrs, bname, ex, best["horizon"], best["stop"], best["tp"])
            o = net_in(w.trades, oos_rng)
            res["oos_once"] = {"trades": o["trades"], "net_pnl": round(o["net"], 4),
                               "net_pct": round(o["net"] / eq * 100, 3),
                               "net_over_fees": round(o["net"] / o["fees"], 3) if o["fees"] else None,
                               "win_rate": round(o["wins"] / o["trades"], 4) if o["trades"] else None}
            oos_trades = [t for t in w.trades if t.entry_idx in oos_rng]
            res["oos_monthly_net_pct"] = {k: round(v / eq * 100, 3) for k, v in monthly(oos_trades, rows).items()}
            full = w.trades
            res["full_run_monthly_net_pct_of_1000"] = {k: round(v / eq * 100, 3)
                                                      for k, v in monthly(full, rows).items()}
            res["criterion_met"] = bool(o["net"] > 0 and o["fees"] and o["net"] / o["fees"] > 1)
        else:
            res["criterion_met"] = False
        res["top5_validation"] = sorted(eligible, key=lambda g: g["val"]["net"], reverse=True)[:5]
        out["brains"][bname] = res
    any_met = any(b.get("criterion_met") for b in out["brains"].values())
    out["decision"] = "CANDIDATE_FOR_REVIEW" if any_met else "NOT_APPLIED"
    path = os.path.join(ROOT, "reports", "search_rules_v1.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    for b, r in out["brains"].items():
        print(b, "best(val):", r["best_on_validation"] and {k: r["best_on_validation"][k] for k in ("horizon", "stop", "tp")},
              "OOS:", r.get("oos_once"), "criterion:", r["criterion_met"])
    print("decision:", out["decision"], "combos:", out["combinations"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
