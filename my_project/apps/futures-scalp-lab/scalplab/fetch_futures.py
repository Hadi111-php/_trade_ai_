"""دریافت کندل «فیوچرز» عمومی از Bybit (v5، category=linear) و Bitunix (futures) با manifest.

- فقط endpoint فیوچرز؛ اسپات وجود ندارد.
- تایم‌فریم‌ها: 1m، 15m، 1h. Bybit v5 interval="1" (حداکثر limit=1000)؛ Bitunix interval="1m" (حداکثر limit=200)، هر دو طبق مستندات رسمی.
- فقط داده عمومی؛ کلید API لازم نیست و هیچ سفارشی ارسال نمی‌شود.
- هر درخواست با زمان دریافت ثبت می‌شود؛ کندل‌های هنوز بسته‌نشده کنار گذاشته می‌شوند.
- خطای صرافی (retCode/code غیر صفر) بی‌صدا نادیده گرفته نمی‌شود و FetchError می‌دهد.
- خروجی: پاسخ‌های خام (raw)، CSV کندل‌های بسته، و manifest با sha256.

اجرا (روی سیستم خودتان):
  python3 -m scalplab.fetch_futures --exchange all --symbol BTCUSDT --interval 1h \
      --start 2025-06-18T00:00:00Z --end 2026-12-17T23:00:00Z
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

BYBIT_BASE = "https://api.bybit.com/v5/market/kline"
BITUNIX_BASE = "https://fapi.bitunix.com/api/v1/futures/market/kline"
INTERVAL_MS = {"1m": 60_000, "15m": 15 * 60_000, "1h": 60 * 60_000}
BYBIT_INTERVAL = {"1m": "1", "15m": "15", "1h": "60"}  # Bybit v5 docs: 1,3,5,15,30,60,...
BYBIT_LIMIT = 1000
BITUNIX_LIMIT = 200
REQUEST_PAUSE_SEC = 0.3
TIMEOUT_SEC = 20
MAX_NET_RETRIES = 3
SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}USDT$")
EXCHANGES = ("bybit", "bitunix")

Getter = Callable[[str], dict]
Clock = Callable[[], int]


class FetchError(RuntimeError):
    """خطای دریافت یا اعتبارسنجی پاسخ صرافی."""


def now_ms() -> int:
    return int(time.time() * 1000)


def http_get_json(url: str) -> dict:
    """GET با retry فقط برای خطای شبکه؛ خطای HTTP و خطای JSON فوراً FetchError می‌دهد."""
    req = urllib.request.Request(url, headers={"User-Agent": "scalplab-fetch/1"})
    last: Optional[Exception] = None
    for attempt in range(1, MAX_NET_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
                raw = r.read().decode("utf-8")
            break
        except urllib.error.HTTPError as e:
            raise FetchError(f"HTTP {e.code} از {url}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(attempt * 2)
    else:
        raise FetchError(f"خطای شبکه پس از {MAX_NET_RETRIES} تلاش: {last}")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise FetchError(f"پاسخ JSON نیست از {url}") from e


def parse_iso_utc_ms(s: str) -> int:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"زمان باید منطقهٔ زمانی داشته باشد: {s}")
    ms = int(dt.astimezone(timezone.utc).timestamp() * 1000)
    return ms


def validate_symbol(symbol: str) -> str:
    if not SYMBOL_RE.match(symbol):
        raise ValueError(f"نماد فیوچرز USDT معتبر نیست: {symbol!r}")
    return symbol


def _candle(ts: int, o: str, h: str, l: str, c: str, v: str, to: str, source: str) -> dict:
    try:
        vals = [float(x) for x in (o, h, l, c, v, to)]
    except (TypeError, ValueError) as e:
        raise FetchError(f"{source}: مقدار عددی نامعتبر در کندل {ts}") from e
    return {"ts": ts, "o": vals[0], "h": vals[1], "l": vals[2], "c": vals[3],
            "v": vals[4], "turnover": vals[5]}


def _keep_closed(ts: int, interval_ms: int, fetched_at_ms: int) -> bool:
    """فقط کندلی که در لحظهٔ دریافت بسته شده."""
    return ts + interval_ms <= fetched_at_ms


def fetch_bybit(symbol: str, interval: str, start_ms: int, end_ms: int,
                get: Getter = http_get_json, clock: Clock = now_ms,
                pause: float = REQUEST_PAUSE_SEC) -> Tuple[List[dict], List[dict], List[str]]:
    """برمی‌گرداند: (pages، candles بسته، warnings). Bybit نزولی برمی‌گرداند."""
    H = INTERVAL_MS[interval]
    pages: List[dict] = []
    warnings: List[str] = []
    by_ts: Dict[int, dict] = {}
    cur_end = end_ms
    while True:
        s = max(start_ms, cur_end - (BYBIT_LIMIT - 1) * H)
        params = {"category": "linear", "symbol": symbol, "interval": BYBIT_INTERVAL[interval],
                  "start": s, "end": cur_end, "limit": BYBIT_LIMIT}
        url = f"{BYBIT_BASE}?{urllib.parse.urlencode(params)}"
        fetched = clock()
        body = get(url)
        pages.append({"request": url, "fetched_at_ms": fetched, "response": body})
        if body.get("retCode") != 0:
            raise FetchError(f"Bybit retCode={body.get('retCode')} msg={body.get('retMsg')}")
        res = body.get("result") or {}
        if res.get("category") != "linear" or res.get("symbol") != symbol:
            raise FetchError("Bybit: category/symbol پاسخ با درخواست همخوان نیست")
        rows = res.get("list") or []
        for r in rows:
            if len(r) < 7:
                raise FetchError("Bybit: ردیف کندل ناقص است")
            ts = int(r[0])
            if ts % H != 0:
                raise FetchError(f"Bybit: زمان کندل {ts} روی مرز {interval} نیست")
            if not (start_ms <= ts <= end_ms):
                continue
            if not _keep_closed(ts, H, fetched):
                warnings.append(f"Bybit: کندل در حال تشکیل {ts} کنار گذاشته شد")
                continue
            by_ts[ts] = _candle(ts, r[1], r[2], r[3], r[4], r[5], r[6], "Bybit")
        if s <= start_ms:
            break
        cur_end = s - H
        if pause:
            time.sleep(pause)
    return pages, [by_ts[k] for k in sorted(by_ts)], warnings


def fetch_bitunix(symbol: str, interval: str, start_ms: int, end_ms: int,
                  get: Getter = http_get_json, clock: Clock = now_ms,
                  pause: float = REQUEST_PAUSE_SEC) -> Tuple[List[dict], List[dict], List[str]]:
    """endTime برون‌مرزی است؛ برای گرفتن کندل end_ms، باید end_ms+H ارسال شود."""
    H = INTERVAL_MS[interval]
    pages: List[dict] = []
    warnings: List[str] = []
    by_ts: Dict[int, dict] = {}
    cur = end_ms + H
    while True:
        params = {"symbol": symbol, "interval": interval, "endTime": cur, "limit": BITUNIX_LIMIT}
        url = f"{BITUNIX_BASE}?{urllib.parse.urlencode(params)}"
        fetched = clock()
        body = get(url)
        pages.append({"request": url, "fetched_at_ms": fetched, "response": body})
        if body.get("code") != 0:
            raise FetchError(f"Bitunix code={body.get('code')} msg={body.get('msg')}")
        rows = body.get("data") or []
        if not rows:
            warnings.append(f"Bitunix: پاسخ خالی قبل از {cur}؛ تاریخچهٔ صرافی ممکن است کوتاه‌تر باشد")
            break
        oldest = None
        for r in rows:
            ts = int(r["time"])
            if ts % H != 0:
                raise FetchError(f"Bitunix: زمان کندل {ts} روی مرز {interval} نیست")
            oldest = ts if oldest is None else min(oldest, ts)
            if not (start_ms <= ts <= end_ms):
                continue
            if not _keep_closed(ts, H, fetched):
                warnings.append(f"Bitunix: کندل در حال تشکیل {ts} کنار گذاشته شد")
                continue
            by_ts[ts] = _candle(ts, r["open"], r["high"], r["low"], r["close"],
                                r["baseVol"], r["quoteVol"], "Bitunix")
        if oldest is None or oldest <= start_ms:
            break
        if oldest >= cur:
            raise FetchError("Bitunix: پیشرفت صفحه‌بندی متوقف شد (زمان تکراری)")
        cur = oldest
        if pause:
            time.sleep(pause)
    return pages, [by_ts[k] for k in sorted(by_ts)], warnings


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_outputs(exchange: str, symbol: str, interval: str, start_ms: int, end_ms: int,
                  pages: List[dict], candles: List[dict], warnings: List[str],
                  out_dir: str, fetched_at_iso: str) -> Dict[str, str]:
    """raw JSON، CSV کندل‌های بسته و manifest می‌نویسد. کندل صفر → خطا (نه فایل خالی بی‌صدا)."""
    if not candles:
        raise FetchError(f"{exchange}: هیچ کندل بسته‌ای در بازه پیدا نشد")
    raw_dir = os.path.join(out_dir, "raw", exchange)
    os.makedirs(raw_dir, exist_ok=True)
    base = f"{symbol}_{interval}_{start_ms}_{end_ms}"
    raw_path = os.path.join(raw_dir, f"{base}.json")
    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump({"exchange": exchange, "market_type": "futures", "symbol": symbol,
                   "interval": interval, "pages": pages}, f, ensure_ascii=False, indent=1)

    csv_path = os.path.join(out_dir, f"{exchange}_{symbol.lower()}_{interval}_closed_{start_ms}_{end_ms}.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume", "turnover"])
        for c in candles:
            w.writerow([c["ts"], c["o"], c["h"], c["l"], c["c"], c["v"], c["turnover"]])

    endpoint = BYBIT_BASE if exchange == "bybit" else BITUNIX_BASE
    manifest = {
        "exchange": exchange,
        "market_type": "futures",
        "symbol": symbol,
        "timeframe": interval,
        "endpoint": endpoint,
        "fetched_at": fetched_at_iso,
        "requested_start_ms": start_ms,
        "requested_end_ms": end_ms,
        "candles": len(candles),
        "first_ts": candles[0]["ts"],
        "last_ts": candles[-1]["ts"],
        "pages": len(pages),
        "raw_file": os.path.relpath(raw_path, out_dir),
        "raw_sha256": _sha256(raw_path),
        "sha256": _sha256(csv_path),
        "warnings": sorted(set(warnings))[:50],
        "note": "manifest توسط اجرای fetch_futures ساخته شده؛ منشأ = endpoint فیوچرز ثبت‌شده + hash.",
    }
    man_path = csv_path + ".manifest.json"
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return {"csv": csv_path, "manifest": man_path, "raw": raw_path}


def run(exchanges: List[str], symbol: str, interval: str, start_ms: int, end_ms: int,
        out_dir: str, get: Getter = http_get_json, clock: Clock = now_ms,
        pause: float = REQUEST_PAUSE_SEC) -> Dict[str, Dict[str, str]]:
    validate_symbol(symbol)
    if interval not in INTERVAL_MS:
        raise ValueError(f"interval پشتیبانی نمی‌شود: {interval}")
    if start_ms > end_ms:
        raise ValueError("start بعد از end است")
    result: Dict[str, Dict[str, str]] = {}
    for ex in exchanges:
        fetched_iso = datetime.now(timezone.utc).isoformat()
        if ex == "bybit":
            pages, candles, warn = fetch_bybit(symbol, interval, start_ms, end_ms, get, clock, pause)
        elif ex == "bitunix":
            pages, candles, warn = fetch_bitunix(symbol, interval, start_ms, end_ms, get, clock, pause)
        else:
            raise ValueError(f"صرافی مجاز نیست: {ex!r}")
        result[ex] = write_outputs(ex, symbol, interval, start_ms, end_ms, pages, candles,
                                   warn, out_dir, fetched_iso)
        print(f"[{ex}] کندل بسته: {len(candles)}  صفحه: {len(pages)}  -> {result[ex]['csv']}")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="دریافت کندل فیوچرز Bybit/Bitunix با manifest")
    p.add_argument("--exchange", default="all", choices=["all", *EXCHANGES])
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--interval", default="1h", choices=sorted(INTERVAL_MS))
    p.add_argument("--start", required=True, help="ISO UTC، مثل 2025-06-18T00:00:00Z")
    p.add_argument("--end", required=True, help="ISO UTC؛ زمان شروع آخرین کندل مورد نظر")
    p.add_argument("--out", default="data", help="پوشهٔ خروجی (پیش‌فرض data)")
    args = p.parse_args(argv)
    exchanges = list(EXCHANGES) if args.exchange == "all" else [args.exchange]
    try:
        run(exchanges, args.symbol, args.interval,
            parse_iso_utc_ms(args.start), parse_iso_utc_ms(args.end), args.out)
    except (FetchError, ValueError) as e:
        print(f"خطا: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
