"""Bitunix Futures (عمومی) — هدف اصلی (Target) در هر دو پروژه.

مستندات بررسی‌شده:
- GET /api/v1/futures/market/kline: symbol, interval (1h, 4h, ...), endTime (انحصاری، ms)، limit تا 200.
  فقط کندل‌های بسته؛ time = زمان باز شدن کندل (ms). پاسخ code=0 و data (معمولاً نزولی).
- GET /api/v1/futures/market/get_funding_rate_history: symbol, startTime, endTime, limit تا 200.
  فیلدها: fundingRate, fundingTime, markPrice.
  در مستندات وجود دارد؛ هنوز با درخواست زنده تأیید نشده. تا آن زمان فاندینگ تقریب زده نمی‌شود.
- Open Interest و liquidation تاریخی در مستندات پیدا نشد → NotSupported.

زمان بستن کندل: پاسخ kline هیچ زمان دریافت ندارد؛ اعتبارسنجی در ingest با fetched_at انجام می‌شود.
"""
from __future__ import annotations

import urllib.parse
from typing import Callable, List, Optional

from ..candles import Candle
from .base import AdapterError, MarketDataAdapter, check_window, require_unique
from .bybit import _http_get_json


class BitunixAdapter(MarketDataAdapter):
    name = "bitunix"

    def __init__(self, base_url: str, kline_limit: int = 200, funding_limit: int = 200,
                 get_json: Optional[Callable[[str], dict]] = None):
        self.base_url = base_url.rstrip("/")
        self.kline_limit = kline_limit
        self.funding_limit = funding_limit
        self._get = get_json or _http_get_json

    def kline_url(self, symbol: str, interval: str, end_ms: int, limit: Optional[int] = None) -> str:
        q = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "endTime": end_ms,
                                    "limit": limit or self.kline_limit})
        return f"{self.base_url}/api/v1/futures/market/kline?{q}"

    def funding_url(self, symbol: str, start_ms: int, end_ms: int) -> str:
        q = urllib.parse.urlencode({"symbol": symbol, "startTime": start_ms,
                                    "endTime": end_ms, "limit": self.funding_limit})
        return f"{self.base_url}/api/v1/futures/market/get_funding_rate_history?{q}"

    @staticmethod
    def parse_klines(payload: dict) -> List[Candle]:
        _check_code(payload, "kline")
        rows = payload.get("data") or []
        out = [Candle(ts=int(r["time"]), open=float(r["open"]), high=float(r["high"]),
                      low=float(r["low"]), close=float(r["close"]),
                      volume=float(r["baseVol"]), turnover=float(r["quoteVol"])) for r in rows]
        require_unique([c.ts for c in out])
        return sorted(out, key=lambda c: c.ts)

    @staticmethod
    def parse_funding(payload: dict) -> List[dict]:
        _check_code(payload, "funding")
        rows = payload.get("data") or []
        out = [{"ts": int(r["fundingTime"]), "rate": float(r["fundingRate"]),
                "mark_price": float(r["markPrice"])} for r in rows]
        return sorted(out, key=lambda r: r["ts"])

    def klines_page(self, symbol: str, interval: str, end_ms: int, limit: Optional[int] = None) -> List[Candle]:
        """یک صفحه: کندل‌های قبل از end_ms (انحصاری)."""
        return self.parse_klines(self._get(self.kline_url(symbol, interval, end_ms, limit)))

    def klines(self, symbol: str, interval: str, start_ms: int, end_ms: int) -> List[Candle]:
        """صفحه‌بندی عقب‌گرد تا پوشش کامل [start, end). هیچ کندلی ساخته نمی‌شود."""
        check_window(start_ms, end_ms)
        got = {}
        cursor = end_ms
        for _ in range(100000):  # سقف ایمنی
            page = self.klines_page(symbol, interval, cursor)
            if not page:
                break
            for c in page:
                if start_ms <= c.ts < end_ms:
                    got[c.ts] = c
            oldest = page[0].ts
            if oldest <= start_ms or oldest >= cursor:
                break
            cursor = oldest
        return [got[t] for t in sorted(got)]

    def funding_history(self, symbol: str, start_ms: int, end_ms: int) -> List[dict]:
        check_window(start_ms, end_ms)
        return self.parse_funding(self._get(self.funding_url(symbol, start_ms, end_ms)))


def _check_code(payload: dict, what: str) -> None:
    if not isinstance(payload, dict):
        raise AdapterError(f"bitunix {what}: پاسخ غیرJSON-object")
    if str(payload.get("code")) != "0":
        raise AdapterError(f"bitunix {what}: code={payload.get('code')} msg={payload.get('msg')}")
