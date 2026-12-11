"""منابع داده: synthetic (برای اعتبارسنجی در هر محیطی)، csv (بازپخش واقعی)، binance (زنده روی PC)."""
from __future__ import annotations

import csv as _csv
import json
import math
import random
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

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


def synthetic_candles(cfg: LabConfig, seed: int) -> List[Candle]:
    """دادهٔ مصنوعی با رژیم‌های متغیر (روند / بازگشت به میانگین / رنج) + جهش.

    فقط برای اعتبارسنجی مکانیزم؛ به‌هیچ‌وجه نمایندهٔ بازار واقعی نیست.
    """
    rng = random.Random(seed)
    n = cfg.candles
    price = 30000.0 + rng.uniform(-2000, 2000)
    ts0 = 1_700_000_000_000
    step_ms = 60_000
    candles: List[Candle] = []

    regime = "chop"
    drift = 0.0
    mr = 0.0
    anchor = price
    remain = 0
    base_vol = 0.0006

    for i in range(n):
        if remain <= 0:
            regime = rng.choice(["trend", "trend", "meanrev", "chop", "chop"])
            remain = rng.randint(80, 300)
            anchor = price
            if regime == "trend":
                drift = rng.choice([-1, 1]) * rng.uniform(0.00004, 0.0002)
                mr = 0.0
            elif regime == "meanrev":
                drift = 0.0
                mr = rng.uniform(0.05, 0.15)
            else:
                drift = 0.0
                mr = 0.0
        remain -= 1

        vol = base_vol * rng.uniform(0.6, 1.8)
        shock = 0.0
        if rng.random() < 0.01:                      # جهش خبری
            shock = rng.gauss(0, 8 * vol)
        ret = drift + rng.gauss(0, vol) + shock
        if regime == "meanrev":                      # کشش به سمت لنگر
            ret -= mr * (price - anchor) / price

        o = price
        c = price * math.exp(ret)
        hi = max(o, c) * (1 + abs(rng.gauss(0, vol)) * 0.5)
        lo = min(o, c) * (1 - abs(rng.gauss(0, vol)) * 0.5)
        v = rng.uniform(50, 200) * (1 + 10 * abs(ret) / vol if vol else 1)
        candles.append(Candle(ts0 + i * step_ms, round(o, 2), round(hi, 2),
                              round(lo, 2), round(c, 2), round(v, 2)))
        price = c
    return candles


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


def binance_candles(cfg: LabConfig) -> List[Candle]:
    """کندل‌های زندهٔ Binance (فقط روی PC با اینترنت). خطا شفاف گزارش می‌شود."""
    url = f"{cfg.binance_url}?symbol={cfg.symbol}&interval={cfg.timeframe}&limit={cfg.candles}"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            raw = json.load(resp)
    except Exception as e:  # pragma: no cover - وابسته به شبکه
        raise RuntimeError(
            f"دسترسی به Binance ممکن نشد ({e}). "
            f"این حالت فقط روی PC با اینترنت کار می‌کند؛ برای آزمایش بدون شبکه از "
            f"--data synthetic یا --data csv استفاده کن.") from e
    return [Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]),
                   float(r[4]), float(r[5])) for r in raw]


def _bybit_interval(cfg: LabConfig) -> str:
    """Convert friendly timeframes (15m, 1h) into Bybit V5 intervals."""
    tf = cfg.timeframe.strip().lower()
    if tf.endswith("m") and tf[:-1].isdigit():
        return tf[:-1]
    if tf.endswith("h") and tf[:-1].isdigit():
        return str(int(tf[:-1]) * 60)
    if tf.endswith("d") and tf[:-1].isdigit():
        return "D" if tf[:-1] == "1" else str(int(tf[:-1]) * 1440)
    if tf in ("w", "1w"):
        return "W"
    if tf in ("mo", "1mo", "1mth", "month"):
        return "M"
    if tf.isdigit():
        return tf
    raise ValueError(f"تایم‌فریم Bybit پشتیبانی نمی‌شود: {cfg.timeframe}")


def _write_candles_csv(candles: List[Candle], output_path: str) -> str:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = _csv.writer(f)
        writer.writerow(("ts", "open", "high", "low", "close", "volume"))
        for candle in candles:
            writer.writerow((candle.ts, candle.o, candle.h, candle.l,
                             candle.c, candle.v))
    return str(path)


def fetch_bybit(cfg: LabConfig, count: Optional[int] = None,
                output_path: Optional[str] = None, opener=None,
                page_size: int = 1000) -> List[Candle]:
    """Download chronological Bybit V5 klines using backward pagination.

    Public endpoint, no API key. Bybit returns newest-first pages of at most
    1000 rows; `end` walks the cursor backwards without overlaps.
    """
    target = int(count if count is not None else cfg.candles)
    if target <= 0:
        raise ValueError("تعداد کندل باید مثبت باشد")
    if not 1 <= page_size <= 1000:
        raise ValueError("اندازهٔ صفحه باید بین 1 تا 1000 باشد")
    interval = _bybit_interval(cfg)
    open_url = opener or urllib.request.urlopen
    by_ts = {}
    end_ms = None
    pages = 0
    while len(by_ts) < target:
        page_limit = min(page_size, target - len(by_ts))
        query = {"category": cfg.bybit_category, "symbol": cfg.symbol,
                 "interval": interval, "limit": page_limit}
        if end_ms is not None:
            query["end"] = end_ms
        url = cfg.bybit_url + "?" + urllib.parse.urlencode(query)
        try:
            with open_url(url, timeout=10) as resp:
                raw = json.load(resp)
        except Exception as exc:
            raise RuntimeError(
                f"دانلود Bybit ناموفق شد؛ صفحهٔ {pages + 1}، timeout=10s: {exc}") from exc
        if raw.get("retCode") != 0:
            raise RuntimeError(f"خطای Bybit API: {raw.get('retCode')} {raw.get('retMsg')}")
        rows = raw.get("result", {}).get("list", [])
        if not rows:
            break
        timestamps = []
        for row in rows:
            candle = Candle(int(row[0]), float(row[1]), float(row[2]),
                            float(row[3]), float(row[4]), float(row[5]))
            by_ts[candle.ts] = candle
            timestamps.append(candle.ts)
        pages += 1
        oldest = min(timestamps)
        print(f"Bybit download: {min(len(by_ts), target)}/{target} candles "
              f"({pages} page(s); oldest ts={oldest})", flush=True)
        if len(rows) < page_limit or end_ms is not None and oldest >= end_ms:
            # A short page means the exchange has no more older records.
            if len(by_ts) < target:
                break
        end_ms = oldest - 1

    candles = sorted(by_ts.values(), key=lambda candle: candle.ts)[-target:]
    if len(candles) < target:
        raise RuntimeError(f"Bybit فقط {len(candles)} از {target} کندل در دسترس داشت")
    if output_path:
        saved = _write_candles_csv(candles, output_path)
        print(f"Saved {len(candles)} Bybit candles to {saved}", flush=True)
    return candles


def bybit_candles(cfg: LabConfig) -> List[Candle]:
    """Fetch requested chronological candles from public Bybit V5 API."""
    return fetch_bybit(cfg, count=cfg.candles)


def bybit_last_closed(cfg: LabConfig):
    """آخر کندلِ بستهٔ Bybit (برای حالت auto)."""
    url = (f"{cfg.bybit_url}?category={cfg.bybit_category}&symbol={cfg.symbol}"
           f"&interval={_bybit_interval(cfg)}&limit=3")
    with urllib.request.urlopen(url, timeout=10) as resp:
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
    if cfg.data_mode == "binance":
        return binance_candles(cfg)
    if cfg.data_mode == "bybit":
        return bybit_candles(cfg)
    return synthetic_candles(cfg, seed)
