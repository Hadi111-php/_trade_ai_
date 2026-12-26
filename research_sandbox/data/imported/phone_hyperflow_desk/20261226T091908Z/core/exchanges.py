"""Small standard-library exchange adapters for futures execution.

Bitunix's private REST API is implemented behind a strict environment lock.
LBank currently exposes only public futures market data here; private futures
balance/order endpoints remain disabled until their official contract is
verified. No credentials are written to SQLite, JSON, logs, or HTTP responses.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Callable

BITUNIX_FUTURES_URL = "https://fapi.bitunix.com"
LBANK_FUTURES_URL = "https://lbkperp.lbank.com"
HYPERLIQUID_API_URL = "https://api.hyperliquid.xyz"
REQUEST_TIMEOUT = 8.0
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


class ExchangeError(RuntimeError):
    """Sanitized exchange/protocol error; never contains credentials."""


class LiveTradingLocked(ExchangeError):
    """Raised when a private order is attempted without the explicit unlock."""


def live_unlock_enabled(environ: Any = None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get("HYPERFLOW_LIVE_UNLOCKED", "")).strip().lower() == "true"


def hmac_sha256_hex(secret: str, message: str) -> str:
    """Return lowercase HMAC-SHA256 hex for protocols that explicitly require it."""
    if not isinstance(secret, str) or not secret:
        raise ValueError("secret must be a non-empty string")
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def lbank_hmac_signature(api_secret: str, params: dict[str, Any]) -> str:
    """Implement the documented LBank V2 HMAC pre-hash for offline verification.

    LBank's contract documentation is marked as no longer maintained, so this
    helper is intentionally not wired to any private LBank endpoint.
    """
    if not api_secret:
        raise ValueError("secret must be a non-empty string")
    canonical = "&".join(
        f"{key}={params[key]}" for key in sorted(params)
        if key != "sign" and params[key] is not None
    )
    prepared = hashlib.md5(canonical.encode("utf-8")).hexdigest().upper()
    return hmac_sha256_hex(api_secret, prepared)


def bitunix_signature(
    api_key: str,
    api_secret: str,
    nonce: str,
    timestamp: str,
    params: dict[str, Any] | None = None,
    body_text: str | None = None,
) -> str:
    """Sign a Bitunix request using Bitunix's two-stage SHA-256 scheme.

    Bitunix does not use a raw HMAC-SHA256 signature for its current REST
    authentication. The canonical request is nonce + timestamp + api-key,
    sorted query key/value pairs, then the exact compact JSON body; the digest
    is SHA256(SHA256(canonical) + secret).
    """
    if not api_key or not api_secret:
        raise ValueError("Bitunix API credentials are required")
    canonical = f"{nonce}{timestamp}{api_key}"
    if params:
        canonical += "".join(
            f"{key}{params[key]}" for key in sorted(params)
            if params[key] is not None
        )
    if body_text is not None:
        canonical += body_text
    first = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return hashlib.sha256((first + api_secret).encode("utf-8")).hexdigest()


def _finite_positive(value: Any, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ExchangeError(f"Invalid {label} in exchange response") from None
    if not math.isfinite(result) or result <= 0:
        raise ExchangeError(f"Invalid {label} in exchange response")
    return result


def _finite_nonnegative(value: Any, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ExchangeError(f"Invalid {label} in exchange response") from None
    if not math.isfinite(result) or result < 0:
        raise ExchangeError(f"Invalid {label} in exchange response")
    return result


def _symbol_key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


def _quantity_text(value: Any, precision: Any = None) -> str:
    try:
        quantity = Decimal(str(value))
        if not quantity.is_finite() or quantity <= 0:
            raise InvalidOperation
        if precision is not None:
            digits = int(precision)
            if not 0 <= digits <= 18:
                raise ValueError
            quantum = Decimal(1).scaleb(-digits)
            quantity = quantity.quantize(quantum, rounding=ROUND_DOWN)
        if quantity <= 0:
            raise InvalidOperation
        return format(quantity, "f").rstrip("0").rstrip(".") if "." in format(quantity, "f") else format(quantity, "f")
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        raise ExchangeError("Order quantity must be positive and fit the contract precision") from None


class _RestAdapter:
    venue = ""
    base_url = ""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        base_url: str | None = None,
        opener: Callable[..., Any] | None = None,
        timeout: float = REQUEST_TIMEOUT,
        max_429_retries: int = RATE_LIMIT_MAX_RETRIES,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.environ.get(self.key_env, "")).strip()
        self.api_secret = (api_secret if api_secret is not None else os.environ.get(self.secret_env, "")).strip()
        self.base_url = (base_url or self.base_url).rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self.timeout = float(timeout)
        self._max_429_retries = max(0, int(max_429_retries))
        self._sleep = sleep_fn
        self.rate_limit_retries = 0

    @property
    def key_env(self) -> str:
        raise NotImplementedError

    @property
    def secret_env(self) -> str:
        raise NotImplementedError

    @property
    def credentials_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _request_json(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        query = urllib.parse.urlencode(
            [(str(key), str(value)) for key, value in (params or {}).items() if value is not None]
        )
        url = self.base_url + path + (f"?{query}" if query else "")
        raw_body = None
        request_headers = {"Accept": "application/json", "User-Agent": "HyperFlowDesk/1.0"}
        if body is not None:
            raw_body = json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        request = urllib.request.Request(url, data=raw_body, headers=request_headers, method=method.upper())
        for attempt in range(self._max_429_retries + 1):
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
                return payload
            except urllib.error.HTTPError as exc:
                code = exc.code
                headers = exc.headers
                try:
                    exc.close()
                except Exception:
                    pass
                # Retry ONLY HTTP 429 (rejected at rate limiter before execution)
                if code == 429 and attempt < self._max_429_retries:
                    delay = _retry_after_seconds(headers, attempt)
                    self.rate_limit_retries += 1
                    self._sleep(delay)
                    continue
                # Do not relay response bodies: private error payloads can contain
                # account details or request data.
                raise ExchangeError(f"{self.venue} returned HTTP {code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise ExchangeError(f"{self.venue} request failed: {type(exc).__name__}") from None
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ExchangeError(f"{self.venue} returned invalid JSON") from None
        raise ExchangeError(f"{self.venue} returned HTTP 429")

    @staticmethod
    def _response_data(payload: Any, venue: str) -> Any:
        if not isinstance(payload, dict):
            raise ExchangeError(f"{venue} returned an unexpected response")
        code = payload.get("code", payload.get("error_code"))
        if code not in (0, "0", None) or payload.get("success") is False:
            # Error text is intentionally not copied from the exchange response;
            # it can contain account/order details and is later shown in the UI.
            raise ExchangeError(f"{venue} rejected the request (exchange code {str(code)[:24]})")
        if payload.get("result") is False:
            raise ExchangeError(f"{venue} rejected the request")
        return payload.get("data", payload)


class BitunixFuturesAdapter(_RestAdapter):
    """Bitunix USDT-margined perpetual REST adapter (stdlib only)."""

    venue = "bitunix"
    base_url = BITUNIX_FUTURES_URL
    key_env = "BITUNIX_API_KEY"
    secret_env = "BITUNIX_API_SECRET"

    def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.credentials_configured:
            raise ExchangeError("Set BITUNIX_API_KEY and BITUNIX_API_SECRET in the environment")
        query_params = dict(params or {})
        nonce = secrets.token_hex(8)  # 64-bit random nonce, as required by Bitunix.
        timestamp = str(int(time.time() * 1000))
        body_text = (
            json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            if body is not None else None
        )
        signature = bitunix_signature(
            self.api_key, self.api_secret, nonce, timestamp, query_params, body_text
        )
        auth_headers = {
            "api-key": self.api_key,
            "nonce": nonce,
            "timestamp": timestamp,
            "sign": signature,
        }
        return self._request_json(method, path, query_params, body, auth_headers)

    @staticmethod
    def _normal_symbol(symbol: str) -> str:
        key = _symbol_key(symbol)
        if not key:
            raise ExchangeError("symbol is required")
        return key if key.endswith("USDT") else key + "USDT"

    def get_futures_symbols(self) -> list[dict[str, Any]]:
        payload = self._request_json("GET", "/api/v1/futures/market/trading_pairs")
        rows = self._response_data(payload, self.venue)
        if not isinstance(rows, list):
            raise ExchangeError("Bitunix returned an invalid futures symbol list")
        return [row for row in rows if isinstance(row, dict)]

    def get_live_ticker(self, symbol: str) -> dict[str, Any]:
        requested = self._normal_symbol(symbol)
        payload = self._request_json(
            "GET", "/api/v1/futures/market/tickers", params={"symbols": requested}
        )
        rows = self._response_data(payload, self.venue)
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ExchangeError("Bitunix returned an invalid ticker list")
        item = next((
            row for row in rows if isinstance(row, dict)
            and _symbol_key(row.get("symbol")) == requested
        ), None)
        if item is None:
            raise ExchangeError(f"{requested} is not available on Bitunix Futures")
        mark = item.get("markPrice") or item.get("lastPrice") or item.get("last")

        def optional_positive(*keys: str) -> float | None:
            for key in keys:
                raw = item.get(key)
                if raw in (None, ""):
                    continue
                try:
                    value = float(raw)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(value) and value > 0:
                    return value
            return None

        best_bid = optional_positive("bid1Price", "bidPrice", "bid1", "bid")
        best_ask = optional_positive("ask1Price", "askPrice", "ask1", "ask")
        if best_bid is None or best_ask is None:
            combined = item.get("bid1Ask1Price") or item.get("bidAskPrice")
            if isinstance(combined, str) and ("/" in combined or "," in combined):
                parts = combined.replace(",", "/").split("/")
                try:
                    pair = [float(part) for part in parts[:2]]
                except (TypeError, ValueError, OverflowError):
                    pair = []
                if len(pair) == 2 and all(math.isfinite(value) and value > 0 for value in pair):
                    best_bid = best_bid if best_bid is not None else pair[0]
                    best_ask = best_ask if best_ask is not None else pair[1]
        ticker = {
            "venue": self.venue,
            "symbol": requested,
            "price": _finite_positive(mark, "ticker price"),
            "mark_price": _finite_positive(item.get("markPrice") or mark, "mark price"),
            "last_price": _finite_positive(item.get("lastPrice") or item.get("last") or mark, "last price"),
            "ts": time.time(),
        }
        if best_bid is not None and best_ask is not None and best_bid < best_ask:
            ticker["best_bid"] = best_bid
            ticker["best_ask"] = best_ask
        return ticker

    def get_open_positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = self._normal_symbol(symbol)
        payload = self._signed_request(
            "GET", "/api/v1/futures/position/get_pending_positions", params=params
        )
        rows = self._response_data(payload, self.venue)
        if isinstance(rows, dict):
            rows = rows.get("positionList", rows.get("list", rows.get("positions", [rows])))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ExchangeError("Bitunix returned an invalid positions list")
        return rows

    def get_account_balance(self, asset: str = "USDT") -> dict[str, Any]:
        payload = self._signed_request(
            "GET", "/api/v1/futures/account", params={"marginCoin": asset.upper()}
        )
        data = self._response_data(payload, self.venue)
        if isinstance(data, list):
            data = next((row for row in data if isinstance(row, dict)
                         and str(row.get("marginCoin", asset)).upper() == asset.upper()), None)
        if not isinstance(data, dict):
            raise ExchangeError("Bitunix returned an invalid futures account balance")
        if str(data.get("marginCoin") or "").upper() != asset.upper():
            raise ExchangeError("Bitunix returned a balance for the wrong margin asset")
        try:
            required = ("available", "frozen", "margin", "crossUnrealizedPNL", "isolationUnrealizedPNL")
            if any(data.get(key) is None for key in required):
                raise ValueError
            available = float(data["available"])
            frozen = float(data["frozen"])
            margin = float(data["margin"])
            cross_pnl = float(data["crossUnrealizedPNL"])
            isolated_pnl = float(data["isolationUnrealizedPNL"])
        except (TypeError, ValueError, OverflowError):
            raise ExchangeError("Bitunix returned invalid or incomplete balance values") from None
        values = (available, frozen, margin, cross_pnl, isolated_pnl)
        if not all(math.isfinite(value) for value in values) or min(available, frozen, margin) < 0:
            raise ExchangeError("Bitunix returned invalid balance values")
        position_mode = str(data.get("positionMode") or "").upper()
        if position_mode not in {"ONE_WAY", "HEDGE"}:
            raise ExchangeError("Bitunix returned an unknown or missing position mode")
        return {
            "venue": self.venue,
            "asset": asset.upper(),
            "available": available,
            "frozen": frozen,
            "margin": margin,
            "cross_unrealized_pnl": cross_pnl,
            "isolated_unrealized_pnl": isolated_pnl,
            "equity": available + frozen + margin + cross_pnl + isolated_pnl,
            "position_mode": position_mode,
            "checked_at": time.time(),
        }

    def get_pending_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": 100, "skip": 0}
        if symbol:
            params["symbol"] = self._normal_symbol(symbol)
        payload = self._signed_request(
            "GET", "/api/v1/futures/trade/get_pending_orders", params=params
        )
        data = self._response_data(payload, self.venue)
        total: int | None = None
        if isinstance(data, dict):
            rows = data.get("orderList", data.get("list", []))
            if data.get("total") is not None:
                try:
                    total = int(data["total"])
                except (TypeError, ValueError, OverflowError):
                    raise ExchangeError("Bitunix returned an invalid pending-order count") from None
        else:
            rows = data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ExchangeError("Bitunix returned an invalid pending orders list")
        if total is not None:
            if total < len(rows) or total < 0:
                raise ExchangeError("Bitunix returned an inconsistent pending-order count")
            if total > len(rows):
                raise ExchangeError("Bitunix pending-order list is incomplete; refusing to treat the account as clear")
        elif len(rows) >= 100:
            raise ExchangeError("Bitunix pending-order page may be truncated; refusing to treat the account as clear")
        return rows

    def get_leverage_margin_mode(self, symbol: str) -> dict[str, Any]:
        payload = self._signed_request(
            "GET", "/api/v1/futures/account/get_leverage_margin_mode",
            params={"symbol": self._normal_symbol(symbol), "marginCoin": "USDT"},
        )
        data = self._response_data(payload, self.venue)
        if not isinstance(data, dict):
            raise ExchangeError("Bitunix returned invalid leverage/margin settings")
        return data

    def require_one_way_mode(self, balance: dict[str, Any] | None = None) -> str:
        """Enforce Bitunix ONE_WAY position mode to prevent conflicting dual-side positions."""
        acct = balance if isinstance(balance, dict) else self.get_account_balance()
        mode = str(acct.get("position_mode") or "").upper()
        if mode != "ONE_WAY":
            raise LiveTradingLocked(
                f"Bitunix live execution is locked to ONE_WAY mode (detected {mode or 'UNKNOWN'}); "
                "switch account position mode to ONE_WAY before trading."
            )
        return mode

    def ensure_order_configuration(
        self,
        symbol: str,
        leverage: int,
        margin_mode: str = "isolated",
        force_one_way: bool = False,
        balance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Set and then read-verify symbol risk parameters before opening a position."""
        self._require_live_unlock()
        if force_one_way:
            self.require_one_way_mode(balance)
        if isinstance(leverage, bool) or not isinstance(leverage, int) or not 1 <= leverage <= 5:
            raise ExchangeError("LIVE leverage must be an integer from 1x to 5x")
        margin_mode = str(margin_mode).lower()
        if margin_mode not in {"isolated", "cross"}:
            raise ExchangeError("margin_mode must be isolated or cross")
        contract = self._normal_symbol(symbol)
        positions = self.get_open_positions(symbol)
        if any(_finite_nonnegative(row.get("qty"), "open position quantity") > 0 for row in positions):
            raise LiveTradingLocked("Refusing to change Bitunix risk settings while this symbol has an open position")
        if self.get_pending_orders(symbol):
            raise LiveTradingLocked("Refusing to change Bitunix risk settings while this symbol has a pending order")

        desired_mode = "ISOLATION" if margin_mode == "isolated" else "CROSS"
        current = self.get_leverage_margin_mode(symbol)
        current_mode = str(current.get("marginMode") or "").upper()
        try:
            current_leverage = int(current.get("leverage"))
        except (TypeError, ValueError, OverflowError):
            current_leverage = 0
        if current_mode not in {"ISOLATION", "CROSS"} or current_leverage < 1:
            raise ExchangeError("Bitunix returned unknown current leverage or margin mode")
        if current_mode != desired_mode:
            self.set_margin_mode(symbol, margin_mode)
        if current_leverage != leverage:
            self.set_leverage(symbol, leverage)
        verified = self.get_leverage_margin_mode(symbol)
        try:
            verified_leverage = int(verified.get("leverage"))
        except (TypeError, ValueError, OverflowError):
            verified_leverage = 0
        if str(verified.get("marginMode") or "").upper() != desired_mode or verified_leverage != leverage:
            raise ExchangeError("Bitunix did not confirm the requested leverage and margin mode")
        return verified

    def set_leverage(self, symbol: str, leverage: int) -> Any:
        self._require_live_unlock()
        if isinstance(leverage, bool) or not isinstance(leverage, int) or not 1 <= leverage <= 5:
            raise ExchangeError("LIVE leverage must be an integer from 1x to 5x")
        contract = self._normal_symbol(symbol)
        payload = self._signed_request("POST", "/api/v1/futures/account/change_leverage", body={
            "symbol": contract, "marginCoin": "USDT", "leverage": leverage,
        })
        return self._response_data(payload, self.venue)

    def set_margin_mode(self, symbol: str, margin_mode: str) -> Any:
        self._require_live_unlock()
        margin_mode = str(margin_mode).lower()
        if margin_mode not in {"isolated", "cross"}:
            raise ExchangeError("margin_mode must be isolated or cross")
        api_mode = "ISOLATION" if margin_mode == "isolated" else "CROSS"
        payload = self._signed_request("POST", "/api/v1/futures/account/change_margin_mode", body={
            "symbol": self._normal_symbol(symbol), "marginCoin": "USDT", "marginMode": api_mode,
        })
        return self._response_data(payload, self.venue)

    def get_order_detail(self, order_id: str) -> dict[str, Any]:
        payload = self._signed_request(
            "GET", "/api/v1/futures/trade/get_order_detail", params={"orderId": str(order_id)}
        )
        data = self._response_data(payload, self.venue)
        if not isinstance(data, dict):
            raise ExchangeError("Bitunix returned an invalid order detail")
        return data

    def get_pending_position_tpsl(
        self, symbol: str, position_id: str
    ) -> list[dict[str, Any]]:
        payload = self._signed_request(
            "GET", "/api/v1/futures/tpsl/get_pending_orders",
            params={"symbol": self._normal_symbol(symbol), "positionId": str(position_id)},
        )
        rows = self._response_data(payload, self.venue)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ExchangeError("Bitunix returned an invalid pending TP/SL list")
        return rows

    def place_position_tpsl(
        self, symbol: str, position_id: str, tp_price: Any = None, sl_price: Any = None
    ) -> dict[str, Any]:
        return self._position_tpsl_request(
            "/api/v1/futures/tpsl/position/place_order", symbol, position_id,
            tp_price, sl_price,
        )

    def modify_position_tpsl(
        self, symbol: str, position_id: str, tp_price: Any = None, sl_price: Any = None
    ) -> dict[str, Any]:
        return self._position_tpsl_request(
            "/api/v1/futures/tpsl/position/modify_order", symbol, position_id,
            tp_price, sl_price,
        )

    def _position_tpsl_request(
        self, path: str, symbol: str, position_id: str,
        tp_price: Any = None, sl_price: Any = None,
    ) -> dict[str, Any]:
        self._require_live_unlock()
        if not position_id:
            raise ExchangeError("Bitunix position ID is required for TP/SL protection")
        if tp_price is None and sl_price is None:
            raise ExchangeError("At least one TP or SL price is required")
        body: dict[str, Any] = {
            "symbol": self._normal_symbol(symbol), "positionId": str(position_id),
        }
        if tp_price is not None:
            body.update({"tpPrice": str(_finite_positive(tp_price, "take-profit price")),
                         "tpStopType": "MARK_PRICE"})
        if sl_price is not None:
            body.update({"slPrice": str(_finite_positive(sl_price, "stop-loss price")),
                         "slStopType": "MARK_PRICE"})
        payload = self._signed_request("POST", path, body=body)
        data = self._response_data(payload, self.venue)
        return data if isinstance(data, dict) else {"result": data}

    def cancel_position_tpsl(self, symbol: str, order_id: str) -> dict[str, Any]:
        self._require_live_unlock()
        payload = self._signed_request(
            "POST", "/api/v1/futures/tpsl/cancel_order", body={
                "symbol": self._normal_symbol(symbol), "orderId": str(order_id),
            }
        )
        data = self._response_data(payload, self.venue)
        return data if isinstance(data, dict) else {"result": data}

    def _require_credentials(self) -> None:
        if not self.credentials_configured:
            raise LiveTradingLocked("Bitunix API credentials are not configured")

    def _require_live_unlock(self) -> None:
        if not live_unlock_enabled():
            raise LiveTradingLocked("LIVE is locked; set HYPERFLOW_LIVE_UNLOCKED=true explicitly")
        self._require_credentials()

    def place_futures_order(
        self,
        symbol: str,
        side: str,
        quantity: Any,
        leverage: int,
        margin_mode: str = "isolated",
        order_type: str = "MARKET",
        price: Any = None,
        tp_price: Any = None,
        sl_price: Any = None,
        client_id: str | None = None,
        post_only: bool = False,
    ) -> dict[str, Any]:
        """Set risk parameters then submit a Bitunix Futures OPEN order."""
        self._require_live_unlock()
        side = str(side).upper()
        if side not in {"LONG", "SHORT"}:
            raise ExchangeError("side must be LONG or SHORT")
        order_type = str(order_type).upper()
        if order_type not in {"MARKET", "LIMIT"}:
            raise ExchangeError("order_type must be MARKET or LIMIT")
        contract = self._normal_symbol(symbol)
        selected: dict[str, Any] | None = None
        for row in self.get_futures_symbols():
            if _symbol_key(row.get("symbol")) == contract:
                selected = row
                break
        if selected is None:
            raise ExchangeError(f"{contract} is not listed on Bitunix Futures")
        status = str(selected.get("symbolStatus") or "OPEN").upper()
        if status != "OPEN" or selected.get("isApiSupported") is False:
            raise ExchangeError(f"{contract} is not currently API-tradable on Bitunix")
        precision = selected.get("basePrecision")
        if precision is None:
            precision = selected.get("qtyPrecision") or selected.get("quantityPrecision") or selected.get("volumePrecision")
        qty_text = _quantity_text(quantity, precision)
        try:
            qty_value = Decimal(qty_text)
            minimum = Decimal(str(selected.get("minTradeVolume", "0") or "0"))
            maximum_raw = selected.get("maxMarketOrderVolume") if order_type == "MARKET" else selected.get("maxLimitOrderVolume")
            maximum = Decimal(str(maximum_raw)) if maximum_raw not in (None, "") else None
            max_leverage = int(selected.get("maxLeverage", 5) or 5)
            min_leverage = int(selected.get("minLeverage", 1) or 1)
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            raise ExchangeError("Bitunix returned invalid contract limits") from None
        if qty_value < minimum or (maximum is not None and qty_value > maximum):
            raise ExchangeError("Order quantity is outside the Bitunix contract limits")
        if isinstance(leverage, bool) or not isinstance(leverage, int) or not min_leverage <= leverage <= min(5, max_leverage):
            raise ExchangeError(f"LIVE leverage exceeds the Bitunix contract limit (max {min(5, max_leverage)}x)")
        price_text = None if price is None else str(_finite_positive(price, "limit price"))
        if order_type == "LIMIT" and price_text is None:
            raise ExchangeError("A limit order requires a positive price")
        if post_only and order_type != "LIMIT":
            raise ExchangeError("post_only requires a LIMIT order")
        if client_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(client_id)):
            raise ExchangeError("client_id must be 1-32 letters, digits, underscores, or hyphens")

        # This performs an exact read-back and refuses symbol-wide mutations
        # whenever an open position or pending order exists for the symbol.
        self.ensure_order_configuration(symbol, leverage, margin_mode)

        body: dict[str, Any] = {
            "symbol": contract,
            "side": "BUY" if side == "LONG" else "SELL",
            "orderType": order_type,
            "qty": qty_text,
            "tradeSide": "OPEN",
            "reduceOnly": False,
        }
        if price_text is not None:
            body["price"] = price_text
            body["effect"] = "POST_ONLY" if post_only else "GTC"
        if tp_price is not None:
            body["tpPrice"] = str(_finite_positive(tp_price, "take-profit price"))
            body["tpStopType"] = "MARK_PRICE"
            body["tpOrderType"] = "MARKET"
        if sl_price is not None:
            body["slPrice"] = str(_finite_positive(sl_price, "stop-loss price"))
            body["slStopType"] = "MARK_PRICE"
            body["slOrderType"] = "MARKET"
        if client_id:
            body["clientId"] = str(client_id)
        payload = self._signed_request("POST", "/api/v1/futures/trade/place_order", body=body)
        data = self._response_data(payload, self.venue)
        if not isinstance(data, dict) or not data.get("orderId"):
            raise ExchangeError("Bitunix did not confirm the futures order")
        return {
            **data,
            "venue": self.venue, "symbol": contract, "side": side,
            "quantity": qty_text,
            "clientId": str(client_id or data.get("clientId") or ""),
        }

    def close_futures_order(self, position_id: str) -> dict[str, Any]:
        """Close one position by its official position ID (safe under entry lock)."""
        self._require_live_unlock()
        if not position_id or len(str(position_id)) > 64:
            raise ExchangeError("A valid Bitunix position ID is required to close")
        payload = self._signed_request(
            "POST", "/api/v1/futures/trade/flash_close_position",
            body={"positionId": str(position_id)},
        )
        data = self._response_data(payload, self.venue)
        return {
            "venue": self.venue,
            "positionId": str(position_id),
            "confirmed": True,
            "exchange_response": data if isinstance(data, (dict, list, str, int, float, bool)) else None,
        }

    def cancel_futures_order(self, order_id: str) -> dict[str, Any]:
        """Cancel one unfilled/partially-filled order by its official order ID."""
        self._require_live_unlock()
        if not order_id or len(str(order_id)) > 64:
            raise ExchangeError("A valid Bitunix order ID is required to cancel")
        payload = self._signed_request(
            "POST", "/api/v1/futures/trade/cancel_order",
            body={"orderId": str(order_id)},
        )
        data = self._response_data(payload, self.venue)
        return {
            "venue": self.venue,
            "orderId": str(order_id),
            "confirmed": True,
            "exchange_response": data if isinstance(data, (dict, list, str, int, float, bool)) else None,
        }


class LBankFuturesAdapter(_RestAdapter):
    """LBank public futures market-data adapter; private futures stays disabled."""

    venue = "lbank"
    base_url = LBANK_FUTURES_URL
    key_env = "LBANK_API_KEY"
    secret_env = "LBANK_API_SECRET"

    def get_live_ticker(self, symbol: str) -> dict[str, Any]:
        requested = _symbol_key(symbol)
        if not requested:
            raise ExchangeError("symbol is required")
        payload = self._request_json(
            "GET", "/cfd/openApi/v1/pub/marketData", params={"productGroup": "SwapU"}
        )
        rows = self._response_data(payload, self.venue)
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ExchangeError("LBank returned an invalid futures ticker list")
        item = next((
            row for row in rows if isinstance(row, dict)
            and _symbol_key(row.get("symbol")) in {requested, requested + "USDT"}
        ), None)
        if item is None:
            raise ExchangeError(f"{symbol} was not found in LBank Futures market data")
        mark = (
            item.get("markedPrice") or item.get("markPrice") or item.get("mark_price")
            or item.get("lastPrice") or item.get("last") or item.get("price")
        )
        price = _finite_positive(mark, "ticker price")
        return {
            "venue": self.venue,
            "symbol": str(item.get("symbol") or symbol).upper(),
            "price": price,
            "mark_price": price,
            "last_price": price,
            "ts": time.time(),
        }

    def get_account_balance(self, asset: str = "USDT") -> dict[str, Any]:
        # The public API does not verify private API-key permissions or balances.
        # Do not call guessed private endpoints for a real-money account.
        raise ExchangeError(
            "LBank Futures private balance endpoint is not verified; account test and LIVE remain disabled"
        )

    def place_futures_order(self, *_: Any, **__: Any) -> dict[str, Any]:
        raise LiveTradingLocked(
            "LBank Futures live orders are disabled until official private API endpoints are verified"
        )

    def close_futures_order(self, *_: Any, **__: Any) -> dict[str, Any]:
        raise LiveTradingLocked(
            "LBank Futures live close orders are disabled until official private API endpoints are verified"
        )


class HyperliquidLiveAdapter(_RestAdapter):
    """Hyperliquid perpetual live-execution standby guard (stdlib only).

    Credentials are read ONLY from environment variables (``HL_WALLET_ADDRESS``
    and ``HL_API_PRIVATE_KEY``) and are NEVER written to SQLite, JSON, logs, or
    HTTP responses. Actual L1 order submission requires EIP-712 signing
    (``eth_account``), which is intentionally not bundled in this
    zero-dependency core; live order methods remain hard-locked until an
    explicit signer and ``HYPERFLOW_HL_LIVE_UNLOCKED=true`` are provided.
    """

    venue = "hyperliquid"
    base_url = HYPERLIQUID_API_URL
    key_env = "HL_WALLET_ADDRESS"
    secret_env = "HL_API_PRIVATE_KEY"

    @staticmethod
    def _mask_address(addr: str) -> str:
        clean = str(addr or "").strip()
        if len(clean) < 10:
            return ""
        return f"{clean[:6]}…{clean[-4:]}"

    def credentials_status(self) -> dict[str, Any]:
        wallet_set = bool(self.api_key and self.api_key.startswith("0x") and len(self.api_key) == 42)
        key_set = bool(self.api_secret)
        unlocked = str(os.environ.get("HYPERFLOW_HL_LIVE_UNLOCKED", "")).strip().lower() == "true"
        try:
            import eth_account  # type: ignore[import-not-found]
            signer_available = bool(eth_account)
        except ImportError:
            signer_available = False
        return {
            "venue": self.venue,
            "wallet_configured": wallet_set,
            "wallet_masked": self._mask_address(self.api_key) if wallet_set else "",
            "private_key_configured": key_set,
            "env_unlocked": unlocked,
            "signer_available": signer_available,
            "ready_for_live": bool(wallet_set and key_set and unlocked and signer_available),
        }

    def get_account_balance(self, asset: str = "USDC") -> dict[str, Any]:
        if not self.api_key:
            raise ExchangeError("HL_WALLET_ADDRESS is not configured in environment")
        payload = self._request_json(
            "POST", "/info", body={"type": "clearinghouseState", "user": self.api_key}
        )
        summary = payload.get("marginSummary") if isinstance(payload, dict) else None
        if not isinstance(summary, dict):
            raise ExchangeError("Hyperliquid returned an unexpected clearinghouseState")
        equity = _finite_nonnegative(summary.get("accountValue", 0), "equity")
        margin = _finite_nonnegative(summary.get("totalMarginUsed", 0), "margin")
        withdrawable = _finite_nonnegative(payload.get("withdrawable", 0), "withdrawable")
        return {
            "venue": self.venue,
            "asset": asset.upper(),
            "available": withdrawable,
            "margin": margin,
            "equity": equity,
            "position_mode": "ONE_WAY",
            "checked_at": time.time(),
        }

    def place_futures_order(self, *_: Any, **__: Any) -> dict[str, Any]:
        status = self.credentials_status()
        if not status["env_unlocked"]:
            raise LiveTradingLocked(
                "Hyperliquid live trading is locked (set HYPERFLOW_HL_LIVE_UNLOCKED=true and enable toggle)"
            )
        if not (status["wallet_configured"] and status["private_key_configured"]):
            raise LiveTradingLocked(
                "Hyperliquid live trading requires HL_WALLET_ADDRESS and HL_API_PRIVATE_KEY environment variables"
            )
        if not status["signer_available"]:
            raise LiveTradingLocked(
                "Hyperliquid EIP-712 signing requires eth_account; zero-dependency core remains in standby"
            )
        raise LiveTradingLocked(
            "Hyperliquid live order signing integration is in standby — verify signer contract before enabling"
        )

    def close_futures_order(self, *_: Any, **__: Any) -> dict[str, Any]:
        return self.place_futures_order()


def make_exchange_adapter(venue: str, **kwargs: Any) -> _RestAdapter:
    normalized = str(venue).strip().lower()
    if normalized == "bitunix":
        return BitunixFuturesAdapter(**kwargs)
    if normalized == "lbank":
        return LBankFuturesAdapter(**kwargs)
    if normalized == "hyperliquid":
        return HyperliquidLiveAdapter(**kwargs)
    raise ExchangeError("execution_venue must be paper, bitunix, hyperliquid, or lbank")
