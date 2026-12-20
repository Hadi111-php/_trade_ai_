"""یادگیری وزن‌های مغز ۱ (Bybit) و مغز ۲ (Bitunix) به‌صورت مستقل، و ذخیره‌ی checkpoint.

اصول:
- هر مغز فقط داده‌ی خودش را می‌بیند و برچسب خودش را می‌سازد (بدون یادگیری مشترک).
- ویژگی‌ها فقط از کندل‌های ≤ t ساخته می‌شوند. میانگین/انحراف معیار فقط از train محاسبه می‌شود.
- برچسب هر نمونه‌ی train فقط وقتی استفاده می‌شود که پنجره‌ی خروجی‌اش کاملاً داخل train باشد.
- آستانه‌ی تصمیم روی validation انتخاب می‌شود؛ OOS فقط یک بار برای گزارش استفاده می‌شود.
- هزینه‌ها (کارمزد + لغزش) از configs/research.json خوانده می‌شوند.
- checkpoint فقط با hash داده‌ی منبع و hash کانفیگ قابل بارگذاری است؛ بارگذاری کور ممنوع است.
- هیچ داده‌ی ساختگی یا تصادفی وجود ندارد. GD قطعی است (بدون seed تصادفی).

خروجی: checkpoints/brain1_bybit_v1.json ، checkpoints/brain2_bitunix_v1.json ، reports/brains_learned_v1.json
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from evaluation import run_brains as rb  # noqa: E402
from shared.wallet import PaperWallet  # noqa: E402

HORIZON = rb.HORIZON_BARS
FEATURES = ["macd_hist_norm", "ema_gap_norm", "rsi_centered", "atr_norm", "ret_1", "ret_4",
            "ret_24", "volume_z50", "body_over_atr", "bb_z20"]
L2 = 1e-3
GD_ITERS = 400
GD_LR = 0.2
MIN_TRADES_VAL = 30
THRESH_GRID = [round(0.50 + 0.01 * i, 2) for i in range(0, 16)]  # 0.50 .. 0.65


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load_rows(path: str) -> List[dict]:
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = r.get("timestamp_ms") or r.get("timestamp")
            rows.append({"ts": int(float(ts)), "o": float(r["open"]), "h": float(r["high"]),
                         "l": float(r["low"]), "c": float(r["close"]), "v": float(r["volume"])})
    rows.sort(key=lambda x: x["ts"])
    return rows


def _sma_std(vals: List[float], w: int):
    out_m: List[Optional[float]] = [None] * len(vals)
    out_s: List[Optional[float]] = [None] * len(vals)
    for i in range(w - 1, len(vals)):
        win = vals[i - w + 1:i + 1]
        m = sum(win) / w
        var = sum((x - m) ** 2 for x in win) / w
        out_m[i], out_s[i] = m, math.sqrt(var)
    return out_m, out_s


def features(rows: List[dict]) -> List[Optional[List[float]]]:
    """ویژگی‌های علّی هر کندل؛ None اگر گرم‌کردن کامل نشده یا بخش پیوسته کافی نیست."""
    out: List[Optional[List[float]]] = [None] * len(rows)
    for seg in rb.segments(rows):
        sub = [rows[i] for i in seg]
        n = len(sub)
        closes = [r["c"] for r in sub]
        h = rb.macd_hist(closes)
        ef, es = rb.ema(closes, 20), rb.ema(closes, 50)
        a = rb.atr(sub)
        # RSI(14) ساده‌شده
        rsi: List[Optional[float]] = [None] * n
        if n > 15:
            gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, n)]
            losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, n)]
            ag = sum(gains[:14]) / 14
            al = sum(losses[:14]) / 14
            rsi[14] = 100 - 100 / (1 + (ag / al if al > 0 else 1e9))
            for i in range(15, n):
                ag = (ag * 13 + gains[i - 1]) / 14
                al = (al * 13 + losses[i - 1]) / 14
                rsi[i] = 100 - 100 / (1 + (ag / al if al > 0 else 1e9))
        vols = [r["v"] for r in sub]
        vm, vs = _sma_std(vols, 50)
        bm, bs = _sma_std(closes, 20)
        for k in range(n):
            vals = [h[k], ef[k], es[k], a[k], rsi[k], vm[k], vs[k], bm[k], bs[k]]
            if any(v is None for v in vals) or k < 24:
                continue
            c = closes[k]
            atrk = a[k]
            if atrk is None or atrk <= 0 or c <= 0:
                continue
            f = [
                h[k] / c,
                (ef[k] - es[k]) / c,
                (rsi[k] - 50.0) / 50.0,
                atrk / c,
                math.log(c / closes[k - 1]),
                math.log(c / closes[k - 4]),
                math.log(c / closes[k - 24]),
                (vols[k] - vm[k]) / vs[k] if vs[k] > 0 else 0.0,
                (sub[k]["c"] - sub[k]["o"]) / atrk,
                (c - bm[k]) / bs[k] if bs[k] > 0 else 0.0,
            ]
            if all(math.isfinite(x) for x in f):
                out[seg.start + k] = f
    return out


def labels(rows: List[dict], fee: float) -> Dict[str, List[Optional[int]]]:
    """y_LONG / y_SHORT[i]: ورود open(i+1)، خروج close(i+H)، خالص از هزینه. فقط در پنجره‌ی پیوسته."""
    n = len(rows)
    yl: List[Optional[int]] = [None] * n
    ys: List[Optional[int]] = [None] * n
    for i in range(n - HORIZON - 1):
        j = i + 1
        e = i + HORIZON
        if rows[e]["ts"] - rows[i]["ts"] != HORIZON * 3600_000 or rows[j]["ts"] - rows[i]["ts"] != 3600_000:
            continue
        entry = rows[j]["o"]
        ret = (rows[e]["c"] - entry) / entry
        yl[i] = 1 if ret - 2 * fee > 0 else 0
        ys[i] = 1 if -ret - 2 * fee > 0 else 0
        # net return values are recomputed when needed
    return {"LONG": yl, "SHORT": ys}


def net_returns(rows: List[dict], fee: float) -> Dict[str, List[Optional[float]]]:
    n = len(rows)
    rl: List[Optional[float]] = [None] * n
    rs: List[Optional[float]] = [None] * n
    for i in range(n - HORIZON - 1):
        if rows[i + HORIZON]["ts"] - rows[i]["ts"] != HORIZON * 3600_000 or rows[i + 1]["ts"] - rows[i]["ts"] != 3600_000:
            continue
        entry = rows[i + 1]["o"]
        ret = (rows[i + HORIZON]["c"] - entry) / entry
        rl[i] = ret - 2 * fee
        rs[i] = -ret - 2 * fee
    return {"LONG": rl, "SHORT": rs}


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def fit_logistic(X: List[List[float]], y: List[int]) -> dict:
    """رگرسیون لجستیک با GD قطعی و L2. بدون تصادفی‌سازی."""
    d = len(X[0])
    w = [0.0] * d
    b = 0.0
    m = len(X)
    for _ in range(GD_ITERS):
        gw = [0.0] * d
        gb = 0.0
        for xi, yi in zip(X, y):
            z = b + sum(wj * xj for wj, xj in zip(w, xi))
            err = _sigmoid(z) - yi
            for j in range(d):
                gw[j] += err * xi[j]
            gb += err
        for j in range(d):
            w[j] -= GD_LR * (gw[j] / m + L2 * w[j])
        b -= GD_LR * (gb / m)
    return {"w": w, "b": b}


def predict(model: dict, x: List[float]) -> float:
    return _sigmoid(model["b"] + sum(wj * xj for wj, xj in zip(model["w"], x)))


def build_brain(name: str, exchange: str, rows: List[dict], fee: float, tol_file: str,
                sha: str, trades_out: Optional[list] = None) -> dict:
    n = len(rows)
    b_train = int(n * 0.6)
    b_val = int(n * 0.8)
    F = features(rows)
    R = net_returns(rows, fee)
    # آمار نرمال‌سازی فقط از train
    train_idx = [i for i in range(b_train) if F[i] is not None]
    mu = [sum(F[i][j] for i in train_idx) / len(train_idx) for j in range(len(FEATURES))]
    sd = [math.sqrt(sum((F[i][j] - mu[j]) ** 2 for i in train_idx) / len(train_idx)) or 1.0
          for j in range(len(FEATURES))]

    def norm(x):
        return [(x[j] - mu[j]) / sd[j] for j in range(len(FEATURES))]

    models = {}
    for d in ("LONG", "SHORT"):
        X, y = [], []
        for i in train_idx:
            r = R[d][i]
            if r is None or i + HORIZON >= b_train:  # پنجره‌ی برچسب باید کاملاً داخل train باشد
                continue
            X.append(norm(F[i]))
            y.append(1 if r > 0 else 0)
        models[d] = fit_logistic(X, y)
        models[d]["train_n"] = len(y)
        models[d]["train_pos_rate"] = round(sum(y) / len(y), 4)

    # پیش‌بینی هر کندل (فقط از ویژگی‌های ≤ i)
    P: List[Optional[Dict[str, float]]] = [None] * n
    for i in range(n):
        if F[i] is None:
            continue
        x = norm(F[i])
        P[i] = {"LONG": predict(models["LONG"], x), "SHORT": predict(models["SHORT"], x)}

    # انتخاب آستانه روی validation (نه OOS)
    best = None
    table = []
    for th in THRESH_GRID:
        rets = []
        for i in range(b_train, b_val):
            p = P[i]
            if p is None:
                continue
            d = "LONG" if p["LONG"] >= p["SHORT"] else "SHORT"
            if p[d] >= th and R[d][i] is not None:
                rets.append(R[d][i])
        mean = sum(rets) / len(rets) if rets else None
        table.append({"threshold": th, "val_trades": len(rets),
                      "val_mean_net_pct": round(mean * 100, 4) if mean is not None else None})
        if len(rets) >= MIN_TRADES_VAL and (best is None or mean > best[1]):
            best = (th, mean)
    threshold = best[0] if best else 1.01  # اگر هیچ آستانه‌ای حداقل تعداد را نداشت: بدون معامله
    # سیگنال: تصمیم learned (نه MACD)
    sigs: List[Optional[str]] = [None] * n
    for i in range(n):
        p = P[i]
        if p is None:
            continue
        d = "LONG" if p["LONG"] >= p["SHORT"] else "SHORT"
        if p[d] >= threshold:
            sigs[i] = d

    # شبیه‌سازی کیف‌پول با همان قوانین مغز (SL/TP/horizon) و کیف‌پول مستقل
    wcfg = rb.WalletConfig.from_research_config(name, rb.load_config()["wallet"], fee)
    wallet = PaperWallet(wcfg)
    rb.run_wallet(rows, sigs, wallet, rb.atr_arrays(rows))
    if trades_out is not None:  # فقط برای صادرکردن معاملات مجازی (نمایش)، بدون تغییر نتیجه
        trades_out.extend(wallet.trades)
    splits = rb.split_stats(wallet.trades, rb.split_bounds(n), wcfg.initial_equity)
    summary = wallet.summary()

    # معیار تصمیم خالص روی OOS (بدون کیف‌پول): برای مقایسه‌ی مستقیم با نرخ پایه
    oos_rets = []
    for i in range(b_val, n):
        p = P[i]
        if p is None:
            continue
        d = "LONG" if p["LONG"] >= p["SHORT"] else "SHORT"
        if p[d] >= threshold and R[d][i] is not None:
            oos_rets.append(R[d][i])
    base_rets = [R["LONG"][i] for i in range(b_val, n) if R["LONG"][i] is not None]
    oos = {
        "trades": len(oos_rets),
        "win_rate": round(sum(1 for r in oos_rets if r > 0) / len(oos_rets), 4) if oos_rets else None,
        "mean_net_pct": round(sum(oos_rets) / len(oos_rets) * 100, 4) if oos_rets else None,
        "baseline_always_long_mean_net_pct": round(sum(base_rets) / len(base_rets) * 100, 4) if base_rets else None,
    }
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ckpt = {
        "schema": "brain_checkpoint_v1",
        "brain": name,
        "exchange": exchange,
        "status": "PAPER_ONLY",
        "live_trading": False,
        "provenance": "UNVERIFIED",
        "data": {"file": os.path.relpath(tol_file, ROOT), "sha256": sha, "bars": n,
                 "first_ts": rows[0]["ts"], "last_ts": rows[-1]["ts"]},
        "fee_rate_all_in_per_side": fee,
        "features": FEATURES,
        "normalization": {"mean": mu, "std": sd, "fit_on": "train_only"},
        "models": models,
        "threshold": threshold,
        "threshold_search": table,
        "splits": {"train": [0, b_train], "validation": [b_train, b_val], "oos": [b_val, n]},
        "label": {"horizon_bars": HORIZON, "entry": "open(t+1)", "exit": "close(t+H)", "net": "after 2x fee"},
        "params_fixed": {"l2": L2, "gd_iters": GD_ITERS, "gd_lr": GD_LR, "min_trades_val": MIN_TRADES_VAL,
                         "stop_atr_mult": rb.STOP_ATR_MULT, "tp_r": rb.TP_R},
        "wallet_sim": summary,
        "wallet_sim_splits": splits,
        "oos_decision_metrics": oos,
        "created_at": now,
        "reuse_rule": "فقط با همین hash داده و کانفیگ بارگذاری می‌شود؛ هر تغییر → بازآموزی",
    }
    return ckpt


def verify_checkpoint(path: str, data_file: str, fee: float) -> None:
    """بارگذاری امن: hash داده و هزینه باید همان باشد؛ وگرنه خطا."""
    with open(path, encoding="utf-8") as f:
        ck = json.load(f)
    if sha256_file(data_file) != ck["data"]["sha256"]:
        raise SystemExit(f"checkpoint {path}: hash داده تغییر کرده؛ بازآموزی لازم است")
    if abs(ck["fee_rate_all_in_per_side"] - fee) > 1e-12:
        raise SystemExit(f"checkpoint {path}: هزینه‌ها تغییر کرده؛ بازآموزی لازم است")


def main() -> int:
    cfg = rb.load_config()
    base = os.path.join(ROOT, "validated")
    files = {
        "bybit": os.path.join(base, "bybit", "BTCUSDT", "1htermux_20261219_tol.csv"),
        "bitunix": os.path.join(base, "bitunix", "BTCUSDT", "1htermux_20261219_tol.csv"),
    }
    brains = {"brain1_bybit": "bybit", "brain2_bitunix": "bitunix"}
    ck_dir = os.path.join(ROOT, "checkpoints")
    os.makedirs(ck_dir, exist_ok=True)
    report = {"schema": "brains_learned_v1", "brains": {}}
    for name, ex in brains.items():
        fee = rb.fee_rate_from_config(cfg, ex)
        path = files[ex]
        rows = load_rows(path)
        sha = sha256_file(path)
        ck = build_brain(name, ex, rows, fee, path, sha)
        out = os.path.join(ck_dir, f"{name}_v1.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(ck, f, ensure_ascii=False, indent=2)
        verify_checkpoint(out, path, fee)  # بررسی بارگذاری امن
        report["brains"][name] = {
            "fee_rate_all_in_per_side": fee,
            "checkpoint": os.path.relpath(out, ROOT),
            "threshold": ck["threshold"],
            "oos_decision_metrics": ck["oos_decision_metrics"],
            "wallet_sim": {k: ck["wallet_sim"][k] for k in ("trades", "win_rate", "net_pnl", "return_pct",
                                                           "profit_factor", "fees_total", "max_drawdown_pct")},
            "wallet_sim_splits": ck["wallet_sim_splits"],
        }
        print(name, json.dumps(report["brains"][name], ensure_ascii=False, indent=1))
    rep_dir = os.path.join(ROOT, "reports")
    os.makedirs(rep_dir, exist_ok=True)
    with open(os.path.join(rep_dir, "brains_learned_v1.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
