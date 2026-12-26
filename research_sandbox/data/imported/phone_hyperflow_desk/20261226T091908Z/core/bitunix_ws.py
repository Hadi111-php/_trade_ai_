"""Experimental Bitunix Futures WebSocket codec for Brain_C (default OFF).

The mission asks for the official WebSocket channels but restricts them to a
design/experimental implementation until REST is validated live. This module
contains ONLY frame codecs and a subscription plan builder — pure functions,
offline-testable. No connection is opened unless the experimental switch is
enabled at runtime (``brain_c_ws_enabled``), and even then failures fall back
to REST polling without ever fabricating data.

Public channels per the official API inventory:
* ``market.depth``  — order book
* ``market.kline``  — candles
* ``market.price``  — mark/index/funding prices (index price lives here)
* ``market.ticker`` — tickers
* ``market.trade``  — trades

Limits observed in the official docs: 5 messages/second, 300 subscriptions
per connection, heartbeat keep-alive, reconnect + resubscribe.
"""

from __future__ import annotations

import json
import time
from typing import Any

DEFAULT_WS_URL = "wss://ws.bitunix.com/"  # experimental — pending live verification
CHANNELS = ("market.depth", "market.kline", "market.price", "market.ticker", "market.trade")


def build_subscribe(channel: str, symbols: list[str], interval: str = "1m", nonce: float | None = None) -> dict[str, Any]:
    """Build a subscribe frame (no API key: public channels only)."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown Bitunix channel: {channel}")
    params: dict[str, Any] = {
        "symbols": [str(symbol).upper() for symbol in symbols],
        "nonce": str(int((nonce if nonce is not None else time.time()) * 1000)),
        "timestamp": int((nonce if nonce is not None else time.time()) * 1000),
    }
    if channel == "market.kline":
        params["interval"] = interval
    return {"id": params["nonce"], "method": channel, "params": params}


def parse_message(raw: str | bytes) -> dict[str, Any]:
    """Parse one WS text frame into a normalized observation record.

    Unknown or malformed frames return {"kind": "UNKNOWN"} with no data —
    they are never turned into market records.
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return {"kind": "UNKNOWN"}
    if not isinstance(payload, dict):
        return {"kind": "UNKNOWN"}
    channel = str(payload.get("method") or payload.get("channel") or "")
    data = payload.get("data", payload.get("params"))
    ts = payload.get("timestamp") or payload.get("ts")
    try:
        ts_value = float(ts) / 1000.0 if ts is not None and float(ts) > 1e12 else (float(ts) if ts is not None else None)
    except (TypeError, ValueError, OverflowError):
        ts_value = None
    if channel in ("ping", "pong", "") and payload.get("ping") is not None:
        return {"kind": "PING", "ping": payload.get("ping")}
    if not channel or data is None:
        return {"kind": "UNKNOWN"}
    record: dict[str, Any] = {"kind": channel, "exchange_ts": ts_value, "raw": data}
    if channel == "market.price":
        if isinstance(data, dict):
            record["mark_price"] = _float(data.get("markPrice") or data.get("mark"))
            record["index_price"] = _float(data.get("indexPrice") or data.get("index"))
            record["funding_rate_pct"] = _float(data.get("fundingRate") or data.get("funding"))
            record["symbol"] = str(data.get("symbol") or data.get("symbolName") or "").upper()
        elif isinstance(data, list) and data and isinstance(data[0], dict):
            first = data[0]
            record["mark_price"] = _float(first.get("markPrice") or first.get("mark"))
            record["index_price"] = _float(first.get("indexPrice") or first.get("index"))
            record["funding_rate_pct"] = _float(first.get("fundingRate") or first.get("funding"))
            record["symbol"] = str(first.get("symbol") or "").upper()
    elif channel == "market.ticker" and isinstance(data, dict):
        record["symbol"] = str(data.get("symbol") or "").upper()
        record["last_price"] = _float(data.get("lastPrice") or data.get("last"))
        record["mark_price"] = _float(data.get("markPrice"))
    elif channel == "market.trade" and isinstance(data, dict):
        record["symbol"] = str(data.get("symbol") or "").upper()
        record["price"] = _float(data.get("price"))
        record["size"] = _float(data.get("size") or data.get("qty"))
        record["side"] = str(data.get("side") or "").upper() or None
    return record


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None
