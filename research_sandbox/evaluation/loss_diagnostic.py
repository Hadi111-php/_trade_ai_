"""فاز ۲A — تشخیص منشأ زیان (قابل‌اندازه‌گیری با داده‌ی موجود).

سؤال: زیان از کارمزد است یا از حرکت brut قیمت؟ و کدام خروج (SL/TP/زمان) بیشترین زیان را می‌سازد؟
این فایل فقط تشخیص می‌دهد؛ هیچ پارامتری را تغییر نمی‌دهد.
خروجی: reports/phase2a_loss_diagnostic_v1.json
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from evaluation import run_brains as rb  # noqa: E402
from evaluation import learn_brains as lb  # noqa: E402


def diagnose(name: str, exchange: str, cfg: dict) -> dict:
    path = os.path.join(ROOT, "validated", exchange, "BTCUSDT", "1htermux_20261219_tol.csv")
    rows = lb.load_rows(path)
    fee = rb.fee_rate_from_config(cfg, exchange)
    ck_path = os.path.join(ROOT, "checkpoints", f"{name}_v1.json")
    with open(ck_path, encoding="utf-8") as f:
        ck = json.load(f)
    # امضای داده باید همان checkpoint باشد؛ وگرنه تشخیص معتبر نیست
    lb.verify_checkpoint(ck_path, path, fee)
    learned = ck["wallet_sim"]
    macd = rb.PaperWallet(rb.WalletConfig.from_research_config(name, cfg["wallet"], fee))
    rb.run_wallet(rows, rb.macd_flip_signals(rows), macd, rb.atr_arrays(rows))
    m = macd.summary()
    out = {}
    for label, s in (("learned", learned), ("macd_fixed", m)):
        gross = s.get("gross_pnl_total")
        if gross is None:
            raise SystemExit("summary قدیمی است؛ اول evaluation/run_brains.py را اجرا کنید")
        trades = max(1, s["trades"])
        out[label] = {
            "trades": s["trades"],
            "gross_pnl": gross,                       # قبل از کارمزد
            "fees_total": s["fees_total"],
            "net_pnl": s["net_pnl"],                  # بعد از کارمزد
            "gross_per_trade": round(gross / trades, 6),
            "fees_per_trade": round(s["fees_total"] / trades, 6),
            "fees_to_gross_ratio": round(s["fees_total"] / gross, 4) if gross > 0 else None,
            "exit_reasons": s["exit_reasons"],
            "exit_reason_net": s["exit_reason_net"],
        }
    out["fee_rate_all_in_per_side"] = fee
    out["exchange"] = exchange
    return out


def main() -> int:
    cfg = rb.load_config()
    report = {
        "schema": "phase2a_loss_diagnostic_v1",
        "note": "تشخیص منشأ زیان؛ بدون تغییر پارامتر. گروه OOS جداگانه در فایل‌های قبلی است.",
        "brain1_bybit": diagnose("brain1_bybit", "bybit", cfg),
        "brain2_bitunix": diagnose("brain2_bitunix", "bitunix", cfg),
    }
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "phase2a_loss_diagnostic_v1.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    for b in ("brain1_bybit", "brain2_bitunix"):
        for lab in ("learned", "macd_fixed"):
            r = report[b][lab]
            print(b, lab, {k: r[k] for k in ("trades", "gross_pnl", "fees_total", "net_pnl",
                                             "gross_per_trade", "fees_per_trade", "fees_to_gross_ratio")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
