"""Bybit v5 (فیوچرز linear، عمومی) — کمکی (Project B).

مستندات بررسی‌شده:
- GET /v5/market/kline: category, symbol, interval (60=1h, 240=4h), start/end (ms), limit تا 1000.
  ردیف‌ها [startTime, open, high, low, close, volume, turnover]، نزولی مرتب‌اند.
- GET /v5/market/open-interest: category, symbol, intervalTime (5min..1d), start/end، limit تا 200.
- GET /v5/market/funding/history: category, symbol, startTime/endTime، limit.
  (ساختار پاسخ فاندینگ از مستندات؛ هنوز با پاسخ زنده تأیید نشده.)

پاسخ خطا (retCode != 0) همیشه AdapterError می‌شود.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, List, Optional

from ..candles import Candle
from .base import AdapterError, MarketDataAdapter, check_window, require_unique

INTERVAL_CODES = {"1h": "60", "4h": "240"}
OI_INTERVALS = {"1h": "1h", "4h": "4h"}


class BybitAdapter(MarketDataAdapter):
    name = "bybit"

    def __init__(self, base_url: str, category: str = "linear", kline_limit: int = 1000,
                 funding_limit: int = 200, oi_limit: int = 200,
                 get_json: Optional[Callable[[str], dict]] = None):
        self.base_url = base_url.rstrip("/")
        self.category = category
        self.kline_limit = kline_limit
        self.funding_limit = funding_limit
        self.oi_limit = oi_limit
        self._get = get_json or _http_get_json

    # --- URL builders (قابل تست بدون شبکه) ---
    def kline_url(self, symbol: str, interval: str, start_ms: int, end_ms: int) -> str:
        q = urllib.parse.urlencode({
            "category": self.category, "symbol": symbol,
            "interval": INTERVAL_CODES[interval], "start": start_ms, "end": end_ms,
            "limit": self.kline_limit})
        return f"{self.base_url}/v5/market/kline?{q}"

    def funding_url(self, symbol: str, start_ms: int, end_ms: int) -> str:
        q = urllib.parse.urlencode({"category": self.category, "symbol": symbol,
                                    "startTime": start_ms, "endTime": end_ms,
                                    "limit": self.funding_limit})
        return f"{self.base_url}/v5/market/funding/history?{q}"

    def oi_url(self, symbol: str, interval: str, start_ms: int, end_ms: int, cursor: str = "") -> str:
        params = {"category": self.category, "symbol": symbol,
                  "intervalTime": OI_INTERVALS[interval], "startTime": start_ms,
                  "endTime": end_ms, "limit": self.oi_limit}
        if cursor:
            params["cursor"] = cursor
        return f"{self.base_url}/v5/market/open-interest?{urllib.parse.urlencode(params)}"

    # --- parsers (قابل تست با پاسخ واقعی ذخیره‌شده) ---
    @staticmethod
    def parse_klines(payload: dict) -> List[Candle]:
        _check_ret(payload, "kline")
        rows = (payload.get("result") or {}).get("list") or []
        out = [Candle(ts=int(r[0]), open=float(r[1]), high=float(r[2]), low=float(r[3]),
                      close=float(r[4]), volume=float(r[5]), turnover=float(r[6])) for r in rows]
        require_unique([c.ts for c in out])
        return sorted(out, key=lambda c: c.ts)

    @staticmethod
    def parse_funding(payload: dict) -> List[dict]:
        _check_ret(payload, "funding")
        rows = (payload.get("result") or {}).get("list") or []
        out = [{"ts": int(r["fundingRateTimestamp"]), "rate": float(r["fundingRate"])} for r in rows]
        return sorted(out, key=lambda r: r["ts"])

    @staticmethod
    def parse_open_interest(payload: dict) -> List[dict]:
        _check_ret(payload, "open-interest")
        rows = (payload.get("result") or {}).get("list") or []
        out = [{"ts": int(r["timestamp"]), "open_interest": float(r["openInterest"]),
                "single_open_interest": float(r["singleOpenInterest"])} for r in rows]
        return sorted(out, key=lambda r: r["ts"])

    # --- network methods ---
    def klines(self, symbol: str, interval: str, start_ms: int, end_ms: int) -> List[Candle]:
        check_window(start_ms, end_ms)
        return self.parse_klines(self._get(self.kline_url(symbol, interval, start_ms, end_ms)))

    def funding_history(self, symbol: str, start_ms: int, end_ms: int) -> List[dict]:
        check_window(start_ms, end_ms)
        return self.parse_funding(self._get(self.funding_url(symbol, start_ms, end_ms)))

    def open_interest_history(self, symbol: str, interval: str, start_ms: int,
                              end_ms: int) -> List[dict]:
        check_window(start_ms, end_ms)
        return self.parse_open_interest(self._get(self.oi_url(symbol, interval, start_ms, end_ms)))


def _check_ret(payload: dict, what: str) -> None:
    if not isinstance(payload, dict):
        raise AdapterError(f"bybit {what}: پاسخ غیرJSON-object")
    if str(payload.get("retCode")) != "0":
        raise AdapterError(f"bybit {what}: retCode={payload.get('retCode')} msg={payload.get('retMsg')}")


def _http_get_json(url: str, timeout: float = 15.0) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "research-sandbox/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise AdapterError(f"درخواست به {url.split('?')[0]} ناموفق: {e}") from e
