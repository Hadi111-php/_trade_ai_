"""ضبط زنده‌ی دفتر سفارش عمومی Bitunix Futures (فقط خواندنی؛ بدون کلید، بدون سفارش).

- endpoint تأییدشده: GET https://fapi.bitunix.com/api/v1/futures/market/depth?symbol=...&limit=15
  (مستند رسمی: openapidoc.bitunix.com/doc/market/get_depth.html؛ نرخ: 10 req/s/ip)
- trades: endpoint هنوز تأیید نشده؛ عمداً پیاده‌سازی نشده است.
- هر نمونه: زمان دریافت محلی (ms UTC) + قیمت‌های بهترین + imbalance + JSON خام کامل.
- خطا/پاسخ غیر 0 در فایل errors ثبت می‌شود (هیچ نمونه‌ای بی‌صدا حذف نمی‌شود).
- فایل روزانه: <out>/bitunix_depth_<SYMBOL>_<YYYYMMDD>.csv (append، قابل ادامه بعد از قطع).
- وقتی روز عوض شود یا با Ctrl+C، manifest با sha256 و تعداد ردیف نوشته می‌شود.

اجرا (Termux):
  python3 scripts/bitunix_depth_recorder.py --out ~/storage/downloads/TradeAI_Live --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 5
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import signal
import sys
import time
import urllib.request
from datetime import datetime, timezone

BASE = "https://fapi.bitunix.com/api/v1/futures/market/depth"
HEADER = ["recv_ts_ms", "recv_utc", "symbol", "best_bid", "best_ask", "mid", "spread_bps",
          "bid_depth_5", "ask_depth_5", "imb_5", "bid_depth_15", "ask_depth_15", "imb_15", "raw_json"]


def parse_depth(body: dict, levels_top: int = 5, levels_all: int = 15):
    """body پاسخ Bitunix → سطر خلاصه. در خطای ساختاری ValueError (هرگز مقدار ساختگی نمی‌سازد)."""
    if not isinstance(body, dict) or body.get("code") != 0:
        raise ValueError(f"Bitunix code={body.get('code') if isinstance(body, dict) else None}")
    data = body.get("data") or {}
    asks = [(float(p), float(q)) for p, q in data.get("asks", [])]
    bids = [(float(p), float(q)) for p, q in data.get("bids", [])]
    if not asks or not bids:
        raise ValueError("دفتر سفارش خالی است")
    asks.sort(key=lambda x: x[0]); bids.sort(key=lambda x: -x[0])
    bb, ba = bids[0][0], asks[0][0]
    if ba < bb:
        raise ValueError("ask < bid (داده ناسازگار)")
    mid = (bb + ba) / 2
    spread_bps = (ba - bb) / mid * 1e4 if mid > 0 else None

    def side_sum(levels, n):
        return sum(q for _, q in levels[:n])

    bid5, ask5 = side_sum(bids, levels_top), side_sum(asks, levels_top)
    bid15, ask15 = side_sum(bids, levels_all), side_sum(asks, levels_all)

    def imb(b, a):
        return (b - a) / (b + a) if (b + a) > 0 else None

    return {"best_bid": bb, "best_ask": ba, "mid": mid, "spread_bps": spread_bps,
            "bid_depth_5": bid5, "ask_depth_5": ask5, "imb_5": imb(bid5, ask5),
            "bid_depth_15": bid15, "ask_depth_15": ask15, "imb_15": imb(bid15, ask15)}


def _fetch(symbol: str, limit: int = 15, timeout: float = 8.0) -> dict:
    url = f"{BASE}?symbol={symbol}&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "bitunix-depth-recorder/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class Recorder:
    def __init__(self, out_dir: str, symbols: list[str], interval: float, fetch=_fetch, clock=None):
        self.out = out_dir
        self.symbols = symbols
        self.interval = interval
        self.fetch = fetch
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.rows: dict[tuple[str, str], int] = {}
        self.stop = False
        os.makedirs(self.out, exist_ok=True)
        self.err_path = os.path.join(self.out, "errors.log")

    def _day(self, ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y%m%d")

    def _path(self, sym: str, day: str) -> str:
        return os.path.join(self.out, f"bitunix_depth_{sym}_{day}.csv")

    def _log_err(self, ms: int, sym: str, msg: str) -> None:
        with open(self.err_path, "a", encoding="utf-8") as f:
            f.write(f"{ms}\t{sym}\t{msg}\n")

    def _write(self, sym: str, ms: int, rec: dict, raw: dict) -> None:
        day = self._day(ms)
        p = self._path(sym, day)
        new = not os.path.exists(p)
        with open(p, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(HEADER)
            w.writerow([ms, datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(), sym,
                        rec["best_bid"], rec["best_ask"], rec["mid"], rec["spread_bps"],
                        rec["bid_depth_5"], rec["ask_depth_5"], rec["imb_5"],
                        rec["bid_depth_15"], rec["ask_depth_15"], rec["imb_15"],
                        json.dumps(raw, separators=(",", ":"))])
            f.flush(); os.fsync(f.fileno())
        self.rows[(sym, day)] = self.rows.get((sym, day), 0) + 1

    def write_manifests(self) -> None:
        for (sym, day), _ in list(self.rows.items()):
            p = self._path(sym, day)
            if not os.path.exists(p):
                continue
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for c in iter(lambda: f.read(1 << 20), b""):
                    h.update(c)
            with open(p, encoding="utf-8") as f:
                n = sum(1 for _ in f) - 1
            man = {"source": "Bitunix Futures public depth (REST)", "endpoint": BASE, "symbol": sym, "utc_day": day,
                   "rows": n, "sha256": h.hexdigest(), "file": os.path.basename(p),
                   "written_utc": datetime.now(timezone.utc).isoformat(), "applied_to_live": False,
                   "provenance": "UNVERIFIED until reviewed; recorded by user device"}
            with open(p + ".manifest.json", "w", encoding="utf-8") as f:
                json.dump(man, f, ensure_ascii=False, indent=2)

    def poll_once(self) -> None:
        for sym in self.symbols:
            ms = self.clock()
            try:
                body = self.fetch(sym)
                rec = parse_depth(body)
                self._write(sym, ms, rec, body.get("data") or {})
            except Exception as e:  # ثبت خطا؛ هیچ نمونه‌ای ساختگی نیست
                self._log_err(ms, sym, f"{type(e).__name__}: {e}")

    def run(self, max_polls: int | None = None) -> None:
        n = 0
        last_day = None
        while not self.stop:
            t0 = time.time()
            self.poll_once()
            day = self._day(self.clock())
            if last_day and day != last_day:
                self.write_manifests()
            last_day = day
            n += 1
            if max_polls is not None and n >= max_polls:
                break
            time.sleep(max(0.0, self.interval - (time.time() - t0)))
        self.write_manifests()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    ap.add_argument("--interval", type=float, default=5.0, help="ثانیه؛ حداقل 1.0 (محدودیت 10 req/s)")
    a = ap.parse_args(argv)
    if a.interval < 1.0:
        print("interval حداقل 1 ثانیه است", file=sys.stderr); return 2
    rec = Recorder(os.path.expanduser(a.out), [s.strip().upper() for s in a.symbols.split(",") if s.strip()], a.interval)

    def _sig(*_):
        rec.stop = True
    signal.signal(signal.SIGINT, _sig); signal.signal(signal.SIGTERM, _sig)
    rec.run()
    print("stopped; manifests written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
