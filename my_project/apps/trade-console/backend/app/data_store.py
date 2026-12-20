"""دسترسی فقط‌خواندنی به داده‌ی واقعی validated + manifest. هیچ داده‌ی ساختگی تولید نمی‌شود."""
from __future__ import annotations

import csv
import json
import os

from . import config_store

ALLOWED_EXCHANGES = {"bybit", "bitunix"}
ALLOWED_SYMBOLS = {"BTCUSDT", "ETHUSDT"}
ALLOWED_INTERVALS = {"1h"}  # 1m و 15m پس از ingest و تأیید اضافه می‌شوند


def research_root() -> str:
    s = config_store.load()
    root = os.path.normpath(os.path.join(config_store.ROOT, s["data"]["research_root"]))
    if not os.path.isdir(root):
        raise FileNotFoundError(f"ریشهٔ داده پیدا نشد: {root}")
    return root


def _validated_dir(exchange: str, symbol: str) -> str:
    if exchange not in ALLOWED_EXCHANGES or symbol not in ALLOWED_SYMBOLS:
        raise ValueError("صرافی یا نماد مجاز نیست")
    return os.path.join(research_root(), "validated", exchange, symbol)


def list_datasets() -> list[dict]:
    out = []
    for ex in sorted(ALLOWED_EXCHANGES):
        for sym in sorted(ALLOWED_SYMBOLS):
            d = os.path.join(research_root(), "validated", ex, sym)
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if not fn.endswith(".manifest.json"):
                    continue
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    m = json.load(f)
                out.append({
                    "exchange": ex, "symbol": sym, "file": m.get("validated_file"),
                    "provenance": m.get("provenance"), "rows_accepted": m.get("rows_accepted"),
                    "rows_rejected": m.get("rows_rejected"), "first_iso": m.get("first_iso"),
                    "last_iso": m.get("last_iso"), "gap_count": m.get("gap_count"),
                    "sha256": m.get("validated_sha256"),
                })
    return out


def _pick_file(exchange: str, symbol: str, interval: str) -> tuple[str, str]:
    if interval not in ALLOWED_INTERVALS:
        raise ValueError("تایم‌فریم مجاز نیست")
    d = _validated_dir(exchange, symbol)
    # ترجیح: نسخهٔ Termux با tolerance (همان فایلی که مغزها روی آن آموزش دیده‌اند)
    for name in ("1htermux_20261219_tol.csv", "1htermux_20261219.csv"):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p, os.path.relpath(p, research_root())
    raise FileNotFoundError(f"داده‌ی validated برای {exchange}/{symbol}/{interval} پیدا نشد")


def candles(exchange: str, symbol: str, interval: str, start_ms: int | None = None,
            end_ms: int | None = None, limit: int | None = None) -> dict:
    path, rel = _pick_file(exchange, symbol, interval)
    max_n = config_store.load()["data"]["chart_max_candles"]
    limit = min(limit or max_n, max_n)
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = int(float(r.get("timestamp_ms") or r.get("timestamp")))
            if start_ms is not None and ts < start_ms:
                continue
            if end_ms is not None and ts > end_ms:
                continue
            rows.append({"time": ts // 1000, "open": float(r["open"]), "high": float(r["high"]),
                         "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])})
    rows = rows[-limit:]  # جدیدترین‌ها
    prov = None
    man = path[:-len(".csv")] + ".manifest.json"  # مثل 1htermux_20261219_tol.manifest.json
    if os.path.exists(man):
        with open(man, encoding="utf-8") as f:
            prov = json.load(f).get("provenance")
    return {"exchange": exchange, "symbol": symbol, "interval": interval, "file": rel,
            "provenance": prov or "UNKNOWN", "count": len(rows), "candles": rows}
