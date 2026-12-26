"""Bitunix Futures public market-data feed for Brain_C (observation only).

Read-only client for the documented public endpoints of the Bitunix Futures
API (``https://fapi.bitunix.com``, official openapidoc.bitunix.com):

* ``GET /api/v1/futures/market/trading_pairs``  — contract specs for symbol matching
* ``GET /api/v1/futures/market/tickers``        — last/mark/24h volume
* ``GET /api/v1/futures/market/depth``          — order book (1/5/15/50/max)
* ``GET /api/v1/futures/market/kline``          — closed candles only (OHLCV)
* ``GET /api/v1/futures/market/funding_rate``   — current funding rate
* ``GET /api/v1/futures/market/trades``         — recent trades (best-effort;
  not confirmed in the official REST docs at the time of writing — the client
  records ``trades_available=False`` instead of fabricating data)

Known public-API gaps (recorded honestly, never estimated):
* **Open Interest**: no public REST/WebSocket endpoint exists on Bitunix
  (documented API inventory) — ``open_interest`` is always ``None`` here.
* **Index price**: exposed on the WebSocket market-price channel, not on the
  REST tickers endpoint.

This module NEVER touches private endpoints, orders, positions or funds.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

BITUNIX_FUTURES_URL = "https://fapi.bitunix.com"
RATE_LIMIT_MAX_RETRIES = 3
RATE_LIMIT_BACKOFF_BASE = 1.0
RATE_LIMIT_BACKOFF_MAX = 16.0


def _retry_after_seconds(headers: Any, attempt: int) -> float:
    raw = None
    try:
        if headers is not None:
            raw = headers.get("Retry-After")
    except Exception:
        raw = None
    if raw is not None:
        try:
            delay = float(str(raw).strip())
            if math.isfinite(delay) and delay >= 0:
                return min(RATE_LIMIT_BACKOFF_MAX, delay)
        except (TypeError, ValueError):
            pass
    return min(RATE_LIMIT_BACKOFF_MAX, RATE_LIMIT_BACKOFF_BASE * (2 ** attempt))


def _safe_float(value: Any, default: float | None = None) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


class BitunixPublicFeed:
    """Polling client for Bitunix public market data (stdlib only)."""

    def __init__(
        self,
        base_url: str = BITUNIX_FUTURES_URL,
        timeout: float = 10.0,
        transport: Callable[[str, str, dict[str, Any] | None], Any] | None = None,
        max_429_retries: int = RATE_LIMIT_MAX_RETRIES,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        # Cap per-request timeout at bx_stale_quote_sec / 3 (20s) so one slow symbol cannot stale others.
        self.timeout = max(1.0, min(float(timeout), 20.0))
        # Injectable transport for offline tests: (method, path, params) -> payload.
        self._transport = transport
        self._max_429_retries = max(0, int(max_429_retries))
        self._sleep = sleep_fn
        self.rate_limit_retries = 0
        self.last_error = ""

    # ------------------------------------------------------------------ http

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if self._transport is not None:
            return self._transport("GET", path, params)
        query = urllib.parse.urlencode(
            [(str(key), str(value)) for key, value in (params or {}).items() if value is not None]
        )
        url = self.base_url + path + (f"?{query}" if query else "")
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "HyperFlowDesk/1.0"},
            method="GET",
        )
        for attempt in range(self._max_429_retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read(4 * 1024 * 1024)
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                code = exc.code
                headers = exc.headers
                try:
                    exc.close()
                except Exception:
                    pass
                if code == 429 and attempt < self._max_429_retries:
                    delay = _retry_after_seconds(headers, attempt)
                    self.rate_limit_retries += 1
                    self._sleep(delay)
                    continue
                raise ConnectionError(f"Bitunix request failed: HTTP {code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise ConnectionError(f"Bitunix request failed: {type(exc).__name__}") from None
        raise ConnectionError("Bitunix request failed: HTTP 429")

    @staticmethod
    def _data(payload: Any) -> Any:
        if not isinstance(payload, dict):
            raise ValueError("Bitunix returned an unexpected response")
        code = payload.get("code", payload.get("error_code"))
        if code not in (0, "0", None) or payload.get("success") is False:
            raise ValueError(f"Bitunix rejected the request (code {str(code)[:24]})")
        return payload.get("data", payload)

    # ------------------------------------------------------------- endpoints

    def trading_pairs(self, symbols: str | None = None) -> list[dict[str, Any]]:
        params = {"symbols": symbols} if symbols else None
        rows = self._data(self._get("/api/v1/futures/market/trading_pairs", params))
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ValueError("Bitunix returned an invalid trading-pairs payload")
        return [row for row in rows if isinstance(row, dict)]

    def tickers(self, symbols: str) -> dict[str, dict[str, Any]]:
        rows = self._data(self._get("/api/v1/futures/market/tickers", {"symbols": symbols}))
        if isinstance(rows, dict):
            rows = [rows]
        result: dict[str, dict[str, Any]] = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("symbol", "")).upper()
            if not key:
                continue
            result[key] = {
                "symbol": key,
                "mark_price": _safe_float(row.get("markPrice")),
                "last_price": _safe_float(row.get("lastPrice") or row.get("last")),
                "open_24h": _safe_float(row.get("open")),
                "high_24h": _safe_float(row.get("high")),
                "low_24h": _safe_float(row.get("low")),
                "quote_vol_24h": _safe_float(row.get("quoteVol")),
                "base_vol_24h": _safe_float(row.get("baseVol")),
                "best_bid": _safe_float(row.get("bid1Price") or row.get("bidPrice") or row.get("bid1")),
                "best_ask": _safe_float(row.get("ask1Price") or row.get("askPrice") or row.get("ask1")),
                "raw": row,
            }
        return result

    def depth(self, symbol: str, limit: str = "50") -> dict[str, Any]:
        data = self._data(self._get("/api/v1/futures/market/depth", {"symbol": symbol, "limit": limit}))
        if not isinstance(data, dict):
            raise ValueError("Bitunix returned an invalid depth payload")

        def levels(raw: Any) -> list[tuple[float, float]]:
            out: list[tuple[float, float]] = []
            for level in raw if isinstance(raw, list) else []:
                if isinstance(level, (list, tuple)) and len(level) >= 2:
                    price = _safe_float(level[0])
                    size = _safe_float(level[1])
                    if price is not None and size is not None:
                        out.append((price, size))
            return out

        bids = levels(data.get("bids"))
        asks = levels(data.get("asks"))
        bids.sort(key=lambda item: item[0], reverse=True)
        asks.sort(key=lambda item: item[0])
        return {"bids": bids, "asks": asks}

    def kline(
        self, symbol: str, interval: str, limit: int = 100, end_time_ms: int | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "symbol": symbol, "interval": interval,
            "limit": max(1, min(int(limit), 200)),
        }
        if end_time_ms is not None:
            params["endTime"] = int(end_time_ms)
        rows = self._data(self._get("/api/v1/futures/market/kline", params))
        candles: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            open_time = _safe_float(row.get("time"))
            if open_time is None:
                continue
            if open_time > 1e12:  # milliseconds -> seconds
                open_time /= 1000.0
            candles.append({
                "open_time": open_time,
                "open": _safe_float(row.get("open"), 0.0) or 0.0,
                "high": _safe_float(row.get("high"), 0.0) or 0.0,
                "low": _safe_float(row.get("low"), 0.0) or 0.0,
                "close": _safe_float(row.get("close"), 0.0) or 0.0,
                "volume": _safe_float(row.get("quoteVol") or row.get("baseVol"), 0.0) or 0.0,
                # Official docs: only closed candles are returned.
                "closed": 1,
            })
        candles.sort(key=lambda item: item["open_time"])
        return candles

    def funding_rate(self, symbol: str) -> dict[str, Any] | None:
        try:
            data = self._data(self._get("/api/v1/futures/market/funding_rate", {"symbol": symbol}))
        except (ConnectionError, ValueError):
            return None
        if isinstance(data, list):
            data = data[0] if data and isinstance(data[0], dict) else None
        if not isinstance(data, dict):
            return None
        # Bitunix reports fundingRate as a percentage string (0.0075 means 0.0075%).
        rate_pct = _safe_float(data.get("fundingRate") or data.get("funding_rate"))
        return {"funding_rate_pct": rate_pct, "raw": data}

    def recent_trades(self, symbol: str, limit: int = 50) -> tuple[list[dict[str, Any]], bool]:
        """Best-effort public recent trades. Returns (trades, available).

        The official REST docs do not confirm a public trades endpoint (the
        trades channel exists on WebSocket). When the endpoint is missing the
        client reports ``available=False`` and returns no rows — it never
        fabricates trades.
        """
        try:
            rows = self._data(self._get(
                "/api/v1/futures/market/trades", {"symbol": symbol, "limit": limit}
            ))
        except (ConnectionError, ValueError):
            return [], False
        trades: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            price = _safe_float(row.get("price"))
            size = _safe_float(row.get("size") or row.get("qty") or row.get("volume"))
            ts = _safe_float(row.get("ts") or row.get("time") or row.get("timestamp"))
            if ts is not None and ts > 1e12:
                ts /= 1000.0
            if price is None or size is None:
                continue
            side = str(row.get("side") or row.get("direction") or "").upper() or None
            trades.append({
                "price": price, "size": size,
                "side": side if side in ("BUY", "SELL") else None,
                "ts": ts, "trade_id": str(row.get("id") or row.get("tradeId") or f"{ts}-{price}-{size}"),
            })
        return trades, True


# ------------------------------------------------------------ symbol matching

def match_symbols(
    bitunix_pairs: list[dict[str, Any]],
    hyperliquid_symbols: list[str],
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Match contracts by base/quote/contract specs — never by name alone.

    A pair is ``VERIFIED`` only when the Bitunix contract is a USDT-margined
    perpetual of a base asset that Hyperliquid lists as the same coin AND the
    contract is API-tradeable and not delisted. Everything else stays
    ``UNVERIFIED``/``REJECTED`` and is excluded from cross-exchange analysis.
    """
    now = float(time.time() if now is None else now)
    hl_set = {str(symbol).upper() for symbol in hyperliquid_symbols}
    result: list[dict[str, Any]] = []
    for pair in bitunix_pairs:
        symbol = str(pair.get("symbol", "")).upper()
        base = str(pair.get("base", "")).upper() or (symbol[:-4] if symbol.endswith("USDT") else "")
        quote = str(pair.get("quote", "")).upper() or ("USDT" if symbol.endswith("USDT") else "")
        specs = {
            "minTradeVolume": pair.get("minTradeVolume"),
            "basePrecision": pair.get("basePrecision"),
            "isApiSupported": pair.get("isApiSupported"),
            "launchTime": pair.get("launchTime"),
            "delistTime": pair.get("delistTime"),
            "maxFundingRate": pair.get("maxFundingRate"),
            "minFundingRate": pair.get("minFundingRate"),
        }
        status = "UNVERIFIED"
        reason = ""
        if quote != "USDT":
            status, reason = "REJECTED", "quote is not USDT"
        elif pair.get("isApiSupported") is False:
            status, reason = "REJECTED", "API trading disabled"
        elif pair.get("delistTime") is not None:
            try:
                if float(pair["delistTime"]) <= now * 1000.0:
                    status, reason = "REJECTED", "contract delisted"
            except (TypeError, ValueError, OverflowError):
                status, reason = "REJECTED", "invalid delistTime"
        elif not base or base not in hl_set:
            status, reason = "REJECTED", "no matching Hyperliquid coin"
        else:
            status = "VERIFIED"
        result.append({
            "base": base,
            "bitunix_symbol": symbol,
            "hyperliquid_symbol": base,
            "quote": quote,
            "status": status,
            "reason": reason,
            "specs": specs,
            "ts": now,
        })
    return result
