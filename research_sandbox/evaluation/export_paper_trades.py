"""صادرکردن معاملات مجازی (paper) مغزهای یادگرفته‌شده برای نمایش در کنسول.

فقط بازتولید همان شبیه‌سازی deterministic؛ checkpoint ها دست‌نخورده می‌مانند.
خروجی: reports/paper_trades_<brain>_v1.json  (PAPER — مجازی، نه معامله‌ی واقعی)
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from evaluation import learn_brains as lb  # noqa: E402
from evaluation import run_brains as rb  # noqa: E402

FILES = {"brain1_bybit": ("bybit", "validated/bybit/BTCUSDT/1htermux_20261219_tol.csv"),
         "brain2_bitunix": ("bitunix", "validated/bitunix/BTCUSDT/1htermux_20261219_tol.csv")}


def main() -> int:
    cfg = rb.load_config()
    for name, (ex, rel) in FILES.items():
        path = os.path.join(ROOT, rel)
        rows = lb.load_rows(path)
        fee = rb.fee_rate_from_config(cfg, ex)
        sha = lb.sha256_file(path)
        trades: list = []
        ck = lb.build_brain(name, ex, rows, fee, path, sha, trades_out=trades)
        ck_path = os.path.join(ROOT, "checkpoints", f"{name}_v1.json")
        with open(ck_path, encoding="utf-8") as f:
            saved = json.load(f)
        if saved["data"]["sha256"] != sha or abs(saved["threshold"] - ck["threshold"]) > 1e-12:
            raise SystemExit(f"{name}: بازتولید با checkpoint ذخیره‌شده هم‌خوان نیست؛ صادر نمی‌شود")
        out = {
            "schema": "paper_trades_v1", "brain": name, "exchange": ex, "mode": "PAPER",
            "virtual": True, "live_trading": False, "provenance": "UNVERIFIED",
            "data_file": rel, "data_sha256": sha, "checkpoint": f"checkpoints/{name}_v1.json",
            "trades": [{"side": t.side, "entry_ts": t.entry_ts, "exit_ts": t.exit_ts,
                        "entry_price": t.entry_price, "exit_price": t.exit_price, "qty": t.qty,
                        "gross_pnl": round(t.gross_pnl, 6), "fees": round(t.fees, 6),
                        "net_pnl": round(t.net_pnl, 6), "reason": t.reason} for t in trades],
        }
        dst = os.path.join(ROOT, "reports", f"paper_trades_{name}_v1.json")
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        print(name, "trades:", len(trades), "->", os.path.relpath(dst, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
