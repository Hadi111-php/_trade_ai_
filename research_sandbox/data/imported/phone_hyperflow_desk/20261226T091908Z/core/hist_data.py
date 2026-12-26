"""دانلود دادهٔ تاریخی کندل از Hyperliquid و Bitunix — برای پیش‌آموزش مغزها.

- کندل‌های بستهٔ OHLCV با صفحه‌بندی محترمانه؛ از‌سرگیری‌پذیر (پنجره‌های روزانه).
- ذخیره در `data/history/history.sqlite3` (خارج از git — دادهٔ خام هرگز commit نمی‌شود).
- ورودی هر صرافی با callable تزریق می‌شود → تست بدون شبکه ممکن است.
- ⚠️ این ابزار باید روی دستگاهی اجرا شود که به api.hyperliquid.xyz و
  api.bitunix.com دسترسی دارد (مثلاً Termux)؛ دانلود = دادهٔ واقعی، نه ساختگی.

استفاده:
    python3 -m core.hist_data --status
    python3 -m core.hist_data --symbols BTC,ETH,SOL,DOGE --days 365 --interval 1m
"""
from __future__ import annotations

import argparse
import calendar
import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "history" / "history.sqlite3"
HL_INFO_URL = "https://api.hyperliquid.xyz/info"
DAY = 86_400.0


class HistoryStore:
    """انبارهٔ کندل‌های تاریخی — یکتایی (نماد، منبع، زمان)؛ تکرارِ درج بی‌ضرر است."""

    def __init__(self, db_path: Path | str = DEFAULT_DB) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS candles (
                    symbol TEXT NOT NULL, source TEXT NOT NULL, ts REAL NOT NULL,
                    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
                    close REAL NOT NULL, volume REAL NOT NULL DEFAULT 0,
                    quality TEXT NOT NULL DEFAULT 'OK', fetched_ts REAL NOT NULL,
                    PRIMARY KEY (symbol, source, ts)
                )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS hist_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
                    symbol TEXT, source TEXT, interval TEXT, note TEXT
                )"""
            )
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def ingest(self, symbol: str, source: str, rows: list[dict[str, Any]]) -> int:
        """درج با INSERT OR IGNORE — تکرارِ بازه‌ها هرگز ردیف تکراری نمی‌سازد."""
        now = time.time()
        inserted = 0
        with self._lock:
            for row in rows:
                ts = float(row.get("ts") or 0.0)
                if ts <= 0:
                    continue
                try:
                    cur = self._conn.execute(
                        "INSERT OR IGNORE INTO candles"
                        " (symbol, source, ts, open, high, low, close, volume, quality, fetched_ts)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            symbol.upper(), source, ts,
                            float(row.get("open") or 0.0), float(row.get("high") or 0.0),
                            float(row.get("low") or 0.0), float(row.get("close") or 0.0),
                            float(row.get("volume") or 0.0),
                            str(row.get("quality") or "OK"), now,
                        ),
                    )
                    inserted += int(cur.rowcount or 0)
                except sqlite3.Error:
                    continue
            self._conn.commit()
        return inserted

    def day_covered(self, symbol: str, source: str, day_start: float) -> bool:
        """اگر برای این روز قبلاً کندلی ثبت شده باشد، روز «انجام‌شده» است (از‌سرگیری)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM candles WHERE symbol=? AND source=? AND ts>=? AND ts<? LIMIT 1",
                (symbol.upper(), source, day_start, day_start + DAY),
            ).fetchone()
        return row is not None

    def count(self, symbol: str | None = None, source: str | None = None) -> int:
        query = "SELECT COUNT(*) AS n FROM candles WHERE 1=1"
        args: list[Any] = []
        if symbol:
            query += " AND symbol=?"
            args.append(symbol.upper())
        if source:
            query += " AND source=?"
            args.append(source)
        with self._lock:
            row = self._conn.execute(query, args).fetchone()
        return int(row["n"] if row else 0)

    def coverage(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT symbol, source, COUNT(*) AS n, MIN(ts) AS first_ts, MAX(ts) AS last_ts"
                " FROM candles GROUP BY symbol, source ORDER BY symbol, source"
            ).fetchall()
        return [dict(r) for r in rows]

    def load(self, symbol: str, source: str, start_ts: float = 0.0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, open, high, low, close, volume FROM candles"
                " WHERE symbol=? AND source=? AND ts>=? ORDER BY ts",
                (symbol.upper(), source, float(start_ts)),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_run(self, symbol: str, source: str, interval: str, note: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO hist_runs (ts, symbol, source, interval, note) VALUES (?,?,?,?,?)",
                (time.time(), symbol, source, interval, note),
            )
            self._conn.commit()


def day_windows(start_ts: float, end_ts: float) -> list[tuple[float, float]]:
    """بازه به پنجره‌های یک‌روزه — واحدِ از‌سرگیری و صفحه‌بندی."""
    first = float(start_ts) - float(start_ts) % DAY
    out: list[tuple[float, float]] = []
    cursor = first
    while cursor < end_ts:
        out.append((cursor, min(cursor + DAY, end_ts)))
        cursor += DAY
    return out


# ---- نرمال‌سازی ردیف‌های خام هر صرافی ----

def normalize_bitunix(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        ts = float(row.get("ts") or row.get("open_time") or row.get("t") or row.get("timestamp") or 0.0)
        if ts > 1e12:
            ts /= 1000.0
        out.append({
            "ts": ts, "open": row.get("open"), "high": row.get("high"),
            "low": row.get("low"), "close": row.get("close"),
            "volume": row.get("volume"), "quality": "OK",
        })
    return out


def normalize_hyperliquid(rows: list[Any]) -> list[dict[str, Any]]:
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        ts = float(row.get("t") or 0.0)
        if ts > 1e12:
            ts /= 1000.0
        out.append({
            "ts": ts, "open": row.get("o"), "high": row.get("h"),
            "low": row.get("l"), "close": row.get("c"),
            "volume": row.get("v"), "quality": "OK",
        })
    return out


# ---- دانلودرها (callable تزریق‌پذیر برای تست بدون شبکه) ----

def _retry_call(
    fn: Callable[[], Any], log: Callable[[str], None], label: str,
    tries: int = 4, base_wait: float = 5.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """تلاش مجدد با پشت‌صورتی نمایی — قطعی لحظه‌ای شبکه/VPN هرگز کل دانلود را نمی‌کشد."""
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except (ConnectionError, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            if attempt >= tries:
                raise
            wait = base_wait * (3 ** (attempt - 1))  # 5s, 15s, 45s
            log(f"  ⚠️ {label}: {type(exc).__name__} — تلاش {attempt}/{tries} پس از {wait:.0f}s")
            sleep_fn(wait)
    return None


def download_bitunix(
    feed: Any, store: HistoryStore, symbol: str, interval: str = "1m",
    days: int = 365, pace_sec: float = 0.35,
    sleep_fn: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> int:
    """دانلود از Bitunix با صفحه‌بندی رو به عقب (endTime) — از‌سرگیری روزانه + مقاوم به قطعی شبکه."""
    pair = f"{symbol.upper()}USDT" if not symbol.upper().endswith("USDT") else symbol.upper()
    end_ts = time.time()
    start_ts = end_ts - days * DAY
    total = 0
    failed_days: list[str] = []
    for day_start, day_end in day_windows(start_ts, end_ts):
        if store.day_covered(symbol, "bitunix", day_start):
            continue
        window_end = day_end
        rows: list[dict[str, Any]] = []
        day_label = time.strftime("%Y-%m-%d", time.gmtime(day_start))
        try:
            while window_end > day_start:
                batch = _retry_call(
                    lambda we=window_end: feed.kline(pair, interval, 200, end_time_ms=int(we * 1000)),
                    log, f"bitunix {pair} {day_label}", sleep_fn=sleep_fn,
                )
                batch = normalize_bitunix(batch or [])
                if not batch:
                    break
                rows.extend(batch)
                earliest = min(float(r["ts"]) for r in batch)
                if earliest >= window_end:  # پیشرفت نکرد — جلوی حلقهٔ بی‌نهایت
                    break
                window_end = earliest - 1.0
                sleep_fn(pace_sec)
        except (ConnectionError, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            # روز ناتمام می‌ماند؛ چون ردیفی ثبت نشده، اجرای بعدی همین روز را دوباره می‌گیرد
            failed_days.append(day_label)
            log(f"[bitunix {pair}] روز {day_label} ناتمام ماند ({type(exc).__name__}) — در اجرای بعدی تکرار می‌شود")
            continue
        kept = store.ingest(symbol, "bitunix", rows)
        total += kept
        log(f"[bitunix {pair}] روز {day_label}: {kept} کندل")
    store.record_run(symbol, "bitunix", interval, f"days={days}; failed_days={len(failed_days)}")
    if failed_days:
        log(f"⚠️ {len(failed_days)} روز ناتمام ماند (دوباره اجرا کنید تا تکمیل شوند): {failed_days[:5]} …")
    return total


def download_hyperliquid(
    post_info: Callable[[dict[str, Any]], Any], store: HistoryStore, symbol: str,
    interval: str = "1m", days: int = 365, pace_sec: float = 0.25,
    sleep_fn: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> int:
    """دانلود از Hyperliquid (candleSnapshot عمومی — بدون کلید) — از‌سرگیری روزانه."""
    end_ts = time.time()
    start_ts = end_ts - days * DAY
    total = 0
    for day_start, day_end in day_windows(start_ts, end_ts):
        if store.day_covered(symbol, "hyperliquid", day_start):
            continue
        payload = {
            "type": "candleSnapshot",
            "req": {
                "coin": symbol.upper(), "interval": interval,
                "startTime": int(day_start * 1000), "endTime": int(day_end * 1000),
            },
        }
        try:
            rows = normalize_hyperliquid(_retry_call(
                lambda: post_info(payload), log,
                f"hyperliquid {symbol} {time.strftime('%Y-%m-%d', time.gmtime(day_start))}",
                sleep_fn=sleep_fn,
            ))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, ConnectionError) as exc:
            log(f"[hyperliquid {symbol}] خطا در روز {time.strftime('%Y-%m-%d', time.gmtime(day_start))}: {exc} — در اجرای بعدی تکرار می‌شود")
            rows = []
        kept = store.ingest(symbol, "hyperliquid", rows)
        total += kept
        log(f"[hyperliquid {symbol}] روز {time.strftime('%Y-%m-%d', time.gmtime(day_start))}: {kept} کندل")
        sleep_fn(pace_sec)
    store.record_run(symbol, "hyperliquid", interval, f"days={days}")
    return total


def _to_ts(value: Any) -> float:
    """زمان: ثانیه/میلی‌ثانیه/تاریخ — به ثانیه."""
    if value is None or value == "":
        return 0.0
    s = str(value).strip()
    try:
        ts = float(s)
        return ts / 1000.0 if ts > 1e12 else ts
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return float(calendar.timegm(time.strptime(s[:19], fmt)))
        except ValueError:
            continue
    return 0.0


def parse_import_file(path: Path, symbol_hint: str | None = None) -> tuple[str, list[dict[str, Any]], str]:
    """خواندن فایل کندل موجود (CSV یا JSON) با تشخیص خودکار ستون‌ها.

    - زمان: ثانیه/میلی‌ثانیه/رشتهٔ تاریخ · ستون‌ها: با نام یا ترتیبی (t,o,h,l,c[,v])
    - نماد: از ستون، یا نام فایل (BTCUSDT_1h.csv → BTC)، یا symbol_hint
    - خروجی: (نماد، ردیف‌های مرتب، برچسبِ فاصلهٔ کندل مثل 1m/1h) — فایل مبدأ فقط خوانده می‌شود
    """
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        raise ValueError(f"فایل خالی است: {path}")
    raw_rows: list[dict[str, Any]] = []

    if text[0] in "[{":
        import json as _json
        data = _json.loads(text)
        items = data if isinstance(data, list) else data.get("candles") or data.get("data") or [data]
        for item in items:
            if isinstance(item, dict):
                raw_rows.append(item)
    else:
        lines = [line for line in text.splitlines() if line.strip()]
        delim = max((",", ";", "\t"), key=lambda d: lines[0].count(d))
        first = [c.strip().strip('"') for c in lines[0].split(delim)]
        # سطرِ داده = سلول اول قابل‌تبدیل به زمان/عدد؛ وگرنه اگر نام ستون داشت = هدر
        try:
            float(first[0])
            has_header = False
        except ValueError:
            has_header = _to_ts(first[0]) <= 0
        if has_header:
            aliases = {
                "ts": ("ts", "time", "timestamp", "date", "datetime", "open_time", "opentime"),
                "open": ("open", "o"), "high": ("high", "h"), "low": ("low", "l"),
                "close": ("close", "c", "price"), "volume": ("volume", "vol", "v"),
                "symbol": ("symbol", "pair", "coin"),
            }
            names = [c.lower() for c in first]
            header_map: dict[str, int] = {}
            for key, keys in aliases.items():
                for i, name in enumerate(names):
                    if name in keys:
                        header_map[key] = i
                        break
            body = lines[1:]
        else:
            header_map = {"ts": 0, "open": 1, "high": 2, "low": 3, "close": 4}
            if len(first) >= 6:
                header_map["volume"] = 5
            if len(first) >= 7:
                header_map["symbol"] = 6
            body = lines
        if "ts" not in header_map or "close" not in header_map:
            raise ValueError(f"ستون زمان/قیمت پیدا نشد — سطر اول: {lines[0][:120]}")
        for line in body:
            cells = [c.strip().strip('"') for c in line.split(delim)]
            if len(cells) <= header_map["ts"]:
                continue

            def _cell(key: str) -> Any:
                idx = header_map.get(key)
                return cells[idx] if idx is not None and idx < len(cells) else None

            raw_rows.append({
                "ts": _to_ts(_cell("ts")), "open": _cell("open"), "high": _cell("high"),
                "low": _cell("low"), "close": _cell("close"), "volume": _cell("volume"),
                "symbol": _cell("symbol"),
            })

    symbol = (symbol_hint or "").upper().strip()
    if not symbol:
        for row in raw_rows:
            if row.get("symbol"):
                symbol = str(row["symbol"]).upper().replace("USDT", "").replace("-", "").strip()
                break
    if not symbol:
        stem = path.stem.upper()
        for base in ("BTC", "ETH", "SOL", "DOGE", "XRP", "ADA", "AVAX", "LINK", "BNB"):
            if base in stem:
                symbol = base
                break
    if not symbol:
        raise ValueError(f"نماد تشخیص داده نشد — بدهید: --import-symbol BTC (فایل: {path.name})")

    rows = normalize_bitunix(raw_rows)
    rows = [r for r in rows if r["ts"] > 0 and r.get("close") is not None]
    rows.sort(key=lambda r: r["ts"])
    gaps = [rows[i + 1]["ts"] - rows[i]["ts"] for i in range(min(50, len(rows) - 1))]
    gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    label = {60: "1m", 300: "5m", 900: "15m", 1800: "30m", 3600: "1h",
             14400: "4h", 86400: "1d"}.get(int(gap), f"{gap:.0f}s")
    return symbol, rows, label


def import_files(
    store: HistoryStore, paths: list[Path], source: str,
    symbol_hint: str | None = None,
    log: Callable[[str], None] = print,
) -> int:
    """وارد کردن فایل‌های کندل موجود به انباره — فایل مبدأ هرگز تغییر نمی‌کند (فقط خواندن)."""
    total = 0
    for path in paths:
        symbol, rows, label = parse_import_file(path, symbol_hint)
        kept = store.ingest(symbol, source, rows)
        total += kept
        store.record_run(symbol, source, label, note=f"import:{path.name}")
        log(f"✓ {path.name} → {symbol} × {source}: {kept} کندل جدید ({len(rows)} ردیف، فاصلهٔ {label})")
    return total


def make_hyperliquid_poster(timeout: float = 20.0) -> Callable[[dict[str, Any]], Any]:
    """callable واقعی POST به /info هایپرلیکویید (بدون کلید)."""

    def post(payload: dict[str, Any]) -> Any:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            HL_INFO_URL, data=data,
            headers={"Content-Type": "application/json", "User-Agent": "hyperflow-hist/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    return post


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="دانلود دادهٔ تاریخی کندل (Hyperliquid + Bitunix)")
    parser.add_argument("--symbols", default="BTC,ETH,SOL,DOGE")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--interval", default="1m")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--sources", default="bitunix,hyperliquid")
    parser.add_argument("--pace", type=float, default=0.35, help="مکث بین درخواست‌ها (ثانیه)")
    parser.add_argument("--import-file", default="",
                        help="فایل(های) کندل موجود (CSV/JSON، جداشده با کاما) — وارد انباره می‌شود")
    parser.add_argument("--import-source", default="bitunix_import",
                        help="برچسب منبع برای داده‌های واردشده (مثلاً bitunix_1h)")
    parser.add_argument("--import-symbol", default="",
                        help="نماد فایل واردشده وقتی از نام فایل/ستون تشخیص داده نمی‌شود")
    parser.add_argument("--status", action="store_true", help="فقط وضعیت پوشش داده را نشان بده")
    args = parser.parse_args(argv)

    store = HistoryStore(args.db)
    try:
        if args.import_file:
            paths = [Path(s.strip()) for s in args.import_file.split(",") if s.strip()]
            print(f"وارد کردن {len(paths)} فایل با برچسب «{args.import_source}» …")
            n = import_files(store, paths, args.import_source,
                             symbol_hint=args.import_symbol or None)
            print(f"✓ {n} کندل وارد شد. وضعیت: python3 -m core.hist_data --status")
            return 0
        if args.status:
            rows = store.coverage()
            if not rows:
                print("هنوز داده‌ای نیست. اجرا کنید:")
                print(f"  python3 -m core.hist_data --symbols {args.symbols} --days {args.days}")
            for row in rows:
                first = time.strftime("%Y-%m-%d", time.gmtime(row["first_ts"] or 0))
                last = time.strftime("%Y-%m-%d", time.gmtime(row["last_ts"] or 0))
                print(f"{row['symbol']:>6} × {row['source']:<12}: {row['n']:>7} کندل ({first} → {last})")
            return 0

        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        sources = [s.strip().lower() for s in args.sources.split(",") if s.strip()]
        print(f"دانلود {len(symbols)} نماد × {len(sources)} منبع × {args.days} روز @ {args.interval} …")
        for symbol in symbols:
            if "bitunix" in sources:
                from .bitunix_feed import BitunixPublicFeed
                feed = BitunixPublicFeed()
                n = download_bitunix(feed, store, symbol, args.interval, args.days, args.pace)
                print(f"✓ bitunix {symbol}: {n} کندل جدید")
            if "hyperliquid" in sources:
                n = download_hyperliquid(
                    make_hyperliquid_poster(), store, symbol, args.interval, args.days, args.pace,
                )
                print(f"✓ hyperliquid {symbol}: {n} کندل جدید")
        print("پایان. وضعیت: python3 -m core.hist_data --status")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
