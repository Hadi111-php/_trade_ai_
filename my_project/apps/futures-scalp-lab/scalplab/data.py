"""منابع داده واقعی فقط: csv (بازپخش فایل واقعی) و bybit (کندل عمومی Bybit v5 linear).

هیچ داده‌ی ساختگی یا تصادفی در این مودول نیست (synthetic و Binance حذف شده‌اند).
"""
from __future__ import annotations

import csv as _csv
import json
import math
import random
import urllib.request
from dataclasses import dataclass
from typing import List

from .config import LabConfig


@dataclass
class Candle:
    ts: int
    o: float
    h: float
    l: float
    c: float
    v: float

    def to_dict(self):
        return {"ts": self.ts, "o": self.o, "h": self.h, "l": self.l,
                "c": self.c, "v": self.v}


def csv_candles(cfg: LabConfig) -> List[Candle]:
    """فایل CSV با ستون‌های ts,open,high,low,close,volume (هدر اختیاری).

    header‌های timestamp/time/vol نیز recognition می‌شوند.
    """
    candles: List[Candle] = []
    with open(cfg.csv_path, newline="", encoding="utf-8") as f:
        rows = list(_csv.reader(f))
    if not rows:
        return candles
    start = 0
    first = [c.strip().lower() for c in rows[0]]
    if any(h in ("ts", "timestamp", "open", "time") for h in first):
        idx: dict = {}
        for i, h in enumerate(first):
            key = "ts" if h in ("ts", "timestamp", "time") else ("volume" if h in ("vol", "volume") else h)
            if key not in idx:
                idx[key] = i
        start = 1
    else:
        idx = {"ts": 0, "open": 1, "high": 2, "low": 3, "close": 4, "volume": 5}
    for r in rows[start:]:
        if not r or len(r) < 5:
            continue
        candles.append(Candle(
            int(float(r[idx["ts"]])), float(r[idx["open"]]), float(r[idx["high"]]),
            float(r[idx["low"]]), float(r[idx["close"]]),
            float(r[idx["volume"]] if "volume" in idx and len(r) > idx["volume"] else 0.0)))
    return candles


def _bybit_interval(cfg: LabConfig) -> str:
    return cfg.timeframe.replace("m", "") or "1"


def bybit_candles(cfg: LabConfig) -> List[Candle]:
    """کندل‌های زندهٔ Bybit (v5, عمومی، بدون کلید). جدیدترین اول → برعکس می‌کنیم."""
    url = (f"{cfg.bybit_url}?category={cfg.bybit_category}&symbol={cfg.symbol}"
           f"&interval={_bybit_interval(cfg)}&limit={cfg.candles}")
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            raw = json.load(resp)
        rows = raw["result"]["list"]
    except Exception as e:  # pragma: no cover - وابسته به شبکه
        raise RuntimeError(
            f"دسترسی به Bybit ممکن نشد ({e}). فقط روی PC با اینترنت؛ "
            f"برای بدون شبکه از --data csv استفاده کن.") from e
    out = [Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]),
                  float(r[4]), float(r[5])) for r in rows]
    out.reverse()
    return out


def bybit_last_closed(cfg: LabConfig):
    """آخر کندلِ بستهٔ Bybit (برای حالت auto)."""
    url = (f"{cfg.bybit_url}?category={cfg.bybit_category}&symbol={cfg.symbol}"
           f"&interval={_bybit_interval(cfg)}&limit=3")
    with urllib.request.urlopen(url, timeout=15) as resp:
        raw = json.load(resp)
    rows = raw["result"]["list"]
    if len(rows) < 2:
        return None
    r = rows[-2]   # جدیدترین اول → اندیس -2 کندل بسته است
    return Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]),
                  float(r[4]), float(r[5]))


def load_candles(cfg: LabConfig, seed: int) -> List[Candle]:
    if cfg.data_mode == "csv":
        return csv_candles(cfg)
    if cfg.data_mode == "bybit":
        return bybit_candles(cfg)
    raise ValueError(f"data_mode نامعتبر: {cfg.data_mode!r} — فقط csv یا bybit مجاز است")
