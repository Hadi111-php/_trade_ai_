#!/usr/bin/env python3
"""دانلود قابل‌ادامه‌ی کندل ۱ساعته‌ی فیوچرز (فقط داده‌ی عمومی، بدون کلید API) در تکه‌های ۳ماهه.

- تایم‌فریم: 1m، 15m یا 1h (پیش‌فرض 1h؛ برای یک دقیقه: --interval 1m).
- خروجی مستقیم روی حافظه‌ی گوشی: Download/TradeAI_Data/<پوشه‌ی اجرا>/
- هر تکه (۳ ماه) جداگانه ذخیره می‌شود + raw JSON + manifest با sha256.
- state.json وضعیت هر تکه را نگه می‌دارد. اگر قطع شد، دوباره همان دستور را بزنید؛
  تکه‌های DONE دوباره دانلود نمی‌شوند و از جای قطع ادامه می‌یابد.
- هیچ کندلی حدس زده یا پر نمی‌شود. شکاف‌ها در gap_report.json ثبت می‌شوند.
- خطای صرافی یا شبکه بی‌صدا رد نمی‌شود: پس از ۳ تلاش، اجرا با خطای مشخص متوقف می‌شود.

استفاده (در پوشهٔ ریشهٔ مخزن، بعد از git pull):
  python3 my_project/apps/futures-scalp-lab/scripts/termux_chunked_download.py --exchange bybit
  python3 my_project/apps/futures-scalp-lab/scripts/termux_chunked_download.py --exchange bitunix
  برای یک دقیقه: همان دستورها با --interval 1m (حجم: حدود ۷۹۰ هزار کندل در هر صرافی؛ مدت: چند ساعت)
پیش‌نیاز یک‌بار: termux-setup-storage  (تا پوشهٔ Download قابل نوشتن شود)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
if APP not in sys.path:
    sys.path.insert(0, APP)

from scalplab import fetch_futures as ff  # noqa: E402

DEFAULT_START = "2025-06-18T00:00:00Z"
DEFAULT_END = "2026-12-17T23:00:00Z"
DEFAULT_OUT = os.path.join(os.path.expanduser("~"), "storage", "downloads", "TradeAI_Data")
CHUNK_TRY = 3


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _add_months(ms: int, months: int) -> int:
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)


def make_chunks(start_ms: int, end_ms: int, interval_ms: int, months: int) -> List[Tuple[int, int]]:
    """تکه‌ها بدون همپوشانی و بدون فاصله: هر تکه از ابتدای خودش تا قبل از شروع تکهٔ بعد."""
    out: List[Tuple[int, int]] = []
    s = start_ms
    while s <= end_ms:
        nxt = min(_add_months(s, months), end_ms + interval_ms)
        e = min(nxt - interval_ms, end_ms)
        out.append((s, e))
        s = nxt
    return out


def find_gaps(ts_sorted: List[int], s_ms: int, e_ms: int, H: int) -> List[dict]:
    """شکاف‌ها در بازهٔ [s_ms, e_ms] (شامل ابتدا و انتها)."""
    gaps: List[dict] = []
    prev = s_ms - H
    for t in ts_sorted:
        if t - prev > H:
            gaps.append({"from": _iso(prev + H), "to": _iso(t - H), "missing_bars": (t - prev) // H - 1})
        prev = t
    if e_ms - prev >= H:
        gaps.append({"from": _iso(prev + H), "to": _iso(e_ms), "missing_bars": (e_ms - prev) // H})
    return gaps


Getter = Callable[[str], dict]
Clock = Callable[[], int]


def fetch_chunk(exchange: str, symbol: str, interval: str, s: int, e: int,
                get: Optional[Getter], clock: Optional[Clock], pause: float):
    fn = ff.fetch_bybit if exchange == "bybit" else ff.fetch_bitunix
    kw = {"pause": pause}
    if get is not None:
        kw["get"] = get
    if clock is not None:
        kw["clock"] = clock
    last: Optional[Exception] = None
    for attempt in range(1, CHUNK_TRY + 1):
        try:
            return fn(symbol, interval, s, e, **kw)
        except Exception as err:  # خطا را پنهان نمی‌کنیم؛ بعد از تلاش‌ها دوباره بالا می‌آید
            last = err
            print(f"  تلاش {attempt}/{CHUNK_TRY} ناموفق: {err}", file=sys.stderr)
            time.sleep(5 * attempt)
    raise RuntimeError(f"{exchange} تکه {_iso(s)}..{_iso(e)} پس از {CHUNK_TRY} تلاش: {last}")


def load_state(path: str) -> dict:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"schema": "chunked_download_state_v1", "chunks": {}}


def save_state(path: str, st: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)  # نوشتن اتمیک: قطع وسط کار state خراب نمی‌کند


def run(exchange: str, symbol: str, interval: str, start_ms: int, end_ms: int, run_dir: str,
        months: int = 3, get: Optional[Getter] = None, clock: Optional[Clock] = None,
        pause: float = ff.REQUEST_PAUSE_SEC) -> dict:
    ff.validate_symbol(symbol)
    H = ff.INTERVAL_MS[interval]
    os.makedirs(run_dir, exist_ok=True)
    state_path = os.path.join(run_dir, f"state_{exchange}.json")
    st = load_state(state_path)
    chunks = make_chunks(start_ms, end_ms, H, months)
    print(f"[{exchange}] {len(chunks)} تکه‌ی {months}ماهه، {_iso(start_ms)} → {_iso(end_ms)}")

    for s, e in chunks:
        key = f"{s}_{e}"
        rec = st["chunks"].get(f"{exchange}:{key}")
        if rec and rec.get("status") == "DONE" and os.path.exists(rec["csv"]):
            print(f"  ✔ از قبل انجام شده: {_iso(s)} → {_iso(e)} ({rec['candles']} کندل)")
            continue
        print(f"  ↓ دریافت: {_iso(s)} → {_iso(e)}")
        chunk_dir = os.path.join(run_dir, exchange)
        pages, candles, warn = fetch_chunk(exchange, symbol, interval, s, e, get, clock, pause)
        fetched_iso = datetime.now(timezone.utc).isoformat()
        out = ff.write_outputs(exchange, symbol, interval, s, e, pages, candles, warn, chunk_dir, fetched_iso)
        gaps = find_gaps([c["ts"] for c in candles], s, e, H)
        st["chunks"][f"{exchange}:{key}"] = {
            "status": "DONE", "start_ms": s, "end_ms": e, "start": _iso(s), "end": _iso(e),
            "candles": len(candles), "gaps": gaps, "warnings": sorted(set(warn))[:20],
            "csv": out["csv"], "manifest": out["manifest"], "fetched_at": fetched_iso,
        }
        save_state(state_path, st)  # بعد از هر تکه ذخیره می‌شود تا قطع احتمالی ضرری نداشته باشد
        print(f"    کندل بسته: {len(candles)}  شکاف: {len(gaps)}")

    return merge(exchange, symbol, interval, start_ms, end_ms, run_dir, st, state_path)


def merge(exchange, symbol, interval, start_ms, end_ms, run_dir, st, state_path) -> dict:
    """ادغام جریانی (بدون نگه‌داشتن همه‌ی کندل‌ها در RAM؛ مهم برای گوشی).

    تکه‌ها بدون همپوشانی و به ترتیب زمان هستند؛ پس هر تکه را پشت سر هم می‌نویسیم
    و شکاف را از ts قبلی حساب می‌کنیم. ترتیب یا تکرار ناسازگار → خطا.
    """
    H = ff.INTERVAL_MS[interval]
    keys = sorted((k for k in st["chunks"] if k.startswith(exchange + ":")),
                  key=lambda k: st["chunks"][k]["start_ms"])
    merged = os.path.join(run_dir, f"{symbol}_{interval}_{exchange}_merged.csv")
    gaps: List[dict] = []
    total = 0
    prev = start_ms - H
    with open(merged, "w", encoding="utf-8", newline="") as out:
        w = csv.writer(out)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume", "turnover"])
        for key in keys:
            rec = st["chunks"][key]
            with open(rec["csv"], encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    ts = int(r["timestamp"])
                    if ts <= prev:
                        raise RuntimeError(f"{exchange}: ترتیب یا تکرار زمان ناسازگار در {ts}")
                    if ts - prev > H:
                        gaps.append({"from": _iso(prev + H), "to": _iso(ts - H),
                                     "missing_bars": (ts - prev) // H - 1})
                    w.writerow([r["timestamp"], r["open"], r["high"], r["low"], r["close"],
                                r["volume"], r["turnover"]])
                    prev = ts
                    total += 1
    if end_ms - prev >= H:
        gaps.append({"from": _iso(prev + H), "to": _iso(end_ms), "missing_bars": (end_ms - prev) // H})
    report = {
        "exchange": exchange, "symbol": symbol, "interval": interval,
        "requested": [_iso(start_ms), _iso(end_ms)],
        "candles": total, "duplicates_dropped": 0,
        "gap_count": len(gaps), "gaps": gaps,
        "merged_csv": os.path.basename(merged),
        "note": "شکاف‌ها پر نشده‌اند. داده‌ی شکاف‌دار باید قبل از آموزش بررسی شود.",
    }
    with open(os.path.join(run_dir, f"gap_report_{exchange}.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"[{exchange}] کل کندل: {total}  شکاف: {len(gaps)}  -> {merged}")
    return report


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="دانلود قابل‌ادامه‌ی کندل فیوچرز در تکه‌های ۳ماهه")
    p.add_argument("--exchange", default="bybit", choices=["bybit", "bitunix"])
    p.add_argument("--symbol", default="ETHUSDT")
    p.add_argument("--interval", default="1h", choices=sorted(ff.INTERVAL_MS))
    p.add_argument("--start", default=DEFAULT_START)
    p.add_argument("--end", default=DEFAULT_END)
    p.add_argument("--months", type=int, default=3)
    p.add_argument("--out", default=DEFAULT_OUT, help="ریشهٔ خروجی (پیش‌فرض: Download/TradeAI_Data)")
    p.add_argument("--run-dir", default=None, help="پوشهٔ اجرا؛ برای ادامه همان را بدهید")
    a = p.parse_args(argv)
    s, e = ff.parse_iso_utc_ms(a.start), ff.parse_iso_utc_ms(a.end)
    run_dir = a.run_dir or os.path.join(a.out, f"{a.symbol}_{a.interval}_{_iso(s)[:10]}_{_iso(e)[:10]}")
    try:
        print(f"پوشهٔ اجرا: {run_dir}")
        run(a.exchange, a.symbol, a.interval, s, e, run_dir, a.months)
    except (RuntimeError, ValueError, ff.FetchError, OSError) as err:
        print(f"خطا: {err}  (اگر خطای مسیر/دسترسی است: termux-setup-storage را یک‌بار اجرا کنید)\nبرای ادامه، همین دستور را دوباره بزنید (تکه‌های انجام‌شده نگه داشته می‌شوند).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
