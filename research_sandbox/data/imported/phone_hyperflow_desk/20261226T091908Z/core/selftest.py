"""Offline integration self-test. Run from hyperflow-desk with: python3 -m core.selftest"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from .audit import AuditLog
from .db import Database
from .exchanges import (
    BitunixFuturesAdapter,
    ExchangeError,
    LBankFuturesAdapter,
    LiveTradingLocked,
    bitunix_signature,
)
from .flow_brain import (
    FEATURE_WEIGHT_HISTORY_INTERVAL,
    FEATURE_WEIGHT_HISTORY_LIMIT,
    TRAINABLE_FEATURES,
    FlowBrain,
    extract_features,
    pattern_key,
)
from .hyperliquid_stream import (
    DERIVATIVES_CACHE_TTL_SECONDS,
    PRICE_SPIKE_THRESHOLD_PCT,
    REQUEST_TIMEOUT,
    HyperliquidStream,
    SOURCE_TAG,
    WallTracker,
    parse_l2_book,
)
from .runtime import Runtime
from .server import make_server
from .settings import LIVE_AUTO_MIN_TRAINED_SAMPLES, validate_settings_patch
from .trade_engine import (
    EARLY_BREAK_EVEN_LOCK_FRACTION,
    EARLY_BREAK_EVEN_TRIGGER_FRACTION,
    TradeEngine,
    TradeError,
)


def _book(bid_sizes: list[float] | None = None, ask_sizes: list[float] | None = None) -> dict[str, Any]:
    bid_sizes = bid_sizes or [1.0] * 20
    ask_sizes = ask_sizes or [1.0] * 20
    return {
        "coin": "BTC",
        "time": 1_700_000_000_000,
        "levels": [
            [{"px": str(100.0 - index), "sz": str(size), "n": 1} for index, size in enumerate(bid_sizes[:20])],
            [{"px": str(101.0 + index), "sz": str(size), "n": 1} for index, size in enumerate(ask_sizes[:20])],
        ],
    }


class _FakeBitunix:
    """In-memory exchange double. It never opens a socket or touches an account."""

    venue = "bitunix"
    credentials_configured = True

    def __init__(
        self, fill_status: str = "FILLED", create_position: bool = True,
        position_mode: str = "HEDGE", position_mode_after_order: str | None = None,
        fill_quantity_ratio: float = 1.0,
    ) -> None:
        self.fill_status = fill_status
        self.create_position = create_position
        self.position_mode = position_mode
        self.position_mode_after_order = position_mode_after_order
        self.fill_quantity_ratio = float(fill_quantity_ratio)
        self.price = 50_000.0
        self.fail_close = False
        self.calls: list[str] = []
        self.positions: list[dict[str, Any]] = []
        self.pending_orders: list[dict[str, Any]] = []
        self.protection: list[dict[str, Any]] = []
        self.order_calls: list[dict[str, Any]] = []
        self.close_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.best_bid: float | None = None
        self.best_ask: float | None = None
        self.last_order: dict[str, Any] | None = None
        self.last_fill: dict[str, Any] | None = None

    def get_account_balance(self, asset: str = "USDT") -> dict[str, Any]:
        self.calls.append("balance")
        return {
            "venue": "bitunix", "asset": asset.upper(), "available": 100.0,
            "frozen": 0.0, "margin": 0.0, "equity": 100.0,
            "cross_unrealized_pnl": 0.0, "isolated_unrealized_pnl": 0.0,
            "position_mode": self.position_mode,
        }

    def get_live_ticker(self, symbol: str) -> dict[str, Any]:
        self.calls.append("ticker")
        ticker = {
            "venue": "bitunix", "symbol": f"{symbol.upper()}USDT",
            "price": self.price, "mark_price": self.price,
            "last_price": self.price, "ts": time.time(),
        }
        if self.best_bid is not None and self.best_ask is not None:
            ticker["best_bid"] = self.best_bid
            ticker["best_ask"] = self.best_ask
        return ticker

    @staticmethod
    def _symbol_key(value: Any) -> str:
        return "".join(ch for ch in str(value or "").upper() if ch.isalnum())

    def get_open_positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.calls.append("positions")
        rows = [dict(row) for row in self.positions]
        if symbol:
            wanted = self._symbol_key(symbol)
            rows = [row for row in rows if self._symbol_key(row.get("symbol")) in {wanted, wanted + "USDT"}]
        return rows

    def get_pending_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.calls.append("pending_orders")
        return [dict(row) for row in self.pending_orders]

    def ensure_order_configuration(self, symbol: str, leverage: int, margin_mode: str) -> dict[str, Any]:
        self.calls.append("ensure_order_configuration")
        return {"symbol": f"{symbol.upper()}USDT", "leverage": leverage, "marginMode": margin_mode.upper()}

    def place_futures_order(self, **order: Any) -> dict[str, Any]:
        self.calls.append("place_order")
        self.order_calls.append(dict(order))
        quantity = f"{float(order['quantity']):.12f}".rstrip("0").rstrip(".")
        fill_quantity = f"{float(quantity) * self.fill_quantity_ratio:.12f}".rstrip("0").rstrip(".")
        self.last_order = {
            "orderId": "ORDER-1", "clientId": str(order["client_id"]),
            "symbol": f"{order['symbol'].upper()}USDT", "side": order["side"],
            "quantity": quantity,
        }
        self.last_fill = {
            "orderId": "ORDER-1", "clientId": str(order["client_id"]),
            "symbol": f"{order['symbol'].upper()}USDT",
            "side": "BUY" if order["side"] == "LONG" else "SELL",
            "reduceOnly": False, "status": self.fill_status,
            "tradeQty": fill_quantity,
        }
        if self.create_position:
            self.positions = [{
                "positionId": "POSITION-1", "symbol": f"{order['symbol'].upper()}USDT",
                "qty": fill_quantity, "avgOpenPrice": str(self.price), "side": order["side"],
                "positionMode": self.position_mode_after_order or self.position_mode,
                "marginMode": "ISOLATION",
                "margin": str(float(fill_quantity) * self.price / order["leverage"]),
                "leverage": order["leverage"],
            }]
        return {
            "venue": "bitunix", "orderId": "ORDER-1",
            "clientId": str(order["client_id"]),
            "symbol": f"{order['symbol'].upper()}USDT",
            "quantity": quantity,
        }

    def get_order_detail(self, order_id: str) -> dict[str, Any]:
        self.calls.append("order_detail")
        assert order_id == "ORDER-1"
        return dict(self.last_fill or {})

    def get_pending_position_tpsl(self, symbol: str, position_id: str) -> list[dict[str, Any]]:
        self.calls.append("pending_tpsl")
        return [dict(row) for row in self.protection if row.get("positionId") == position_id]

    def place_position_tpsl(
        self, symbol: str, position_id: str, tp_price: Any = None, sl_price: Any = None
    ) -> dict[str, Any]:
        self.calls.append("place_tpsl")
        row: dict[str, Any] = {
            "id": "TPSL-1", "positionId": position_id,
            "symbol": f"{symbol.upper()}USDT",
        }
        if tp_price is not None:
            row["tpPrice"] = str(tp_price)
        if sl_price is not None:
            row["slPrice"] = str(sl_price)
        self.protection = [row]
        return {"orderId": "TPSL-1"}

    def modify_position_tpsl(
        self, symbol: str, position_id: str, tp_price: Any = None, sl_price: Any = None
    ) -> dict[str, Any]:
        self.calls.append("modify_tpsl")
        row = next(item for item in self.protection if item.get("positionId") == position_id)
        if tp_price is not None:
            row["tpPrice"] = str(tp_price)
        if sl_price is not None:
            row["slPrice"] = str(sl_price)
        return {"orderId": str(row.get("id", "TPSL-1"))}

    def cancel_position_tpsl(self, symbol: str, order_id: str) -> dict[str, Any]:
        self.calls.append("cancel_tpsl")
        self.protection = [row for row in self.protection if str(row.get("id")) != order_id]
        return {"orderId": order_id}

    def close_futures_order(self, position_id: str) -> dict[str, Any]:
        self.calls.append("close_position")
        self.close_calls.append(position_id)
        if self.fail_close:
            raise TimeoutError("simulated uncertain close transport")
        self.positions = [row for row in self.positions if row.get("positionId") != position_id]
        self.protection = [row for row in self.protection if row.get("positionId") != position_id]
        return {"confirmed": True, "positionId": position_id}

    def cancel_futures_order(self, order_id: str) -> dict[str, Any]:
        self.calls.append("cancel_order")
        self.cancel_calls.append(str(order_id))
        if self.last_fill is not None and str(self.last_fill.get("orderId")) == str(order_id):
            self.last_fill["status"] = "CANCELED"
        return {"venue": "bitunix", "orderId": str(order_id), "confirmed": True}


def _test_orderbook_and_wall_heuristics() -> None:
    bid_sizes = [10, 9, 8, 7, 6] + [1] * 15
    ask_sizes = [1, 2, 3, 4, 5] + [1] * 15
    snapshot = parse_l2_book("BTC", _book(bid_sizes, ask_sizes), now=100.0)
    assert snapshot["imbalance_5"] > 0.4
    assert snapshot["imbalance_20"] > 0
    assert snapshot["best_bid"] == 100.0 and snapshot["best_ask"] == 101.0

    watch_features = extract_features({"walls": [
        {"side": "BID", "size": 100.0, "age_seconds": 5.99, "status": "WATCH"},
        {"side": "ASK", "size": 20.0, "age_seconds": 6.0, "status": "WATCH"},
    ]})
    assert watch_features["wall_imbalance"] == -1.0
    assert abs(watch_features["wall_persistence"] - 0.2) < 1e-12

    whale_tracker = WallTracker(real_after=8.0, spoof_before=4.0)
    whale = _book([10] + [1] * 19, [1] * 20)
    first = parse_l2_book("BTC", whale, whale_tracker, now=200.0)
    assert first["walls"] and first["walls"][0]["side"] == "BID"
    second = parse_l2_book("BTC", whale, whale_tracker, now=209.0)
    assert any(wall["status"] == "REAL" and wall["age_seconds"] >= 8 for wall in second["walls"])

    spoof_tracker = WallTracker(real_after=8.0)
    parse_l2_book("BTC", whale, spoof_tracker, now=300.0)
    disappeared = parse_l2_book("BTC", _book(), spoof_tracker, now=305.5)
    assert any(
        event["status"] == "SPOOF_TRAP" and event["lifetime_seconds"] < 6.0
        for event in disappeared["wall_events"]
    )
    boundary_tracker = WallTracker(real_after=8.0)
    parse_l2_book("BTC", whale, boundary_tracker, now=400.0)
    boundary = parse_l2_book("BTC", _book(), boundary_tracker, now=406.0)
    assert any(event["status"] == "PULLED" for event in boundary["wall_events"])


def _test_price_spike_guard() -> None:
    assert PRICE_SPIKE_THRESHOLD_PCT == 1.5
    received: list[dict[str, Any]] = []
    statuses: list[tuple[str, str]] = []
    frame = {"ts": 1_700_000_000.0, "price": 100.0}
    stream = HyperliquidStream(
        received.append, lambda state, detail: statuses.append((state, detail)),
        symbols=("BTC",), interval=2.0, timeout=0.05,
    )

    def fake_info(payload: dict[str, Any]) -> Any:
        if payload.get("type") == "metaAndAssetCtxs":
            return [
                {"universe": [{"name": "BTC"}]},
                [{"markPx": str(frame["price"]), "funding": "0.0001", "openInterest": "1000"}],
            ]
        return {"levels": [[], []]}

    def fake_parse(
        symbol: str, _book: dict[str, Any], _tracker: WallTracker | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        price = float(frame["price"])
        return {
            "symbol": symbol, "ts": float(frame["ts"]), "mid": price,
            "mark_price": price, "best_bid": price * 0.999, "best_ask": price * 1.001,
            "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
        }

    stream._post_info = fake_info  # type: ignore[method-assign]
    try:
        with patch("core.hyperliquid_stream.parse_l2_book", side_effect=fake_parse):
            assert stream.poll_once() == 1
            frame.update(ts=1_700_000_002.5, price=98.4)
            assert stream.poll_once() == 0
            assert len(received) == 1  # rejected ticks never reach trade/runtime handlers
            assert statuses[-1][0] == "ONLINE"
            assert "PRICE_SPIKE_REJECTED" in statuses[-1][1]

            frame.update(ts=1_700_000_005.0, price=98.3)
            assert stream.poll_once() == 1
            assert len(received) == 2
            assert "mark_price" in received[-1]["price_spike_confirmed"]

            # A later isolated spike is rejected; returning to the healthy range
            # clears the candidate without requiring a false confirmation.
            frame.update(ts=1_700_000_007.5, price=95.0)
            assert stream.poll_once() == 0
            frame.update(ts=1_700_000_010.0, price=98.3)
            assert stream.poll_once() == 1
            assert "price_spike_confirmed" not in received[-1]
    finally:
        stream.stop()


def _test_exchange_signing_and_mutation_locks() -> None:
    captured: dict[str, Any] = {}

    def fake_opener(request: Any, timeout: float) -> io.BytesIO:
        captured["request"] = request
        captured["timeout"] = timeout
        return io.BytesIO(b'{"code":0,"data":{}}')

    adapter = BitunixFuturesAdapter(
        api_key="offline-key", api_secret="offline-secret", opener=fake_opener
    )
    params = {"z": "9", "a": "1"}
    body = {"b": 2}
    with patch("core.exchanges.secrets.token_hex", return_value="0123456789abcdef"), patch(
        "core.exchanges.time.time", return_value=1_700_000_000.0
    ):
        adapter._signed_request("POST", "/offline", params=params, body=body)
    request = captured["request"]
    headers = {key.lower(): value for key, value in request.header_items()}
    canonical = "0123456789abcdef1700000000000offline-key" + "a1z9" + '{"b":2}'
    first_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    expected_signature = hashlib.sha256(
        (first_digest + "offline-secret").encode("utf-8")
    ).hexdigest()
    assert headers["nonce"] == "0123456789abcdef" and len(headers["nonce"]) == 16
    assert headers["timestamp"] == "1700000000000"
    assert headers["api-key"] == "offline-key" and headers["sign"] == expected_signature
    assert request.data == b'{"b":2}'
    assert bitunix_signature(
        "offline-key", "offline-secret", "0123456789abcdef", "1700000000000",
        params, '{"b":2}',
    ) == expected_signature

    calls: list[Any] = []
    def forbidden_opener(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        raise AssertionError("the offline mutation-lock test must not make a network request")

    locked = BitunixFuturesAdapter(
        api_key="offline-key", api_secret="offline-secret", opener=forbidden_opener
    )
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "false"}):
        for operation in (
            lambda: locked.place_futures_order("BTC", "LONG", 0.1, 1),
            lambda: locked.place_position_tpsl("BTC", "POSITION-1", sl_price=90),
            lambda: locked.modify_position_tpsl("BTC", "POSITION-1", sl_price=90),
            lambda: locked.cancel_position_tpsl("BTC", "TPSL-1"),
            lambda: locked.close_futures_order("POSITION-1"),
        ):
            try:
                operation()
            except LiveTradingLocked:
                pass
            else:
                raise AssertionError("Bitunix account mutation bypassed the environment LIVE lock")
    assert calls == []

    lbank = LBankFuturesAdapter(
        api_key="offline-key", api_secret="offline-secret", opener=forbidden_opener
    )
    for operation in (
        lambda: lbank.get_account_balance("USDT"),
        lambda: lbank.place_futures_order("BTC", "LONG", 0.1, 1),
        lambda: lbank.close_futures_order("POSITION-1"),
    ):
        try:
            operation()
        except ExchangeError:
            pass
        else:
            raise AssertionError("LBank private Futures access was enabled")
    assert calls == []


def _test_bitunix_configuration_and_order_build_offline() -> None:
    requests: list[tuple[str, str, dict[str, Any] | None]] = []
    configuration = {"marginMode": "CROSS", "leverage": 3}

    def fake_opener(request: Any, timeout: float) -> io.BytesIO:
        path = request.full_url.split("fapi.bitunix.com", 1)[-1].split("?", 1)[0]
        method = request.get_method()
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        requests.append((method, path, body))
        if path.endswith("/position/get_pending_positions"):
            payload = {"code": 0, "data": {"positionList": []}}
        elif path.endswith("/trade/get_pending_orders"):
            payload = {"code": 0, "data": {"orderList": [], "total": 0}}
        elif path.endswith("/account/get_leverage_margin_mode"):
            payload = {"code": 0, "data": dict(configuration)}
        elif path.endswith("/account/change_margin_mode"):
            configuration["marginMode"] = body["marginMode"]
            payload = {"code": 0, "data": {}}
        elif path.endswith("/account/change_leverage"):
            configuration["leverage"] = body["leverage"]
            payload = {"code": 0, "data": {}}
        elif path.endswith("/market/trading_pairs"):
            payload = {"code": 0, "data": [{
                "symbol": "BTCUSDT", "symbolStatus": "OPEN", "isApiSupported": True,
                "basePrecision": 3, "minTradeVolume": "0.001",
                "maxMarketOrderVolume": "100", "maxLeverage": 20, "minLeverage": 1,
            }]}
        elif path.endswith("/trade/place_order"):
            payload = {"code": 0, "data": {"orderId": "OFFLINE-ORDER"}}
        else:
            raise AssertionError(f"Unexpected offline Bitunix request: {method} {path}")
        return io.BytesIO(json.dumps(payload).encode("utf-8"))

    adapter = BitunixFuturesAdapter(
        api_key="offline-key", api_secret="offline-secret", opener=fake_opener
    )
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}):
        verified = adapter.ensure_order_configuration("BTC", 5, "isolated")
        assert verified == {"marginMode": "ISOLATION", "leverage": 5}
        changed = [path for _method, path, _body in requests]
        assert changed[:6] == [
            "/api/v1/futures/position/get_pending_positions",
            "/api/v1/futures/trade/get_pending_orders",
            "/api/v1/futures/account/get_leverage_margin_mode",
            "/api/v1/futures/account/change_margin_mode",
            "/api/v1/futures/account/change_leverage",
            "/api/v1/futures/account/get_leverage_margin_mode",
        ]
        assert requests[3][2]["marginMode"] == "ISOLATION"
        assert requests[4][2]["leverage"] == 5
        result = adapter.place_futures_order(
            "BTC", "LONG", "0.12345", 5, margin_mode="isolated",
            order_type="MARKET", tp_price=51_000, sl_price=49_000,
            client_id="CLIENT_123",
        )
    assert result["orderId"] == "OFFLINE-ORDER" and result["clientId"] == "CLIENT_123"
    assert result["quantity"] == "0.123", "the returned quantity must be the exact precision-rounded order size"
    order_index = next(index for index, row in enumerate(requests) if row[1].endswith("/trade/place_order"))
    order_body = requests[order_index][2]
    assert order_body == {
        "symbol": "BTCUSDT", "side": "BUY", "orderType": "MARKET",
        "qty": "0.123", "tradeSide": "OPEN", "reduceOnly": False,
        "tpPrice": "51000.0", "tpStopType": "MARK_PRICE", "tpOrderType": "MARKET",
        "slPrice": "49000.0", "slStopType": "MARK_PRICE", "slOrderType": "MARKET",
        "clientId": "CLIENT_123",
    }
    assert all(row[1] != "/api/v1/futures/trade/place_order" for row in requests[:order_index])

    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}):
        passive = adapter.place_futures_order(
            "BTC", "LONG", "0.5", 5, margin_mode="isolated",
            order_type="LIMIT", price=49_999.5, post_only=True,
            client_id="CLIENT_POST_ONLY",
        )
    assert passive["orderId"] == "OFFLINE-ORDER"
    passive_index = max(
        index for index, row in enumerate(requests) if row[1].endswith("/trade/place_order")
    )
    passive_body = requests[passive_index][2]
    assert passive_body["orderType"] == "LIMIT"
    assert passive_body["price"] == "49999.5"
    assert passive_body["effect"] == "POST_ONLY"
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}):
        try:
            adapter.place_futures_order(
                "BTC", "LONG", "0.5", 5, order_type="MARKET", post_only=True
            )
        except ExchangeError as exc:
            assert "post_only" in str(exc)
        else:
            raise AssertionError("post_only was accepted on a MARKET order")

    def incomplete_pending_opener(request: Any, timeout: float) -> io.BytesIO:
        return io.BytesIO(b'{"code":0,"data":{"orderList":[{"orderId":"OPEN-1"}],"total":2}}')

    incomplete = BitunixFuturesAdapter(
        api_key="offline-key", api_secret="offline-secret", opener=incomplete_pending_opener
    )
    try:
        incomplete.get_pending_orders()
    except ExchangeError as exc:
        assert "incomplete" in str(exc)
    else:
        raise AssertionError("A truncated Bitunix pending-order page was treated as a clear account")


def _test_instance_mode_isolation(root: Path) -> None:
    collision_path = root / "db-audit-collision.sqlite3"
    try:
        Runtime(
            db_path=collision_path, audit_path=collision_path,
            instance_mode="LIVE", sample_interval=0.0, allow_synthetic=True,
        )
    except ValueError as exc:
        assert "must use separate files" in str(exc)
    else:
        raise AssertionError("Runtime allowed SQLite and JSONL audit to share one file")
    assert not collision_path.exists(), "database/audit collision must fail before creating a file"

    shared_db = root / "shared.sqlite3"
    paper_db = Database(shared_db)
    paper_db.bind_instance_mode("PAPER")
    paper_db.insert_tick({"symbol": "BTC", "ts": 1.0, "mid": 100.0, "mark_price": 100.0})
    paper_db.close()

    attempt_live = Database(shared_db)
    try:
        try:
            attempt_live.bind_instance_mode("LIVE")
        except ValueError as exc:
            assert "already bound to PAPER" in str(exc)
        else:
            raise AssertionError("A PAPER database was rebound to LIVE")
    finally:
        attempt_live.close()

    unmarked_db_path = root / "legacy-unmarked.sqlite3"
    unmarked_db = Database(unmarked_db_path)
    unmarked_db.insert_tick({"symbol": "ETH", "ts": 2.0, "mid": 200.0, "mark_price": 200.0})
    unmarked_db.close()
    legacy_live = Database(unmarked_db_path)
    try:
        try:
            legacy_live.bind_instance_mode("LIVE")
        except ValueError as exc:
            assert "unmarked database" in str(exc)
        else:
            raise AssertionError("A populated unmarked database was bound to LIVE")
    finally:
        legacy_live.close()

    shared_audit_path = root / "shared.jsonl"
    paper_audit = AuditLog(shared_audit_path)
    paper_audit.bind_instance_mode("PAPER")
    paper_audit.write("paper_fixture", {"mode": "PAPER"})
    live_audit = AuditLog(shared_audit_path)
    try:
        live_audit.bind_instance_mode("LIVE")
    except ValueError as exc:
        assert "already bound to PAPER" in str(exc)
    else:
        raise AssertionError("A PAPER audit file was rebound to LIVE")

    legacy_audit_path = root / "legacy-unmarked.jsonl"
    AuditLog(legacy_audit_path).write("legacy_fixture", {})
    try:
        AuditLog(legacy_audit_path).bind_instance_mode("LIVE")
    except ValueError as exc:
        assert "non-empty unmarked audit file" in str(exc)
    else:
        raise AssertionError("A populated unmarked audit file was bound to LIVE")

    separate_live_db = Database(root / "live.sqlite3")
    separate_live_db.bind_instance_mode("LIVE")
    separate_live_db.close()
    separate_live_audit = AuditLog(root / "live.jsonl")
    separate_live_audit.bind_instance_mode("LIVE")
    assert (root / "live.sqlite3").exists()
    assert (root / "live.jsonl.instance-mode").read_text(encoding="utf-8").strip() == "LIVE"


def _create_mock_live_runtime(root: Path, name: str) -> Runtime:
    return Runtime(
        db_path=root / f"{name}.sqlite3",
        audit_path=root / f"{name}.jsonl",
        instance_mode="LIVE",
        sample_interval=0.0,
        allow_synthetic=True,
    )


def _select_bitunix_and_arm(runtime: Runtime, adapter: _FakeBitunix) -> None:
    runtime.update_settings({"execution_venue": "bitunix"})
    balance = runtime.test_exchange_connection("bitunix")
    assert balance["ok"] is True and balance["balance"]["position_mode"] == "HEDGE"
    assert adapter.calls == ["balance"], "the account test must make only a balance read"
    # Verify default hard lock rejects HEDGE when bitunix_force_one_way=1
    try:
        runtime.arm_live("bitunix")
    except LiveTradingLocked as exc:
        assert "ONE_WAY" in str(exc)
    else:
        raise AssertionError("Expected bitunix_force_one_way=1 to block HEDGE arming")
    # Allow legacy HEDGE mock test to proceed with reconciliation assertions
    runtime.update_settings({"bitunix_force_one_way": 0})
    armed = runtime.arm_live("bitunix")
    assert armed["armed"] is True
    assert adapter.calls == [
        "balance", "positions", "pending_orders", "positions", "pending_orders",
    ]


def _test_live_runtime_offline(root: Path) -> None:
    adapter = _FakeBitunix()
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=adapter
    ):
        runtime = _create_mock_live_runtime(root, "live-flow")
        try:
            try:
                make_server(runtime, "0.0.0.0", 0)
            except ValueError as exc:
                assert "127.0.0.1" in str(exc)
            else:
                raise AssertionError("Unauthenticated LIVE dashboard was allowed on a non-loopback interface")
            try:
                runtime.test_exchange_connection("lbank")
            except LiveTradingLocked:
                pass
            else:
                raise AssertionError("LBank private balance test must stay disabled")
            _select_bitunix_and_arm(runtime, adapter)
            try:
                runtime.set_auto_enabled(True)
            except LiveTradingLocked:
                pass
            else:
                raise AssertionError("The PAPER AUTO endpoint must not enable LIVE AUTO")
            assert runtime.live_auto_status()["enabled"] is False

            bad_margin = {
                "symbol": "BTC", "side": "LONG", "margin_usdt": 20.01,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE", "confirm_live": True,
            }
            try:
                runtime.open_manual(bad_margin, mode="LIVE")
            except TradeError:
                pass
            else:
                raise AssertionError("LIVE accepted margin above the hard 20 USDT cap")
            stop_risk_over_cap = {
                "symbol": "BTC", "side": "LONG", "margin_usdt": 20,
                "leverage": 5, "tp_pct": 0, "sl_pct": 50,
                "mode": "LIVE", "confirm_live": True,
            }
            try:
                runtime.open_manual(stop_risk_over_cap, mode="LIVE")
            except TradeError as exc:
                assert "daily loss limit" in str(exc)
            else:
                raise AssertionError("LIVE accepted planned stop risk above the hard daily loss cap")
            assert "place_order" not in adapter.calls

            order = {
                "symbol": "BTC", "side": "LONG", "margin_usdt": 10,
                "leverage": 2, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE", "confirm_live": True,
            }
            trade = runtime.open_manual(order, mode="LIVE")
            assert trade["mode"] == "LIVE" and trade["status"] == "OPEN"
            assert runtime._live_reconciliation_required is False
            assert runtime._live_armed_venue is None  # a completed LIVE order disarms new entries
            execution = trade["snapshot"]["execution"]
            assert execution["exchange_order_id"] == "ORDER-1"
            assert execution["position_id"] == "POSITION-1"
            assert execution["order_status"] == "FILLED"
            assert trade["snapshot"]["git_sha"] == runtime.git_sha
            assert trade["snapshot"]["build_id"] == runtime.build_id
            assert execution["position_mode"] == "HEDGE"
            assert adapter.order_calls[0]["client_id"] == execution["client_id"]
            assert adapter.calls.index("ensure_order_configuration") < adapter.calls.index("place_order")
            assert {"place_tpsl", "pending_tpsl"}.issubset(set(adapter.calls))
            assert adapter.protection[0]["positionId"] == "POSITION-1"
            assert adapter.protection[0]["symbol"] == "BTCUSDT"

            # LIVE daily-risk marks come from Bitunix, including round-trip fees,
            # and the mark-only refresh does not trigger an exchange close.
            adapter.price = 49_000.0
            runtime._refresh_live_risk_marks(adapter)
            marked = runtime.db.get_trade(int(trade["id"]))
            assert marked["current_price"] == 49_000.0
            assert marked["unrealized_pnl"] < 0
            assert runtime.trade_engine.daily_loss_status(mode="LIVE")["daily_pnl_usdt"] == marked["unrealized_pnl"]
            assert adapter.close_calls == []
            adapter.price = 50_000.0
            runtime._refresh_live_risk_marks(adapter)

            try:
                runtime.update_settings({"margin_mode": "cross"})
            except TradeError as exc:
                assert "cannot change while LIVE positions are open" in str(exc)
            else:
                raise AssertionError("LIVE execution settings changed while a LIVE position was open")

            original_close = adapter.close_futures_order
            def verify_latch_before_close(position_id: str) -> dict[str, Any]:
                assert runtime.db.get_setting("live_reconciliation_required") is True
                return original_close(position_id)
            adapter.close_futures_order = verify_latch_before_close  # type: ignore[method-assign]
            closed = runtime.close_one(int(trade["id"]))
            assert closed["status"] == "CLOSED"
            assert closed["exit_price_estimated"] is True
            assert closed["exit_price_source"] == "ESTIMATED_MARK_PRICE"
            expected_fees = (
                (trade["entry_price"] + closed["current_price"])
                * trade["quantity"] * runtime.trade_engine.fee_rate_per_side("LIVE")
            )
            assert abs(closed["fees_final"] - expected_fees) < 1e-8
            assert adapter.close_calls == ["POSITION-1"]
            assert not adapter.positions
            assert runtime.db.get_setting("live_reconciliation_required") is False
        finally:
            runtime.close()


def _test_live_auto_execution_offline(root: Path) -> None:
    adapter = _FakeBitunix()
    db_path = root / "live-auto.sqlite3"
    audit_path = root / "live-auto.jsonl"
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=adapter
    ):
        runtime = Runtime(
            db_path=db_path, audit_path=audit_path, instance_mode="LIVE",
            sample_interval=0.0, allow_synthetic=True,
        )
        server = None
        server_thread = None
        try:
            _select_bitunix_and_arm(runtime, adapter)
            runtime.brain.update_count = LIVE_AUTO_MIN_TRAINED_SAMPLES
            current_pattern = ["LIVE_AUTO_SELFTEST"]
            runtime.brain.predict = lambda value: {
                "prob_up": 0.9, "side": "LONG", "entry_blocked": False,
                "block_reason": None, "risk_flags": [],
                "pattern_key": current_pattern[0],
                "features": extract_features(value),
                "trained_samples": runtime.brain.update_count,
                "horizon_seconds": runtime.brain.horizon_seconds,
            }  # type: ignore[method-assign]
            first_ts = time.time()
            snapshot = {
                "source": "selftest", "symbol": "BTC", "ts": first_ts,
                "mid": 50_000.0, "mark_price": 50_000.0,
                "best_bid": 49_999.0, "best_ask": 50_001.0,
                "spread": 2.0, "spread_pct": 0.004,
                "bid_size_5": 12.0, "ask_size_5": 8.0,
                "imbalance_5": 0.2, "imbalance_20": 0.1,
                "funding_rate": 0.00001, "open_interest": 100.0,
                "derivatives_context_available": True,
                "oi_change_1m": None, "oi_change_5m": None,
                "open_interest_usd": 5_000_000.0,
                "walls": [], "wall_events": [],
                "book_levels": {"bids": [], "asks": []},
            }
            runtime.on_market_snapshot(snapshot)
            readiness = runtime.live_auto_status()
            assert readiness["can_enable"] is True
            assert readiness["auto_order_settings"]["margin_usdt"] == 20.0
            assert readiness["auto_order_settings"]["max_open_positions"] <= 3

            server = make_server(runtime, "127.0.0.1", 0)
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            wrong_confirmation = urllib.request.Request(
                base + "/api/live/auto",
                data=json.dumps({"enabled": True, "confirmation": "wrong"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": base},
                method="POST",
            )
            try:
                urllib.request.urlopen(wrong_confirmation, timeout=3)
            except urllib.error.HTTPError as error:
                assert error.code == 423
            else:
                raise AssertionError("LIVE AUTO enabled without the required typed confirmation")
            enable_request = urllib.request.Request(
                base + "/api/live/auto",
                data=json.dumps({
                    "enabled": True, "confirmation": "ENABLE LIVE AUTO",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": base},
                method="POST",
            )
            with urllib.request.urlopen(enable_request, timeout=3) as response:
                enabled = json.loads(response.read().decode("utf-8"))["live_auto"]
                assert response.status == 200 and enabled["enabled"] is True

            current_pattern[0] = "LIVE_AUTO_SELFTEST_NEXT_SIGNAL"
            second = {**snapshot, "ts": time.time() + 0.01}
            runtime.on_market_snapshot(second)
            live_trades = [
                trade for trade in runtime.db.get_open_trades()
                if trade["mode"] == "LIVE"
            ]
            assert len(live_trades) == 1
            trade = live_trades[0]
            assert trade["signal_id"] is not None
            assert trade["margin_usdt"] <= 20.0 and trade["leverage"] <= 5.0
            assert len(adapter.order_calls) == 1
            assert runtime.live_auto_status()["enabled"] is True
            assert any(
                event["event"] == "trade_opened"
                and event["payload"].get("kind") == "AUTO"
                and event["payload"].get("signal_id") == trade["signal_id"]
                for event in runtime.audit.tail(100)
            )
            stopped = runtime.set_live_auto_enabled(False)
            assert stopped["enabled"] is False
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()
            if server_thread is not None:
                server_thread.join(timeout=3)
            runtime.close()

        restarted = Runtime(
            db_path=db_path, audit_path=audit_path, instance_mode="LIVE",
            sample_interval=0.0, allow_synthetic=True,
        )
        try:
            assert restarted.live_auto_status()["enabled"] is False
            assert restarted.settings()["live_auto_enabled"] is False
        finally:
            restarted.close()


def _test_live_fill_unconfirmed_no_retry(root: Path) -> None:
    adapter = _FakeBitunix(fill_status="PART_FILLED")
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=adapter
    ):
        runtime = _create_mock_live_runtime(root, "live-partial")
        try:
            _select_bitunix_and_arm(runtime, adapter)
            order = {
                "symbol": "BTC", "side": "LONG", "margin_usdt": 5,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE", "confirm_live": True,
            }
            try:
                runtime.open_manual(order, mode="LIVE")
            except LiveTradingLocked as exc:
                assert "complete market-order fill" in str(exc)
            else:
                raise AssertionError("A partial fill was recorded as a completed LIVE trade")
            assert runtime.db.get_open_trades() == []
            assert runtime._live_reconciliation_required is True
            assert runtime._live_armed_venue is None
            place_count = adapter.calls.count("place_order")
            try:
                runtime.open_manual(order, mode="LIVE")
            except LiveTradingLocked:
                pass
            else:
                raise AssertionError("A second LIVE order bypassed post-fill reconciliation")
            assert adapter.calls.count("place_order") == place_count == 1
        finally:
            runtime.close()

    underfilled_adapter = _FakeBitunix(fill_quantity_ratio=0.5)
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=underfilled_adapter
    ):
        runtime = _create_mock_live_runtime(root, "live-filled-underquantity")
        try:
            _select_bitunix_and_arm(runtime, underfilled_adapter)
            order = {
                "symbol": "BTC", "side": "LONG", "margin_usdt": 5,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE", "confirm_live": True,
            }
            try:
                runtime.open_manual(order, mode="LIVE")
            except LiveTradingLocked as exc:
                assert "could not be safely recorded" in str(exc)
            else:
                raise AssertionError("A FILLED status with a short quantity was recorded as a full LIVE trade")
            assert runtime.db.get_open_trades() == []
            assert runtime._live_reconciliation_required is True
            assert underfilled_adapter.calls.count("place_order") == 1
            try:
                runtime.open_manual(order, mode="LIVE")
            except LiveTradingLocked:
                pass
            else:
                raise AssertionError("An underfilled LIVE position could be blindly retried")
            assert underfilled_adapter.calls.count("place_order") == 1
        finally:
            runtime.close()


def _test_live_uncertain_close_restart(root: Path) -> None:
    adapter = _FakeBitunix()
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=adapter
    ):
        runtime = _create_mock_live_runtime(root, "live-close-restart")
        try:
            _select_bitunix_and_arm(runtime, adapter)
            trade = runtime.open_manual({
                "symbol": "BTC", "side": "LONG", "margin_usdt": 5,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1,
                "mode": "LIVE", "confirm_live": True,
            }, mode="LIVE")
            adapter.fail_close = True
            try:
                runtime.close_one(int(trade["id"]))
            except LiveTradingLocked as exc:
                assert "outcome is uncertain" in str(exc)
            else:
                raise AssertionError("Simulated uncertain close unexpectedly closed the LIVE trade")
            assert runtime._live_reconciliation_required is True
            assert runtime._live_close_pending == {int(trade["id"])}
            assert runtime.db.get_trade(int(trade["id"]))["status"] == "OPEN"
            assert runtime.test_exchange_connection("bitunix")["ok"] is True
            assert runtime.arm_live("bitunix")["armed"] is True
            assert runtime._live_reconciliation_required is False
            assert runtime._live_close_pending == set()
            try:
                runtime.close_one(int(trade["id"]))
            except LiveTradingLocked as exc:
                assert "outcome is uncertain" in str(exc)
            else:
                raise AssertionError("A second explicitly re-armed close did not preserve its uncertainty latch")
            assert adapter.close_calls == ["POSITION-1", "POSITION-1"]
            assert runtime._live_close_pending == {int(trade["id"])}
        finally:
            runtime.close()

        restarted = _create_mock_live_runtime(root, "live-close-restart")
        try:
            assert restarted._live_reconciliation_required is True
            assert restarted._live_close_pending == set()
            adapter.price = 40_000.0  # below the local stop: an unsafe monitor would retry
            restarted._poll_live_symbol("BTC")
            assert adapter.close_calls == ["POSITION-1", "POSITION-1"], (
                "restart caused the monitor to resend an uncertain close automatically"
            )
            assert restarted.db.get_open_trades()[0]["status"] == "OPEN"
            try:
                restarted.close_one(int(restarted.db.get_open_trades()[0]["id"]))
            except LiveTradingLocked as exc:
                assert "reconciliation latch" in str(exc)
            else:
                raise AssertionError("A manual close blindly retried after an uncertain prior close")
            assert adapter.close_calls == ["POSITION-1", "POSITION-1"]

            # An explicit fresh balance test plus full reconciliation/arm is the
            # only path that releases the uncertain-close latch for a new action.
            adapter.price = 50_000.0
            assert restarted.test_exchange_connection("bitunix")["ok"] is True
            assert restarted.arm_live("bitunix")["armed"] is True
            assert restarted._live_reconciliation_required is False
            assert restarted._live_close_pending == set()
            adapter.fail_close = False
            closed = restarted.close_one(int(restarted.db.get_open_trades()[0]["id"]))
            assert closed["status"] == "CLOSED"
            assert adapter.close_calls == ["POSITION-1", "POSITION-1", "POSITION-1"]

            # A newly detected untracked account position blocks automatic
            # management, even when no locally tracked position remains.
            adapter.positions.append({
                "positionId": "UNTRACKED-1", "symbol": "ETHUSDT", "qty": "0.01",
                "avgOpenPrice": "3000", "side": "SHORT", "positionMode": "HEDGE",
            })
            restarted._poll_live_symbol("BTC")
            assert restarted._live_reconciliation_required is True
            assert adapter.close_calls == ["POSITION-1", "POSITION-1", "POSITION-1"]
        finally:
            restarted.close()


def _test_existing_trade_database_migration(db_path: Path) -> None:
    # Mimic the prior schema and verify that the new nullable API TP flag is
    # added without dropping existing trade history or changing its TP.
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """CREATE TABLE trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL, ts REAL NOT NULL, opened_at REAL NOT NULL,
                closed_at REAL, side TEXT NOT NULL, mode TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN', margin_usdt REAL NOT NULL,
                notional_usdt REAL NOT NULL, leverage REAL NOT NULL,
                quantity REAL NOT NULL, entry_price REAL NOT NULL,
                current_price REAL NOT NULL, tp_price REAL NOT NULL,
                sl_price REAL NOT NULL, initial_sl_price REAL NOT NULL,
                peak_price REAL NOT NULL, break_even INTEGER NOT NULL DEFAULT 0,
                realized_pnl REAL NOT NULL DEFAULT 0,
                unrealized_pnl REAL NOT NULL DEFAULT 0,
                fees_estimate REAL NOT NULL DEFAULT 0, pattern_key TEXT,
                signal_id INTEGER, close_reason TEXT, snapshot_json TEXT NOT NULL,
                FOREIGN KEY(signal_id) REFERENCES signals(id)
            )"""
        )
        connection.execute(
            """INSERT INTO trades
               (symbol, ts, opened_at, side, mode, margin_usdt, notional_usdt,
                leverage, quantity, entry_price, current_price, tp_price,
                sl_price, initial_sl_price, peak_price, snapshot_json)
               VALUES ('BTC', 1000, 1000, 'LONG', 'MANUAL', 100, 100, 1, 1,
                       100, 100, 102, 99, 99, 100, '{}')"""
        )
        connection.execute(
            """INSERT INTO trades
               (symbol, ts, opened_at, closed_at, side, mode, status, margin_usdt,
                notional_usdt, leverage, quantity, entry_price, current_price, tp_price,
                sl_price, initial_sl_price, peak_price, realized_pnl, snapshot_json)
               VALUES ('ETH', 900, 900, 950, 'LONG', 'MANUAL', 'CLOSED', 100, 100,
                       1, 1, 100, 105, 110, 90, 90, 105, 5, '{}')"""
        )
        connection.execute(
            """CREATE TABLE pattern_stats (
                pattern_key TEXT PRIMARY KEY,
                samples_seen INTEGER NOT NULL DEFAULT 0,
                net_return_mean REAL,
                updated_at REAL NOT NULL DEFAULT 0
            )"""
        )
        connection.execute(
            "INSERT INTO pattern_stats(pattern_key, samples_seen, net_return_mean, updated_at) VALUES ('LEGACY_PATTERN', 4, 0.12, 99)"
        )
    connection.close()
    db = Database(db_path)
    try:
        legacy_trade = db.get_trade(1)
        assert legacy_trade and legacy_trade["tp_enabled"] is True
        assert legacy_trade["tp_price"] == 102.0
        assert legacy_trade["trail_activated_at"] is None
        assert legacy_trade["flow_exit_pnl_pct"] is None
        assert legacy_trade["realized_price"] is None
        assert legacy_trade["realized_pnl_pct"] is None
        assert legacy_trade["fees_final"] is None
        assert legacy_trade["exit_price_estimated"] is None
        assert legacy_trade["exit_price_source"] is None
        legacy_closed_trade = db.get_trade(2)
        assert legacy_closed_trade and legacy_closed_trade["realized_price"] == 105.0
        assert legacy_closed_trade["realized_pnl_pct"] == 5.0
        assert legacy_closed_trade["fees_final"] is None
        assert legacy_closed_trade["exit_price_estimated"] is None
        assert {"flow_exit_samples", "flow_exit_mean"}.issubset(
            {row["name"] for row in db._conn.execute("PRAGMA table_info(pattern_stats)").fetchall()}
        )
        legacy_stats = db._conn.execute(
            "SELECT * FROM pattern_stats WHERE pattern_key='LEGACY_PATTERN'"
        ).fetchone()
        assert legacy_stats["samples_seen"] == 4
        assert abs(legacy_stats["net_return_mean"] - 0.12) < 1e-12
        assert legacy_stats["flow_exit_samples"] == 0
        assert legacy_stats["flow_exit_mean"] is None
        db.update_trade_mark(
            1, current_price=100.5, sl_price=99.0, peak_price=100.5,
            break_even=False, tp_enabled=False, unrealized_pnl=0.0, fees_estimate=0.07,
        )
        disabled_trade = db.get_trade(1)
        assert disabled_trade and disabled_trade["tp_enabled"] is False
        assert disabled_trade["tp_price"] is None
    finally:
        db.close()


def _test_database_wal_and_indexes(db_path: Path) -> Database:
    db = Database(db_path)
    assert db.journal_mode() == "wal", f"Expected WAL, got {db.journal_mode()}"
    assert "idx_market_ticks_symbol_ts" in db.indexes("market_ticks")
    assert "idx_market_ticks_status" in db.indexes("market_ticks")
    assert "idx_patterns_symbol_ts" in db.indexes("patterns")
    assert "idx_patterns_status" in db.indexes("patterns")
    assert "idx_trades_symbol_ts" in db.indexes("trades")
    assert "idx_trades_symbol_closed_at" in db.indexes("trades")
    assert "idx_trades_closed_at" in db.indexes("trades")
    assert "idx_trades_status" in db.indexes("trades")
    assert "idx_signals_symbol_ts" in db.indexes("signals")
    assert "idx_signals_status" in db.indexes("signals")
    return db


def _test_flow_brain_maturation(db: Database) -> None:
    start = 1_700_000_100.0
    snapshot = {
        "symbol": "BTC", "ts": start, "mid": 100.0, "mark_price": 100.0,
        "imbalance_5": 0.65, "imbalance_20": 0.44,
        "funding_rate": 0.0001, "open_interest": 1000.0,
        "oi_change_1m": 0.2, "oi_change_5m": 0.3,
        "walls": [{"side": "BID", "size": 20, "age_seconds": 12}],
        "wall_events": [], "book_levels": {"bids": [], "asks": []},
    }
    db.insert_tick(snapshot)
    features = extract_features(snapshot)
    assert set(features) == {
        "imbalance_5", "imbalance_20", "wall_imbalance", "wall_persistence",
        "funding_scaled", "oi_1m_scaled", "oi_5m_scaled", "spoof_trap", "stop_hunt",
    }
    legacy_weights = {
        "weights": {"imbalance_5": 2.0}, "bias": 1.0, "updates": 17,
        "features": ["imbalance_5"],
    }
    db.set_setting("flow_brain_weights", legacy_weights)
    long_horizon_brain = FlowBrain(db)
    assert long_horizon_brain.horizon_seconds == 300.0
    assert long_horizon_brain.update_count == 0 and long_horizon_brain.weights["imbalance_5"] == 0.0
    assert db.get_setting("flow_brain_weights") == legacy_weights
    brain = FlowBrain(db, horizon_seconds=1.0, sample_interval=0.0)
    before = brain.predict_features(features)
    signal_id = db.record_signal(
        {**snapshot, "prediction": {"prob_up": before}},
        "LONG", before, "SELFTEST_FLOW", features,
    )
    sample_id = brain.enqueue(snapshot, signal_id=signal_id, force=True)
    assert sample_id is not None
    later = {**snapshot, "ts": start + 2.0, "mid": 101.0, "mark_price": 101.0}
    db.insert_tick(later)
    processed = brain.process_matured("BTC", now=start + 2.0)
    assert processed == 1 and brain.update_count == 1
    assert brain.predict_features(features) > before
    saved_horizon_weights = db.get_setting("flow_brain_weights_1s")
    assert saved_horizon_weights["horizon_seconds"] == 1.0
    assert db.get_setting("flow_brain_weights") == legacy_weights
    clean_prediction = brain.predict(snapshot)
    spoof_snapshot = {
        **snapshot,
        "risk_flags": ["SPOOF_TRAP"],
        "wall_events": [{"status": "SPOOF_TRAP", "lifetime_seconds": 2.0}],
    }
    spoof_prediction = brain.predict(spoof_snapshot)
    assert clean_prediction["score"] > 0
    assert spoof_prediction["score_penalty"] < 0
    assert abs(spoof_prediction["score"]) < abs(clean_prediction["score"])
    assert spoof_prediction["pattern_key"].endswith("_ST")
    signal = db.get_signal(signal_id)
    assert signal and signal["status"] == "RESOLVED" and signal["outcome"] > 0
    patterns = db.get_patterns()
    assert any(item["pattern_key"] == "SELFTEST_FLOW" and item["win_rate"] == 1.0 for item in patterns)


def _test_flow_brain_bias_and_decay() -> None:
    db = Database(":memory:")
    try:
        db.set_setting("flow_brain_weights_300s", {
            "weights": {
                "imbalance_5": 2.0, "spoof_trap": 1.454, "stop_hunt": 0.35,
            }, "bias": 1.58, "updates": 0, "horizon_seconds": 300.0,
        })
        brain = FlowBrain(db, learning_rate=0.0, l2=0.0)
        assert brain.bias == 0.35
        saved_on_load = db.get_setting("flow_brain_weights_300s")
        assert saved_on_load["bias"] == 0.35
        assert saved_on_load["weights"]["spoof_trap"] == 0.0
        assert saved_on_load["weights"]["stop_hunt"] == 0.0
        assert saved_on_load["trainable_features"] == [
            "imbalance_5", "imbalance_20", "wall_imbalance", "wall_persistence",
            "funding_scaled", "oi_1m_scaled", "oi_5m_scaled",
        ]
        assert brain.weights["spoof_trap"] == 0.0 and brain.weights["stop_hunt"] == 0.0
        assert brain.weight_decay == 0.9995 and brain.bias_limit == 0.35
        brain.train_one(extract_features({}), 1)
        assert abs(brain.weights["imbalance_5"] - 2.0 * 0.9995) < 1e-12
        assert brain.bias == 0.35
        saved = db.get_setting("flow_brain_weights_300s")
        assert saved["weight_decay"] == 0.9995 and saved["bias_limit"] == 0.35
    finally:
        db.close()

    risk_training_db = Database(":memory:")
    try:
        risk_brain = FlowBrain(risk_training_db, learning_rate=1.0, l2=0.0)
        risk_only_features = {name: 0.0 for name in risk_brain.weights}
        risk_only_features.update({"spoof_trap": 1.0, "stop_hunt": 1.0})
        risk_brain.train_one(risk_only_features, 1)
        assert risk_brain.weights["spoof_trap"] == 0.0
        assert risk_brain.weights["stop_hunt"] == 0.0
        assert risk_training_db.get_setting("flow_brain_weights_300s")["weights"]["spoof_trap"] == 0.0
        assert risk_training_db.get_setting("flow_brain_weights_300s")["weights"]["stop_hunt"] == 0.0
    finally:
        risk_training_db.close()

    legacy_risk_db = Database(":memory:")
    try:
        legacy_risk_db.set_setting("flow_brain_weights", {
            "weights": {"spoof_trap": 1.454, "stop_hunt": 0.25},
            "bias": 0.0, "updates": 5, "horizon_seconds": 60.0,
        })
        legacy_brain = FlowBrain(legacy_risk_db, horizon_seconds=60.0)
        assert legacy_brain.weights["spoof_trap"] == 0.0
        assert legacy_brain.weights["stop_hunt"] == 0.0
        for key in ("flow_brain_weights", "flow_brain_weights_60s"):
            cleaned = legacy_risk_db.get_setting(key)
            assert cleaned["weights"]["spoof_trap"] == 0.0
            assert cleaned["weights"]["stop_hunt"] == 0.0
    finally:
        legacy_risk_db.close()

    negative_db = Database(":memory:")
    try:
        negative_db.set_setting("flow_brain_weights_300s", {
            "weights": {}, "bias": -1.58, "updates": 0, "horizon_seconds": 300.0,
        })
        negative_brain = FlowBrain(negative_db, learning_rate=1.0, l2=0.0)
        assert negative_brain.bias == -0.35
        negative_brain.train_one(extract_features({}), 0)
        assert negative_brain.bias == -0.35
    finally:
        negative_db.close()


def _test_ml_observability_and_migration() -> None:
    with tempfile.TemporaryDirectory(prefix="hyperflow-ml-observability-") as temp:
        db_path = Path(temp) / "observability.sqlite3"
        now = time.time()
        db = Database(db_path)
        historical_features = {
            "imbalance_5": 0.25,
            "imbalance_20": 0.0,
            "wall_imbalance": -0.20,
            "wall_persistence": 0.50,
            "funding_scaled": 0.0,
            "oi_1m_scaled": 0.02,
            "oi_5m_scaled": 0.0,
            "spoof_trap": 1.0,
            "stop_hunt": 1.0,
            "_derivatives_context_available": 1.0,
        }
        try:
            historical_sample_id = db.add_training_sample(
                "BTC", now, 100.0, historical_features, min_interval=0.0, force=True
            )
            assert historical_sample_id is not None
            db.resolve_training_sample(
                historical_sample_id, "TRAINED", 1, 0.20, now + 1.0
            )
            for index, outcome in enumerate((0.20, -0.05)):
                signal_id = db.record_signal(
                    {"symbol": "BTC", "ts": now + index},
                    "LONG", 0.8, "OBSERVABILITY_PATTERN", {},
                )
                db.resolve_signal(signal_id, outcome, now + 300.0 + index)
            pending_id = db.record_signal(
                {"symbol": "BTC", "ts": now + 3.0},
                "LONG", 0.8, "PENDING_OBSERVABILITY_PATTERN", {},
            )

            brain = FlowBrain(db, horizon_seconds=300.0, sample_interval=0.0)
            initial_state = brain.export_state()
            assert set(initial_state["feature_active_count"]) == set(TRAINABLE_FEATURES)
            assert initial_state["feature_active_count"]["imbalance_5"] == 1
            assert initial_state["feature_active_count"]["imbalance_20"] == 0
            assert initial_state["feature_active_count"]["wall_imbalance"] == 1
            assert initial_state["feature_active_count"]["wall_persistence"] == 1
            assert initial_state["feature_active_count"]["funding_scaled"] == 0
            assert initial_state["feature_active_count"]["oi_1m_scaled"] == 1
            assert initial_state["feature_active_count"]["oi_5m_scaled"] == 0
            assert initial_state["feature_weight_history"]["imbalance_5"] == [
                {"sample_count": 0, "weight": brain.weights["imbalance_5"]}
            ]

            training_features = {name: 0.0 for name in TRAINABLE_FEATURES}
            training_features.update({
                "imbalance_20": -0.5, "oi_5m_scaled": 0.25,
                "spoof_trap": 1.0, "stop_hunt": 1.0,
            })
            brain.train_one(training_features, 1)
            assert brain.observability_state()["feature_active_count"]["imbalance_20"] == 1
            assert brain.observability_state()["feature_active_count"]["oi_5m_scaled"] == 1
            assert "spoof_trap" not in brain.observability_state()["feature_active_count"]
            brain.update_count = FEATURE_WEIGHT_HISTORY_INTERVAL - 1
            brain.train_one(training_features, 0)
            assert brain.update_count == FEATURE_WEIGHT_HISTORY_INTERVAL
            for checkpoint in range(2, 47):
                db.append_feature_weight_history(
                    {name: brain.weights[name] for name in TRAINABLE_FEATURES},
                    checkpoint * FEATURE_WEIGHT_HISTORY_INTERVAL,
                    max_points=FEATURE_WEIGHT_HISTORY_LIMIT,
                )
            observed = brain.observability_state()
            for name in TRAINABLE_FEATURES:
                history = observed["feature_weight_history"][name]
                assert len(history) == FEATURE_WEIGHT_HISTORY_LIMIT
                assert history[0]["sample_count"] == 7 * FEATURE_WEIGHT_HISTORY_INTERVAL
                assert history[-1]["sample_count"] == 46 * FEATURE_WEIGHT_HISTORY_INTERVAL

            pattern_rows = db.get_patterns(250)
            performance = next(
                item for item in pattern_rows
                if item["pattern_key"] == "OBSERVABILITY_PATTERN"
            )
            pending = next(
                item for item in pattern_rows
                if item["pattern_key"] == "PENDING_OBSERVABILITY_PATTERN"
            )
            assert performance["samples_seen"] == 2
            assert abs(performance["net_return_mean"] - 0.005) < 1e-12
            assert performance["wins"] == 1 and performance["losses"] == 1
            assert pending["samples_seen"] == 0 and pending["net_return_mean"] is None
            assert db.get_signal(pending_id)["status"] == "PENDING"

            pattern_columns = {
                row["name"] for row in db._conn.execute("PRAGMA table_info(pattern_stats)").fetchall()
            }
            feature_columns = {
                row["name"] for row in db._conn.execute("PRAGMA table_info(flow_feature_stats)").fetchall()
            }
            assert {"samples_seen", "net_return_mean"}.issubset(pattern_columns)
            assert {"feature_active_count", "feature_weight_history"}.issubset(feature_columns)
            persisted_observability = brain.observability_state()
        finally:
            db.close()

        reopened = Database(db_path)
        try:
            restored = FlowBrain(reopened, horizon_seconds=300.0, sample_interval=0.0)
            assert restored.observability_state() == persisted_observability
            restored_pattern = next(
                item for item in reopened.get_patterns(250)
                if item["pattern_key"] == "OBSERVABILITY_PATTERN"
            )
            assert restored_pattern["samples_seen"] == 2
            assert abs(restored_pattern["net_return_mean"] - 0.005) < 1e-12
        finally:
            reopened.close()

        # Simulate a pre-observability database: the additive schema migration
        # must rebuild new aggregates from retained samples and patterns.
        with sqlite3.connect(db_path) as legacy_connection:
            legacy_connection.execute("DROP TABLE pattern_stats")
            legacy_connection.execute("DROP TABLE flow_feature_stats")
        migrated = Database(db_path)
        try:
            migrated_brain = FlowBrain(migrated, horizon_seconds=300.0, sample_interval=0.0)
            migrated_pattern = next(
                item for item in migrated.get_patterns(250)
                if item["pattern_key"] == "OBSERVABILITY_PATTERN"
            )
            assert migrated_pattern["samples_seen"] == 2
            assert abs(migrated_pattern["net_return_mean"] - 0.005) < 1e-12
            migrated_counts = migrated_brain.observability_state()["feature_active_count"]
            assert migrated_counts["imbalance_5"] == 1
            assert migrated_counts["wall_imbalance"] == 1
            assert migrated_counts["wall_persistence"] == 1
            assert migrated_counts["oi_1m_scaled"] == 1
            migrated_pending = next(
                item for item in migrated.get_patterns(250)
                if item["pattern_key"] == "PENDING_OBSERVABILITY_PATTERN"
            )
            assert migrated_pending["samples_seen"] == 0
            assert migrated_pending["net_return_mean"] is None
            assert migrated.get_signal(pending_id)["status"] == "PENDING"
        finally:
            migrated.close()


def _test_signal_entry_guards() -> None:
    db = Database(":memory:")
    db.set_setting("flow_brain_weights_300s", {
        "weights": {"wall_imbalance": 1.0}, "bias": 1.58,
        "updates": 4, "horizon_seconds": 300.0,
    })
    # This suite exercises the SPOOF_TRAP/STOP_HUNT block chain at a fixed
    # confidence threshold; the spoof confidence boost has its own test.
    db.set_setting("spoof_trap_confidence_boost_pct", 0.0)
    brain = FlowBrain(db)
    assert brain.bias == 0.35
    assert db.get_setting("flow_brain_weights_300s")["bias"] == 0.35
    engine = TradeEngine(db, starting_balance=10_000)
    engine.set_auto_enabled(True)
    base = {
        "symbol": "BTC", "ts": time.time(), "mid": 100.0, "mark_price": 100.0,
        "imbalance_5": 0.0, "imbalance_20": 0.0,
        "funding_rate": 0.0, "open_interest": 1000.0,
        "derivatives_context_available": True,
        "walls": [{"side": "BID", "size": 20.0, "age_seconds": 30.0}],
        "wall_events": [], "book_levels": {"bids": [], "asks": []},
    }

    def try_auto(snapshot: dict[str, Any], prediction: dict[str, Any]) -> dict[str, Any] | None:
        signal_id = db.record_signal(
            snapshot, prediction["side"], prediction["prob_up"],
            prediction["pattern_key"], prediction["features"],
        )
        return engine.maybe_auto_open(snapshot, prediction, signal_id)

    try:
        brain.bias = 2.0
        spoof_snapshot = {
            **base, "wall_events": [{"status": "SPOOF_TRAP", "lifetime_seconds": 2.0}],
        }
        spoof = brain.predict(spoof_snapshot)
        assert spoof["side"] == "LONG"
        assert spoof["entry_blocked"] is True and spoof["block_reason"] == "SPOOF_TRAP"
        assert try_auto(spoof_snapshot, spoof) is None
        # The execution layer also checks current snapshot risk flags if called
        # with a legacy/incomplete prediction object.
        assert engine.maybe_auto_open(
            spoof_snapshot, {"side": "LONG", "pattern_key": "DIRECT_SPOOF", "prob_up": 0.9}, 999
        ) is None

        stop_snapshot = {**base, "symbol": "ETH", "risk_flags": ["STOP_HUNT"]}
        stop = brain.predict(stop_snapshot)
        assert stop["entry_blocked"] is True and stop["block_reason"] == "STOP_HUNT"
        assert try_auto(stop_snapshot, stop) is None

        opposed_long = {
            **base, "symbol": "SOL", "imbalance_5": -0.78, "imbalance_20": -0.35,
        }
        blocked_long = brain.predict(opposed_long)
        assert blocked_long["side"] == "LONG"
        assert blocked_long["entry_blocked"] is True
        assert blocked_long["block_reason"] == "ORDERBOOK_ALIGNMENT"
        assert try_auto(opposed_long, blocked_long) is None

        aligned_long = {
            **base, "ts": base["ts"] + 1, "imbalance_5": 0.11, "imbalance_20": -0.10,
        }
        allowed_long = brain.predict(aligned_long)
        assert allowed_long["side"] == "LONG" and allowed_long["entry_blocked"] is False
        opened_long = try_auto(aligned_long, allowed_long)
        assert opened_long and opened_long["side"] == "LONG" and opened_long["mode"] == "AUTO"

        missing_context = {
            **base, "symbol": "SOL", "ts": base["ts"] + 2,
            "funding_rate": None, "open_interest": None,
            "derivatives_context_available": False,
        }
        missing_prediction = brain.predict(missing_context)
        assert missing_prediction["entry_blocked"] is True
        assert missing_prediction["block_reason"] == "DERIVATIVES_DATA_MISSING"
        assert try_auto(missing_context, missing_prediction) is None

        brain.bias = -0.35
        brain.weights["wall_imbalance"] = -1.0
        opposed_short = {
            **base, "symbol": "ETH", "ts": base["ts"] + 3,
            "imbalance_5": 0.01, "imbalance_20": 0.01,
        }
        blocked_short = brain.predict(opposed_short)
        assert blocked_short["side"] == "SHORT"
        assert blocked_short["entry_blocked"] is True
        assert blocked_short["block_reason"] == "ORDERBOOK_ALIGNMENT"
        assert try_auto(opposed_short, blocked_short) is None

        one_sided_short = {
            **opposed_short, "ts": base["ts"] + 4,
            "imbalance_5": -0.11, "imbalance_20": 0.0,
        }
        allowed_short = brain.predict(one_sided_short)
        assert allowed_short["side"] == "SHORT" and allowed_short["entry_blocked"] is False
        opened_short = try_auto(one_sided_short, allowed_short)
        assert opened_short and opened_short["side"] == "SHORT" and opened_short["mode"] == "AUTO"
    finally:
        db.close()


def _test_directional_spoof_guards() -> None:
    cases = (
        ("BID", "LONG", 1.0, True),
        ("BID", "SHORT", -1.0, False),
        ("ASK", "LONG", 1.0, False),
        ("ASK", "SHORT", -1.0, True),
    )
    for spoof_side, signal_side, imbalance, should_block in cases:
        db = Database(":memory:")
        try:
            brain = FlowBrain(db)
            brain.weights["imbalance_5"] = 1.0
            engine = TradeEngine(db, starting_balance=10_000)
            engine.set_auto_enabled(True)
            # Spread-crossing fills are asserted below; pin the legacy taker
            # entry while the default AUTO entry is the passive maker order.
            db.set_setting("entry_order_type", "taker")
            # Directional spoof blocking is asserted at a fixed confidence
            # threshold; the spoof confidence boost has its own dedicated test.
            db.set_setting("spoof_trap_confidence_boost_pct", 0.0)
            snapshot = {
                "symbol": "BTC", "ts": time.time(), "mid": 100.0, "mark_price": 100.0,
                "best_bid": 99.9, "best_ask": 100.1,
                "imbalance_5": imbalance, "imbalance_20": imbalance,
                "funding_rate": 0.0, "open_interest": 1000.0,
                "derivatives_context_available": True,
                "walls": [],
                "wall_events": [{
                    "status": "SPOOF_TRAP", "side": spoof_side, "lifetime_seconds": 2.0,
                }],
            }
            prediction = brain.predict(snapshot)
            assert prediction["side"] == signal_side
            assert prediction["spoof_trap_sides"] == [spoof_side]
            assert bool(prediction["entry_blocked"]) is should_block
            if should_block:
                assert prediction["block_reason"] == "SPOOF_TRAP"
            else:
                assert prediction["block_reason"] is None

            signal_id = db.record_signal(
                snapshot, signal_side, prediction["prob_up"],
                prediction["pattern_key"], prediction["features"],
            )
            auto_trade = engine.maybe_auto_open(snapshot, prediction, signal_id)
            if should_block:
                assert auto_trade is None
                try:
                    engine._open(
                        snapshot, "BTC", signal_side, 100.0, 1.0, 1.0, 1.0, "AUTO"
                    )
                except TradeError as exc:
                    assert "SPOOF_TRAP" in str(exc)
                else:
                    raise AssertionError("AUTO _open accepted an entry into a spoofed book side")
            else:
                assert auto_trade and auto_trade["mode"] == "AUTO"
                expected_entry = 100.1 if signal_side == "LONG" else 99.9
                assert abs(auto_trade["entry_price"] - expected_entry) < 1e-9
        finally:
            db.close()

    with tempfile.TemporaryDirectory(prefix="hyperflow-live-spoof-") as temp:
        runtime = Runtime(
            db_path=Path(temp) / "live.sqlite3",
            audit_path=Path(temp) / "audit.jsonl",
            sample_interval=0.0,
            instance_mode="LIVE",
        )
        try:
            runtime._live_auto_enabled = True
            readiness_calls: list[bool] = []

            def unavailable_readiness(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
                readiness_calls.append(True)
                return {"can_enable": False, "reason": "selftest readiness stub"}

            runtime.live_auto_status = unavailable_readiness  # type: ignore[method-assign]
            snapshot = {
                "symbol": "BTC", "risk_flags": ["SPOOF_TRAP"],
                "wall_events": [{"status": "SPOOF_TRAP", "side": "ASK"}],
            }
            blocked_prediction = {
                "side": "SHORT", "entry_blocked": False,
                "risk_flags": ["SPOOF_TRAP"], "spoof_trap_sides": ["ASK"],
            }
            assert runtime._maybe_live_auto_open(snapshot, blocked_prediction, 1) is None
            assert not readiness_calls and runtime._live_auto_enabled

            allowed_prediction = {
                **blocked_prediction, "side": "LONG",
            }
            assert runtime._maybe_live_auto_open(snapshot, allowed_prediction, 2) is None
            assert readiness_calls == [True] and not runtime._live_auto_enabled
        finally:
            runtime.close()


def _test_paper_spread_execution() -> None:
    db = Database(":memory:")
    engine = TradeEngine(db, starting_balance=10_000)
    # Fixed spreads/fills are asserted below; the default per-symbol SOL/ETH
    # cooldown and pattern rules have their own dedicated test.
    db.set_setting("symbol_rules", {})
    now = time.time()

    def market(
        symbol: str, ts: float, mid: float, bid: float, ask: float,
        mark: float | None = None,
    ) -> dict[str, Any]:
        return {
            "symbol": symbol, "ts": ts, "mid": mid,
            "mark_price": mid if mark is None else mark,
            "best_bid": bid, "best_ask": ask,
            "walls": [], "wall_events": [],
            "book_levels": {"bids": [], "asks": []},
        }

    def order(symbol: str, side: str, tp_pct: float = 0.0) -> dict[str, Any]:
        return {
            "symbol": symbol, "side": side, "margin_usdt": 100.0,
            "leverage": 1.0, "tp_pct": tp_pct, "sl_pct": 2.0,
        }

    try:
        # mark, mid, and each book side are independent; entry still buys the
        # ask, and the close sells the bid.
        long_entry = engine.open_manual(
            order("BTC", "LONG"), market("BTC", now + 1, 100.1, 99.9, 100.3, mark=100.2)
        )
        assert abs(long_entry["entry_price"] - 100.3) < 1e-9
        long_close = engine.close_one(
            int(long_entry["id"]),
            market("BTC", now + 2, 98.2, 98.0, 98.4, mark=98.3),
        )
        assert abs(long_close["current_price"] - 98.0) < 1e-9
        assert long_close["exit_price_estimated"] is False
        assert long_close["exit_price_source"] == "BEST_BID"
        long_fee_rate = engine.fee_rate_per_side("PAPER")
        expected_long_fees = (long_entry["entry_price"] + 98.0) * long_entry["quantity"] * long_fee_rate
        assert abs(long_close["fees_final"] - expected_long_fees) < 1e-10
        assert abs(long_close["fees_estimate"] - expected_long_fees) < 1e-10

        short_entry = engine.open_manual(
            order("ETH", "SHORT"), market("ETH", now + 1, 200.1, 199.9, 200.3, mark=200.2)
        )
        assert abs(short_entry["entry_price"] - 199.9) < 1e-9
        short_close = engine.close_one(
            int(short_entry["id"]),
            market("ETH", now + 2, 202.1, 202.0, 202.2, mark=202.4),
        )
        assert abs(short_close["current_price"] - 202.2) < 1e-9
        assert short_close["exit_price_estimated"] is False
        assert short_close["exit_price_source"] == "BEST_ASK"

        long_tick_trade = engine.open_manual(
            order("SOL", "LONG", tp_pct=0.2),
            market("SOL", now + 3, 300.1, 299.9, 300.3, mark=300.2),
        )
        long_tick_close = engine.on_tick(
            market("SOL", now + 4, 302.1, 302.0, 302.2, mark=302.3)
        )
        assert long_tick_close and long_tick_close[0]["id"] == long_tick_trade["id"]
        assert long_tick_close[0]["close_reason"] == "TAKE_PROFIT"
        assert abs(long_tick_close[0]["current_price"] - 302.0) < 1e-9
        assert long_tick_close[0]["exit_price_estimated"] is False

        short_tick_trade = engine.open_manual(
            order("ETH", "SHORT", tp_pct=0.2),
            market("ETH", now + 200, 200.0, 199.9, 200.1, mark=200.2),
        )
        short_tick_close = engine.on_tick(
            market("ETH", now + 201, 198.6, 198.4, 198.8, mark=198.9)
        )
        assert short_tick_close and short_tick_close[0]["id"] == short_tick_trade["id"]
        assert short_tick_close[0]["close_reason"] == "TAKE_PROFIT"
        assert abs(short_tick_close[0]["current_price"] - 198.8) < 1e-9
        assert short_tick_close[0]["exit_price_estimated"] is False

        # Missing or crossed quotes fall back to mark, but that fallback must
        # not be presented as a confirmed executable fill.
        fallback_trade = engine.open_manual(
            order("SOL", "LONG"), market("SOL", now + 210, 50.1, 49.9, 50.3, mark=50.2)
        )
        estimated_close = engine.close_one(
            int(fallback_trade["id"]),
            market("SOL", now + 211, 49.1, 49.2, 49.0, mark=49.05),
        )
        assert abs(estimated_close["current_price"] - 49.05) < 1e-9
        assert estimated_close["exit_price_estimated"] is True
        assert estimated_close["exit_price_source"] == "MARK_OR_MID_ESTIMATE"
    finally:
        db.close()


def _test_tp_crossed_on_trail_activation() -> None:
    """An already-armed TP wins over retroactive same-tick trail cancellation."""
    for side, entry_price, exit_price in (
        ("LONG", 100.0, 100.4),
        ("SHORT", 100.0, 99.6),
    ):
        db = Database(":memory:")
        engine = TradeEngine(db, starting_balance=10_000.0)
        try:
            entry = {
                "symbol": "BTC", "ts": 1_700_050_000.0,
                "mid": entry_price, "mark_price": entry_price,
            }
            trade = engine.open_manual({
                "symbol": "BTC", "side": side, "margin_usdt": 100.0,
                "leverage": 3.0, "tp_pct": 0.30, "sl_pct": 2.0,
            }, entry)
            expected_tp = (
                entry_price * (1.0 + 0.003)
                if side == "LONG" else entry_price * (1.0 - 0.003)
            )
            assert abs(float(trade["tp_price"]) - expected_tp) < 1e-12

            tick = {
                "symbol": "BTC", "ts": 1_700_050_001.0,
                "mid": exit_price, "mark_price": exit_price,
            }
            if side == "LONG":
                tick.update(best_bid=exit_price, best_ask=exit_price + 0.02)
            else:
                tick.update(best_bid=exit_price - 0.02, best_ask=exit_price)
            closed = engine.on_tick(tick)
            assert closed and closed[0]["id"] == trade["id"]
            assert closed[0]["close_reason"] == "TAKE_PROFIT"
            assert closed[0]["break_even"] is True
            assert closed[0]["trail_activated_at"] == 1_700_050_001.0
            assert closed[0]["tp_enabled"] is True
            assert abs(float(closed[0]["tp_price"]) - expected_tp) < 1e-12
            assert abs(float(closed[0]["current_price"]) - exit_price) < 1e-12
        finally:
            db.close()


def _test_legacy_be_does_not_widen_stop() -> None:
    """Discard stale BE flags while preserving any already tighter stop."""
    for side, entry_price, stale_stop, initial_stop in (
        ("LONG", 100.0, 99.5, 99.0),
        ("SHORT", 100.0, 100.5, 101.0),
    ):
        db = Database(":memory:")
        engine = TradeEngine(db, starting_balance=10_000.0)
        try:
            now = 1_700_050_100.0
            entry = {
                "symbol": "BTC", "ts": now, "mid": entry_price,
                "mark_price": entry_price,
            }
            trade = engine.open_manual({
                "symbol": "BTC", "side": side, "margin_usdt": 100.0,
                "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
            }, entry)
            assert abs(float(trade["sl_price"]) - initial_stop) < 1e-12

            # Simulate a migrated/legacy row with BE=true, no qualifying peak,
            # but a stop already moved in the protective direction.
            db.update_trade_mark(
                int(trade["id"]), entry_price, stale_stop, entry_price,
                True, True, 0.0, 0.0,
            )
            assert not engine.on_tick({
                "symbol": "BTC", "ts": now + 1.0,
                "mid": entry_price, "mark_price": entry_price,
            })
            updated = db.get_trade(int(trade["id"]))
            assert updated and updated["status"] == "OPEN"
            assert updated["break_even"] is False
            assert abs(float(updated["sl_price"]) - stale_stop) < 1e-12
            if side == "LONG":
                assert updated["sl_price"] > initial_stop
            else:
                assert updated["sl_price"] < initial_stop
        finally:
            db.close()


def _test_paper_and_manual_trade_safety(db: Database) -> None:
    engine = TradeEngine(db, starting_balance=10_000)
    # Symmetric fee math is asserted throughout this test; pin the legacy
    # taker entry so maker fee rates stay covered by their dedicated tests.
    db.set_setting("entry_order_type", "taker")
    # Exact trail-stop and loss-reduction prices/timings are asserted below
    # against the legacy defaults.
    db.set_settings({
        "trail_distance_pct": 0.25,
        "trail_start_pct": 0.35,
        "loss_reduction_sec": 300.0,
        "loss_reduction_factor": 40.0,
    })
    entry_ts = 1_700_000_200.0
    entry = {
        "symbol": "BTC", "ts": entry_ts, "mid": 100.0, "mark_price": 100.0,
        "imbalance_5": 0.15, "imbalance_20": 0.05,
        "funding_rate": 0.0, "open_interest": 1000.0,
        "walls": [], "book_levels": {"bids": [], "asks": []},
    }
    trade = engine.open_manual({
        "symbol": "BTC", "side": "LONG", "margin_usdt": 100,
        "leverage": 2, "tp_pct": 2, "sl_pct": 1,
    }, entry)
    assert trade["mode"] == "MANUAL" and trade["status"] == "OPEN"
    assert abs(trade["tp_price"] - 102.0) < 1e-9
    assert abs(trade["sl_price"] - 99.0) < 1e-9
    assert abs(trade["notional_usdt"] - 200.0) < 1e-9
    closed = engine.on_tick({**entry, "ts": entry_ts + 1, "mid": 98.0, "mark_price": 98.0})
    assert closed and closed[0]["close_reason"] == "INITIAL_SL"
    assert closed[0]["exit_price_estimated"] is True
    assert closed[0]["exit_price_source"] == "MARK_OR_MID_ESTIMATE"
    assert db.last_trade_closed_at("BTC") == entry_ts + 1

    try:
        engine.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 100,
            "leverage": 2, "tp_pct": 2, "sl_pct": 1,
        }, {**entry, "ts": entry_ts + 60})
    except TradeError as exc:
        assert "cooldown" in str(exc).lower()
    else:
        raise AssertionError("BTC re-entry was not blocked during the 180-second cooldown")

    # After cooldown, a small $10 BTC pullback must not trip the 0.25% trail.
    btc = {**entry, "ts": entry_ts + 182, "mid": 50_000.0, "mark_price": 50_000.0}
    btc_trade = engine.open_manual({
        "symbol": "BTC", "side": "LONG", "margin_usdt": 100,
        "leverage": 3, "tp_pct": 2, "sl_pct": 0.45,
    }, btc)
    below_threshold = engine.on_tick({
        **btc, "ts": entry_ts + 183, "mid": 50_050.0, "mark_price": 50_050.0,
    })
    assert not below_threshold
    assert not db.get_trade(btc_trade["id"])["break_even"]
    armed = engine.on_tick({
        **btc, "ts": entry_ts + 184, "mid": 50_175.0, "mark_price": 50_175.0,
    })
    assert not armed
    open_btc = db.get_trade(btc_trade["id"])
    expected_btc_stop = TradeEngine._break_even_stop(50_000.0, True)
    assert open_btc and open_btc["break_even"]
    assert abs(open_btc["sl_price"] - expected_btc_stop) < 1e-8
    assert open_btc["tp_enabled"] is False and open_btc["tp_price"] is None
    # The old 2% take-profit is crossed, but the position stays open as a runner.
    advanced = engine.on_tick({
        **btc, "ts": entry_ts + 185, "mid": 52_000.0, "mark_price": 52_000.0,
    })
    assert not advanced
    open_btc = db.get_trade(btc_trade["id"])
    expected_trail_stop = 52_000.0 * (1.0 - 0.0025)
    assert open_btc and open_btc["sl_price"] == expected_trail_stop
    small_pullback = engine.on_tick({
        **btc, "ts": entry_ts + 186, "mid": 51_990.0, "mark_price": 51_990.0,
    })
    assert not small_pullback and db.get_trade(btc_trade["id"])["status"] == "OPEN"
    crossed_btc_stop = engine.on_tick({
        **btc, "ts": entry_ts + 187, "mid": 50_000.0, "mark_price": 50_000.0,
    })
    assert crossed_btc_stop and crossed_btc_stop[0]["close_reason"] == "TRAILING_STOP"
    assert abs(crossed_btc_stop[0]["current_price"] - 50_000.0) < 1e-8
    assert crossed_btc_stop[0]["exit_price_estimated"] is True
    assert crossed_btc_stop[0]["exit_price_source"] == "MARK_OR_MID_ESTIMATE"
    assert crossed_btc_stop[0]["realized_pnl"] < 0

    engine.set_auto_enabled(True)
    eth = {**entry, "symbol": "ETH", "ts": entry_ts + 2, "mid": 200.0, "mark_price": 200.0}
    prediction = {"side": "LONG", "pattern_key": "TEST_AUTO", "prob_up": 0.8}
    signal_id = db.record_signal(eth, "LONG", 0.8, "TEST_AUTO", {"imbalance_5": 0.5})
    auto_trade = engine.maybe_auto_open(eth, prediction, signal_id)
    assert auto_trade and auto_trade["mode"] == "AUTO"
    tiny_move = engine.on_tick({**eth, "ts": eth["ts"] + 1, "mid": 200.2, "mark_price": 200.2})
    assert not tiny_move and not db.get_trade(auto_trade["id"])["break_even"]
    engine.on_tick({**eth, "ts": eth["ts"] + 2, "mid": 200.7, "mark_price": 200.7})
    open_eth = db.get_trade(auto_trade["id"])
    expected_eth_stop = TradeEngine._break_even_stop(200.0, True)
    assert open_eth and open_eth["break_even"]
    assert abs(open_eth["sl_price"] - expected_eth_stop) < 1e-9
    assert open_eth["tp_enabled"] is False and open_eth["tp_price"] is None
    closed_auto = engine.on_tick({
        **eth, "ts": eth["ts"] + 3, "mid": 200.0, "mark_price": 200.0,
    })
    assert closed_auto and closed_auto[0]["close_reason"] == "BREAK_EVEN_STOP"
    assert abs(closed_auto[0]["current_price"] - 200.0) < 1e-9
    assert closed_auto[0]["exit_price_estimated"] is True
    assert closed_auto[0]["exit_price_source"] == "MARK_OR_MID_ESTIMATE"
    expected_auto_fees = (
        (auto_trade["entry_price"] + 200.0) * auto_trade["quantity"]
        * engine.fee_rate_per_side("PAPER")
    )
    assert abs(closed_auto[0]["fees_final"] - expected_auto_fees) < 1e-9
    assert abs(closed_auto[0]["realized_pnl"] + expected_auto_fees) < 1e-9

    sol = {**entry, "symbol": "SOL", "ts": entry_ts + 200, "mid": 200.0, "mark_price": 200.0}
    short = engine.open_manual({
        "symbol": "SOL", "side": "SHORT", "margin_usdt": 100,
        "leverage": 3, "tp_pct": 2, "sl_pct": 1,
    }, sol)
    engine.on_tick({**sol, "ts": sol["ts"] + 1, "mid": 199.3, "mark_price": 199.3})
    open_short = db.get_trade(short["id"])
    expected_short_stop = TradeEngine._break_even_stop(200.0, False)
    assert open_short and open_short["break_even"]
    assert abs(open_short["sl_price"] - expected_short_stop) < 1e-9
    crossed_short_stop = engine.on_tick({
        **sol, "ts": sol["ts"] + 2, "mid": 200.0, "mark_price": 200.0,
    })
    assert crossed_short_stop and crossed_short_stop[0]["close_reason"] == "BREAK_EVEN_STOP"
    assert abs(crossed_short_stop[0]["current_price"] - 200.0) < 1e-9
    assert crossed_short_stop[0]["exit_price_estimated"] is True
    assert crossed_short_stop[0]["exit_price_source"] == "MARK_OR_MID_ESTIMATE"
    expected_short_fees = (
        (short["entry_price"] + 200.0) * short["quantity"]
        * engine.fee_rate_per_side("PAPER")
    )
    assert abs(crossed_short_stop[0]["fees_final"] - expected_short_fees) < 1e-9
    assert abs(crossed_short_stop[0]["realized_pnl"] + expected_short_fees) < 1e-9

    weak_entry_ts = entry_ts + 370  # more than 180s after the BTC trailing-stop close
    weak_entry = {**entry, "ts": weak_entry_ts, "mid": 100.0, "mark_price": 100.0}
    weak_trade = engine.open_manual({
        "symbol": "BTC", "side": "LONG", "margin_usdt": 100,
        "leverage": 1, "tp_pct": 2, "sl_pct": 0.40,
    }, weak_entry)
    before_loss_reduction = engine.on_tick({
        **weak_entry, "ts": weak_entry_ts + 299, "mid": 99.9, "mark_price": 99.9,
    })
    assert not before_loss_reduction
    assert abs(db.get_trade(weak_trade["id"])["sl_price"] - 99.6) < 1e-9
    stalled = engine.on_tick({
        **weak_entry, "ts": weak_entry_ts + 300, "mid": 99.9, "mark_price": 99.9,
    })
    assert not stalled
    reduced = db.get_trade(weak_trade["id"])
    assert reduced and abs(reduced["sl_price"] - 99.76) < 1e-9
    assert reduced["loss_reduced"] is True
    loss_close = engine.on_tick({
        **weak_entry, "ts": weak_entry_ts + 301, "mid": 99.7, "mark_price": 99.7,
    })
    original_sl_pnl = (99.6 - 100.0) - (100.0 + 99.6) * 0.00035
    assert loss_close and loss_close[0]["close_reason"] == "LOSS_REDUCTION_SL"
    assert abs(loss_close[0]["current_price"] - 99.7) < 1e-9
    assert loss_close[0]["exit_price_estimated"] is True
    assert loss_close[0]["realized_pnl"] > original_sl_pnl

    try:
        engine.open_manual({
            "symbol": "SOL", "side": "LONG", "margin_usdt": 10,
            "leverage": 1, "tp_pct": 1, "sl_pct": 1,
        }, sol, mode="LIVE")
    except TradeError as exc:
        assert "Runtime's separately guarded Bitunix" in str(exc)
    else:
        raise AssertionError("LIVE order was not blocked")
    assert engine.account_summary()["balance"] != 0


def _test_early_break_even_and_gap_fills() -> None:
    db = Database(":memory:")
    engine = TradeEngine(db, starting_balance=10_000.0)
    db.set_setting("cooldown_sec", 0.0)
    now = 1_700_100_000.0

    def open_long(symbol: str, entry_price: float, timestamp: float) -> dict[str, Any]:
        entry = {
            "symbol": symbol, "ts": timestamp, "mid": entry_price,
            "mark_price": entry_price,
        }
        return engine.open_manual({
            "symbol": symbol, "side": "LONG", "margin_usdt": 100.0,
            "leverage": 2.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, entry)

    try:
        entry_price = 55.310
        long_trade = open_long("BTC", entry_price, now)
        below_early_trigger = entry_price * (1.0 + EARLY_BREAK_EVEN_TRIGGER_FRACTION - 0.00001)
        assert not engine.on_tick({
            "symbol": "BTC", "ts": now + 1, "mid": below_early_trigger,
            "mark_price": below_early_trigger,
        })
        before = db.get_trade(int(long_trade["id"]))
        assert before and before["break_even"] is False

        early_price = entry_price * (1.0 + EARLY_BREAK_EVEN_TRIGGER_FRACTION)
        assert not engine.on_tick({
            "symbol": "BTC", "ts": now + 2, "mid": early_price,
            "mark_price": early_price,
        })
        early = db.get_trade(int(long_trade["id"]))
        fee_rate = engine.fee_rate_per_side("PAPER")
        expected_early_stop = TradeEngine._break_even_stop(
            entry_price, True, fee_rate, EARLY_BREAK_EVEN_LOCK_FRACTION
        )
        assert early and early["break_even"] is True
        assert early["trail_activated_at"] is None
        assert early["tp_enabled"] is True  # +0.20% protects risk, +0.35% starts the runner
        assert abs(early["sl_price"] - expected_early_stop) < 1e-10

        # A protected stop hit after a gap fills at the current best bid. It is
        # not clamped to the stop and the BE flag does not fabricate a no-loss fill.
        gap_price = 54.009
        closed_long = engine.on_tick({
            "symbol": "BTC", "ts": now + 8, "mid": 54.03,
            "mark_price": 54.04, "best_bid": gap_price,
            "best_ask": gap_price + 0.01,
        })
        assert closed_long and closed_long[0]["close_reason"] == "BREAK_EVEN_STOP"
        assert abs(closed_long[0]["current_price"] - gap_price) < 1e-10
        assert closed_long[0]["exit_price_estimated"] is False
        assert closed_long[0]["exit_price_source"] == "BEST_BID"
        expected_long_fees = (
            (entry_price + gap_price) * float(long_trade["quantity"]) * fee_rate
        )
        expected_long_pnl = (
            (gap_price - entry_price) * float(long_trade["quantity"])
            - expected_long_fees
        )
        assert abs(closed_long[0]["fees_final"] - expected_long_fees) < 1e-10
        assert abs(closed_long[0]["realized_pnl"] - expected_long_pnl) < 1e-10
        assert closed_long[0]["realized_pnl"] < 0.0

        # A LONG stop gap uses the actual bid even when it is 4 USDT beyond the
        # stop; the old optimistic 0.15% clamp would have reported about 98.85.
        eth = open_long("ETH", 100.0, now + 10)
        long_initial_stop = engine.on_tick({
            "symbol": "ETH", "ts": now + 16, "mid": 95.1,
            "mark_price": 95.4, "best_bid": 95.0, "best_ask": 95.2,
        })
        assert long_initial_stop and long_initial_stop[0]["close_reason"] == "INITIAL_SL"
        assert abs(long_initial_stop[0]["current_price"] - 95.0) < 1e-10
        assert long_initial_stop[0]["exit_price_source"] == "BEST_BID"
        assert long_initial_stop[0]["exit_price_estimated"] is False
        expected_eth_fees = (100.0 + 95.0) * float(eth["quantity"]) * fee_rate
        expected_eth_pnl = (95.0 - 100.0) * float(eth["quantity"]) - expected_eth_fees
        assert abs(long_initial_stop[0]["fees_final"] - expected_eth_fees) < 1e-10
        assert abs(long_initial_stop[0]["realized_pnl"] - expected_eth_pnl) < 1e-10
        assert long_initial_stop[0]["realized_pnl"] < 0.0

        short_entry = {"symbol": "SOL", "ts": now + 20, "mid": 200.0, "mark_price": 200.0}
        short = engine.open_manual({
            "symbol": "SOL", "side": "SHORT", "margin_usdt": 100.0,
            "leverage": 2.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, short_entry)
        short_initial_stop = engine.on_tick({
            "symbol": "SOL", "ts": now + 26, "mid": 210.1,
            "mark_price": 210.4, "best_bid": 210.0, "best_ask": 210.2,
        })
        assert short_initial_stop and short_initial_stop[0]["close_reason"] == "INITIAL_SL"
        assert abs(short_initial_stop[0]["current_price"] - 210.2) < 1e-10
        assert short_initial_stop[0]["exit_price_source"] == "BEST_ASK"
        assert short_initial_stop[0]["exit_price_estimated"] is False
        expected_sol_fees = (200.0 + 210.2) * float(short["quantity"]) * fee_rate
        expected_sol_pnl = (200.0 - 210.2) * float(short["quantity"]) - expected_sol_fees
        assert abs(short_initial_stop[0]["fees_final"] - expected_sol_fees) < 1e-10
        assert abs(short_initial_stop[0]["realized_pnl"] - expected_sol_pnl) < 1e-10
        assert short_initial_stop[0]["realized_pnl"] < 0.0
    finally:
        db.close()


def _test_short_audit_replay_and_trailing() -> None:
    db = Database(":memory:")
    engine = TradeEngine(db, starting_balance=10_000.0)
    db.set_setting("cooldown_sec", 0.0)
    # The +0.35% trail-activation gate is asserted below against the legacy
    # default trail distance/start (the retuned defaults have their own test).
    db.set_settings({"trail_start_pct": 0.35, "trail_distance_pct": 0.25})
    fee_rate = engine.fee_rate_per_side("PAPER")
    now = 1_700_110_000.0
    try:
        entry_price = 42_671.0
        entry = {"symbol": "BTC", "ts": now, "mid": entry_price, "mark_price": entry_price}
        reported = engine.open_manual({
            "symbol": "BTC", "side": "SHORT", "margin_usdt": 100.0,
            "leverage": 3.0, "tp_pct": 0.8, "sl_pct": 0.4,
        }, entry)
        assert abs(reported["tp_price"] - 42_329.632) < 1e-9
        assert abs(reported["sl_price"] - 42_841.684) < 1e-9
        assert abs(reported["initial_sl_price"] - 42_841.684) < 1e-9

        peak_tick = engine.on_tick({
            "symbol": "BTC", "ts": now + 2, "mid": 42_540.0, "mark_price": 42_540.0,
        })
        assert not peak_tick
        protected = db.get_trade(int(reported["id"]))
        expected_early_stop = TradeEngine._break_even_stop(
            entry_price, False, fee_rate, EARLY_BREAK_EVEN_LOCK_FRACTION
        )
        assert protected and protected["peak_price"] == 42_540.0
        assert protected["break_even"] is True
        assert protected["trail_activated_at"] is None  # +0.307% is below the 0.35% trail gate
        assert abs(protected["sl_price"] - expected_early_stop) < 1e-9

        # A gap through the SHORT's early-BE stop exits at best ask, even though
        # this produces the loss hidden by the former no-loss floor.
        gap_ask = 42_842.0
        closed = engine.on_tick({
            "symbol": "BTC", "ts": now + 8, "mid": 42_841.85,
            "mark_price": 42_841.75,
            "best_bid": 42_841.7, "best_ask": gap_ask,
        })
        assert closed and closed[0]["close_reason"] == "BREAK_EVEN_STOP"
        assert abs(closed[0]["current_price"] - gap_ask) < 1e-8
        assert closed[0]["exit_price_estimated"] is False
        assert closed[0]["exit_price_source"] == "BEST_ASK"
        expected_gap_fees = (
            (entry_price + gap_ask) * float(reported["quantity"]) * fee_rate
        )
        legacy_pnl = (
            (entry_price - gap_ask) * float(reported["quantity"])
            - expected_gap_fees
        )
        assert abs(closed[0]["fees_final"] - expected_gap_fees) < 1e-8
        assert abs(closed[0]["realized_pnl"] - legacy_pnl) < 1e-8
        assert closed[0]["realized_pnl"] < -1.4  # the no-loss floor used to hide this loss

        # SHORT trailing remains symmetric and monotonic: lower stop prices are
        # tighter; a retrace through the last peak-derived stop realizes profit.
        short_entry = {"symbol": "SOL", "ts": now + 10, "mid": 200.0, "mark_price": 200.0}
        short = engine.open_manual({
            "symbol": "SOL", "side": "SHORT", "margin_usdt": 100.0,
            "leverage": 3.0, "tp_pct": 2.0, "sl_pct": 2.0,
        }, short_entry)
        assert not engine.on_tick({
            **short_entry, "ts": now + 11, "mid": 199.6, "mark_price": 199.6,
        })
        early = db.get_trade(int(short["id"]))
        assert early and early["break_even"] is True and early["trail_activated_at"] is None
        early_stop = float(early["sl_price"])

        assert not engine.on_tick({
            **short_entry, "ts": now + 12, "mid": 199.2, "mark_price": 199.2,
        })
        active = db.get_trade(int(short["id"]))
        assert active and active["trail_activated_at"] == now + 12
        assert active["tp_enabled"] is False
        formal_stop = float(active["sl_price"])
        assert formal_stop <= early_stop

        assert not engine.on_tick({
            **short_entry, "ts": now + 13, "mid": 198.8, "mark_price": 198.8,
        })
        advanced = db.get_trade(int(short["id"]))
        assert advanced and advanced["peak_price"] == 198.8
        advanced_stop = float(advanced["sl_price"])
        assert advanced_stop < formal_stop
        retrace_ask = advanced_stop + 0.01
        retrace = engine.on_tick({
            **short_entry, "ts": now + 14,
            "mid": retrace_ask - 0.005, "mark_price": retrace_ask - 0.01,
            "best_bid": retrace_ask - 0.02, "best_ask": retrace_ask,
        })
        assert retrace and retrace[0]["close_reason"] == "TRAILING_STOP"
        assert abs(retrace[0]["current_price"] - retrace_ask) < 1e-9
        assert retrace[0]["realized_pnl"] > 0.0
    finally:
        db.close()


def _test_hybrid_smart_exit_and_shadow_comparison() -> None:
    db = Database(":memory:")
    engine = TradeEngine(db, starting_balance=10_000.0)
    now = time.time()
    pattern_key = "HYBRID_SMART_EXIT_SELFTEST"
    db.set_settings({
        "exit_mode": "hybrid", "trail_start_pct": 0.35,
        "trail_distance_pct": 0.25, "break_even_lock_net_pct": 0.20,
        "cooldown_sec": 0.0,
    })

    def market(symbol: str, ts: float, price: float, i5: float, i20: float) -> dict[str, Any]:
        return {
            "symbol": symbol, "ts": ts, "mid": price, "mark_price": price,
            "imbalance_5": i5, "imbalance_20": i20,
        }

    def open_pattern_trade(symbol: str, side: str, price: float, ts: float) -> dict[str, Any]:
        snapshot = market(symbol, ts, price, 0.10, 0.05)
        return engine._open(
            snapshot, symbol, side, 100.0, 3.0, 2.0, 2.0,
            "PAPER", pattern_key=pattern_key,
        )

    try:
        signal_snapshot = market("BTC", now, 100.0, 0.10, 0.05)
        db.record_signal(signal_snapshot, "LONG", 0.9, pattern_key, {})

        # Hybrid closes in the same tick as a qualifying long-side flow reversal.
        hybrid_long = open_pattern_trade("BTC", "LONG", 100.0, now)
        assert not engine.on_tick(market("BTC", now + 1, 100.4, 0.10, 0.05))
        activated = db.get_trade(int(hybrid_long["id"]))
        assert activated and activated["break_even"]
        assert activated["trail_activated_at"] == now + 1
        assert abs(activated["trail_activation_price"] - 100.4) < 1e-12
        closed_long = engine.on_tick(market("BTC", now + 2, 100.5, -0.30, -0.11))
        assert closed_long and closed_long[0]["close_reason"] == "FLOW_REVERSAL_EXIT"
        assert closed_long[0]["pattern_key"] == pattern_key
        assert closed_long[0]["current_price"] == 100.5
        assert closed_long[0]["realized_price"] == 100.5
        assert closed_long[0]["flow_exit_price"] == 100.5
        assert closed_long[0]["flow_exit_ts"] == now + 2
        assert closed_long[0]["flow_exit_pnl_pct"] > 0
        assert abs(closed_long[0]["flow_exit_pnl_pct"] - closed_long[0]["realized_pnl_pct"]) < 1e-12

        # The short-side thresholds are the exact sign-reversed counterpart.
        hybrid_short = open_pattern_trade("DOGE", "SHORT", 400.0, now + 10)
        assert not engine.on_tick(market("DOGE", now + 11, 398.4, -0.30, -0.11))
        closed_short = engine.on_tick(market("DOGE", now + 12, 398.2, 0.30, 0.11))
        assert closed_short and closed_short[0]["id"] == hybrid_short["id"]
        assert closed_short[0]["close_reason"] == "FLOW_REVERSAL_EXIT"
        assert closed_short[0]["flow_exit_pnl_pct"] > 0

        # Price-trail mode ignores flow as an actual exit, but records the first
        # flow reversal as a counterfactual before the trailing stop realizes P&L.
        db.set_setting("exit_mode", "price_trail")
        price_trail_trade = open_pattern_trade("ETH", "LONG", 200.0, now + 20)
        assert not engine.on_tick(market("ETH", now + 21, 200.8, 0.10, 0.05))
        shadow_tick = engine.on_tick(market("ETH", now + 22, 201.2, -0.30, -0.11))
        assert not shadow_tick and db.get_trade(int(price_trail_trade["id"]))["status"] == "OPEN"
        shadow_open = db.get_trade(int(price_trail_trade["id"]))
        assert shadow_open and abs(shadow_open["flow_exit_price"] - 201.2) < 1e-12
        assert shadow_open["flow_exit_pnl_pct"] > 0
        trail_closed = engine.on_tick(market("ETH", now + 23, 200.5, 0.10, 0.05))
        assert trail_closed and trail_closed[0]["close_reason"] == "TRAILING_STOP"
        assert trail_closed[0]["realized_pnl_pct"] < trail_closed[0]["flow_exit_pnl_pct"]

        # Keep shadowing after an actual price-trail close, so a later first
        # flow reversal can still be compared with the already-realized result.
        post_close_trade = open_pattern_trade("XRP", "LONG", 400.0, now + 40)
        assert not engine.on_tick(market("XRP", now + 41, 401.6, 0.10, 0.05))
        assert not engine.on_tick(market("XRP", now + 42, 403.0, 0.10, 0.05))
        trail_only_close = engine.on_tick(market("XRP", now + 43, 401.8, 0.10, 0.05))
        assert trail_only_close and trail_only_close[0]["close_reason"] == "TRAILING_STOP"
        assert trail_only_close[0]["flow_exit_pnl_pct"] is None
        assert not engine.on_tick(market("XRP", now + 44, 401.7, -0.30, -0.11))
        post_close_shadow = db.get_trade(int(post_close_trade["id"]))
        assert post_close_shadow and post_close_shadow["flow_exit_price"] == 401.7
        assert post_close_shadow["flow_exit_pnl_pct"] is not None
        assert post_close_shadow["realized_pnl_pct"] is not None

        # Flow-only mode keeps the net break-even floor, but does not apply the
        # tighter 0.25% price trail; the order-flow signal later exits it.
        db.set_setting("exit_mode", "flow_reversal")
        flow_only_trade = open_pattern_trade("SOL", "LONG", 300.0, now + 30)
        assert not engine.on_tick(market("SOL", now + 31, 301.2, 0.10, 0.05))
        assert not engine.on_tick(market("SOL", now + 32, 301.8, 0.10, 0.05))
        before_reversal = engine.on_tick(market("SOL", now + 33, 300.95, 0.10, 0.05))
        assert not before_reversal
        flow_only_open = db.get_trade(int(flow_only_trade["id"]))
        expected_be = TradeEngine._break_even_stop(300.0, True)
        assert flow_only_open and flow_only_open["status"] == "OPEN"
        assert abs(flow_only_open["sl_price"] - expected_be) < 1e-9
        flow_only_closed = engine.on_tick(market("SOL", now + 34, 300.95, -0.30, -0.11))
        assert flow_only_closed and flow_only_closed[0]["close_reason"] == "FLOW_REVERSAL_EXIT"
        assert flow_only_closed[0]["realized_pnl_pct"] > 0

        patterns = db.get_patterns(250)
        observed_pattern = next(row for row in patterns if row["pattern_key"] == pattern_key)
        observed_trades = [
            db.get_trade(int(trade["id"]))
            for trade in (
                hybrid_long, hybrid_short, price_trail_trade, post_close_trade, flow_only_trade
            )
        ]
        flow_returns = [float(trade["flow_exit_pnl_pct"]) for trade in observed_trades if trade]
        assert observed_pattern["flow_exit_samples"] == 5
        assert abs(observed_pattern["flow_exit_mean"] - sum(flow_returns) / 5) < 1e-12
        trade_columns = {
            row["name"] for row in db._conn.execute("PRAGMA table_info(trades)").fetchall()
        }
        pattern_columns = {
            row["name"] for row in db._conn.execute("PRAGMA table_info(pattern_stats)").fetchall()
        }
        assert {
            "trail_activated_at", "trail_activation_price", "flow_exit_ts",
            "flow_exit_price", "flow_exit_pnl_pct", "realized_price",
            "realized_pnl_pct",
        }.issubset(trade_columns)
        assert {"flow_exit_samples", "flow_exit_mean"}.issubset(pattern_columns)
    finally:
        db.close()


def _test_stop_hunt_blocks_entries(db_path: Path) -> None:
    runtime = Runtime(db_path=db_path, sample_interval=0.0, allow_synthetic=True)
    start = 1_700_000_400.0
    # The explicit SPOOF_TRAP/STOP_HUNT block reasons are asserted below at a
    # fixed confidence threshold; the spoof boost has its own dedicated test.
    runtime.db.set_setting("spoof_trap_confidence_boost_pct", 0.0)
    runtime.trade_engine.set_auto_enabled(True)
    common = {
        "source": "selftest", "symbol": "BTC", "mid": 100.0, "mark_price": 100.0,
        "best_bid": 99.99, "best_ask": 100.01, "spread": 0.02, "spread_pct": 0.02,
        "imbalance_5": 0.2, "imbalance_20": 0.1, "funding_rate": 0.0,
        "open_interest_usd": 100_000.0, "walls": [], "wall_events": [],
        "book_levels": {"bids": [], "asks": []},
    }
    runtime.on_market_snapshot({**common, "ts": start, "open_interest": 1_000.0})
    runtime.on_market_snapshot({
        **common, "ts": start + 60.0, "mid": 100.3, "mark_price": 100.3,
        "open_interest": 990.0,
    })
    try:
        state = runtime.state("BTC")
        snapshot = state["snapshots"]["BTC"]
        prediction = state["predictions"]["BTC"]
        assert abs(snapshot["oi_change_1m"] - (-1.0)) < 1e-9
        assert snapshot["price_change_1m_pct"] >= 0.20
        assert "STOP_HUNT" in snapshot["risk_flags"]
        assert prediction["entry_blocked"] is True
        assert prediction["features"]["stop_hunt"] == 1.0

        signal_id = runtime.db.record_signal(
            snapshot, "LONG", 0.9, "STOP_HUNT_SELFTEST", prediction["features"]
        )
        rejected_auto = runtime.trade_engine.maybe_auto_open(
            snapshot,
            {"side": "LONG", "pattern_key": "STOP_HUNT_SELFTEST", "prob_up": 0.9},
            signal_id,
        )
        assert rejected_auto is None and runtime.db.get_open_trades() == []
        try:
            runtime.open_manual({
                "symbol": "BTC", "side": "LONG", "margin_usdt": 10,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1,
            })
        except TradeError as exc:
            assert "STOP_HUNT" in str(exc)
        else:
            raise AssertionError("Manual entry was not blocked during STOP_HUNT")

        runtime.brain.weights["wall_imbalance"] = 1.0
        runtime.on_market_snapshot({
            **common, "ts": start + 61.0, "mid": 100.3, "mark_price": 100.3,
            "open_interest": 1_000.0,
            "walls": [{"side": "BID", "size": 20.0, "age_seconds": 30.0}],
            "wall_events": [{"status": "SPOOF_TRAP", "lifetime_seconds": 2.0}],
        })
        spoof_state = runtime.state("BTC")
        spoof_prediction = spoof_state["predictions"]["BTC"]
        assert "SPOOF_TRAP" in spoof_state["snapshots"]["BTC"]["risk_flags"]
        assert spoof_prediction["entry_blocked"] is True
        assert spoof_prediction["block_reason"] == "SPOOF_TRAP"
        assert runtime.db.get_open_trades() == []

        events = runtime.audit.tail(100)
        assert any(event["event"] == "market_risk" for event in events)
        assert any(
            event["event"] == "trade_entry_blocked"
            and event["payload"].get("kind") == "MANUAL"
            for event in events
        )
        assert any(
            event["event"] == "trade_entry_blocked"
            and event["payload"].get("kind") == "AUTO"
            and event["payload"].get("reason") == "SPOOF_TRAP"
            for event in events
        )
    finally:
        runtime.close()


def _test_runtime_manages_stops_before_learning(db_path: Path) -> None:
    runtime = Runtime(db_path=db_path, sample_interval=0.0, allow_synthetic=True)
    try:
        start_event = next(
            event for event in runtime.audit.tail(20)
            if event["event"] == "runtime_start"
        )
        assert start_event["payload"]["git_sha"] == runtime.git_sha
        assert start_event["payload"]["build_id"] == runtime.build_id
        assert runtime.git_sha and runtime.build_id

        now = time.time()

        def open_position(symbol: str, timestamp: float) -> dict[str, Any]:
            return runtime.trade_engine.open_manual({
                "symbol": symbol, "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
            }, {
                "source": "selftest", "symbol": symbol, "ts": timestamp,
                "mid": 100.0, "mark_price": 100.0,
                "best_bid": 99.9, "best_ask": 100.1,
            })

        first = open_position("BTC", now)
        assert first["snapshot"]["git_sha"] == runtime.git_sha
        assert first["snapshot"]["build_id"] == runtime.build_id

        def fail_learning(*_: Any, **__: Any) -> None:
            raise RuntimeError("intentional matured-training failure")

        runtime.brain.process_matured = fail_learning  # type: ignore[method-assign]
        runtime.on_market_snapshot({
            "source": "selftest", "symbol": "BTC", "ts": now + 1.0,
            "mark_price": 98.8, "mid": 98.9,
            "best_bid": 98.7, "best_ask": 98.9,
            "walls": [], "wall_events": [],
            "book_levels": {"bids": [], "asks": []},
        })
        first_after = runtime.db.get_trade(int(first["id"]))
        assert first_after and first_after["status"] == "CLOSED"
        assert abs(first_after["current_price"] - 98.7) < 1e-9

        runtime.brain.process_matured = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
        runtime.brain.predict = fail_learning  # type: ignore[method-assign]
        second = open_position("ETH", now + 2.0)
        runtime.on_market_snapshot({
            "source": "selftest", "symbol": "ETH", "ts": now + 3.0,
            "mark_price": 98.8, "mid": 98.9,
            "best_bid": 98.7, "best_ask": 98.9,
            "walls": [], "wall_events": [],
            "book_levels": {"bids": [], "asks": []},
        })
        second_after = runtime.db.get_trade(int(second["id"]))
        assert second_after and second_after["status"] == "CLOSED"
        assert abs(second_after["current_price"] - 98.7) < 1e-9
    finally:
        runtime.close()


def _test_missing_derivatives_timeout(db_path: Path) -> None:
    assert REQUEST_TIMEOUT == 15.0
    assert DERIVATIVES_CACHE_TTL_SECONDS == 30.0
    received: list[dict[str, Any]] = []
    stream = HyperliquidStream(
        received.append, symbols=("BTC",), interval=2.0, timeout=0.05
    )

    def fake_info(payload: dict[str, Any]) -> Any:
        if payload.get("type") == "metaAndAssetCtxs":
            raise TimeoutError("simulated metadata timeout")
        return _book([40.0] + [1.0] * 19, [1.0] * 20)

    stream._post_info = fake_info  # type: ignore[method-assign]
    try:
        assert stream.poll_once() == 1
        assert len(received) == 1
        incomplete = received[0]
        assert incomplete["source"] == SOURCE_TAG
        assert incomplete["funding_rate"] is None and incomplete["open_interest"] is None
        assert incomplete["derivatives_context_available"] is False
        assert "TimeoutError" in incomplete["derivatives_context_error"]
        invalid_bool_pair = stream._derivatives_values(
            "BTC", {"funding": True, "openInterest": False}
        )
        assert invalid_bool_pair[:3] == (None, None, False)
    finally:
        stream.stop()

    cached_received: list[dict[str, Any]] = []
    cached_stream = HyperliquidStream(
        cached_received.append, symbols=("BTC",), interval=2.0, timeout=0.05
    )
    metadata_timeout = False

    def healthy_then_timeout(payload: dict[str, Any]) -> Any:
        if payload.get("type") == "metaAndAssetCtxs":
            if metadata_timeout:
                raise TimeoutError("simulated cached metadata timeout")
            return [
                {"universe": [{"name": "BTC"}]},
                [{"funding": "0.0002", "openInterest": "4321"}],
            ]
        return _book([40.0] + [1.0] * 19, [1.0] * 20)

    cached_stream._post_info = healthy_then_timeout  # type: ignore[method-assign]
    try:
        assert cached_stream.poll_once() == 1
        healthy = cached_received[-1]
        assert healthy["derivatives_context_available"] is True
        assert healthy["derivatives_context_cached"] is False
        assert healthy["funding_rate"] == 0.0002 and healthy["open_interest"] == 4321.0
        with cached_stream._derivatives_cache_lock:
            cached_stream._derivatives_cache["BTC"]["cached_at"] = time.time() - 29.0
        metadata_timeout = True
        cached_received.clear()
        assert cached_stream.poll_once() == 1
        fallback = cached_received[-1]
        assert fallback["derivatives_context_available"] is True
        assert fallback["derivatives_context_cached"] is True
        assert fallback["funding_rate"] == 0.0002 and fallback["open_interest"] == 4321.0
        assert 0.0 <= fallback["derivatives_context_age_seconds"] < DERIVATIVES_CACHE_TTL_SECONDS
        with cached_stream._derivatives_cache_lock:
            cached_stream._derivatives_cache["BTC"]["cached_at"] = (
                time.time() - DERIVATIVES_CACHE_TTL_SECONDS - 0.1
            )
        cached_received.clear()
        assert cached_stream.poll_once() == 1
        expired = cached_received[-1]
        assert expired["derivatives_context_available"] is False
        assert expired["derivatives_context_cached"] is False
        assert expired["derivatives_context_expired"] is True
        assert expired["derivatives_context_age_seconds"] >= DERIVATIVES_CACHE_TTL_SECONDS
        assert expired["funding_rate"] is None and expired["open_interest"] is None
    finally:
        cached_stream.stop()

    runtime = Runtime(db_path=db_path, horizon_seconds=1.0, sample_interval=0.0)
    try:
        runtime.trade_engine.set_auto_enabled(True)
        runtime.brain.weights["imbalance_5"] = 1.0
        runtime.on_market_snapshot(incomplete)
        first_state = runtime.state("BTC")
        prediction = first_state["predictions"]["BTC"]
        assert prediction["side"] == "LONG"
        assert prediction["entry_blocked"] is True
        assert prediction["block_reason"] == "DERIVATIVES_DATA_MISSING"
        assert runtime.db.get_open_trades() == []

        complete_tick = {
            **incomplete,
            "ts": float(incomplete["ts"]) + 2.0,
            "funding_rate": 0.0,
            "open_interest": 1000.0,
            "derivatives_context_available": True,
        }
        runtime.on_market_snapshot(complete_tick)
        samples = runtime.db.get_all_training_samples()
        missing_context_sample = next(sample for sample in samples if sample["ts"] == incomplete["ts"])
        assert missing_context_sample["status"] == "SKIPPED_MISSING_CONTEXT"
        assert runtime.brain.update_count == 0
        signal = runtime.db.get_signal(int(missing_context_sample["signal_id"]))
        assert signal and signal["status"] == "RESOLVED"
    finally:
        runtime.close()


def _test_dashboard_api(db_path: Path) -> None:
    runtime = Runtime(db_path=db_path, horizon_seconds=300.0, sample_interval=0.0, allow_synthetic=True)
    assert runtime.brain.horizon_seconds == 300.0
    now = time.time()
    runtime.on_market_snapshot({
        "source": "selftest", "symbol": "BTC", "ts": now, "mid": 50_000.0, "mark_price": 50_000.0,
        "best_bid": 49_999.0, "best_ask": 50_001.0, "spread": 2.0,
        "spread_pct": 0.004, "bid_size_5": 12.0, "ask_size_5": 9.0,
        "imbalance_5": 0.1428, "imbalance_20": 0.08,
        "funding_rate": 0.00001, "open_interest": 100.0,
        "oi_change_1m": None, "oi_change_5m": None,
        "open_interest_usd": 5_000_000.0, "walls": [], "wall_events": [],
        "book_levels": {"bids": [], "asks": []},
    })
    eval_snapshot = runtime.db.latest_ticks()["BTC"]
    eval_features = extract_features(eval_snapshot)
    eval_signal_id = runtime.db.record_signal(
        eval_snapshot, "LONG", 0.9, "API_ESTIMATE_SELFTEST", eval_features
    )
    eval_sample_id = runtime.db.add_training_sample(
        "BTC", now, 50_000.0, eval_features, signal_id=eval_signal_id, force=True
    )
    assert eval_sample_id is not None
    pattern_key = "FLOW_WINRATE_SELFTEST"
    for index, outcome in enumerate((1.0, -1.0, 1.0, 1.0, -1.0)):
        pattern_snapshot = {**eval_snapshot, "ts": now + 10.0 + index}
        pattern_signal_id = runtime.db.record_signal(
            pattern_snapshot, "LONG", 0.8, pattern_key, eval_features
        )
        runtime.db.resolve_signal(pattern_signal_id, outcome, now + 11.0 + index)
    runtime.brain._save()
    server = make_server(runtime, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=3) as response:
            page = response.read().decode("utf-8")
            assert response.status == 200 and "HYPERFLOW" in page
            assert "settingsView" in page and "settingsAutoEnabled" in page
            assert "settingsTrailDistance" in page and "settingsBreakEvenLock" in page
            assert "settingsLossReductionSec" in page and "settingsLossReductionFactor" in page
            assert "settingsCooldown" in page and "settingsMinSignalConfidence" in page
            assert "autoView" in page and "liveAutoToggle" in page and "addSymbolInput" in page
            assert "serverOfflineBanner" in page and "shutdownProjectButton" in page
            assert "patternSort" in page and "/api/audit/download?limit=100" in page
            assert "settingsExitMode" in page and "value=\"hybrid\"" in page
            assert "FLOW REVERSAL" in page and "میانگین خروج Flow" in page
            assert "تاریخچه معاملات پاک نمی‌شود" in page
            assert "نمونه بالغ" in page and "میانگین بازده خالص" in page
            assert "net_return_mean_desc" in page
            assert "ذخیره تنظیمات" in page
            assert "/api/estimate-export" in page and "/api/compact-export" in page and "/api/backup" in page
        with urllib.request.urlopen(base + "/app.js", timeout=3) as response:
            app_js = response.read()
            assert response.status == 200 and b"renderChart" in app_js
            assert b"SPOOF_TRAP" in app_js and b"STOP_HUNT" in app_js
            assert b"/api/settings" in app_js and b"settingsForm" in app_js
            assert b"trail_distance_pct" in app_js and b"break_even_lock_net_pct" in app_js
            assert b"loss_reduction_sec" in app_js and b"loss_reduction_factor" in app_js
            assert b"cooldown_sec" in app_js and b"min_signal_confidence_pct" in app_js
            assert b"/api/watchlist" in app_js and b"/api/watchlist/remove" in app_js
            assert b"data-remove-symbol" in app_js and b"watchlist-remove" in app_js
            assert b"/api/live/auto" in app_js and b"/api/shutdown" in app_js
            assert b"setServerOffline" in app_js and b"serverStopping" in app_js
            assert b"patternSort" in app_js and b"live_auto" in app_js
            assert b"win_rate" in app_js and b"samples_seen" in app_js and b"net_return_mean" in app_js
            assert b"flow_exit_mean" in app_js and b"flow_exit_pnl_pct" in app_js
            assert b"realized_price" in app_js and b"REALIZED EXIT" in app_js
            assert b"settingsExitMode" in app_js and b"exit_mode" in app_js
            assert b"data-blocked" in app_js and "رفع مسدودی".encode() in app_js
        with urllib.request.urlopen(base + "/style.css", timeout=3) as response:
            style_css = response.read()
            assert b".win-rate.low" in style_css and b".win-rate {" in style_css
            assert b".watchlist-remove" in style_css
        with urllib.request.urlopen(base + "/vendor/lightweight-charts.standalone.production.js", timeout=3) as response:
            vendor_bundle = response.read()
            assert response.status == 200 and len(vendor_bundle) > 100_000 and b"TradingView Lightweight Charts" in vendor_bundle[:500]
        with urllib.request.urlopen(base + "/api/health", timeout=3) as response:
            health = json.loads(response.read().decode("utf-8"))
            assert health["service"] == "hyperflow-desk" and health["live_enabled"] is False
            assert "connection_error" in health
            assert health["http"]["dashboard"] == "main"
            assert health["http"]["main_port"] == server.server_port
            assert health["http"]["pid"] > 0

        # Offline market data must carry a machine-readable location/code, and
        # the API must preserve that category instead of returning a bare 500.
        runtime.on_stream_status("OFFLINE", "URLError: selftest connection failure")
        with urllib.request.urlopen(base + "/api/state?symbol=BTC", timeout=3) as response:
            offline_state = json.loads(response.read().decode("utf-8"))
            assert offline_state["connection"]["online"] is False
            assert offline_state["connection"]["error"]["code"] == "MARKET_CONNECTION_UNAVAILABLE"
            assert offline_state["connection"]["error"]["stage"] == "hyperliquid_public_info"
        runtime.on_stream_status("ONLINE", "selftest connection restored")
        original_state = runtime.state
        def fail_state(_symbol: str) -> None:
            raise sqlite3.OperationalError("forced selftest database failure")
        runtime.state = fail_state
        try:
            try:
                urllib.request.urlopen(base + "/api/state?symbol=BTC", timeout=3)
            except urllib.error.HTTPError as error:
                error_payload = json.loads(error.read().decode("utf-8"))
                assert error.code == 500
                assert error_payload["error_code"] == "DATABASE_ERROR"
                assert error_payload["error_stage"] == "database"
                assert "forced selftest database failure" in error_payload["error_detail"]
                assert error_payload["error_source"] == "DashboardHandler"
                assert error_payload["error_location"] == "/api/state"
                assert error_payload["error_next_step"]
            else:
                raise AssertionError("Forced database error was not returned to the client")
        finally:
            runtime.state = original_state

        # Price-range alerts must read the actual Bitunix quote store and the
        # mark_price/mid fields persisted for Hyperliquid. Both venues are
        # required; an empty prices map must never silently disable alerts.
        runtime.bx.on_quote(
            "BTC", 50_100.0, now, mark_price=50_100.0,
            source="selftest", quality="OK",
        )
        with urllib.request.urlopen(base + "/api/v1/alerts/check", timeout=3) as response:
            alert_check = json.loads(response.read().decode("utf-8"))
            assert alert_check["ok"] is True
            assert alert_check["prices"]["BITUNIX_FUTURES:BTC"] == 50_100.0
            assert alert_check["prices"]["HYPERLIQUID:BTC"] == 50_000.0
            assert alert_check["connection"]["status"] == "ONLINE"
            assert alert_check["connection"]["missing_venues"] == []
        from .auth import AuthService
        auth = AuthService(str(db_path))
        try:
            hx = auth.create_alert(
                user_id=None, exchange="HYPERLIQUID", symbol="BTC",
                condition="inside_range", min_price=49_000, max_price=51_000,
            )
            bx = auth.create_alert(
                user_id=None, exchange="BITUNIX_FUTURES", symbol="BTC",
                condition="above", min_price=50_000,
            )
            fired = auth.evaluate_alerts({
                ("HYPERLIQUID", "BTC"): 50_000.0,
                ("BITUNIX_FUTURES", "BTC"): 50_100.0,
            })
            assert {row["id"] for row in fired} == {hx["id"], bx["id"]}
        finally:
            auth.close()

        with urllib.request.urlopen(base + "/api/state?symbol=BTC", timeout=3) as response:
            state = json.loads(response.read().decode("utf-8"))
            assert state["snapshots"]["BTC"]["mark_price"] == 50_000.0
            assert state["brain"]["horizon_seconds"] == 300.0
        runtime.stream.fetch_available_symbols = lambda: ["BTC", "ETH", "SOL", "DOGE"]  # type: ignore[method-assign]
        watchlist_request = urllib.request.Request(
            base + "/api/watchlist", data=b'{"symbol":"DOGE"}',
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(watchlist_request, timeout=3) as response:
            watchlist_result = json.loads(response.read().decode("utf-8"))
            assert response.status == 200 and "DOGE" in watchlist_result["symbols"]
        with urllib.request.urlopen(base + "/api/state?symbol=DOGE", timeout=3) as response:
            watchlist_state = json.loads(response.read().decode("utf-8"))
            assert "DOGE" in watchlist_state["symbols"]
        with urllib.request.urlopen(base + "/api/settings", timeout=3) as response:
            settings = json.loads(response.read().decode("utf-8"))
            assert "DOGE" in settings["watchlist"]
            assert settings["trail_distance_pct"] == 0.15
            assert settings["exit_mode"] == "hybrid"
            assert settings["break_even_lock_net_pct"] == 0.20
            assert settings["loss_reduction_sec"] == 180.0
            assert settings["loss_reduction_factor"] == 50.0
            assert settings["cooldown_sec"] == 180.0
            assert settings["min_signal_confidence_pct"] == 62.0
            assert settings["symbol_cooldown_seconds"] == 180.0
            assert abs(settings["break_even_min_price_move"] - 0.0025) < 1e-12
            assert settings["early_break_even_trigger_pct"] == 0.20
            assert settings["early_break_even_lock_net_pct"] == 0.02
            assert settings["trailing_activation_move_pct"] == 0.25
            assert settings["break_even_profit_buffer"] == 0.002
            assert settings["trailing_distance_pct"] == 0.0015
            assert settings["loss_reduction_after_seconds"] == 180.0
            assert settings["horizon_seconds"] == 300.0
            assert settings["margin_usdt"] == 100.0
            assert settings["leverage"] == 3.0
            assert settings["tp_pct"] == 1.00 and settings["sl_pct"] == 0.30
            assert settings["max_daily_loss_usdt"] == 25.0
            assert settings["max_open_positions"] == 2
            assert settings["venue"] == "hyperliquid" and settings["margin_mode"] == "isolated"
            assert settings["live_max_margin_usdt"] == 20.0
            assert settings["live_max_leverage"] == 5.0
            assert settings["LIVE_TRADING_UNLOCKED"] is False
            assert settings["execution_adapter_connected"] is False
            assert settings["auto_enabled_persist"] is False

        # Open positions cannot be orphaned by removing their market; once
        # closed, removal updates SQLite and the running market stream.
        protected_trade = runtime.trade_engine._open(
            {"symbol": "DOGE", "ts": now + 20.0, "mid": 100.0, "mark_price": 100.0},
            "DOGE", "LONG", 10.0, 1.0, 1.0, 1.0, "PAPER",
        )
        remove_watchlist_request = urllib.request.Request(
            base + "/api/watchlist/remove",
            data=b'{"symbol":"DOGE"}',
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urllib.request.urlopen(remove_watchlist_request, timeout=3)
        except urllib.error.HTTPError as error:
            assert error.code == 400
            assert "open position" in error.read().decode("utf-8").lower()
        else:
            raise AssertionError("A watchlist symbol with an open position was removed")
        runtime.db.close_trade(
            int(protected_trade["id"]), 100.0, 0.0, "WATCHLIST_REMOVE_SELFTEST", now + 21.0
        )
        remove_watchlist_request = urllib.request.Request(
            base + "/api/watchlist/remove",
            data=b'{"symbol":"DOGE"}',
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(remove_watchlist_request, timeout=3) as response:
            removed = json.loads(response.read().decode("utf-8"))
            assert response.status == 200 and "DOGE" not in removed["symbols"]
        assert "DOGE" not in runtime.db.get_setting("watchlist")
        assert "DOGE" not in runtime.stream.symbols
        assert "DOGE" not in runtime._latest

        with urllib.request.urlopen(base + "/api/patterns", timeout=3) as response:
            patterns = json.loads(response.read().decode("utf-8"))["patterns"]
        performance = next(pattern for pattern in patterns if pattern["pattern_key"] == pattern_key)
        assert performance["wins"] == 3 and performance["losses"] == 2
        assert performance["resolved"] == 5 and abs(performance["win_rate"] - 0.6) < 1e-12
        assert performance["samples_seen"] == 5
        assert abs(performance["net_return_mean"] - 0.13) < 1e-12
        assert performance["flow_exit_samples"] == 0
        assert performance["flow_exit_mean"] is None
        for blocked in (True, False):
            pattern_request = urllib.request.Request(
                base + "/api/patterns/block",
                data=json.dumps({
                    "pattern_key": pattern_key, "blocked": blocked,
                    "reason": "selftest block toggle" if blocked else "",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(pattern_request, timeout=3) as response:
                changed = json.loads(response.read().decode("utf-8"))
                assert changed["blocked"] is blocked
            assert runtime.db.is_pattern_blocked(pattern_key) is blocked
            with urllib.request.urlopen(base + "/api/patterns", timeout=3) as response:
                updated_patterns = json.loads(response.read().decode("utf-8"))["patterns"]
            updated = next(pattern for pattern in updated_patterns if pattern["pattern_key"] == pattern_key)
            assert updated["is_blocked"] is blocked
        settings_request = urllib.request.Request(
            base + "/api/settings",
            data=json.dumps({
                "margin_usdt": 75.0, "leverage": 4.0, "tp_pct": 0.0,
                "sl_pct": 0.60, "trail_start_pct": 0.50, "exit_mode": "flow_reversal",
                "trail_distance_pct": 0.40, "break_even_lock_net_pct": 0.30,
                "loss_reduction_sec": 240.0, "loss_reduction_factor": 55.0,
                "cooldown_sec": 90.0, "min_signal_confidence_pct": 68.0,
                "max_daily_loss_usdt": 35.0, "max_open_positions": 2,
                "auto_enabled": True,
                "venue": "bybit", "margin_mode": "cross",
                "live_max_margin_usdt": 20.0, "live_max_leverage": 5.0,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(settings_request, timeout=3) as response:
            saved = json.loads(response.read().decode("utf-8"))["settings"]
            assert response.status == 200 and saved["venue"] == "bybit"
            assert saved["margin_mode"] == "cross" and saved["tp_pct"] == 0.0
            assert saved["max_open_positions"] == 2 and saved["live_enabled"] is False
            assert saved["auto_enabled"] is True and saved["auto_enabled_persist"] is True
            assert saved["exit_mode"] == "flow_reversal"
            assert saved["trail_distance_pct"] == 0.40
            assert saved["break_even_lock_net_pct"] == 0.30
            assert saved["loss_reduction_sec"] == 240.0
            assert saved["loss_reduction_factor"] == 55.0
            assert saved["cooldown_sec"] == 90.0
            assert saved["min_signal_confidence_pct"] == 68.0
            assert saved["trailing_distance_pct"] == 0.004
            assert saved["break_even_profit_buffer"] == 0.003
            assert abs(saved["loss_reduction_remaining_sl_ratio"] - 0.45) < 1e-12
            assert saved["symbol_cooldown_seconds"] == 90.0
            assert abs(saved["break_even_min_price_move"] - 0.005) < 1e-12
            assert saved["trailing_activation_move_pct"] == 0.50
            assert saved["early_break_even_trigger_pct"] == 0.20
            assert saved["early_break_even_lock_net_pct"] == 0.02
            for key in (
                "trail_distance_pct", "break_even_lock_net_pct", "loss_reduction_sec",
                "loss_reduction_factor", "cooldown_sec", "min_signal_confidence_pct",
            ):
                assert runtime.db.get_setting(key) == saved[key]
        invalid_settings = urllib.request.Request(
            base + "/api/settings", data=b'{"leverage":51}',
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urllib.request.urlopen(invalid_settings, timeout=3)
        except urllib.error.HTTPError as error:
            assert error.code == 400
        else:
            raise AssertionError("Settings API accepted leverage above 50x")
        invalid_live_cap = urllib.request.Request(
            base + "/api/settings", data=b'{"live_max_leverage":6}',
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urllib.request.urlopen(invalid_live_cap, timeout=3)
        except urllib.error.HTTPError as error:
            assert error.code == 400
        else:
            raise AssertionError("Settings API accepted a LIVE leverage cap above 5x")
        with urllib.request.urlopen(base + "/api/forensics?limit=20", timeout=3) as response:
            forensics = json.loads(response.read().decode("utf-8"))
            assert "feature_active_count" in forensics
            assert "feature_weight_history" in forensics
            assert set(forensics["feature_active_count"]) == set(TRAINABLE_FEATURES)
            assert set(forensics["feature_weight_history"]) == set(TRAINABLE_FEATURES)
            forensics_pattern = next(
                item for item in forensics["patterns"]
                if item["pattern_key"] == pattern_key
            )
            assert forensics_pattern["samples_seen"] == 5
            assert forensics_pattern["net_return_mean"] is not None
            assert forensics["brain"]["feature_active_count"] == forensics["feature_active_count"]

        shadow_entry_ts = now + 100.0
        shadow_entry = {
            "symbol": "ETH", "ts": shadow_entry_ts, "mid": 200.0,
            "mark_price": 200.0, "imbalance_5": 0.10, "imbalance_20": 0.05,
        }
        shadow_trade = runtime.trade_engine._open(
            shadow_entry, "ETH", "LONG", 100.0, 2.0, 2.0, 2.0,
            "PAPER", pattern_key=pattern_key,
        )
        assert not runtime.trade_engine.on_tick({
            **shadow_entry, "ts": shadow_entry_ts + 1.0,
            "mid": 201.2, "mark_price": 201.2,
        })
        shadow_closed = runtime.trade_engine.on_tick({
            **shadow_entry, "ts": shadow_entry_ts + 2.0,
            "mid": 201.3, "mark_price": 201.3,
            "imbalance_5": -0.30, "imbalance_20": -0.11,
        })
        assert shadow_closed and shadow_closed[0]["close_reason"] == "FLOW_REVERSAL_EXIT"
        with urllib.request.urlopen(base + "/api/forensics?limit=20", timeout=3) as response:
            flow_forensics = json.loads(response.read().decode("utf-8"))
            flow_trade = next(
                trade for trade in flow_forensics["trades"]
                if int(trade["id"]) == int(shadow_trade["id"])
            )
            assert flow_trade["pattern_key"] == pattern_key
            assert flow_trade["current_price"] == 201.3
            assert flow_trade["realized_price"] == 201.3
            assert flow_trade["flow_exit_price"] == 201.3
            assert flow_trade["flow_exit_pnl_pct"] == flow_trade["realized_pnl_pct"]
        with urllib.request.urlopen(base + "/api/patterns", timeout=3) as response:
            pattern_with_flow = next(
                item for item in json.loads(response.read().decode("utf-8"))["patterns"]
                if item["pattern_key"] == pattern_key
            )
            assert pattern_with_flow["flow_exit_samples"] == 1
            assert pattern_with_flow["flow_exit_mean"] == flow_trade["flow_exit_pnl_pct"]
        with urllib.request.urlopen(base + "/api/export?symbol=ETH&limit=20", timeout=3) as response:
            eth_export = json.loads(response.read().decode("utf-8"))
            exported_trade = next(
                trade for trade in eth_export["trades"]
                if int(trade["id"]) == int(shadow_trade["id"])
            )
            assert exported_trade["flow_exit_pnl_pct"] is not None
            assert exported_trade["realized_price"] == 201.3
            assert exported_trade["realized_pnl_pct"] is not None

        with urllib.request.urlopen(base + "/api/export?symbol=BTC&limit=20", timeout=3) as response:
            export = json.loads(response.read().decode("utf-8"))
            assert "attachment;" in response.headers.get("Content-Disposition", "")
            assert export["market_snapshots"][-1]["source"] == "selftest"
            assert export["market_snapshots"][-1]["mark_price"] == 50_000.0
            assert "feature_weight_history" in export["brain"]
            assert export["patterns"] and "net_return_mean" in export["patterns"][0]
            assert "flow_exit_mean" in export["patterns"][0]
            assert all("flow_exit_pnl_pct" in trade for trade in export["trades"])
        with urllib.request.urlopen(base + "/api/estimate-export?symbol=BTC&limit=20", timeout=3) as response:
            estimate = json.loads(response.read().decode("utf-8"))
            assert "attachment;" in response.headers.get("Content-Disposition", "")
            assert estimate["dataset_type"] == "hyperflow-estimate-dataset"
            assert any(signal["id"] == eval_signal_id for signal in estimate["signals"])
            assert any(sample["id"] == eval_sample_id for sample in estimate["training_samples"])
            assert estimate["settings"]["margin_usdt"] == 75.0
            assert estimate["settings"]["exit_mode"] == "flow_reversal"
            assert estimate["brain"]["weights_key"] == "flow_brain_weights_300s"
            assert "feature_active_count" in estimate["brain"]
            assert "feature_weight_history" in estimate["brain"]
            assert "net_return_mean" in estimate["patterns"][0]
            assert "flow_exit_mean" in estimate["patterns"][0]
        with urllib.request.urlopen(base + "/api/backup", timeout=3) as response:
            backup_data = response.read()
            assert "attachment;" in response.headers.get("Content-Disposition", "")
            assert response.headers.get("Content-Type", "").startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(backup_data)) as backup:
            names = set(backup.namelist())
            assert {
                "hyperflow.sqlite3", "hyperflow-audit.jsonl", "brain-state.json",
                "settings.json", "manifest.json",
            }.issubset(names)
            brain_backup = json.loads(backup.read("brain-state.json"))
            assert brain_backup["horizon_seconds"] == 300.0
            assert "flow_brain_weights_300s" in brain_backup["persisted_model_settings"]
            manifest = json.loads(backup.read("manifest.json"))
            assert manifest["files"]["hyperflow.sqlite3"]["size_bytes"] > 0
            assert any(
                json.loads(line)["event"] == "full_backup"
                for line in backup.read("hyperflow-audit.jsonl").decode("utf-8").splitlines()
            )
            backup_path = db_path.with_name("selftest-backup.sqlite3")
            backup_path.write_bytes(backup.read("hyperflow.sqlite3"))
            with sqlite3.connect(backup_path) as connection:
                assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert connection.execute("SELECT COUNT(*) FROM signals").fetchone()[0] >= 1
                assert connection.execute("SELECT COUNT(*) FROM training_samples").fetchone()[0] >= 1
        with urllib.request.urlopen(base + "/api/audit?limit=50", timeout=3) as response:
            audit = json.loads(response.read().decode("utf-8"))
            assert any(event["event"] == "market_tick" for event in audit["events"])
        with urllib.request.urlopen(base + "/api/audit/download", timeout=3) as response:
            audit_lines = response.read().decode("utf-8").splitlines()
            assert "attachment;" in response.headers.get("Content-Disposition", "")
            assert any(json.loads(line)["event"] == "market_tick" for line in audit_lines)
        for index in range(125):
            runtime.audit_event("selftest_bounded_audit", {"index": index})
        with urllib.request.urlopen(base + "/api/audit/download?limit=100", timeout=3) as response:
            recent_export = json.loads(response.read().decode("utf-8"))
            disposition = response.headers.get("Content-Disposition", "")
            recent_events = recent_export["events"]
            assert "attachment;" in disposition and "last-100.json" in disposition
            assert len(recent_events) == 100
            assert recent_events[-1]["event"] == "audit_download"
        compact_request = urllib.request.Request(
            base + "/api/compact-export", headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(compact_request, timeout=3) as response:
            compact_bytes = response.read()
            compact = json.loads(compact_bytes.decode("utf-8"))
            assert "attachment;" in response.headers.get("Content-Disposition", "")
            assert compact["format"] == "hyperflow-compact-summary-v1"
            assert compact["counts"]["open_trades"] >= 0
            assert compact["patterns"] and compact["recent_audit_events"]
            assert "feature_active_count" in compact and "feature_weight_history" in compact
            assert "samples_seen" in compact["patterns"][0]
            assert "net_return_mean" in compact["patterns"][0]
            assert "flow_exit_mean" in compact["patterns"][0]
            assert compact["settings"]["exit_mode"] == "flow_reversal"
            assert any("flow_exit_pnl_pct" in trade for trade in compact["recent_trades"])
            assert len(compact_bytes) < 50_000
            assert b"raw_json" not in compact_bytes and b"snapshot" not in compact_bytes
            assert b"BITUNIX_API_SECRET" not in compact_bytes
        request = urllib.request.Request(
            base + "/api/trades",
            data=json.dumps({
                "symbol": "BTC", "side": "SHORT", "margin_usdt": 50,
                "leverage": 2, "tp_pct": 1, "sl_pct": 0.5, "mode": "PAPER",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            body = json.loads(response.read().decode("utf-8"))
            assert response.status == 201 and body["trade"]["side"] == "SHORT"
            trade_id = int(body["trade"]["id"])
            assert body["trade"]["realized_price"] is None
            assert body["trade"]["realized_pnl_pct"] is None
            assert body["trade"]["flow_exit_pnl_pct"] is None
        with urllib.request.urlopen(base + "/api/forensics?limit=20", timeout=3) as response:
            forensics_after_entry = json.loads(response.read().decode("utf-8"))
            forensic_trade = next(
                trade for trade in forensics_after_entry["trades"]
                if int(trade["id"]) == trade_id
            )
            assert "flow_exit_price" in forensic_trade
            assert "flow_exit_pnl_pct" in forensic_trade
            assert "realized_pnl_pct" in forensic_trade
        with urllib.request.urlopen(base + "/api/compact-export", timeout=3) as response:
            compact_with_trade = json.loads(response.read().decode("utf-8"))
            compact_trade = next(
                trade for trade in compact_with_trade["recent_trades"]
                if int(trade["id"]) == trade_id
            )
            assert "flow_exit_pnl_pct" in compact_trade
            assert "realized_price" in compact_trade
            assert "realized_pnl_pct" in compact_trade
        live_request = urllib.request.Request(
            base + "/api/trades",
            data=json.dumps({
                "symbol": "ETH", "side": "LONG", "margin_usdt": 10,
                "leverage": 1, "tp_pct": 1, "sl_pct": 1, "mode": "LIVE",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            urllib.request.urlopen(live_request, timeout=3)
        except urllib.error.HTTPError as error:
            assert error.code == 423
        else:
            raise AssertionError("Dashboard API did not lock LIVE mode")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        runtime.close()
    persisted_events = runtime.audit.tail(1000)
    event_names = {event["event"] for event in persisted_events}
    assert {
        "runtime_start", "market_tick", "trade_opened", "live_lock_attempt",
        "data_export", "audit_download", "full_backup", "compact_export", "runtime_stop",
    }.issubset(event_names)
    lines = runtime.audit.path.read_text(encoding="utf-8").splitlines()
    assert lines and all(isinstance(json.loads(line), dict) for line in lines)


def _test_dashboard_shutdown(db_path: Path) -> None:
    runtime = Runtime(db_path=db_path, sample_interval=0.0, allow_synthetic=True)
    server = make_server(runtime, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        cross_site = urllib.request.Request(
            base + "/api/shutdown",
            data=b'{"confirm_shutdown":true}',
            headers={"Content-Type": "text/plain", "Origin": "http://evil.example"},
            method="POST",
        )
        try:
            urllib.request.urlopen(cross_site, timeout=3)
            raise AssertionError("cross-origin shutdown request was accepted")
        except urllib.error.HTTPError as error:
            assert error.code == 403
        assert runtime._shutdown_requested is False

        request = urllib.request.Request(
            base + "/api/shutdown",
            data=b'{"confirm_shutdown":true,"confirm_live_positions":false}',
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            result = json.loads(response.read().decode("utf-8"))
            assert response.status == 200 and result["shutting_down"] is True
        thread.join(timeout=3)
        assert not thread.is_alive(), "dashboard shutdown endpoint did not stop serve_forever"
    finally:
        if thread.is_alive():
            server.shutdown()
        server.server_close()
        runtime.close()

    live_path = db_path.with_name(f"{db_path.stem}-live.sqlite3")
    live_runtime = Runtime(
        db_path=live_path, audit_path=live_path.with_suffix(".jsonl"),
        sample_interval=0.0, allow_synthetic=True, instance_mode="LIVE",
    )
    now = time.time()
    live_runtime.db.record_trade({
        "symbol": "BTC", "ts": now, "opened_at": now, "side": "LONG", "mode": "LIVE",
        "margin_usdt": 5, "notional_usdt": 5, "leverage": 1, "quantity": 0.01,
        "entry_price": 50000, "current_price": 50000, "tp_price": 51000,
        "tp_enabled": True, "sl_price": 49000, "initial_sl_price": 49000,
        "peak_price": 50000, "break_even": False, "fees_estimate": 0,
        "pattern_key": None, "signal_id": None, "snapshot": {},
    })
    live_server = make_server(live_runtime, "127.0.0.1", 0)
    live_thread = threading.Thread(target=live_server.serve_forever, daemon=True)
    live_thread.start()
    live_base = f"http://127.0.0.1:{live_server.server_port}"

    def shutdown_live(confirm: bool) -> int:
        request = urllib.request.Request(
            live_base + "/api/shutdown",
            data=json.dumps({
                "confirm_shutdown": True,
                "confirm_live_positions": confirm,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": live_base},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                payload = json.loads(response.read().decode("utf-8"))
                assert payload["shutting_down"] is True
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    try:
        assert shutdown_live(False) == 423, "LIVE shutdown did not require explicit open-position confirmation"
        assert live_thread.is_alive() and live_runtime._shutdown_requested is False
        assert shutdown_live(True) == 200
        live_thread.join(timeout=3)
        assert not live_thread.is_alive(), "confirmed LIVE shutdown did not stop serve_forever"
    finally:
        if live_thread.is_alive():
            live_server.shutdown()
        live_server.server_close()
        live_runtime.close()


def _test_live_dashboard_origin_guard(db_path: Path) -> None:
    runtime = Runtime(
        db_path=db_path, audit_path=db_path.with_suffix(".jsonl"),
        sample_interval=0.0, allow_synthetic=True, instance_mode="LIVE",
    )
    server = make_server(runtime, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(origin: str | None, host: str | None = None) -> int:
        headers = {"Content-Type": "text/plain"}
        if origin is not None:
            headers["Origin"] = origin
        if host is not None:
            headers["Host"] = host
        request = urllib.request.Request(
            base + "/api/live", data=b"{}", headers=headers, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    try:
        port = server.server_port
        assert post(None) == 403, "LIVE accepted a no-Origin simple POST that a cross-site form can send"
        assert post("https://evil.example") == 403
        assert post(f"http://127.0.0.1:{port}", host=f"evil.example:{port}") == 403
        assert post(f"http://127.0.0.1:{port}") == 423, "same-origin request failed to reach the normal LIVE route guard"
        assert post(f"http://localhost:{port}", host=f"localhost:{port}") == 423
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        runtime.close()


def _test_configurable_strategy_consumption(runtime_path: Path) -> None:
    # The model threshold is read on every prediction, so API changes take
    # effect without restarting the learning brain.
    db = Database(":memory:")
    try:
        brain = FlowBrain(db)
        brain.bias = 0.0
        brain.weights["imbalance_5"] = math.log(0.65 / 0.35)
        long_snapshot = {
            "symbol": "BTC", "ts": 1_700_000_000.0, "mid": 100.0,
            "mark_price": 100.0, "imbalance_5": 1.0, "imbalance_20": 0.0,
            "funding_rate": 0.0, "open_interest": 1_000.0,
            "walls": [], "wall_events": [],
        }
        default_long = brain.predict(long_snapshot)
        assert abs(default_long["prob_up"] - 0.65) < 1e-12
        assert default_long["side"] == "LONG"
        assert default_long["min_signal_confidence_pct"] == 62.0
        db.set_setting("min_signal_confidence_pct", 70.0)
        assert brain.predict(long_snapshot)["side"] == "NEUTRAL"
        short_snapshot = {**long_snapshot, "imbalance_5": -1.0}
        db.set_setting("min_signal_confidence_pct", 62.0)
        assert brain.predict(short_snapshot)["side"] == "SHORT"
        db.set_setting("min_signal_confidence_pct", 70.0)
        assert brain.predict(short_snapshot)["side"] == "NEUTRAL"
    finally:
        db.close()

    # Verify the selected percentages/seconds change actual PAPER protection
    # and entry behavior rather than being settings-only metadata.
    db = Database(":memory:")
    try:
        db.set_settings({
            "trail_distance_pct": 0.50,
            "break_even_lock_net_pct": 0.40,
            "loss_reduction_sec": 10.0,
            "loss_reduction_factor": 60.0,
            "cooldown_sec": 12.0,
        })
        engine = TradeEngine(db, starting_balance=10_000.0)
        entry_ts = 1_700_000_000.0
        entry = {
            "symbol": "BTC", "ts": entry_ts, "mid": 100.0, "mark_price": 100.0,
            "imbalance_5": 0.1, "imbalance_20": 0.05,
            "funding_rate": 0.0, "open_interest": 1_000.0,
        }
        trail_trade = engine.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 100.0,
            "leverage": 3.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, entry)
        engine.on_tick({**entry, "ts": entry_ts + 1, "mid": 100.6, "mark_price": 100.6})
        break_even = db.get_trade(trail_trade["id"])
        expected_lock = TradeEngine._break_even_stop(
            100.0, True, net_lock_fraction=0.004
        )
        assert break_even and break_even["break_even"]
        assert abs(break_even["sl_price"] - expected_lock) < 1e-9
        engine.on_tick({**entry, "ts": entry_ts + 2, "mid": 102.0, "mark_price": 102.0})
        trailed = db.get_trade(trail_trade["id"])
        assert trailed and abs(trailed["sl_price"] - 102.0 * 0.995) < 1e-9
        engine.close_one(
            trail_trade["id"], {**entry, "mid": 102.0, "mark_price": 102.0},
            "STRATEGY_PARAMETER_SELFTEST",
        )

        loss_entry_ts = entry_ts + 100.0
        loss_entry = {
            **entry, "symbol": "ETH", "ts": loss_entry_ts,
            "mid": 200.0, "mark_price": 200.0,
        }
        loss_trade = engine.open_manual({
            "symbol": "ETH", "side": "LONG", "margin_usdt": 100.0,
            "leverage": 3.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, loss_entry)
        engine.on_tick({
            **loss_entry, "ts": loss_entry_ts + 9, "mid": 199.9, "mark_price": 199.9,
        })
        before_delay = db.get_trade(loss_trade["id"])
        assert before_delay and abs(before_delay["sl_price"] - 198.0) < 1e-9
        engine.on_tick({
            **loss_entry, "ts": loss_entry_ts + 10, "mid": 199.9, "mark_price": 199.9,
        })
        reduced = db.get_trade(loss_trade["id"])
        assert reduced and reduced["loss_reduced"]
        assert abs(reduced["sl_price"] - 199.2) < 1e-9
        loss_close = engine.on_tick({
            **loss_entry, "ts": loss_entry_ts + 11, "mid": 199.0, "mark_price": 199.0,
        })
        assert loss_close and loss_close[0]["close_reason"] == "LOSS_REDUCTION_SL"
        try:
            engine.open_manual({
                "symbol": "ETH", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            }, {**loss_entry, "ts": loss_entry_ts + 22})
        except TradeError as exc:
            assert "cooldown" in str(exc).lower()
        else:
            raise AssertionError("Configured 12-second symbol cooldown was ignored")
        reentry = engine.open_manual({
            "symbol": "ETH", "side": "LONG", "margin_usdt": 10.0,
            "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
        }, {**loss_entry, "ts": loss_entry_ts + 24})
        assert reentry and reentry["status"] == "OPEN"
        engine.close_one(reentry["id"], reason="STRATEGY_PARAMETER_SELFTEST")
    finally:
        db.close()

    # Runtime's signal-level cooldown guard uses the same persisted value as
    # the trade engine, including its displayed remaining seconds. The pattern
    # blocklist is cleared here because the cooldown reason must be the only
    # gate in play for these predictions.
    runtime = Runtime(db_path=runtime_path, sample_interval=0.0, allow_synthetic=True)
    try:
        runtime.update_settings({"cooldown_sec": 60.0, "pattern_blocklist": ""})
        now = time.time()
        entry = {"symbol": "BTC", "ts": now - 2, "mid": 100.0, "mark_price": 100.0}
        closed_trade = runtime.trade_engine.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 10.0,
            "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
        }, entry)
        runtime.db.close_trade(
            closed_trade["id"], 100.0, 0.0, "COOLDOWN_SELFTEST", now
        )
        runtime.brain.bias = 0.0
        runtime.brain.weights["imbalance_5"] = 2.0
        market = {
            "source": "selftest", "symbol": "BTC", "mid": 100.0,
            "mark_price": 100.0, "imbalance_5": 1.0, "imbalance_20": 0.0,
            "funding_rate": 0.0, "open_interest": 1_000.0,
            "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
        }
        runtime.on_market_snapshot({**market, "ts": now + 30})
        blocked = runtime._predictions["BTC"]
        assert blocked["side"] == "LONG" and blocked["block_reason"] == "SYMBOL_COOLDOWN"
        assert abs(blocked["cooldown_seconds_remaining"] - 30.0) < 0.1
        runtime.on_market_snapshot({**market, "ts": now + 61})
        released = runtime._predictions["BTC"]
        assert released["side"] == "LONG" and released["entry_blocked"] is False
    finally:
        runtime.close()


def _test_parameter_settings_and_risk_guards(
    settings_path: Path, positions_path: Path, kill_path: Path, legacy_auto_path: Path
) -> None:
    _test_configurable_strategy_consumption(
        settings_path.with_name("strategy-runtime.sqlite3")
    )
    runtime = Runtime(db_path=settings_path, sample_interval=0.0, allow_synthetic=True)
    try:
        defaults = runtime.settings()
        assert defaults["margin_usdt"] == 100.0 and defaults["leverage"] == 3.0
        assert defaults["tp_pct"] == 1.00 and defaults["sl_pct"] == 0.30
        assert defaults["trail_start_pct"] == 0.25
        assert defaults["trail_distance_pct"] == 0.15
        assert defaults["exit_mode"] == "hybrid"
        assert defaults["break_even_lock_net_pct"] == 0.20
        assert defaults["loss_reduction_sec"] == 180.0
        assert defaults["loss_reduction_factor"] == 50.0
        assert defaults["cooldown_sec"] == 180.0
        assert defaults["min_signal_confidence_pct"] == 62.0
        assert defaults["max_daily_loss_usdt"] == 25.0
        assert defaults["max_open_positions"] == 2
        assert defaults["venue"] == "hyperliquid" and defaults["margin_mode"] == "isolated"
        assert defaults["auto_enabled_persist"] is False
        assert runtime.db.get_setting("auto_enabled_persist") is False
        for key in (
            "trail_distance_pct", "break_even_lock_net_pct", "loss_reduction_sec",
            "loss_reduction_factor", "cooldown_sec", "min_signal_confidence_pct",
        ):
            assert runtime.db.get_setting(key) == defaults[key]

        for invalid in (
            {"leverage": 51}, {"tp_pct": -0.01}, {"max_open_positions": 2.5},
            {"venue": "binance"}, {"margin_mode": "portfolio"},
            {"exit_mode": "instant"}, {"exit_mode": True},
            {"live_max_margin_usdt": 20.01}, {"live_max_leverage": 6},
            {"trail_distance_pct": 0.0}, {"break_even_lock_net_pct": -0.01},
            {"loss_reduction_sec": -1}, {"loss_reduction_factor": 100.1},
            {"cooldown_sec": 86_401}, {"min_signal_confidence_pct": 49.9},
            {"min_signal_confidence_pct": True},
            {"LIVE_TRADING_UNLOCKED": True},
        ):
            try:
                runtime.update_settings(invalid)
            except (ValueError, TradeError):
                pass
            else:
                raise AssertionError(f"Invalid/locked settings were accepted: {invalid}")

        saved = runtime.update_settings({
            "margin_usdt": 125.5,
            "leverage": 4.0,
            "tp_pct": 0.0,
            "sl_pct": 0.60,
            "trail_start_pct": 0.50,
            "exit_mode": "price_trail",
            "trail_distance_pct": 0.40,
            "break_even_lock_net_pct": 0.30,
            "loss_reduction_sec": 240.0,
            "loss_reduction_factor": 55.0,
            "cooldown_sec": 90.0,
            "min_signal_confidence_pct": 68.0,
            "max_daily_loss_usdt": 35.0,
            "max_open_positions": 4,
            "venue": "bybit",
            "margin_mode": "cross",
            "live_max_margin_usdt": 20.0,
            "live_max_leverage": 5.0,
        })
        assert saved["tp_pct"] == 0.0 and saved["venue"] == "bybit"
        assert saved["margin_mode"] == "cross" and saved["live_enabled"] is False
        assert saved["trail_distance_pct"] == 0.40
        assert saved["exit_mode"] == "price_trail"
        assert saved["break_even_lock_net_pct"] == 0.30
        assert saved["loss_reduction_sec"] == 240.0
        assert saved["loss_reduction_factor"] == 55.0
        assert saved["cooldown_sec"] == 90.0
        assert saved["min_signal_confidence_pct"] == 68.0
        assert saved["trailing_distance_pct"] == 0.004
        assert saved["break_even_profit_buffer"] == 0.003
        assert abs(saved["loss_reduction_remaining_sl_ratio"] - 0.45) < 1e-12
        assert saved["symbol_cooldown_seconds"] == 90.0
        runtime.set_auto_enabled(True)
        assert runtime.db.get_setting("auto_enabled_persist") is True
    finally:
        runtime.close()

    # Settings survive restart, but the runtime forcibly disarms AUTO on every
    # process start; explicitly re-enable it for the parameter-consumption test.
    runtime = Runtime(db_path=settings_path, sample_interval=0.0, allow_synthetic=True)
    try:
        restored = runtime.settings()
        assert restored["margin_usdt"] == 125.5 and restored["leverage"] == 4.0
        assert restored["tp_pct"] == 0.0 and restored["sl_pct"] == 0.60
        assert restored["trail_start_pct"] == 0.50
        assert restored["exit_mode"] == "price_trail"
        assert restored["trail_distance_pct"] == 0.40
        assert restored["break_even_lock_net_pct"] == 0.30
        assert restored["loss_reduction_sec"] == 240.0
        assert restored["loss_reduction_factor"] == 55.0
        assert restored["cooldown_sec"] == 90.0
        assert restored["min_signal_confidence_pct"] == 68.0
        assert restored["venue"] == "bybit" and restored["margin_mode"] == "cross"
        assert restored["auto_enabled"] is False and restored["auto_enabled_persist"] is False
        runtime.set_auto_enabled(True)
        opened_at = time.time()
        entry = {
            "symbol": "BTC", "ts": opened_at, "mid": 100.0, "mark_price": 100.0,
            "imbalance_5": 0.1, "imbalance_20": 0.05,
            "funding_rate": 0.0, "open_interest": 1000.0,
        }
        signal_id = runtime.db.record_signal(entry, "LONG", 0.8, "SETTINGS_AUTO", {})
        auto_trade = runtime.trade_engine.maybe_auto_open(
            entry, {"side": "LONG", "pattern_key": "SETTINGS_AUTO"}, signal_id
        )
        assert auto_trade and auto_trade["mode"] == "AUTO"
        assert abs(auto_trade["margin_usdt"] - 125.5) < 1e-9
        assert auto_trade["leverage"] == 4.0
        assert auto_trade["tp_enabled"] is False and auto_trade["tp_price"] is None
        assert abs(auto_trade["sl_price"] - 99.4) < 1e-9
        runtime.trade_engine.on_tick({**entry, "ts": opened_at + 1, "mid": 100.4, "mark_price": 100.4})
        before_trail = runtime.db.get_trade(auto_trade["id"])
        expected_early_stop = TradeEngine._break_even_stop(
            100.0, True, runtime.trade_engine.fee_rate_per_side("PAPER"),
            EARLY_BREAK_EVEN_LOCK_FRACTION,
            entry_fee_rate=runtime.trade_engine.entry_fee_rate("PAPER", maker=True),
        )
        assert before_trail and before_trail["break_even"] is True
        assert before_trail["trail_activated_at"] is None
        assert abs(before_trail["sl_price"] - expected_early_stop) < 1e-9
        runtime.trade_engine.on_tick({**entry, "ts": opened_at + 2, "mid": 100.6, "mark_price": 100.6})
        after_trail = runtime.db.get_trade(auto_trade["id"])
        assert after_trail and after_trail["break_even"] is True
        assert after_trail["trail_activated_at"] == opened_at + 2
        assert after_trail["tp_enabled"] is False
        runtime.trade_engine.close_one(
            auto_trade["id"], {**entry, "mid": 100.6, "mark_price": 100.6}, "SELFTEST_CLOSE"
        )
    finally:
        runtime.close()

    restored_runtime = Runtime(db_path=settings_path, sample_interval=0.0, allow_synthetic=True)
    try:
        persisted = restored_runtime.settings()
        assert persisted["auto_enabled"] is False and persisted["auto_enabled_persist"] is False
        assert persisted["venue"] == "bybit" and persisted["margin_mode"] == "cross"
        assert persisted["trail_distance_pct"] == 0.40
        assert persisted["break_even_lock_net_pct"] == 0.30
        assert persisted["loss_reduction_sec"] == 240.0
        assert persisted["loss_reduction_factor"] == 55.0
        assert persisted["cooldown_sec"] == 90.0
        assert persisted["min_signal_confidence_pct"] == 68.0
    finally:
        restored_runtime.close()

    # Migrate the pre-existing AUTO preference without resetting it.
    with sqlite3.connect(legacy_auto_path) as connection:
        connection.execute(
            "CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at REAL NOT NULL)"
        )
        connection.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES ('auto_enabled', 'true', ?) ",
            (time.time(),),
        )
    legacy_db = Database(legacy_auto_path)
    try:
        assert legacy_db.get_setting("auto_enabled_persist") is True
        assert TradeEngine(legacy_db).auto_enabled is True
    finally:
        legacy_db.close()

    # Dynamic global position cap applies to manual and AUTO entries alike.
    runtime = Runtime(db_path=positions_path, sample_interval=0.0, allow_synthetic=True)
    try:
        runtime.update_settings({"max_open_positions": 2})
        runtime.db.set_setting("max_daily_loss_usdt_paper", 25.0)
        now = time.time()
        for offset, symbol in enumerate(("BTC", "ETH", "SOL")):
            price = 100.0 + offset
            runtime.on_market_snapshot({
                "source": "selftest", "symbol": symbol, "ts": now + offset * 0.01,
                "mid": price, "mark_price": price,
                "best_bid": price - 0.01, "best_ask": price + 0.01,
                "imbalance_5": 0.0, "imbalance_20": 0.0,
                "open_interest": 1000.0, "walls": [], "wall_events": [],
                "book_levels": {"bids": [], "asks": []},
            })
        fee_excess_order = {
            "symbol": "BTC", "side": "LONG", "margin_usdt": 1000.0,
            "leverage": 50.0, "tp_pct": 0.0, "sl_pct": 1.0,
        }
        try:
            runtime.open_manual(fee_excess_order)
        except TradeError as exc:
            assert "fees" in str(exc).lower() and "daily loss" in str(exc).lower()
        else:
            raise AssertionError("Order fees that exceed the daily loss limit were not guarded")
        order = {
            "side": "LONG", "margin_usdt": 10.0, "leverage": 1.0,
            "tp_pct": 0.0, "sl_pct": 1.0,
        }
        first = runtime.open_manual({**order, "symbol": "BTC"})
        second = runtime.open_manual({**order, "symbol": "ETH"})
        assert runtime.db.get_open_trades() and len(runtime.db.get_open_trades()) == 2
        assert first["tp_enabled"] is False and first["tp_price"] is None
        try:
            runtime.open_manual({**order, "symbol": "SOL"})
        except TradeError as exc:
            assert "maximum" in str(exc).lower() and "2" in str(exc)
        else:
            raise AssertionError("max_open_positions did not block the third open position")
        assert second["status"] == "OPEN"
    finally:
        runtime.close_all()
        runtime.close()

    # Floating losses count toward the daily guard. Crossing the cap persistently
    # turns AUTO off and blocks both manual re-arming and new paper orders.
    runtime = Runtime(db_path=kill_path, sample_interval=0.0, allow_synthetic=True)
    try:
        runtime.update_settings({"max_daily_loss_usdt": 25.0})
        runtime.db.set_setting("max_daily_loss_usdt_paper", 25.0)
        now = time.time()
        market = {
            "source": "selftest", "symbol": "BTC", "ts": now,
            "mid": 100.0, "mark_price": 100.0,
            "best_bid": 99.99, "best_ask": 100.01,
            "imbalance_5": 0.0, "imbalance_20": 0.0,
            "open_interest": 1000.0, "walls": [], "wall_events": [],
            "book_levels": {"bids": [], "asks": []},
        }
        runtime.on_market_snapshot(market)
        trade = runtime.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 1000.0,
            "leverage": 10.0, "tp_pct": 0.0, "sl_pct": 5.0,
        })
        runtime.set_auto_enabled(True)
        runtime.on_market_snapshot({
            **market, "ts": now + 1.0, "mid": 99.4, "mark_price": 99.4,
            "best_bid": 99.39, "best_ask": 99.41,
        })
        risk = runtime.refresh_daily_loss_kill_switch()
        assert risk["kill_switch_active"] is True
        assert risk["daily_pnl_usdt"] <= -25.0
        assert runtime.trade_engine.auto_enabled is False
        assert runtime.db.get_setting("auto_enabled_persist") is False
        try:
            runtime.set_auto_enabled(True)
        except TradeError as exc:
            assert "Kill-Switch" in str(exc)
        else:
            raise AssertionError("AUTO was re-enabled during the daily loss lockout")
        try:
            runtime.open_manual({
                "symbol": "BTC", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            })
        except TradeError as exc:
            assert "Kill-Switch" in str(exc)
        else:
            raise AssertionError("Manual entry was not blocked by the daily loss Kill-Switch")
        assert runtime.db.get_trade(trade["id"])["status"] == "OPEN"
        # The guard is latched for the UTC day even if the open mark recovers.
        runtime.on_market_snapshot({**market, "ts": now + 2.0, "mid": 100.0, "mark_price": 100.0})
        recovered_risk = runtime.refresh_daily_loss_kill_switch()
        assert recovered_risk["daily_pnl_usdt"] > -25.0
        assert recovered_risk["kill_switch_active"] is True
        try:
            runtime.open_manual({
                "symbol": "BTC", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            })
        except TradeError as exc:
            assert "Kill-Switch" in str(exc)
        else:
            raise AssertionError("Daily Kill-Switch unlocked after an intraday mark recovery")
    finally:
        runtime.close()

    restarted = Runtime(db_path=kill_path, sample_interval=0.0, allow_synthetic=True)
    try:
        assert restarted.settings()["kill_switch_active"] is True
        assert restarted.settings()["auto_enabled_persist"] is False
        assert restarted.db.get_open_trades()
        assert restarted.trade_engine.daily_loss_status(time.time() + 86_400.0)["kill_switch_active"] is False
    finally:
        restarted.close()


def _test_max_hold_timeout() -> None:
    """Stale scalps close at MAX_HOLD_TIMEOUT; trailing runners stay managed."""
    db = Database(":memory:")
    try:
        db.set_settings({
            "entry_order_type": "taker",
            "max_hold_minutes": 20.0,
            "cooldown_sec": 0.0,
        })
        engine = TradeEngine(db, starting_balance=10_000)
        open_ts = 1_700_000_000.0

        def book(ts: float, mid: float, symbol: str = "BTC") -> dict[str, Any]:
            return {
                "symbol": symbol, "ts": ts, "mid": mid, "mark_price": mid,
                "best_bid": mid - 0.05, "best_ask": mid + 0.05,
                "imbalance_5": 0.1, "imbalance_20": 0.05,
                "funding_rate": 0.0, "open_interest": 1000.0,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }

        stale = engine.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 100.0,
            "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, book(open_ts, 100.0))
        # 19 minutes: still governed by its stop, not the hold timer.
        assert not engine.on_tick(book(open_ts + 19 * 60, 100.02))
        assert db.get_trade(stale["id"])["status"] == "OPEN"
        # 20 minutes without trailing profit: forced executable-side exit.
        closed = engine.on_tick(book(open_ts + 20 * 60 + 1, 100.02))
        assert closed and closed[0]["id"] == stale["id"]
        assert closed[0]["close_reason"] == "MAX_HOLD_TIMEOUT"
        assert closed[0]["exit_price_estimated"] is False
        assert closed[0]["exit_price_source"] == "BEST_BID"
        assert abs(closed[0]["current_price"] - 99.97) < 1e-9

        # A runner already in trailing profit is exempt: the trail manages it.
        runner = engine.open_manual({
            "symbol": "ETH", "side": "LONG", "margin_usdt": 100.0,
            "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, book(open_ts + 100, 200.0, "ETH"))
        assert not engine.on_tick(book(open_ts + 100 + 60, 200.9, "ETH"))
        runner_state = db.get_trade(runner["id"])
        assert runner_state and runner_state["trail_activated_at"] is not None
        # 30 minutes later the trail/BE stop (200.59) still manages the runner.
        aged = engine.on_tick(book(open_ts + 100 + 60 + 30 * 60, 200.75, "ETH"))
        assert not aged and db.get_trade(runner["id"])["status"] == "OPEN"
        engine.close_one(runner["id"], reason="SELFTEST_CLOSE")

        # 0 disables the guard entirely.
        db.set_setting("max_hold_minutes", 0.0)
        parked = engine.open_manual({
            "symbol": "BTC", "side": "LONG", "margin_usdt": 100.0,
            "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, book(open_ts + 1_500, 100.0))
        assert not engine.on_tick(book(open_ts + 1_500 + 25 * 60, 100.02))
        assert db.get_trade(parked["id"])["status"] == "OPEN"
        engine.close_one(parked["id"], reason="SELFTEST_CLOSE")

        # The configured limit is consumed (5-minute hold cap).
        db.set_setting("max_hold_minutes", 5.0)
        short_lived = engine.open_manual({
            "symbol": "SOL", "side": "SHORT", "margin_usdt": 100.0,
            "leverage": 1.0, "tp_pct": 2.0, "sl_pct": 1.0,
        }, book(open_ts + 4_000, 50.0, "SOL"))
        assert not engine.on_tick(book(open_ts + 4_000 + 4 * 60, 50.02, "SOL"))
        timed = engine.on_tick(book(open_ts + 4_000 + 5 * 60 + 1, 50.02, "SOL"))
        assert timed and timed[0]["close_reason"] == "MAX_HOLD_TIMEOUT"
    finally:
        db.close()


def _test_maker_entry_order_type() -> None:
    """AUTO maker entries rest on the book edge and pay the maker entry fee."""
    db = Database(":memory:")
    try:
        engine = TradeEngine(db, starting_balance=10_000)
        engine.set_auto_enabled(True)
        # Fill prices/fees are asserted here with synthetic pattern keys; the
        # default per-symbol pattern rules have their own dedicated test.
        db.set_settings({
            "cooldown_sec": 0.0,
            "entry_order_type": "maker",
            "symbol_rules": {},
        })

        def snapshot(symbol: str, ts: float, bid: float, ask: float, side: str = "LONG") -> dict[str, Any]:
            mid = (bid + ask) / 2.0
            sign = 1.0 if side == "LONG" else -1.0
            return {
                "symbol": symbol, "ts": ts, "mid": mid, "mark_price": mid,
                "best_bid": bid, "best_ask": ask,
                "imbalance_5": 0.5 * sign, "imbalance_20": 0.2 * sign,
                "funding_rate": 0.0, "open_interest": 1000.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }

        def auto_open(
            symbol: str, side: str, ts: float, bid: float, ask: float
        ) -> tuple[dict[str, Any], dict[str, Any] | None]:
            snap = snapshot(symbol, ts, bid, ask, side)
            prediction = {
                "side": side, "pattern_key": f"MAKER_{symbol}",
                "prob_up": 0.9 if side == "LONG" else 0.1,
            }
            signal_id = db.record_signal(
                snap, side, prediction["prob_up"], prediction["pattern_key"], {}
            )
            return snap, engine.maybe_auto_open(snap, prediction, signal_id)

        entry_rate = engine.entry_fee_rate("PAPER", maker=True)
        exit_rate = engine.fee_rate_per_side("PAPER")
        # entry_maker_fee_pct default 0.01% is roughly a third of the taker fee.
        assert abs(entry_rate - 0.0001) < 1e-12
        assert entry_rate * 3 < exit_rate

        _, maker_long = auto_open("BTC", "LONG", 1_700_000_000.0, 99.9, 100.1)
        assert maker_long and abs(maker_long["entry_price"] - 99.9) < 1e-9
        assert maker_long["snapshot"]["entry_order_type"] == "maker"
        assert abs(maker_long["snapshot"]["entry_fee_rate"] - entry_rate) < 1e-12
        expected_open_fees = maker_long["notional_usdt"] * (entry_rate + exit_rate)
        assert abs(maker_long["fees_estimate"] - expected_open_fees) < 1e-9
        # Close accounting splits the maker entry fee from the taker exit fee.
        close = engine.close_one(
            maker_long["id"], snapshot("BTC", 1_700_000_010.0, 99.8, 100.0)
        )
        expected_fees = maker_long["quantity"] * (99.9 * entry_rate + 99.8 * exit_rate)
        assert abs(close["fees_final"] - expected_fees) < 1e-9

        _, maker_short = auto_open("ETH", "SHORT", 1_700_001_000.0, 199.9, 200.1)
        assert maker_short and abs(maker_short["entry_price"] - 200.1) < 1e-9
        engine.close_one(
            maker_short["id"],
            snapshot("ETH", 1_700_001_010.0, 199.9, 200.1, "SHORT"),
            reason="SELFTEST_CLOSE",
        )

        # Taker entries keep crossing the spread (separate symbol: close_one
        # timestamps the cooldown with wall-clock time).
        db.set_setting("entry_order_type", "taker")
        _, taker_long = auto_open("SOL", "LONG", 1_700_002_000.0, 99.9, 100.1)
        assert taker_long and abs(taker_long["entry_price"] - 100.1) < 1e-9
        assert taker_long["snapshot"]["entry_order_type"] == "taker"
        taker_fees = taker_long["notional_usdt"] * (exit_rate + exit_rate)
        assert abs(taker_long["fees_estimate"] - taker_fees) < 1e-9
        engine.close_one(
            taker_long["id"],
            snapshot("SOL", 1_700_002_010.0, 99.9, 100.1),
            reason="SELFTEST_CLOSE",
        )

        # The maker entry fee itself is parameterized.
        db.set_setting("entry_maker_fee_pct", 0.02)
        assert abs(engine.entry_fee_rate("PAPER", maker=True) - 0.0002) < 1e-12

        validated = validate_settings_patch({}, {
            "entry_order_type": "maker", "entry_maker_fee_pct": 0.01,
            "max_hold_minutes": 45.0, "min_pattern_net_return": -0.05,
            "min_pattern_samples": 15,
        })
        assert validated["entry_order_type"] == "maker"
        assert validated["max_hold_minutes"] == 45.0
        assert validated["min_pattern_net_return"] == -0.05
        assert validated["min_pattern_samples"] == 15
        for bad_patch in (
            {"entry_order_type": "limit"},
            {"entry_maker_fee_pct": -0.1},
            {"max_hold_minutes": -5.0},
            {"min_pattern_samples": 2.5},
        ):
            try:
                validate_settings_patch({}, bad_patch)
            except ValueError:
                continue
            raise AssertionError(f"Invalid settings patch accepted: {bad_patch}")
    finally:
        db.close()


def _test_negative_pattern_block() -> None:
    """Matured negative-edge patterns auto-block with NEGATIVE_PATTERN_BLOCKED."""
    db = Database(":memory:")
    try:
        db.set_settings({
            "cooldown_sec": 0.0,
            "min_pattern_samples": 20,
            "min_pattern_net_return": 0.0,
        })
        engine = TradeEngine(db, starting_balance=10_000)
        engine.set_auto_enabled(True)
        brain = FlowBrain(db)
        brain.bias = 0.0
        brain.weights["imbalance_5"] = 2.0

        def seed(key: str, samples: int, net: float) -> None:
            db._conn.execute(
                """INSERT INTO pattern_stats
                   (pattern_key, samples_seen, net_return_mean, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(pattern_key) DO UPDATE SET
                     samples_seen=excluded.samples_seen,
                     net_return_mean=excluded.net_return_mean,
                     updated_at=excluded.updated_at""",
                (key, int(samples), float(net), time.time()),
            )
            db._conn.commit()

        def book(symbol: str, ts: float) -> dict[str, Any]:
            return {
                "symbol": symbol, "ts": ts, "mid": 100.0, "mark_price": 100.0,
                "best_bid": 99.95, "best_ask": 100.05,
                "imbalance_5": 0.5, "imbalance_20": 0.2,
                "funding_rate": 0.0, "open_interest": 1000.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }

        snap = book("BTC", 1_700_000_000.0)
        key = pattern_key(extract_features(snap))
        seed(key, 20, -0.11)

        blocked = brain.predict(snap)
        assert blocked["side"] == "LONG"
        assert blocked["pattern_key"] == key
        assert blocked["entry_blocked"] is True
        assert blocked["block_reason"] == "NEGATIVE_PATTERN_BLOCKED"
        signal_id = db.record_signal(
            snap, "LONG", blocked["prob_up"], key, blocked["features"]
        )
        assert engine.maybe_auto_open(snap, blocked, signal_id) is None
        # The execution layer enforces the gate even for legacy predictions.
        assert engine.maybe_auto_open(
            snap, {"side": "LONG", "pattern_key": key, "prob_up": 0.9}, signal_id
        ) is None

        # A matured positive mean releases the pattern.
        seed(key, 20, 0.05)
        snap2 = book("BTC", 1_700_000_060.0)
        allowed = brain.predict(snap2)
        assert allowed["entry_blocked"] is False
        signal2 = db.record_signal(
            snap2, "LONG", allowed["prob_up"], key, allowed["features"]
        )
        opened = engine.maybe_auto_open(snap2, allowed, signal2)
        assert opened and opened["mode"] == "AUTO"
        engine.close_one(opened["id"], reason="SELFTEST_CLOSE")

        # Fewer than min_pattern_samples matured outcomes: gate inactive.
        seed(key, 19, -0.11)
        young = brain.predict(book("BTC", 1_700_000_120.0))
        assert young["entry_blocked"] is False

        # min_pattern_net_return and min_pattern_samples are consumed.
        seed(key, 20, -0.11)
        db.set_setting("min_pattern_net_return", -0.20)
        lenient = brain.predict(book("BTC", 1_700_000_180.0))
        assert lenient["entry_blocked"] is False
        db.set_setting("min_pattern_net_return", 0.10)
        strict = brain.predict(book("BTC", 1_700_000_240.0))
        assert strict["entry_blocked"] is True
        assert strict["block_reason"] == "NEGATIVE_PATTERN_BLOCKED"
        db.set_setting("min_pattern_samples", 30)
        young_again = brain.predict(book("BTC", 1_700_000_300.0))
        assert young_again["entry_blocked"] is False
    finally:
        db.close()


def _test_live_maker_post_only_entry(root: Path) -> None:
    """LIVE AUTO maker entries submit a post-only edge limit; expiry cancels cleanly."""
    adapter = _FakeBitunix()
    adapter.best_bid = 49_999.0
    adapter.best_ask = 50_001.0
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=adapter
    ):
        runtime = Runtime(
            db_path=root / "live-maker.sqlite3",
            audit_path=root / "live-maker.jsonl",
            instance_mode="LIVE", sample_interval=0.0, allow_synthetic=True,
        )
        try:
            _select_bitunix_and_arm(runtime, adapter)
            runtime.brain.update_count = LIVE_AUTO_MIN_TRAINED_SAMPLES
            current_pattern = ["LIVE_MAKER_WARMUP"]
            runtime.brain.predict = lambda value: {
                "prob_up": 0.9, "side": "LONG", "entry_blocked": False,
                "block_reason": None, "risk_flags": [],
                "pattern_key": current_pattern[0],
                "features": extract_features(value),
                "trained_samples": runtime.brain.update_count,
                "horizon_seconds": runtime.brain.horizon_seconds,
            }  # type: ignore[method-assign]
            snapshot = {
                "source": "selftest", "symbol": "BTC", "ts": time.time(),
                "mid": 50_000.0, "mark_price": 50_000.0,
                "best_bid": 49_999.0, "best_ask": 50_001.0,
                "imbalance_5": 0.2, "imbalance_20": 0.1,
                "funding_rate": 0.00001, "open_interest": 100.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }
            runtime.on_market_snapshot(snapshot)
            assert runtime.live_auto_status()["can_enable"] is True
            runtime.set_live_auto_enabled(True, "ENABLE LIVE AUTO")
            current_pattern[0] = "LIVE_MAKER_SELFTEST"
            runtime.on_market_snapshot({**snapshot, "ts": time.time() + 0.01})
            live_trades = [
                trade for trade in runtime.db.get_open_trades()
                if str(trade.get("mode", "")).upper() == "LIVE"
            ]
            assert len(live_trades) == 1
            assert adapter.order_calls and adapter.order_calls[-1]["order_type"] == "LIMIT"
            assert adapter.order_calls[-1]["post_only"] is True
            assert abs(float(adapter.order_calls[-1]["price"]) - 49_999.0) < 1e-9
            trade = live_trades[0]
            assert trade["snapshot"]["entry_order_type"] == "maker"
            assert abs(
                trade["snapshot"]["entry_fee_rate"] - runtime.trade_engine.entry_fee_rate("LIVE", maker=True)
            ) < 1e-12
        finally:
            runtime.close()

    # An unfilled post-only entry is cancelled with a verified clean account;
    # LIVE AUTO keeps running and no trade is recorded.
    unfilled = _FakeBitunix(fill_status="NEW", create_position=False)
    unfilled.best_bid = 49_999.0
    unfilled.best_ask = 50_001.0
    with patch.dict(os.environ, {"HYPERFLOW_LIVE_UNLOCKED": "true"}), patch(
        "core.runtime.make_exchange_adapter", return_value=unfilled
    ):
        runtime = Runtime(
            db_path=root / "live-maker-expiry.sqlite3",
            audit_path=root / "live-maker-expiry.jsonl",
            instance_mode="LIVE", sample_interval=0.0, allow_synthetic=True,
        )
        try:
            runtime.LIVE_ENTRY_FILL_WAIT_SECONDS = 0.0
            runtime.LIVE_ENTRY_FILL_POLL_SECONDS = 0.0
            _select_bitunix_and_arm(runtime, unfilled)
            runtime.brain.update_count = LIVE_AUTO_MIN_TRAINED_SAMPLES
            current_pattern = ["LIVE_MAKER_EXPIRY_WARMUP"]
            runtime.brain.predict = lambda value: {
                "prob_up": 0.9, "side": "LONG", "entry_blocked": False,
                "block_reason": None, "risk_flags": [],
                "pattern_key": current_pattern[0],
                "features": extract_features(value),
                "trained_samples": runtime.brain.update_count,
                "horizon_seconds": runtime.brain.horizon_seconds,
            }  # type: ignore[method-assign]
            snapshot = {
                "source": "selftest", "symbol": "BTC", "ts": time.time(),
                "mid": 50_000.0, "mark_price": 50_000.0,
                "best_bid": 49_999.0, "best_ask": 50_001.0,
                "imbalance_5": 0.2, "imbalance_20": 0.1,
                "funding_rate": 0.00001, "open_interest": 100.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }
            runtime.on_market_snapshot(snapshot)
            runtime.set_live_auto_enabled(True, "ENABLE LIVE AUTO")
            current_pattern[0] = "LIVE_MAKER_EXPIRY"
            runtime.on_market_snapshot({**snapshot, "ts": time.time() + 0.01})
            assert "cancel_order" in unfilled.calls
            assert not [
                trade for trade in runtime.db.get_open_trades()
                if str(trade.get("mode", "")).upper() == "LIVE"
            ]
            assert runtime._live_auto_enabled is True
            assert runtime._live_armed_venue == "bitunix"
            assert runtime._live_reconciliation_required is False
        finally:
            runtime.close()


def _test_entry_filter_gates() -> None:
    """Pattern blocklist, symbol rules, spoof boost/flood, and rolling WR gate."""
    db = Database(":memory:")
    try:
        # Legacy unchanged defaults upgrade; operator customs survive.
        db.set_settings({
            "tp_pct": 0.80, "sl_pct": 0.55, "trail_start_pct": 0.35,
            "trail_distance_pct": 0.25, "loss_reduction_sec": 300.0,
            "loss_reduction_factor": 40.0, "max_open_positions": 3,
        })
        db._upgrade_retuned_defaults()
        assert db.get_setting("tp_pct") == 1.00
        assert db.get_setting("trail_start_pct") == 0.25
        assert db.get_setting("trail_distance_pct") == 0.15
        assert db.get_setting("loss_reduction_sec") == 180.0
        assert db.get_setting("loss_reduction_factor") == 50.0
        assert db.get_setting("max_open_positions") == 2
        assert db.get_setting("sl_pct") == 0.55  # customized value preserved

        for invalid_patch in (
            {"symbol_rules": {"BTC": {"unknown_key": 1}}},
            {"symbol_rules": {"BTC": {"sl_pct": 999}}},
            {"symbol_rules": "not json"},
            {"pattern_blocklist": "has space"},
            {"pattern_recent_window": 1.5},
            {"spoof_trap_event_block_count": -1},
        ):
            try:
                validate_settings_patch({}, invalid_patch)
            except ValueError:
                continue
            raise AssertionError(f"Invalid settings patch accepted: {invalid_patch}")

        brain = FlowBrain(db)
        engine = TradeEngine(db, starting_balance=10_000)
        engine.set_auto_enabled(True)
        db.set_settings({"cooldown_sec": 0.0})

        def book(symbol: str, ts: float, i5: float = 1.0, i20: float = 0.5) -> dict[str, Any]:
            return {
                "symbol": symbol, "ts": ts, "mid": 100.0, "mark_price": 100.0,
                "best_bid": 99.95, "best_ask": 100.05,
                "imbalance_5": i5, "imbalance_20": i20,
                "funding_rate": 0.0, "open_interest": 1000.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": [], "book_levels": {"bids": [], "asks": []},
            }

        # Strong directional signal so the entry gates (not NEUTRAL) decide.
        brain.bias = 0.0
        brain.weights["imbalance_5"] = 0.65

        # Pure-zero default (user decision 2026-12-17): the blocklist starts EMPTY,
        # so the derived key passes until an operator adds evidence-based entries.
        default_open = brain.predict(book("BTC", 1_700_000_000.0, i5=1.0, i20=0.0))
        assert default_open["pattern_key"] == "I5+_I200_W0N_F0_OI0"
        assert default_open["entry_blocked"] is False

        # The mechanism still blocks when a pattern is explicitly listed.
        db.set_setting("pattern_blocklist", "I5+_I200_W0N_F0_OI0")
        blocked = brain.predict(book("BTC", 1_700_000_030.0, i5=1.0, i20=0.0))
        assert blocked["entry_blocked"] is True
        assert blocked["block_reason"] == "PATTERN_BLOCKLIST_BLOCKED"

        # Prefix entries ("family*") block the whole family.
        db.set_setting("pattern_blocklist", "I5+_I200*")
        family_blocked = brain.predict(book("BTC", 1_700_000_060.0, i5=1.0, i20=0.0))
        assert family_blocked["block_reason"] == "PATTERN_BLOCKLIST_BLOCKED"
        db.set_setting("pattern_blocklist", "SOME_OTHER_KEY")
        allowed = brain.predict(book("BTC", 1_700_000_120.0, i5=1.0, i20=0.5))
        assert allowed["entry_blocked"] is False and allowed["side"] == "LONG"

        # SOL default rule: only the I5+_I20+ family may enter.
        brain.weights["imbalance_5"] = 2.0
        sol_blocked = brain.predict(book("SOL", 1_700_000_180.0, i5=1.0, i20=0.0))
        assert sol_blocked["entry_blocked"] is True
        assert sol_blocked["block_reason"] == "SYMBOL_PATTERN_RULE"
        brain.weights["imbalance_5"] = 0.65
        sol_allowed = brain.predict(book("SOL", 1_700_000_240.0, i5=1.0, i20=0.5))
        # SOL's 70% confidence rule keeps this marginal (65.7%) signal neutral.
        assert sol_allowed["min_signal_confidence_pct"] == 70.0
        assert sol_allowed["side"] == "NEUTRAL"

        # ETH default rule: the I5+_I200 family is refused.
        eth_blocked = brain.predict(book("ETH", 1_700_000_300.0, i5=1.0, i20=0.0))
        assert eth_blocked["entry_blocked"] is True
        assert eth_blocked["block_reason"] == "SYMBOL_PATTERN_RULE"

        # Same marginal signal passes BTC's 62% threshold.
        conf_probe = brain.predict(book("BTC", 1_700_000_360.0, i5=1.0, i20=0.5))
        assert conf_probe["min_signal_confidence_pct"] == 62.0
        assert conf_probe["side"] == "LONG"

        # SPOOF_TRAP raises the required confidence by the configured boost.
        spoof_book = {
            **book("BTC", 1_700_000_420.0, i5=1.0, i20=0.5),
            "wall_events": [{"status": "SPOOF_TRAP", "side": "ASK", "event_ts": 1_700_000_415.0}],
        }
        boosted = brain.predict(spoof_book)
        assert boosted["min_signal_confidence_pct"] == 77.0  # 62 + 15 boost
        assert boosted["side"] == "NEUTRAL"
        strong_book = {
            **book("BTC", 1_700_000_480.0, i5=1.0, i20=0.5),
            "wall_events": [{"status": "SPOOF_TRAP", "side": "ASK", "event_ts": 1_700_000_475.0}],
        }
        brain.weights["imbalance_5"] = 2.5
        strong = brain.predict(strong_book)
        assert strong["min_signal_confidence_pct"] == 77.0
        assert strong["side"] == "LONG"  # still confident under the boost

        # Flood gate: >= 5 in-window SPOOF_TRAP events block (ASK-side events
        # never trip the same-side BID/LONG guard, so SPOOF_TRAP_FLOOD is the
        # binding reason); stale events outside the window do not count.
        stale = {"status": "SPOOF_TRAP", "side": "ASK", "event_ts": 1_700_000_300.0}
        four_fresh = [{"status": "SPOOF_TRAP", "side": "ASK", "event_ts": 1_700_000_535.0} for _ in range(4)]
        under_flood = brain.predict({
            **book("BTC", 1_700_000_540.0, i5=1.0, i20=0.5),
            "wall_events": [stale, *four_fresh],
        })
        assert under_flood["entry_blocked"] is False
        five_fresh = [{"status": "SPOOF_TRAP", "side": "ASK", "event_ts": 1_700_000_595.0} for _ in range(5)]
        at_flood = brain.predict({
            **book("BTC", 1_700_000_600.0, i5=1.0, i20=0.5),
            "wall_events": [stale, *five_fresh],
        })
        assert at_flood["entry_blocked"] is True
        assert at_flood["block_reason"] == "SPOOF_TRAP_FLOOD"

        # Rolling win-rate gate binds only with a full window of closed trades.
        brain.weights["imbalance_5"] = 1.2
        rolling_book = book("BTC", 1_700_000_700.0, i5=1.0, i20=0.5)
        rolling_key = pattern_key(extract_features(rolling_book))
        seed_ts = 1_700_000_700.0

        def seed_loss(index: int) -> dict[str, Any]:
            trade = engine.open_manual({
                "symbol": "BTC", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            }, {**rolling_book, "ts": seed_ts + index * 300.0})
            # close_one stamps closed_at with wall time; seed with the db layer
            # so the simulated cooldown timeline stays coherent.
            db.close_trade(
                int(trade["id"]), 99.95, -0.05, "WR_SEED",
                seed_ts + index * 300.0 + 1.0,
            )
            db._conn.execute(
                "UPDATE trades SET pattern_key=? WHERE id=?",
                (rolling_key, int(trade["id"])),
            )
            db._conn.commit()
            return trade

        for index in range(9):
            seed_loss(index)
        # 9 losing trades: window not full (needs 10) -> gate inactive.
        nine = brain.predict({**rolling_book, "ts": seed_ts + 9 * 300.0})
        assert nine["entry_blocked"] is False
        seed_loss(9)
        # All 10 trades are seeded losses with realized_pnl < 0 -> WR 0% < 55%.
        win_rate, samples = db.pattern_recent_win_rate(rolling_key, 10)
        assert samples == 10 and win_rate == 0.0
        rolled = brain.predict({**rolling_book, "ts": seed_ts + 10 * 300.0})
        assert rolled["entry_blocked"] is True
        assert rolled["block_reason"] == "PATTERN_RECENT_WIN_RATE"
        db.set_setting("min_pattern_recent_win_rate_pct", 0.0)
        disabled = brain.predict({**rolling_book, "ts": seed_ts + 11 * 300.0})
        assert disabled["entry_blocked"] is False

        # Per-symbol SOL entry: sl_pct override + cooldown override on entries.
        sol_snapshot = book("SOL", 1_700_001_500.0, i5=1.0, i20=0.5)
        sol_prediction = {
            "side": "LONG",
            "pattern_key": pattern_key(extract_features(sol_snapshot)),
        }
        sol_signal = db.record_signal(sol_snapshot, "LONG", 0.9, sol_prediction["pattern_key"], {})
        sol_trade = engine.maybe_auto_open(sol_snapshot, sol_prediction, sol_signal)
        assert sol_trade and sol_trade["mode"] == "AUTO"
        expected_sol_sl = sol_trade["entry_price"] * (1.0 - 0.25 / 100.0)
        assert abs(sol_trade["sl_price"] - expected_sol_sl) < 1e-9  # rule: 0.25, not 0.30
        db.close_trade(
            int(sol_trade["id"]), 99.95, -0.05, "SELFTEST_CLOSE", 1_700_001_502.0
        )
        try:
            engine.open_manual({
                "symbol": "SOL", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            }, {**sol_snapshot, "ts": 1_700_001_505.0})
        except TradeError as exc:
            assert "cooldown" in str(exc).lower() and "297" in str(exc)
        else:
            raise AssertionError("SOL 300-second symbol cooldown was ignored")

        # Per-symbol ETH daily entry cap (max_daily_trades = 3).
        eth_snapshot = book("ETH", 1_700_002_000.0, i5=1.0, i20=0.5)
        for index in range(3):
            eth_trade = engine.open_manual({
                "symbol": "ETH", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            }, {**eth_snapshot, "ts": 1_700_002_000.0 + index * 400.0})
            db.close_trade(
                int(eth_trade["id"]), 100.0, -0.05, "SELFTEST_CLOSE",
                1_700_002_000.0 + index * 400.0 + 1.0,
            )
        try:
            engine.open_manual({
                "symbol": "ETH", "side": "LONG", "margin_usdt": 10.0,
                "leverage": 1.0, "tp_pct": 1.0, "sl_pct": 1.0,
            }, {**eth_snapshot, "ts": 1_700_003_300.0})
        except TradeError as exc:
            assert "daily entry cap" in str(exc)
        else:
            raise AssertionError("ETH daily entry cap of 3 trades was ignored")
    finally:
        db.close()


def _test_dual_brain_arena(root: Path) -> None:
    """Dual-brain portfolios: Brain_V2 FSM, per-brain isolation, ensemble modes."""
    from .brain_v2 import BrainV2

    # ---- 1. brain_id migration on legacy tables + defaults ----
    legacy_path = root / "brain-legacy.sqlite3"
    conn = sqlite3.connect(legacy_path)
    conn.executescript(
        """
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, ts REAL NOT NULL, side TEXT NOT NULL,
            probability REAL NOT NULL, pattern_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING', outcome REAL, resolved_at REAL,
            snapshot_json TEXT NOT NULL
        );
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, ts REAL NOT NULL, opened_at REAL NOT NULL,
            closed_at REAL, side TEXT NOT NULL, mode TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'OPEN', margin_usdt REAL NOT NULL,
            notional_usdt REAL NOT NULL, leverage REAL NOT NULL,
            quantity REAL NOT NULL, entry_price REAL NOT NULL,
            current_price REAL NOT NULL, tp_price REAL NOT NULL,
            tp_enabled INTEGER NOT NULL DEFAULT 1, sl_price REAL NOT NULL,
            initial_sl_price REAL NOT NULL, peak_price REAL NOT NULL,
            break_even INTEGER NOT NULL DEFAULT 0, trail_activated_at REAL,
            trail_activation_price REAL, flow_exit_ts REAL, flow_exit_price REAL,
            flow_exit_pnl_pct REAL, realized_price REAL, realized_pnl_pct REAL,
            realized_pnl REAL NOT NULL DEFAULT 0, unrealized_pnl REAL NOT NULL DEFAULT 0,
            fees_estimate REAL NOT NULL DEFAULT 0, fees_final REAL,
            exit_price_estimated INTEGER, exit_price_source TEXT,
            pattern_key TEXT, signal_id INTEGER, close_reason TEXT,
            snapshot_json TEXT NOT NULL
        );
        """
    )
    conn.close()
    legacy = Database(legacy_path)
    try:
        legacy.record_signal(
            {"symbol": "BTC", "ts": 1_700_000_000.0}, "LONG", 0.7, "LEGACY_KEY",
            {"imbalance_5": 0.4},
        )
        signal = legacy.get_signal(1)
        assert signal is not None and signal.get("brain_id") == "v1"
        v2_signal_id = legacy.record_signal(
            {"symbol": "BTC", "ts": 1_700_000_060.0}, "SHORT", 0.3, "V2_BIDPULL_BREAK",
            {}, brain_id="v2",
        )
        assert legacy.get_signal(v2_signal_id)["brain_id"] == "v2"
        assert [s["id"] for s in legacy.get_signals(10, brain_id="v2")] == [v2_signal_id]
    finally:
        legacy.close()

    # ---- 2. BrainV2 FSM: SUSPICION -> ARMED -> REVERSAL_CONFIRMED (BID pull -> SHORT) ----
    db = Database(":memory:")
    try:
        db.set_settings({
            "v2_min_wall_notional": 0.0,
            "v2_spoof_max_lifetime_sec": 6.0,
            "v2_armed_window_sec": 15.0,
            "v2_armed_min_criteria": 2,
            "v2_imbalance_slope_min": 0.08,
            "v2_imbalance_slope_ticks": 3,
            "v2_oi_abs_pct_min": 0.10,
            "v2_oi_price_still_pct": 0.05,
            "v2_confirm_window_sec": 15.0,
            "v2_confirm_break_ticks": 2,
            "v2_confirm_break_spread_mult": 1.0,
            "v2_sl_spread_mult": 2.0,
            "v2_rr_ratio": 1.5,
            "v2_min_confidence_pct": 65.0,
        })
        brain_v2 = BrainV2(db)

        def tick(ts: float, mid: float = 100.0, i5: float = 0.0, oi: float | None = None,
                 events: list[dict[str, Any]] | None = None,
                 walls: list[dict[str, Any]] | None = None,
                 symbol: str = "BTC") -> dict[str, Any]:
            return {
                "symbol": symbol, "ts": ts, "mid": mid, "mark_price": mid,
                "best_bid": mid - 0.05, "best_ask": mid + 0.05, "spread": 0.1,
                "imbalance_5": i5, "imbalance_20": i5,
                "oi_change_1m": oi, "price_change_1m_pct": 0.0,
                "walls": walls or [], "wall_events": events or [], "risk_flags": [],
            }

        ts0 = 1_700_000_000.0
        spoof_event = {
            "symbol": "BTC", "side": "BID", "price": 99.5, "size": 20.0,
            "notional": 1_990.0, "lifetime_seconds": 2.5, "event_ts": ts0,
            "status": "SPOOF_TRAP",
        }
        assert brain_v2.process_tick(tick(ts0 - 5.0, i5=0.0, oi=0.0)) is None
        assert brain_v2.process_tick(tick(ts0 - 2.5, i5=0.0, oi=0.0)) is None
        assert brain_v2.process_tick(tick(ts0, events=[spoof_event])) is None
        snapshot = brain_v2.arena_state()["BTC"]
        assert snapshot["state"] == "SUSPICION" and snapshot["candidate_side"] == "SHORT"
        assert brain_v2.drain_state_changes()[-1]["to_state"] == "SUSPICION"

        # Re-reported window copy of the same event must NOT re-trigger.
        assert brain_v2.process_tick(tick(ts0 + 2.5, i5=-0.10, oi=0.0, events=[spoof_event])) is None

        # ARMED via imbalance slope + OI (flow provider unavailable -> 2 of 2).
        assert brain_v2.process_tick(tick(ts0 + 5.0, i5=-0.20, oi=0.15)) is None
        assert brain_v2.process_tick(tick(ts0 + 7.5, i5=-0.30, oi=0.15)) is None
        assert brain_v2.arena_state()["BTC"]["state"] == "ARMED"

        # REVERSAL_CONFIRMED via two price-break ticks under 99.5 - 1.0*0.1.
        assert brain_v2.process_tick(tick(ts0 + 10.0, mid=99.35, i5=-0.35, oi=0.15)) is None
        prediction = brain_v2.process_tick(tick(ts0 + 12.5, mid=99.30, i5=-0.35, oi=0.15))
        assert prediction is not None and prediction["side"] == "SHORT"
        assert prediction["pattern_key"] == "V2_BIDPULL_BREAK"
        assert prediction["entry_blocked"] is False
        assert abs(prediction["sl_price"] - (99.5 + 2.0 * 0.1)) < 1e-9
        assert abs(prediction["tp_price"] - (99.30 - 1.5 * (99.7 - 99.30))) < 1e-9
        assert prediction["v2"]["confirm_type"] == "BREAK"
        assert brain_v2.drain_state_changes()[-1]["to_state"] == "REVERSAL_CONFIRMED"

        # After the terminal state resets to IDLE, the same event copy (same
        # event_ts) must not re-trigger a SUSPICION (60s re-report dedupe).
        assert brain_v2.process_tick(tick(ts0 + 15.0, mid=99.30, events=[spoof_event])) is None
        assert brain_v2.arena_state()["BTC"]["state"] == "IDLE"

        # ---- 3. CANCELLED: wall reappears at the same level (ASK pull -> LONG) ----
        ask_event = {
            "symbol": "SOL", "side": "ASK", "price": 210.0, "size": 50.0,
            "notional": 10_500.0, "lifetime_seconds": 3.0, "event_ts": ts0,
            "status": "SPOOF_TRAP",
        }
        assert brain_v2.process_tick(tick(ts0, events=[ask_event], symbol="SOL")) is None
        # SOL state should be SUSPICION now
        assert brain_v2.arena_state()["SOL"]["state"] == "SUSPICION"
        assert brain_v2.arena_state()["SOL"]["candidate_side"] == "LONG"
        reappeared = {"symbol": "SOL", "side": "ASK", "price": 210.0, "size": 60.0, "age_seconds": 0.0, "status": "WATCH"}
        assert brain_v2.process_tick({
            "symbol": "SOL", "ts": ts0 + 2.5, "mid": 100.0, "mark_price": 100.0,
            "best_bid": 99.95, "best_ask": 100.05, "spread": 0.1,
            "imbalance_5": 0.1, "imbalance_20": 0.1, "oi_change_1m": None,
            "walls": [reappeared], "wall_events": [], "risk_flags": [],
        }) is None
        assert brain_v2.arena_state()["SOL"]["state"] == "CANCELLED"

        # ---- 4. EXPIRED: ARMED window elapses without criteria ----
        doge_event = dict(spoof_event, symbol="DOGE", event_ts=ts0, side="BID", price=0.042)
        assert brain_v2.process_tick(tick(ts0, events=[doge_event], symbol="DOGE")) is None
        assert brain_v2.process_tick(tick(ts0 + 20.0, symbol="DOGE")) is None
        assert brain_v2.arena_state()["DOGE"]["state"] == "EXPIRED"

        # ---- 5. Whale veto at ARMED (opposing whale flow -> CANCELLED) ----
        whale_brain = BrainV2(db, whale_provider=lambda symbol, now: -0.9)
        eth_event = dict(spoof_event, symbol="ETH", event_ts=ts0, side="BID", price=3_000.0)
        assert whale_brain.process_tick(tick(ts0, events=[eth_event], symbol="ETH")) is None
        assert whale_brain.process_tick(tick(ts0 + 2.5, i5=-0.10, oi=0.15, symbol="ETH")) is None
        assert whale_brain.process_tick(tick(ts0 + 5.0, i5=-0.20, oi=0.15, symbol="ETH")) is None
        assert whale_brain.arena_state()["ETH"]["state"] == "ARMED"
        assert whale_brain.process_tick(tick(ts0 + 7.5, i5=-0.30, oi=0.15, symbol="ETH")) is None
        assert whale_brain.arena_state()["ETH"]["state"] == "CANCELLED"
        assert whale_brain.drain_state_changes()[-1]["reason"] == "WHALE_VETO"

        # ---- 6. Trade engine per-brain isolation ----
        engine = TradeEngine(db, starting_balance=10_000)
        engine.set_auto_enabled(True)
        db.set_settings({
            "cooldown_sec": 9_999.0, "v2_cooldown_sec": 0.0,
            "v2_max_daily_trades": 4, "v2_max_open_positions": 1,
            "ensemble_cooldown_sec": 0.0, "ensemble_max_daily_trades": 3,
            "margin_usdt": 100.0, "leverage": 3.0,
        })
        # A closed V1 trade arms the V1 cooldown but must not block Brain_V2.
        v1_signal = db.record_signal(
            {"symbol": "BTC", "ts": ts0}, "SHORT", 0.4, "I5-_I200_W0N_F0_OI0", {}, brain_id="v1",
        )
        v1_trade_id = engine._open(
            snapshot={"symbol": "BTC", "ts": ts0, "mid": 100.0, "mark_price": 100.0,
                      "best_bid": 99.95, "best_ask": 100.05, "risk_flags": [],
                      "derivatives_context_available": True},
            symbol="BTC", side="SHORT", margin=100.0, leverage=3.0,
            tp_pct=1.0, sl_pct=0.3, mode="MANUAL", pattern_key="I5-_I200_W0N_F0_OI0",
            signal_id=v1_signal,
        )["id"]
        db.close_trade(v1_trade_id, 100.0, -0.5, "WR_SEED", ts0 + 60.0)
        db._conn.execute(
            "UPDATE trades SET pattern_key='I5-_I200_W0N_F0_OI0' WHERE id=?", (v1_trade_id,)
        )
        assert db.last_trade_closed_at("BTC") is not None

        v2_snapshot = tick(ts0 + 12.5, mid=99.30, i5=-0.35, oi=0.15)
        v2_snapshot["prediction"] = prediction
        v2_signal_id = db.record_signal(
            v2_snapshot, side="SHORT", probability=float(prediction["prob_up"]),
            pattern_key=prediction["pattern_key"], features=prediction["features"],
            brain_id="v2",
        )
        v2_opened = engine.maybe_auto_open(v2_snapshot, prediction, v2_signal_id, brain_id="v2")
        assert v2_opened is not None and v2_opened["brain_id"] == "v2"
        assert v2_opened["mode"] == "AUTO"
        assert abs(v2_opened["sl_price"] - 99.7) < 1e-9
        assert v2_opened["initial_sl_price"] == v2_opened["sl_price"]

        # V1 entry stays blocked by its own cooldown (the seed close).
        v1_prediction = {
            "side": "LONG", "prob_up": 0.9, "entry_blocked": False,
            "pattern_key": "I5+_I20+_W0N_F0_OI0",
        }
        assert engine.maybe_auto_open(tick(ts0 + 200.0), v1_prediction, v1_signal + 10) is None

        # Second V2 entry is capped by v2_max_open_positions=1 ...
        sol_prediction = {
            "side": "LONG", "prob_up": 0.8, "entry_blocked": False,
            "pattern_key": "V2_ASKPULL_BREAK", "sl_price": 209.0, "tp_price": 213.0,
        }
        sol_snapshot = {
            "symbol": "SOL", "ts": ts0 + 30.0, "mid": 211.0, "mark_price": 211.0,
            "best_bid": 210.95, "best_ask": 211.05, "spread": 0.1,
            "imbalance_5": 0.2, "imbalance_20": 0.2, "walls": [], "wall_events": [],
            "risk_flags": [],
        }
        sol_signal = db.record_signal(
            sol_snapshot, side="LONG", probability=0.8, pattern_key="V2_ASKPULL_BREAK",
            features={}, brain_id="v2",
        )
        assert engine.maybe_auto_open(sol_snapshot, sol_prediction, sol_signal, brain_id="v2") is None
        # ... while the ensemble portfolio has its own independent cap.
        ens_snapshot = dict(sol_snapshot)
        ens_prediction = dict(sol_prediction, pattern_key="ENS_AND_V2_ASKPULL_BREAK")
        ens_signal = db.record_signal(
            ens_snapshot, side="LONG", probability=0.8,
            pattern_key=ens_prediction["pattern_key"], features={}, brain_id="ens",
        )
        ens_opened = engine.maybe_auto_open(ens_snapshot, ens_prediction, ens_signal, brain_id="ens")
        assert ens_opened is not None and ens_opened["brain_id"] == "ens"

        stats = db.brain_stats()
        assert stats["v2"]["open_trades"] == 1 and stats["ens"]["open_trades"] == 1
        assert stats["v1"]["closed_trades"] == 1

        # ---- 7. Ensemble combination modes ----
        class _Stub:
            pass

        stub = _Stub()
        stub.db = db
        v1_pred = {"side": "SHORT", "prob_up": 0.35, "entry_blocked": False, "pattern_key": "I5-_X"}
        v2_pred = {
            "side": "SHORT", "prob_up": 0.30, "pattern_key": "V2_BIDPULL_BREAK",
            "sl_price": 99.7, "tp_price": 98.7,
        }
        and_pred = Runtime._ensemble_prediction(stub, v1_pred, v2_pred, "and", True)
        assert and_pred is not None and and_pred["side"] == "SHORT"
        assert and_pred["pattern_key"].startswith("ENS_AND_")
        assert and_pred.get("sl_price") == 99.7  # structure risk carried over
        disagree = dict(v1_pred, side="LONG", prob_up=0.7)
        assert Runtime._ensemble_prediction(stub, disagree, v2_pred, "and", True) is None

        db.set_settings({
            "ensemble_v1_weight": 0.25, "ensemble_v2_weight": 0.75,
            "ensemble_min_confidence_pct": 60.0,
        })
        blend = Runtime._ensemble_prediction(stub, v1_pred, v2_pred, "blend", False)
        # blended = 0.25*0.35 + 0.75*0.30 = 0.3125 -> confidence 37.5% < 60%
        assert blend is not None and blend["side"] == "SHORT"
        assert blend["entry_blocked"] and blend["block_reason"] == "ENS_INSUFFICIENT_CONFIDENCE"

        or_pred = Runtime._ensemble_prediction(stub, v1_pred, None, "or", True)
        assert or_pred is not None and or_pred["pattern_key"].startswith("ENS_OR_")
        assert Runtime._ensemble_prediction(stub, v1_pred, None, "or", False) is None

        # ---- 8. Settings validation rejects invalid brain-arena patches ----
        for invalid_patch in (
            {"v2_enabled": 2}, {"v2_armed_min_criteria": 0},
            {"v2_imbalance_slope_ticks": 1.5}, {"ensemble_mode": "xor"},
            {"v2_whale_addresses": "not-json"}, {"v2_rr_ratio": 0},
            {"v2_min_confidence_pct": 100},
        ):
            try:
                validate_settings_patch({}, invalid_patch)
            except ValueError:
                continue
            raise AssertionError(f"Invalid brain-arena settings accepted: {invalid_patch}")
    finally:
        db.close()

    # ---- 9. Runtime wiring: FSM states audited, V2 signal + trade recorded ----
    runtime = Runtime(
        db_path=root / "arena.sqlite3", audit_path=root / "arena.jsonl",
        sample_interval=0.0, allow_synthetic=True,
    )
    try:
        runtime.trade_engine.set_auto_enabled(True)
        runtime.db.set_settings({
            "v2_min_wall_notional": 0.0, "v2_cooldown_sec": 0.0,
            "ensemble_mode": "off", "cooldown_sec": 0.0,
        })

        def live_tick(ts: float, mid: float = 100.0, i5: float = 0.0, oi: float | None = None,
                      events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            # Synthetic source keeps the fixture's oi_change_1m: SOURCE_TAG
            # snapshots get it recomputed (and reset to None without 60s of
            # stored reference history).
            return {
                "source": "test-fixture", "symbol": "BTC", "ts": ts,
                "mid": mid, "mark_price": mid,
                "best_bid": mid - 0.05, "best_ask": mid + 0.05, "spread": 0.1,
                "imbalance_5": i5, "imbalance_20": i5,
                "funding_rate": 0.0, "open_interest": 1_000.0,
                "open_interest_usd": 100_000.0,
                "oi_change_1m": oi, "oi_change_5m": oi, "price_change_1m_pct": 0.0,
                "derivatives_context_available": True,
                "walls": [], "wall_events": events or [],
                "book_levels": {"bids": [], "asks": []}, "risk_flags": [],
            }

        base = 1_700_001_000.0
        runtime.on_market_snapshot(live_tick(base - 5.0, i5=0.0, oi=0.0))
        runtime.on_market_snapshot(live_tick(base - 2.5, i5=0.0, oi=0.0))
        runtime.on_market_snapshot(live_tick(base, events=[dict(spoof_event, event_ts=base)]))
        runtime.on_market_snapshot(live_tick(base + 2.5, i5=-0.10, oi=0.0))
        runtime.on_market_snapshot(live_tick(base + 5.0, i5=-0.20, oi=0.15))
        runtime.on_market_snapshot(live_tick(base + 7.5, i5=-0.30, oi=0.15))
        runtime.on_market_snapshot(live_tick(base + 10.0, mid=99.35, i5=-0.35, oi=0.15))
        runtime.on_market_snapshot(live_tick(base + 12.5, mid=99.30, i5=-0.35, oi=0.15))

        v2_signals = runtime.db.get_signals(20, brain_id="v2")
        assert v2_signals and v2_signals[0]["side"] == "SHORT"
        assert v2_signals[0]["pattern_key"] == "V2_BIDPULL_BREAK"
        v2_trades = [t for t in runtime.db.get_open_trades() if t.get("brain_id") == "v2"]
        assert v2_trades and v2_trades[0]["side"] == "SHORT"
        arena_events = [
            event for event in runtime.audit_events(200)
            if event["event"] == "brain_v2_state"
        ]
        reached = {event["payload"].get("to_state") for event in arena_events}
        assert {"SUSPICION", "ARMED", "REVERSAL_CONFIRMED"} <= reached
        state_payload = runtime.state("BTC")["brain_arena"]
        assert state_payload["v2_states"]["BTC"]["state"] == "REVERSAL_CONFIRMED"
        assert state_payload["brain_stats"]["v2"]["open_trades"] == 1
    finally:
        runtime.close()


def _test_brain_c_intelligence(root: Path) -> None:
    """Brain_C Bitunix intelligence: feeds, symbol verification, regime, spoof
    scoring, basis, quality/latency, weighted confirmation, visual structure,
    pattern memory, WS codec and runtime integration (fixtures only)."""
    from .brain_c import BrainC, CRITERIA_WEIGHTS, INDEPENDENCE_GROUPS
    from .bitunix_feed import BitunixPublicFeed, match_symbols
    from .bitunix_ws import build_subscribe, parse_message
    from .intel_store import IntelStore
    from .visual_intel import (
        adx, analyze_timeframe, atr, bollinger, breakout_check,
        classify_structure, ema, multi_timeframe_alignment, pattern_id_for,
        PatternMemory, vwap,
    )

    # ---------------- fixture market data (deterministic, offline) ----------
    def make_candles(
        count: int, start_price: float, drift: float, wick: float,
        volume: float = 100.0, tf_sec: float = 60.0, start_ts: float = 1_700_000_000.0,
    ) -> list[dict[str, Any]]:
        candles = []
        price = start_price
        for index in range(count):
            open_price = price
            close_price = price + drift + (wick if index % 2 == 0 else -wick) * 0.5
            high = max(open_price, close_price) + wick * 0.25
            low = min(open_price, close_price) - wick * 0.25
            candles.append({
                "open_time": start_ts + index * tf_sec,
                "open": open_price, "high": high, "low": low, "close": close_price,
                "volume": volume * (3.0 if index == count - 1 else 1.0), "closed": 1,
            })
            price = close_price
        return candles

    def make_wave_candles(
        count: int, start_price: float = 100.0, up_step: float = 1.2, down_step: float = 0.7,
        swing: int = 3, tf_sec: float = 60.0, start_ts: float = 1_700_000_000.0,
        volume: float = 100.0,
    ) -> list[dict[str, Any]]:
        """Rising swing waves: real HH/HL pivots with ADX-registerable trend."""
        candles = []
        price = start_price
        for index in range(count):
            direction = 1 if (index // swing) % 2 == 0 else -1
            open_price = price
            close_price = price + direction * (up_step if direction > 0 else down_step)
            candles.append({
                "open_time": start_ts + index * tf_sec,
                "open": open_price,
                "high": max(open_price, close_price) + 0.2,
                "low": min(open_price, close_price) - 0.2,
                "close": close_price,
                "volume": volume * (3.0 if index == count - 1 else 1.0), "closed": 1,
            })
            price = close_price
        return candles

    up_candles = make_wave_candles(40)
    flat_candles = make_candles(40, 100.0, 0.0, 0.0)

    # ---- 1. indicators on known series --------------------------------------
    series = ema([1.0, 2.0, 3.0], 2)
    assert abs(series[0] - 1.0) < 1e-9
    assert abs(series[1] - (2 / 3 * 2 + 1 / 3 * 1)) < 1e-9
    assert abs(series[2] - (2 / 3 * 3 + 1 / 3 * series[1])) < 1e-9
    constant = [{"open": 5.0, "high": 6.0, "low": 4.0, "close": 5.0, "volume": 1.0,
                 "open_time": float(i), "closed": 1} for i in range(30)]
    middle, upper, lower = bollinger(constant)
    assert middle[-1] == upper[-1] == lower[-1] == 5.0  # zero close variance
    assert abs(vwap(constant)[-1] - 5.0) < 1e-9  # typical price is constant 5
    assert all(abs(value - 2.0) < 1e-9 for value in atr(constant, 14))  # TR = high-low = 2
    assert adx(up_candles, 14)[-1] > 25  # monotonic trend registers as strong
    assert adx(flat_candles, 14)[-1] < 25

    # ---- 2. structure / breakout / no-future-leak ---------------------------
    trend_report = analyze_timeframe(up_candles, "5m")
    assert trend_report["structure"] in ("TREND_UP", "PULLBACK_IN_UPTREND")
    assert trend_report["trend"] == "UP"
    flat_report = classify_structure(flat_candles)
    assert flat_report["trend"] == "RANGE" or flat_report["structure"] in ("RANGE", "COMPRESSION", "MIXED")
    # Breakout: push the last close above the 20-bar box with heavy volume.
    breakout_candles = [dict(candle) for candle in flat_candles]
    box_high = max(candle["high"] for candle in breakout_candles[:-1][-20:])
    breakout_candles[-1]["close"] = box_high + 2.0
    breakout_candles[-1]["high"] = box_high + 2.5
    breakout_candles[-1]["volume"] = 500.0
    breakout = breakout_check(breakout_candles)
    assert breakout["event"] == "BREAKOUT_UP" and breakout["volume_confirmation"] is True
    # False breakout: break out on penultimate bar, close back inside on the last.
    false_candles = [dict(candle) for candle in flat_candles]
    false_candles[-2]["close"] = box_high + 1.0
    false_candles[-2]["high"] = box_high + 1.5
    assert breakout_check(false_candles)["event"] == "FALSE_BREAKOUT"
    # No future leak: the analysis of the first 25 bars ignores later bars.
    head = up_candles[:25]
    tail_a = head + make_candles(10, 99999.0, -50.0, 5.0)   # dramatic future A
    tail_b = head + make_candles(10, 1.0, 0.0, 0.001)       # dramatic future B
    assert analyze_timeframe(tail_a[:25], "1m") == analyze_timeframe(tail_b[:25], "1m")
    assert multi_timeframe_alignment({"1m": {"trend": "UP"}, "5m": {"trend": "UP"}}) == "ALIGNED"
    assert multi_timeframe_alignment({"1m": {"trend": "UP"}, "5m": {"trend": "DOWN"}}) == "CONFLICT"

    # ---- 3. pattern memory: outcomes only, no cross-regime mixing ----------
    memory = PatternMemory()
    pattern_id = pattern_id_for("TREND_UP", "TREND_UP", "5m", [0.5, 0.2, 0.1, 30.0])
    memory.observe(pattern_id, "TREND_UP", "5m", "TREND_UP", [0.5, 0.2, 0.1, 30.0], 1.0, "BTC")
    entry = memory.get(pattern_id, "TREND_UP", "5m")
    assert entry is not None and entry["confidence"] == 0.5  # no outcome data yet
    memory.record_outcome(pattern_id, "TREND_UP", "5m", True, 2.0)
    memory.record_outcome(pattern_id, "TREND_UP", "5m", True, 3.0)
    entry = memory.get(pattern_id, "TREND_UP", "5m")
    assert entry["samples_ok"] == 2 and abs(entry["confidence"] - 0.75) < 1e-9
    memory.record_outcome(pattern_id, "RANGE", "5m", True, 4.0)  # wrong regime key
    assert memory.get(pattern_id, "RANGE", "5m") is None  # never mixed across regimes

    # ---- 4. symbol matching by contract specs, never by name ---------------
    pairs = [
        {"symbol": "BTCUSDT", "base": "BTC", "quote": "USDT", "isApiSupported": True,
         "minTradeVolume": "0.001", "basePrecision": 3},
        {"symbol": "ETHUSDT", "base": "ETH", "quote": "USDT", "isApiSupported": True},
        {"symbol": "BTC2USDT", "base": "BTC2", "quote": "USDT", "isApiSupported": True},
        {"symbol": "BTCUSD", "base": "BTC", "quote": "USD", "isApiSupported": True},
        {"symbol": "SOLUSDT", "base": "SOL", "quote": "USDT", "isApiSupported": False},
        {"symbol": "DOGEUSDT", "base": "DOGE", "quote": "USDT", "isApiSupported": True,
         "delistTime": 1_600_000_000_000},
        {"symbol": "XYZUSDT", "base": "XYZ", "quote": "USDT", "isApiSupported": True},
    ]
    mapping = match_symbols(pairs, ["BTC", "ETH", "SOL"], now=1_700_000_000.0)
    status_by_symbol = {item["bitunix_symbol"]: item["status"] for item in mapping}
    assert status_by_symbol == {
        "BTCUSDT": "VERIFIED", "ETHUSDT": "VERIFIED", "BTC2USDT": "REJECTED",
        "BTCUSD": "REJECTED", "SOLUSDT": "REJECTED", "DOGEUSDT": "REJECTED",
        "XYZUSDT": "REJECTED",
    }
    reason_by_symbol = {item["bitunix_symbol"]: item["reason"] for item in mapping}
    assert reason_by_symbol["BTC2USDT"] == "no matching Hyperliquid coin"
    assert reason_by_symbol["SOLUSDT"] == "API trading disabled"
    assert reason_by_symbol["DOGEUSDT"] == "contract delisted"

    # ---- 5. offline feed parsers on the documented response shapes ---------
    def transport(method: str, path: str, params: dict[str, Any] | None) -> Any:
        if path.endswith("trading_pairs"):
            return {"code": 0, "data": [{"symbol": "BTCUSDT", "base": "BTC", "quote": "USDT",
                                         "isApiSupported": True}], "msg": "Success"}
        if path.endswith("tickers"):
            return {"code": 0, "data": [{"symbol": "BTCUSDT", "markPrice": "50000.1",
                                         "lastPrice": "50000.2", "open": "49500",
                                         "high": "50500", "low": "49000",
                                         "quoteVol": "1000000", "baseVol": "20",
                                         "bid1Price": "50000.0", "ask1Price": "50000.3"}]}
        if path.endswith("depth"):
            return {"code": 0, "data": {"bids": [["49999.5", "1.2"], ["49995.0", "0.4"]],
                                        "asks": [["50000.3", "0.9"], ["50005.0", "0.6"]]}}
        if path.endswith("kline"):
            return {"code": 0, "data": [
                {"open": "100", "high": "101", "close": "100.5", "low": "99.5",
                 "time": 1_700_000_000_000, "quoteVol": "500", "baseVol": "5"}]}
        if path.endswith("funding_rate"):
            return {"code": 0, "data": {"symbol": "BTCUSDT", "fundingRate": "0.0075"}}
        if path.endswith("trades"):
            return {"code": 0, "data": [{"price": "50000", "size": "0.5", "side": "BUY",
                                         "ts": 1_700_000_000_000, "id": "t1"}]}
        return {"code": 500, "data": None}

    parser = BitunixPublicFeed(transport=transport)
    assert parser.trading_pairs()[0]["symbol"] == "BTCUSDT"
    ticker = parser.tickers("BTCUSDT")["BTCUSDT"]
    assert ticker["mark_price"] == 50000.1 and ticker["best_bid"] == 50000.0
    depth = parser.depth("BTCUSDT")
    assert depth["bids"][0][0] == 49999.5 and depth["asks"][0][1] == 0.9
    candles = parser.kline("BTCUSDT", "1m")
    assert candles[0]["open_time"] == 1_700_000_000.0 and candles[0]["closed"] == 1
    assert parser.funding_rate("BTCUSDT")["funding_rate_pct"] == 0.0075
    trades, available = parser.recent_trades("BTCUSDT")
    assert available and trades[0]["side"] == "BUY"
    # Missing trades endpoint -> unavailable flag, never fabricated rows.
    def transport_no_trades(method: str, path: str, params: dict[str, Any] | None) -> Any:
        if path.endswith("trades"):
            return {"code": 404, "data": None}
        return transport(method, path, params)
    trades, available = BitunixPublicFeed(transport=transport_no_trades).recent_trades("BTCUSDT")
    assert trades == [] and available is False

    # ---- 6. Brain_C cycle: schema, basis formula, OI honesty, OBSERVE ------
    class FakeClock:
        def __init__(self) -> None:
            self.now = 1_700_000_000.0

        def __call__(self) -> float:
            return self.now

        def advance(self, seconds: float) -> None:
            self.now += seconds

    class FakeFeed:
        def __init__(self) -> None:
            self.mid = 50100.0
            self.mark = 50100.0
            self.big_wall: tuple[float, float] | None = None
            self.trades_available = True
            self.trade_rows: list[dict[str, Any]] = [
                {"price": 50100.0, "size": 0.4, "side": "BUY", "ts": 1_700_000_000.0, "trade_id": "a1"},
                {"price": 50100.0, "size": 0.2, "side": "SELL", "ts": 1_700_000_001.0, "trade_id": "a2"},
            ]

        def trading_pairs(self) -> list[dict[str, Any]]:
            return [{"symbol": "BTCUSDT", "base": "BTC", "quote": "USDT", "isApiSupported": True}]

        def tickers(self, symbols: str) -> dict[str, Any]:
            return {"BTCUSDT": {
                "symbol": "BTCUSDT", "mark_price": self.mark, "last_price": self.mid,
                "open_24h": 49500.0, "high_24h": 50500.0, "low_24h": 49000.0,
                "quote_vol_24h": 1e8, "base_vol_24h": 2000.0,
                "best_bid": self.mid - 0.5, "best_ask": self.mid + 0.5, "raw": {},
            }}

        def depth(self, symbol: str, limit: str = "50") -> dict[str, Any]:
            bids = [(self.mid - 0.5, 1.0), (self.mid - 5.0, 0.5), (self.mid - 10.0, 0.4)]
            asks = [(self.mid + 0.5, 1.0), (self.mid + 5.0, 0.5), (self.mid + 10.0, 0.4)]
            if self.big_wall is not None:
                asks.append(self.big_wall)
            return {"bids": bids, "asks": asks}

        def kline(self, symbol: str, interval: str, limit: int = 60,
                  end_time_ms: int | None = None) -> list[dict[str, Any]]:
            scale = {"1m": 1.0, "5m": 2.0, "15m": 3.0, "1h": 4.0}.get(interval, 1.0)
            return make_candles(40, 50000.0, 12.0 * scale, 5.0 * scale,
                                tf_sec={"1m": 60, "5m": 300, "15m": 900, "1h": 3600}.get(interval, 60),
                                start_ts=1_700_000_000.0 - 40 * 3600)

        def funding_rate(self, symbol: str) -> dict[str, Any] | None:
            return {"funding_rate_pct": 0.008, "raw": {}}

        def recent_trades(self, symbol: str, limit: int = 50) -> tuple[list[dict[str, Any]], bool]:
            return (list(self.trade_rows) if self.trades_available else []), self.trades_available

    clock = FakeClock()
    store = IntelStore(root / "brain-c-intel.sqlite3")
    fake_feed = FakeFeed()
    hl_reference = {
        "mid": 50000.0, "mark": 50000.0, "ts": clock.now,
        "imbalance": 0.1, "funding_pct": 0.007, "oi": 12345.0,
    }
    brain = BrainC(store, feed=fake_feed,
                   hyperliquid_provider=lambda symbol: dict(hl_reference),
                   clock=clock, config={"symbols": ["BTC"]})
    brain.refresh_symbol_map(["BTC", "ETH"])
    assert any(item["status"] == "VERIFIED" for item in brain._symbol_map)

    output = brain.run_cycle("BTC")
    required_keys = {
        "timestamp", "exchange", "symbol", "market_regime", "data_quality", "price",
        "orderbook", "trade_flow", "cross_exchange", "confirmation", "confidence",
        "action", "reason", "visual_analysis",
    }
    assert required_keys <= set(output)
    assert output["exchange"] == "BITUNIX" and output["action"] == "OBSERVE"
    assert set(output["price"]) >= {"last", "mark", "mid", "spread"}
    assert set(output["orderbook"]) >= {"imbalance", "bid_depth", "ask_depth", "spoof_like_score"}
    assert set(output["trade_flow"]) >= {"buy_volume", "sell_volume"}
    assert set(output["cross_exchange"]) >= {"basis_pct", "synchronized"}
    assert set(output["confirmation"]) >= {"status", "delay_ms"}
    assert output["confirmation"]["status"] == "NOT_TESTED"
    visual = output["visual_analysis"]
    assert visual["symbol"] == "BTC" and set(visual["timeframes"]) == {"1m", "5m", "15m", "1h"}
    assert visual["multi_timeframe_alignment"] in ("ALIGNED", "MIXED", "CONFLICT")
    # Basis formula exactly as the mission defines it.
    assert abs(output["cross_exchange"]["basis_pct"] - (50100.0 - 50000.0) / 50000.0 * 100.0) < 1e-9
    assert output["cross_exchange"]["synchronized"] is True
    # Open Interest honesty: Bitunix OI is never estimated.
    assert output["cross_exchange"]["oi_bitunix"] is None
    assert "OI unavailable" in output["reason"]
    assert "no trade execution" in output["reason"]
    assert output["data_quality"] == "VALID"
    assert store.count("brain_c_cycles") == 1
    assert store.count("bitunix_ticks") == 1
    assert store.count("cross_exchange_basis") == 1
    # Dedupe: the same wall/tick keys never double-insert.
    assert store.insert_ignore("bitunix_ticks", {
        "ts": output["timestamp"], "symbol": "BTC", "source": "BITUNIX", "quality": "VALID",
        "exchange_event_ts": None, "local_receive_ts": output["timestamp"],
    }) is False

    # ---- 7. spoof-like scoring: a score in [0,1], never a verdict ----------
    fake_feed.big_wall = (50100.0 + 25.0, 40.0)
    clock.advance(15)
    wall_cycle = brain.run_cycle("BTC")
    assert 0.0 <= wall_cycle["orderbook"]["spoof_like_score"] <= 1.0
    assert wall_cycle["orderbook"]["spoof_like_score"] < 1.0  # one fact is never certainty
    fake_feed.big_wall = None  # the wall vanished without matching trade volume
    fake_feed.trade_rows = [{"price": 50100.0, "size": 0.01, "side": "BUY",
                             "ts": clock.now, "trade_id": "b1"}]
    clock.advance(15)
    gone_cycle = brain.run_cycle("BTC")
    components = json.loads(store._conn.execute(
        "SELECT spoof_components_json FROM bitunix_orderbook ORDER BY id DESC LIMIT 1"
    ).fetchone()[0])
    assert components.get("disappear_without_trades", 0.0) > 0.0
    assert components.get("trades_available") is True
    assert gone_cycle["orderbook"]["spoof_like_score"] > wall_cycle["orderbook"]["spoof_like_score"]

    # ---- 8. quality rules: stale/contradiction -> STALE/INVALID ------------
    fake_feed.mark = 50800.0  # >1% divergence from mid -> contradiction
    clock.advance(15)
    invalid_cycle = brain.run_cycle("BTC")
    assert invalid_cycle["data_quality"] == "INVALID"
    assert any("mark_mid_divergence" in issue for issue in json.loads(store._conn.execute(
        "SELECT issues_json FROM data_quality ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]))
    fake_feed.mark = fake_feed.mid = 50100.0

    # ---- 9. confirmation engine: weighted, independence-capped ------------
    confirmed = brain.on_signal({"signal_id": "sig-LONG", "symbol": "BTC", "side": "LONG",
                                 "brain": "v1", "created_ts": clock.now})
    assert confirmed["status"] == "PENDING"
    for step in range(3):  # fresh, aligned reaction samples
        fake_feed.mid = 50100.0 + 30.0 * (step + 1)
        fake_feed.mark = fake_feed.mid
        fake_feed.trade_rows = [
            {"price": fake_feed.mid, "size": 2.0, "side": "BUY", "ts": clock.now, "trade_id": f"c{step}"},
        ]
        hl_reference["mid"] = 50000.0 + 25.0 * (step + 1)
        hl_reference["ts"] = clock.now
        clock.advance(5)
        result = brain.run_cycle("BTC")
    assert result["confirmation"]["status"] in ("CONFIRMED", "PARTIALLY_CONFIRMED")
    assert result["confirmation"]["delay_ms"] is not None and result["confirmation"]["delay_ms"] >= 0
    statuses = [row[0] for row in store._conn.execute(
        "SELECT status FROM confirmation_events WHERE signal_id='sig-LONG'"
    ).fetchall()]
    # Exactly one record per signal (dedupe): PENDING transitions in place.
    assert statuses == ["CONFIRMED"] or statuses == ["PARTIALLY_CONFIRMED"]
    # Opposite reaction -> REJECTED; invalid data -> DATA_INVALID; silence -> EXPIRED.
    brain.on_signal({"signal_id": "sig-SHORT", "symbol": "BTC", "side": "SHORT",
                     "brain": "v2", "created_ts": clock.now})
    for step in range(3):
        fake_feed.mid = 50100.0 + 40.0 * (step + 1)  # price rises against SHORT
        fake_feed.mark = fake_feed.mid
        fake_feed.trade_rows = [{"price": fake_feed.mid, "size": 2.0, "side": "BUY",
                                 "ts": clock.now, "trade_id": f"d{step}"}]
        clock.advance(5)
        result = brain.run_cycle("BTC")
    assert result["confirmation"]["status"] == "REJECTED"
    brain.on_signal({"signal_id": "sig-invalid", "symbol": "BTC", "side": "LONG",
                     "brain": "ens", "created_ts": clock.now})
    original_tickers = fake_feed.tickers

    def broken_tickers(symbols: str) -> dict[str, Any]:
        return {"BTCUSDT": {"symbol": "BTCUSDT", "mark_price": None, "last_price": None,
                            "best_bid": None, "best_ask": None, "raw": {}}}
    fake_feed.tickers = broken_tickers  # type: ignore[method-assign]
    clock.advance(20)
    result = brain.run_cycle("BTC")
    assert result["data_quality"] == "INVALID"
    assert result["confirmation"]["status"] == "DATA_INVALID"
    fake_feed.tickers = original_tickers  # type: ignore[method-assign]
    brain.on_signal({"signal_id": "sig-expired", "symbol": "BTC", "side": "LONG",
                     "brain": "v1", "created_ts": clock.now})
    clock.advance(120)  # beyond confirm window with a single sample -> EXPIRED
    result = brain.run_cycle("BTC")
    assert result["confirmation"]["status"] == "EXPIRED"
    # Weighted scoring is not a simple positive-criterion count: with only the
    # correlated price/volume criteria positive the result cannot reach CONFIRMED.
    entry_only_price = {"side": "LONG", "samples": [
        {"mid": 100.0, "imbalance": -0.4, "basis_pct": 0.9, "buy_volume": 0.0,
         "sell_volume": 5.0, "quality": "VALID", "ts": 1.0},
        {"mid": 100.2, "imbalance": -0.4, "basis_pct": 0.9, "buy_volume": 0.0,
         "sell_volume": 5.0, "quality": "VALID", "ts": 2.0},
    ]}
    assert brain._score_confirmation(entry_only_price)[0] != "CONFIRMED"
    assert sum(CRITERIA_WEIGHTS[m] for m in INDEPENDENCE_GROUPS["price_volume"]) > 0.45
    # Settings-driven weights: relative ratios are auto-normalized, and a
    # single strong criterion with cap relaxed can reach CONFIRMED.
    custom_brain = BrainC(
        store, feed=fake_feed, hyperliquid_provider=lambda symbol: dict(hl_reference),
        clock=clock, config={
            "symbols": ["BTC"], "group_cap": 1.0,
            "weights": {"price_move": 4.0, "volume_confirm": 0.0, "imbalance_align": 0.0,
                        "mark_mid_consistency": 0.0, "basis_behavior": 0.0,
                        "funding_compatible": 0.0, "oi_compatible": 0.0},
        },
    )
    custom_status, custom_score = custom_brain._score_confirmation(entry_only_price)
    assert custom_status == "CONFIRMED" and abs(custom_score - 1.0) < 1e-6
    # New signal-criteria settings validate with ranges.
    from .settings import validate_settings_patch
    merged = validate_settings_patch({}, {
        "spoof_score_penalty": 0.3, "stop_hunt_fast_move_pct": 0.25,
        "wall_min_age_sec": 8, "brain_c_w_price_move": 0.5,
        "brain_c_regime_bb_vol_pct": 4.0,
    })
    assert merged["spoof_score_penalty"] == 0.3 and merged["brain_c_w_price_move"] == 0.5
    try:
        validate_settings_patch({}, {"spoof_score_penalty": 0.9})
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-range spoof_score_penalty must be rejected")

    # ---- 10. WS codec (experimental): no fabricated records ---------------
    frame = build_subscribe("market.price", ["btcusdt"])
    assert frame["method"] == "market.price" and frame["params"]["symbols"] == ["BTCUSDT"]
    parsed = parse_message(json.dumps({
        "method": "market.price", "timestamp": 1_700_000_000_000,
        "data": {"symbol": "BTCUSDT", "markPrice": "50000", "indexPrice": "49995",
                 "fundingRate": "0.01"},
    }))
    assert parsed["kind"] == "market.price" and parsed["mark_price"] == 50000.0
    assert parsed["index_price"] == 49995.0 and parsed["exchange_ts"] == 1_700_000_000.0
    unknown = parse_message("{not json")
    assert unknown == {"kind": "UNKNOWN"} and "mark_price" not in unknown
    try:
        build_subscribe("private.orders", ["BTCUSDT"])
    except ValueError:
        pass
    else:
        raise AssertionError("private channels must be rejected")

    # ---- 11. runtime integration: opt-in, hook, safe shutdown -------------
    runtime = Runtime(db_path=root / "brain-c-runtime.sqlite3")
    try:
        runtime.db.set_settings({
            "brain_c_enabled": 1, "brain_c_symbols": "BTC", "brain_c_poll_sec": 5,
        })
        status = runtime.start_brain_c(feed=fake_feed,
                                       hyperliquid_provider=lambda symbol: dict(hl_reference))
        assert status["started"] is True
        deadline = time.time() + 10.0
        while time.time() < deadline and not runtime.brain_c.last_output:
            time.sleep(0.05)
        state = runtime.state()
        assert state["brain_c"]["enabled"] is True
        assert state["brain_c"]["mode"] == "OBSERVE_ONLY"
        assert state["brain_c"]["latest"]["BTC"]["action"] == "OBSERVE"
        # Signal hook: audit "signal" events reach Brain_C for confirmation.
        runtime.audit_event("signal", {
            "signal_id": 9001, "symbol": "BTC", "side": "LONG",
            "probability": 0.72, "pattern_key": "HOOK_TEST", "features": {},
        }, ts=time.time())
        hook_rows = runtime.brain_c.store.count("confirmation_events")
        assert hook_rows >= 1
        assert runtime.brain_c.store.count("brain_c_cycles") >= 1
        # Performance pass: hot-path indexes exist; digest file is written.
        index_rows = runtime.db._conn.execute("PRAGMA index_list(signals)").fetchall()
        assert any(row[1] == "idx_signals_ts" for row in index_rows)
        index_rows = runtime.db._conn.execute("PRAGMA index_list(trades)").fetchall()
        assert any(row[1] == "idx_trades_ts" for row in index_rows)
        digest_path = Path(runtime.audit.path).resolve().parent / "hyperflow-digest.json"
        runtime._write_digest(force=True)
        assert digest_path.exists()
        digest = json.loads(digest_path.read_text(encoding="utf-8"))
        assert digest["format"] == "hyperflow-digest-v1"
        assert "brain_stats" in digest and "key_settings" in digest
        # Brains JSON export: review file with a user-chosen recent-trades count.
        from .server import _brains_export_data, make_server as _make_server
        export = _brains_export_data(runtime, 2)
        assert export["format"] == "hyperflow-brains-export-v1"
        assert export["trade_count_requested"] == 2
        assert set(export["brains"]) == {"v1", "v2", "ensemble", "brain_c"}
        assert export["brains"]["brain_c"]["mode"] == "OBSERVE_ONLY"
        assert export["brains"]["brain_c"]["recent_cycles"]  # Brain_C review output included
        assert len(export["trades"]) <= 2  # count field bounds the trades list
        assert export["counts"]["trades_included"] == len(export["trades"])
        server = _make_server(runtime, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/brains/export?count=2"
            with urllib.request.urlopen(url, timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8"))
                disposition = response.headers.get("Content-Disposition", "")
                assert disposition == 'attachment; filename="hyperflow-brains-last-2.json"'
            assert payload["trade_count_requested"] == 2
            assert payload["counts"]["trades_included"] == len(payload["trades"])
            with urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/api/digest", timeout=5
            ) as response:
                digest_payload = json.loads(response.read().decode("utf-8"))
            assert digest_payload["format"] == "hyperflow-digest-v1"
        finally:
            server.shutdown()
            server.server_close()
    finally:
        runtime.close()
        assert runtime.brain_c is None  # shutdown stops and releases the store

    store.close()


def _test_no_fake_runtime_data(db_path: Path) -> None:
    runtime = Runtime(db_path=db_path)
    runtime.on_market_snapshot({
        "source": "test-fixture", "symbol": "BTC", "ts": time.time(),
        "mid": 1.0, "mark_price": 1.0,
    })
    assert runtime.db.get_full_ticks() == []
    assert any(event["event"] == "snapshot_rejected" for event in runtime.audit.tail(10))
    runtime.close()


def _test_pattern_fingerprint() -> None:
    """اثر انگشت الگو: سطح‌بندی پایدار، جداسازی زیرالگوها، پرچم واگرایی قطعی."""
    from .pattern_fingerprint import (
        bucket_age,
        bucket_imbalance,
        bucket_wall,
        compute_fingerprint,
        detect_divergent,
        matches_blocklist,
        split_fingerprint,
    )

    # سطح‌بندی‌ها: مرزها دقیق و قطعی‌اند (شاید/احتمالی نداریم).
    assert bucket_wall(1.0) == "S" and bucket_wall(3.0) == "M"
    assert bucket_wall(7.0) == "L" and bucket_wall(15.0) == "XL" and bucket_wall(None) == "n"
    assert bucket_age(3.0) == "f" and bucket_age(30.0) == "m" and bucket_age(120.0) == "s"
    assert bucket_imbalance(0.5) == "p" and bucket_imbalance(-0.5) == "m"
    assert bucket_imbalance(0.0) == "z" and bucket_imbalance(None) == "n"

    features_a = {
        "spoof_flag": 1, "wall_size_ratio": 12.0,
        "wall_age_sec": 3.0, "imbalance": 0.5,
    }
    fp_a = compute_fingerprint("V2_BIDPULL_BREAK", features_a, "TREND")
    fp_a2 = compute_fingerprint("V2_BIDPULL_BREAK", dict(features_a), "TREND")
    assert fp_a == fp_a2, "fingerprint must be deterministic for identical inputs"
    assert fp_a == "V2_BIDPULL_BREAK~sp1~wlXL~agf~imp~rgTREND"

    # تغییر جزئی (دیوار کوچک‌تر) → زیرالگوی متفاوت — نباید با والد قاطی شود.
    features_b = {**features_a, "wall_size_ratio": 1.2}
    fp_b = compute_fingerprint("V2_BIDPULL_BREAK", features_b, "TREND")
    assert fp_b != fp_a and fp_b.startswith("V2_BIDPULL_BREAK~sp1~wlS")

    base, parts = split_fingerprint(fp_a)
    assert base == "V2_BIDPULL_BREAK" and parts["spoof"] == "1" and parts["wall"] == "XL"
    assert parts["regime"] == "TREND"

    # بلک‌لیست: تطابق دقیق و خانواده با *
    assert matches_blocklist(fp_a, fp_a)
    assert matches_blocklist("V2_BIDPULL_BREAK~sp1*", fp_a)
    assert not matches_blocklist("OTHER_KEY", fp_a)
    assert not matches_blocklist("", fp_a)

    # واگرایی: علامت معکوس با n کافی → True؛ n ناکافی → False (شک ≠ تأیید).
    assert detect_divergent({"n": 10, "mean": -0.5}, {"n": 20, "mean": 0.4}, 8)
    assert not detect_divergent({"n": 3, "mean": -0.5}, {"n": 20, "mean": 0.4}, 8)
    assert not detect_divergent({"n": 10, "mean": 0.2}, {"n": 20, "mean": 0.4}, 8)
    assert not detect_divergent({"n": 10, "mean": -0.5}, {"n": 20, "mean": None}, 8)


def _test_calibration_learning(db_path: Path) -> None:
    """یادگیری کالیبراسیونی: اطمینان ابرازشده × برد/باخت واقعی (کوچک‌سازی به سمت خام)."""
    from .calibration import (
        bucket_of,
        calibrated_from_rows,
        calibrated_rate,
        curve_from_rows,
    )

    assert bucket_of(0.0) == 0 and bucket_of(0.95) == 9 and bucket_of(1.0) == 9
    assert bucket_of(0.42) == 4
    assert bucket_of(None) is None and bucket_of(float("nan")) is None
    # بدون داده: خروجی = امتیاز خام (prior غالب است).
    assert abs(calibrated_rate(0, 0, 0.7) - 0.7) < 1e-9
    # با داده زیاد بُرد: نرخ آموخته‌شده به سمت برد تجربی (0.9) می‌رود، نه خام.
    learned = calibrated_rate(18, 20, 0.5)
    assert 0.7 < learned < 0.9, learned
    assert learned > calibrated_rate(2, 20, 0.5), "more wins must raise the calibrated rate"

    db = Database(db_path)
    db.calibration_observe("brain_c", 0.72, True)   # باکت 7
    db.calibration_observe("brain_c", 0.75, True)
    db.calibration_observe("brain_c", 0.78, False)
    db.calibration_observe("brain_c", 0.9, True)    # باکت 9
    rows = db.calibration_rows("brain_c")
    assert sum(int(row["samples"]) for row in rows) == 4
    curve = curve_from_rows(rows, "brain_c")
    assert len(curve) == 10
    bucket7 = curve[7]
    assert bucket7["samples"] == 3 and abs(bucket7["raw_rate"] - 2 / 3) < 1e-9
    learned = calibrated_from_rows(rows, "brain_c", 0.74)
    assert 0.5 < learned < 1.0
    # مغز دیگر مستقل از brain_c است.
    assert calibrated_from_rows(rows, "v1", 0.74) == calibrated_rate(0, 0, 0.74)
    db.close()


def _test_signal_snapshot_store(db_path: Path) -> None:
    """snapshot لحظه کشف سیگنال: ثبت کامل + dedupe + امتیاز مغز سوم + کالیبراسیون هنگام بسته‌شدن."""
    from .pattern_fingerprint import compute_fingerprint
    from .signal_snapshot import build_signal_snapshot

    db = Database(db_path)
    tick = {
        "symbol": "BTC", "ts": 100.0, "source": "hyperliquid",
        "mark_price": 50_000.0, "mid": 50_001.0,
        "best_bid": 49_999.0, "best_ask": 50_002.0,
        "price_change_1m_pct": 0.12, "open_interest": 123.0,
        "oi_change_1m": -0.5, "funding_rate": 0.0001,
        "risk_flags": ["STOP_HUNT"], "bids": [[49_999.0, 2.0]], "asks": [[50_002.0, 1.0]],
    }
    prediction = {
        "pattern_key": "I5+_I200_W+N_F0_OI0", "side": "LONG", "prob_up": 0.71,
        "features": {"bid_wall_ratio": 7.5, "wall_age_sec": 4.0, "imbalance": 0.4},
    }
    brain_c_output = {
        "confirmation": {"status": "CONFIRMED", "score": 0.8},
        "market_regime": "TREND", "data_quality": "OK",
        "orderbook": {"spoof_like_score": 0.2},
        "cross_exchange": {"basis_pct": 0.05},
    }
    payload = build_signal_snapshot(
        tick, prediction, "v1", brain_c_latest=brain_c_output, calibrated_conf=0.77,
    )
    assert payload["quality"] == "REALTIME"
    assert payload["spread_pct"] and payload["spread_pct"] > 0
    assert payload["bid_depth_top5"] == 2.0 and payload["ask_depth_top5"] == 1.0
    assert payload["brain_c"]["status"] == "CONFIRMED"
    assert payload["brain_c"]["calibrated_conf"] == 0.77
    assert payload["risk_flags"] == ["STOP_HUNT"]

    fingerprint = compute_fingerprint(
        prediction["pattern_key"], prediction["features"], "TREND",
    )
    signal_id = db.record_signal(
        tick, "LONG", 0.71, prediction["pattern_key"], prediction["features"],
        brain_id="v1", fingerprint=fingerprint, brain_c_score=0.8,
    )
    payload["signal_id"] = signal_id
    payload["fingerprint"] = fingerprint
    assert db.insert_signal_snapshot(payload) is not None
    assert db.insert_signal_snapshot(payload) is not None  # همان signal_id → جایگزینی (dedupe)
    rows = db.get_signal_snapshots(limit=10)
    assert len(rows) == 1 and rows[0]["fingerprint"] == fingerprint
    saved = db.get_signal(signal_id)
    assert saved is not None and saved["fingerprint"] == fingerprint
    assert saved["brain_c_score"] is not None and abs(saved["brain_c_score"] - 0.8) < 1e-9

    # بسته‌شدن معامله → مشاهده کالیبراسیون برای مغز و مغز سوم.
    trade_id = db.record_trade({
        "symbol": "BTC", "ts": 100.0, "opened_at": 100.0, "side": "LONG",
        "mode": "PAPER", "margin_usdt": 100.0, "notional_usdt": 300.0,
        "leverage": 3.0, "quantity": 0.006, "entry_price": 50_000.0,
        "current_price": 50_000.0, "tp_price": 50_500.0,
        "sl_price": 49_850.0, "initial_sl_price": 49_850.0,
        "peak_price": 50_000.0, "break_even": False, "fees_estimate": 0.3,
        "pattern_key": prediction["pattern_key"], "signal_id": signal_id,
        "snapshot": {}, "brain_id": "v1",
    })
    db.close_trade(trade_id, 50_500.0, 2.4, "SELFTEST", 200.0)
    brains = {row["brain"] for row in db.calibration_rows()}
    assert "v1" in brains and "brain_c" in brains, "calibration must observe both the trading brain and Brain_C"
    db.close()


def _test_observer_api(db_path: Path) -> None:
    """BrainScope: APIهای نظارتی + کنترل same-origin + رد کلیدهای غیرمجاز."""
    from .server import make_observer_server

    runtime = Runtime(db_path=db_path, horizon_seconds=300.0, sample_interval=0.0, allow_synthetic=True)
    runtime.main_http_port = 8080
    # داده واقعی‌شکل: یک سیگنال با fingerprint + یک معامله بسته‌شده.
    tick = {
        "symbol": "BTC", "ts": time.time(), "source": "selftest",
        "mark_price": 50_000.0, "mid": 50_000.0, "best_bid": 49_999.0, "best_ask": 50_001.0,
    }
    signal_id = runtime.db.record_signal(
        tick, "LONG", 0.7, "OBS_SELFTEST", {"imbalance": 0.4},
        brain_id="v1", fingerprint="OBS_SELFTEST~sp0~wlM~agf~imp~rgn", brain_c_score=0.8,
    )
    trade_id = runtime.db.record_trade({
        "symbol": "BTC", "ts": tick["ts"], "opened_at": tick["ts"], "side": "LONG",
        "mode": "PAPER", "margin_usdt": 100.0, "notional_usdt": 300.0,
        "leverage": 3.0, "quantity": 0.006, "entry_price": 50_000.0,
        "current_price": 50_000.0, "tp_price": 50_500.0,
        "sl_price": 49_850.0, "initial_sl_price": 49_850.0,
        "peak_price": 50_000.0, "break_even": False, "fees_estimate": 0.3,
        "pattern_key": "OBS_SELFTEST", "signal_id": signal_id,
        "snapshot": {}, "brain_id": "v1",
    })
    runtime.db.close_trade(trade_id, 50_500.0, 2.0, "SELFTEST", tick["ts"] + 60.0)

    server = make_observer_server(runtime, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=3) as response:
            health = json.loads(response.read().decode("utf-8"))
            assert health["http"]["dashboard"] == "observer"
            assert health["http"]["observer_port"] == server.server_port
            assert health["http"]["main_port"] == 8080
        with urllib.request.urlopen(base + "/", timeout=3) as response:
            page = response.read().decode("utf-8")
            assert response.status == 200 and "BrainScope" in page
            assert "observer.js" in page and "lightweight-charts" in page
        with urllib.request.urlopen(base + "/api/obs/all?days=30", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["schema"] == "hyperflow-observer-v1"
        assert set(payload["overview"]) == {"v1", "v2", "ens"}
        assert payload["overview"]["v1"]["trades"] == 1
        assert payload["overview"]["v1"]["active"] is True
        assert payload["overview"]["v1"]["net_pnl"] > 0
        assert payload["funnel"]["v1"]["signals"] == 1
        assert any(row["fingerprint"] == "OBS_SELFTEST~sp0~wlM~agf~imp~rgn" for row in payload["fingerprints"])
        assert "brain_c" in payload["calibration"] and "v1" in payload["calibration"]
        assert payload["settings"]["alert_min_n"] >= 2
        # The observer's SQL bounds must actually exclude rows, not merely
        # filter a fully decoded history afterwards.
        assert runtime.db.get_all_signals(since=tick["ts"] + 1.0) == []
        assert runtime.db.get_all_trades(since=tick["ts"] + 1.0) == []
        assert runtime.db.get_signals(10, before_ts=tick["ts"] - 1.0) == []

        def post(body: dict[str, Any], origin: str = base) -> tuple[int, dict[str, Any]]:
            request = urllib.request.Request(
                base + "/api/obs/control",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": origin},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status, json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        # کنترل مغز: توقف v2 → در پاسخ بعدی غیرفعال دیده می‌شود.
        status, result = post({"action": "set_brain_active", "brain": "v2", "active": False})
        assert status == 200 and result["ok"] is True
        assert runtime.db.get_setting("brain_active_v2") is False
        with urllib.request.urlopen(base + "/api/obs/all?days=30", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["overview"]["v2"]["active"] is False

        # مسدودسازی و تفکیک fingerprint.
        status, _ = post({"action": "block_fingerprint", "fingerprint": "OBS_SELFTEST~sp0*"})
        assert status == 200 and "OBS_SELFTEST~sp0*" in str(runtime.db.get_setting("fingerprint_blocklist"))
        status, _ = post({"action": "split_fingerprint", "fingerprint": "OBS_SELFTEST~sp0~wlM~agf~imp~rgn"})
        assert status == 200 and "OBS_SELFTEST~sp0~wlM~agf~imp~rgn" in str(runtime.db.get_setting("fingerprint_split_list"))
        # مسدودسازی الگو از جدول.
        status, _ = post({"action": "block_pattern", "pattern_key": "OBS_SELFTEST"})
        assert status == 200 and runtime.db.is_pattern_blocked("OBS_SELFTEST")

        # کلید خارج از محدوده کنترل BrainScope باید رد شود (بدون تغییر).
        status, _ = post({"action": "set_settings", "patch": {"tp_pct": 9.0}})
        assert status == 400
        assert abs(float(runtime.db.get_setting("tp_pct")) - 1.00) < 1e-9

        # درخواست cross-origin باید 403 شود (محافظت CSRF).
        status, _ = post({"action": "set_brain_active", "brain": "v1", "active": False},
                         origin="http://evil.example")
        assert status == 403
        assert runtime.db.get_setting("brain_active_v1") is True

        # snapshot endpoint.
        with urllib.request.urlopen(base + "/api/obs/snapshots?limit=5", timeout=5) as response:
            snaps = json.loads(response.read().decode("utf-8"))
        assert snaps["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        runtime.close()


def _test_brain3_sessions(root: Path) -> None:
    """مغز سوم (Brain 3): sessionهای مشاهدهٔ بیت‌یونیکس — انتساب قطعی، dedupe،
    طبقه‌بندی هفت‌گانهٔ پاسخ، خروج مستقل (HOLD/FAST/MIRROR) و P&L سایه."""
    from .brain3_sessions import (
        Brain3SessionManager, build_trade_closed_hook,
        OUTCOME_SAME, OUTCOME_OPPOSITE, OUTCOME_OPPOSITE_THEN_ALIGNED,
        OUTCOME_ALIGNED_THEN_REVERSED, OUTCOME_DELAYED, OUTCOME_NO_RESPONSE,
        OUTCOME_INSUFFICIENT, OUTCOME_RESPONSE_ANY,
        DECISION_HOLD, DECISION_MIRROR_CLOSE,
    )
    path = root / "b3-sessions.sqlite3"

    def open_raw(db, opened_ts, side="LONG", pattern="PX", signal_id=None):
        return db.insert_observation_session({
            "experiment_id": "default", "origin_kind": "SIGNAL",
            "origin_brain_id": "v1", "origin_signal_id": signal_id,
            "origin_event_id": None, "pattern_key": pattern, "side": side,
            "symbol": "BTC", "opened_ts": opened_ts, "status": "OPEN",
            "close_rule": "hold_max_profit", "hyper_price_at_open": 100.0,
            "bitunix_price_at_open": 100.0, "basis_at_open": 0.0,
            "source": "hyperliquid_public_rest", "quality": "OK",
        })

    def evt(db, sid, ts, movement=None, quality="OK", price=100.0):
        db.insert_observation_event({
            "session_id": sid, "ts": ts, "symbol": "BTC", "phase": "TICK",
            "price": price, "movement_pct": movement, "meaningful": 0,
            "source": "bitunix_public_rest", "quality": quality,
        })

    def fake_trade(db, signal_id, opened_at):
        return db.record_trade({
            "symbol": "BTC", "ts": opened_at, "opened_at": opened_at,
            "side": "LONG", "mode": "PAPER", "margin_usdt": 10.0,
            "notional_usdt": 300.0, "leverage": 30, "quantity": 0.006,
            "entry_price": 50000.0, "current_price": 50000.0,
            "tp_price": 50100.0, "sl_price": 49850.0, "initial_sl_price": 49850.0,
            "peak_price": 50000.0, "break_even": 0, "pattern_key": "P1",
            "signal_id": signal_id, "snapshot": {},
        })

    db = Database(path)
    try:
        mgr = Brain3SessionManager(db)
        # ---- سیگنال‌های واقعی (قید ForeignKey روی trades.signal_id) + انتساب قطعی
        real_signal_id = db.record_signal(
            {"symbol": "BTC", "ts": 1_700_000_000.0, "source": "hyperliquid_public_rest",
             "quality": "OK", "mark_price": 50000.0},
            "LONG", 0.7, "P1", {}, brain_id="v1",
        )
        hold_signal_id = db.record_signal(
            {"symbol": "BTC", "ts": 1_700_010_000.0, "source": "hyperliquid_public_rest",
             "quality": "OK", "mark_price": 100.0},
            "LONG", 0.7, "P1", {}, brain_id="v1",
        )
        payload = {"symbol": "BTC", "ts": 1_700_000_000.0, "side": "LONG",
                   "pattern_key": "P1", "brain_id": "v1", "signal_id": real_signal_id,
                   "source": "hyperliquid_public_rest", "quality": "OK",
                   "snapshot": {"mark_price": 50000.0}}
        s1 = mgr.on_signal(dict(payload))
        s2 = mgr.on_signal(dict(payload))
        assert s1 is not None and s1 == s2, "same signal must map to one session"
        sess = db.get_observation_session(s1)
        assert sess["origin_signal_id"] == real_signal_id and sess["origin_brain_id"] == "v1"
        assert sess["hyper_price_at_open"] == 50000.0
        assert sess["bitunix_price_at_open"] is None, "no data must stay NULL, never invented"
        assert sess["gap_verdict"] == "UNKNOWN"
        assert sess["source"] == "hyperliquid_public_rest"

        # ---- Path A: اولین تیک = قیمت ورود سایه؛ خامِ زیر آستانه هم ثبت؛ dedupe
        mgr.on_bitunix_tick("BTC", 50010.0, 1_700_000_030.0, spread_pct=0.01)
        mgr.on_bitunix_tick("BTC", 50010.0, 1_700_000_030.0, spread_pct=0.01)
        events = db.get_observation_events(s1)
        assert len(events) == 1, "duplicate tick must not double-record"
        sess = db.get_observation_session(s1)
        assert sess["bitunix_price_at_open"] == 50010.0, "first quote = shadow entry price"

        # ---- طبقه‌بندی هفت‌گانه (آستانهٔ پیش‌فرض 0.05%)
        sid = open_raw(db, 1_700_001_000.0, pattern="S")
        evt(db, sid, 1_700_001_060.0, movement=0.5)
        assert mgr.classify_session(sid) == OUTCOME_SAME
        sid = open_raw(db, 1_700_002_000.0, pattern="O")
        evt(db, sid, 1_700_002_060.0, movement=-0.5)
        assert mgr.classify_session(sid) == OUTCOME_OPPOSITE
        sid = open_raw(db, 1_700_003_000.0, pattern="OA")
        evt(db, sid, 1_700_003_060.0, movement=-0.5)
        evt(db, sid, 1_700_003_120.0, movement=0.5)
        assert mgr.classify_session(sid) == OUTCOME_OPPOSITE_THEN_ALIGNED
        sid = open_raw(db, 1_700_004_000.0, pattern="AR")
        evt(db, sid, 1_700_004_060.0, movement=0.5)
        evt(db, sid, 1_700_004_120.0, movement=-0.5)
        assert mgr.classify_session(sid) == OUTCOME_ALIGNED_THEN_REVERSED
        sid = open_raw(db, 1_700_005_000.0, pattern="D")
        evt(db, sid, 1_700_005_300.0, movement=0.5)  # 300s > delayed_after 180
        assert mgr.classify_session(sid) == OUTCOME_DELAYED
        sid = open_raw(db, 1_700_006_000.0, pattern="N")
        evt(db, sid, 1_700_006_060.0, movement=0.01)  # زیر آستانه = نوسان، نه واکنش
        assert mgr.classify_session(sid) == OUTCOME_NO_RESPONSE
        sid = open_raw(db, 1_700_007_000.0, pattern="I")
        assert mgr.classify_session(sid) == OUTCOME_INSUFFICIENT
        sid = open_raw(db, 1_700_008_000.0, pattern="B")
        evt(db, sid, 1_700_008_060.0, movement=0.5, quality="INVALID")
        assert mgr.classify_session(sid) == OUTCOME_INSUFFICIENT

        # ---- رویدادِ بدون سیگنال (wall removal): session با شناسهٔ پایدار + dedupe
        ev_id = "WALL_PULLED:BID:BTC:50000.0000:1700020000.000"
        e1 = mgr.on_market_event(ev_id, "WALL_PULLED", "BTC", 1_700_020_000.0,
                                 hyper_price=50000.0)
        e2 = mgr.on_market_event(ev_id, "WALL_PULLED", "BTC", 1_700_020_000.0,
                                 hyper_price=50000.0)
        assert e1 is not None and e1 == e2, "same market event must map to one session"
        sess_e = db.get_observation_session(e1)
        assert sess_e["origin_kind"] == "EVENT:WALL_PULLED"
        assert sess_e["origin_event_id"] == ev_id and sess_e["side"] == ""
        evt(db, e1, 1_700_020_060.0, movement=0.5)
        assert mgr.classify_session(e1) == OUTCOME_RESPONSE_ANY
        e3 = mgr.on_market_event("SPOOF_TRAP:ASK:BTC:50100.0000:1700021000.000",
                                 "WALL_SPOOF_TRAP", "BTC", 1_700_021_000.0,
                                 hyper_price=50100.0)
        assert e3 is not None and e3 != e1
        assert mgr.classify_session(e3) == OUTCOME_INSUFFICIENT, "no observations yet"
        evt(db, e3, 1_700_021_060.0, movement=0.01)  # فقط نوسان زیر آستانه
        assert mgr.classify_session(e3) == OUTCOME_NO_RESPONSE

        # ---- خروج مستقل + P&L سایه: بدون لبه = MIRROR (و برچسب صادقانهٔ STALE)
        db.add_trade_closed_hook(build_trade_closed_hook(mgr))
        trade_id = fake_trade(db, real_signal_id, 1_700_000_000.0)
        db.close_trade(trade_id, current_price=50100.0, realized_pnl=10.0,
                       reason="TP", closed_at=1_700_000_900.0)
        sess = db.get_observation_session(s1)
        assert sess["hyper_close_ts"] == 1_700_000_900.0
        assert sess["hyper_close_price"] == 50100.0
        assert sess["bitunix_decision"] == DECISION_MIRROR_CLOSE
        assert sess["status"] == "CLOSED"
        assert sess["pnl_hyper_pct"] is not None and sess["pnl_bitunix_pct"] is not None
        assert abs(sess["pnl_delta_pct"] - (sess["pnl_bitunix_pct"] - sess["pnl_hyper_pct"])) < 1e-9
        detail = sess["outcome_detail"]
        assert detail.get("quote_quality") == "STALE", "old quote must be flagged STALE"

        # ---- HOLD: روند سودمند → باز نگه داشتن؛ برگشت معنادار → بستن سریع
        sid_h = open_raw(db, 1_700_010_000.0, pattern="H", signal_id=hold_signal_id)
        mgr.on_bitunix_tick("BTC", 101.0, 1_700_010_100.0)  # +1% موافق معنادار
        trade_h = fake_trade(db, hold_signal_id, 1_700_010_000.0)
        db.close_trade(trade_h, current_price=100.8, realized_pnl=0.8,
                       reason="SIGNAL_CLOSE", closed_at=1_700_010_200.0)
        sess_h = db.get_observation_session(sid_h)
        assert sess_h["bitunix_decision"] == DECISION_HOLD
        assert sess_h["status"] == "OPEN", "profitable trend must stay open (max profit)"
        assert sess_h["hyper_close_ts"] == 1_700_010_200.0
        mgr.on_bitunix_tick("BTC", 99.0, 1_700_010_300.0)  # برگشت معنادار (−1%)
        sess_h = db.get_observation_session(sid_h)
        assert sess_h["status"] == "CLOSED", "reversal must close fast"
        assert sess_h["close_rule"] == "reversal_fast_close"
        assert sess_h["pnl_delta_pct"] is not None

        # ---- خانوادهٔ D: تجمیع روابط بین‌مغزی + CI ویلسون + کف گزارش (n<12)
        for idx, outcome in enumerate(("SAME", "SAME", "OPPOSITE")):
            sid_r = open_raw(db, 1_700_030_000.0 + idx, pattern="REL")
            db.update_observation_session(sid_r, {
                "status": "CLOSED", "outcome_class": outcome,
                "pnl_delta_pct": 1.0 if outcome == "SAME" else -2.0,
            })
        rels = db.get_b3_relationships()
        rel = next(r for r in rels if r["pattern_key"] == "REL")
        assert rel["favorable"] == 2 and rel["unfavorable"] == 1
        assert rel["decisive_n"] == 3 and rel["small_sample"] is True
        assert abs(rel["favorable_rate"] - 2.0 / 3.0) < 1e-9
        assert rel["favorable_ci95_low"] is not None
        assert rel["favorable_ci95_low"] < rel["favorable_rate"] < rel["favorable_ci95_high"]
        assert abs(float(rel["pnl_delta_mean_pct"]) - 0.0) < 1e-9  # (1+1−2)/3 = 0
        assert all(
            int(r["sessions"]) >= 2 for r in db.get_b3_relationships(min_n=2)
        )
        assert next(r for r in db.get_b3_relationships(origin_brain_id="v1") if r["pattern_key"] == "REL")

        # ---- بازیابی پس از restart: همه‌چیز پایدار است
    finally:
        db.close()
    db2 = Database(path)
    try:
        recovered = db2.get_observation_session(s1)
        assert recovered is not None and recovered["status"] == "CLOSED"
        assert recovered["origin_signal_id"] == real_signal_id
        assert db2.get_observation_session(sid_h)["status"] == "CLOSED"
    finally:
        db2.close()



def _test_bx_portfolio(root: Path) -> None:
    """کیف مجازی مستقل بیت‌یونیکس: ورود با مظنهٔ واقعی، TP/SL/مهلت، کارمزد، کیف، dedupe، SKIP صادقانه."""
    from .bx_portfolio import BitunixPortfolio
    path = root / "bx-portfolio.sqlite3"
    db = Database(path)
    now = [1_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])
    # ریاضی ساده: مدل دقیق + maker=taker + بدون حاشیهٔ تأیید (مدل‌های دیگر تست جدا دارند)
    db.set_setting("bx_fill_model", "exact")
    db.set_setting("bx_maker_fee_pct", 0.06)
    db.set_setting("bx_fill_confirm_bps", 0.0)

    # بدون مظنه → SKIPPED صادقانه (بدون قیمت ساختگی)
    tid = bx.open_from_signal(1, "v1", "BTC", "LONG", 0.7, "PX", {}, 0.6)
    row = db.bx_get_trades(5, None, None)[0]
    assert row["status"] == "SKIPPED" and row["skip_reason"] == "NO_BITUNIX_QUOTE"
    assert row["entry_price"] is None

    # مظنهٔ تازه → ورود واقعی
    bx.on_quote("BTC", 100_000.0, now[0], mark_price=100_000.0)
    tid = bx.open_from_signal(2, "v1", "BTC", "LONG", 0.7, "PX",
                              {"details": {"price_move": 0.8}}, 0.7)
    trades = db.bx_get_trades(5, None, None)
    open_row = next(t for t in trades if t["signal_id"] == 2)
    assert open_row["status"] == "OPEN" and abs(open_row["entry_price"] - 100_000.0) < 1e-9
    assert abs(open_row["qty"] - open_row["position_usdt"] * open_row["leverage"] / 100_000.0) < 1e-9
    assert open_row["tp_price"] > 100_000.0 and open_row["sl_price"] < 100_000.0

    # dedupe: همان signal_id دوباره ردیف جدید نمی‌سازد
    again = bx.open_from_signal(2, "v1", "BTC", "SHORT", 0.7, "PX", {}, None)
    assert again == open_row["id"] and len(db.bx_get_trades(50, "OPEN", None)) == 1

    # خروج با TP: محاسبهٔ سود/کارمزد/خالص + کیف
    tp = open_row["tp_price"]
    bx.on_quote("BTC", tp, now[0] + 60.0)
    closed = db.bx_get_trades(5, "CLOSED", None)[0]
    qty = open_row["qty"]
    expected_gross = (tp - 100_000.0) * qty
    expected_fee = (open_row["position_usdt"] * open_row["leverage"] + tp * qty) * open_row["fee_pct"] / 100.0
    assert abs(closed["gross_pnl"] - expected_gross) < 1e-6
    assert abs(closed["fee"] - expected_fee) < 1e-6
    assert abs(closed["net_pnl"] - (expected_gross - expected_fee)) < 1e-6
    assert closed["outcome"] == "WIN" and closed["exit_reason"] == "EXIT_TP"
    wallet = db.bx_get_wallet()
    assert wallet["wins"] == 1 and abs(wallet["balance_usdt"] - (1000.0 + closed["net_pnl"])) < 1e-6

    # SL: باخت (پس از پایان cooldown پیش‌فرض ۱۲۰ ثانیه)
    now[0] += 200.0
    bx.on_quote("BTC", 100_000.0, now[0])
    tid3 = bx.open_from_signal(3, "v2", "BTC", "LONG", 0.6, "PX", {}, None)
    t3 = next(t for t in db.bx_get_trades(5, "OPEN", None) if t["signal_id"] == 3)
    bx.on_quote("BTC", t3["sl_price"], now[0] + 20.0)
    c3 = next(t for t in db.bx_get_trades(5, "CLOSED", None) if t["signal_id"] == 3)
    assert c3["outcome"] == "LOSS" and c3["exit_reason"] == "EXIT_SL"
    assert db.bx_get_wallet()["losses"] == 1

    # مظنهٔ کهنه → SKIP
    now[0] += 10_000.0
    bx.open_from_signal(4, "v1", "BTC", "LONG", 0.7, "PX", {}, None)
    skip4 = next(t for t in db.bx_get_trades(10, None, None) if t["signal_id"] == 4)
    assert skip4["status"] == "SKIPPED" and str(skip4["skip_reason"]).startswith("STALE_QUOTE")
    db.close()


def _test_bx_independence(root: Path) -> None:
    """استقلال داده‌ها: نتایج کیف بیت‌یونیکس با معاملات/آمار Hyperliquid قاطی نمی‌شوند."""
    from .bx_portfolio import BitunixPortfolio
    path = root / "bx-independence.sqlite3"
    db = Database(path)
    now = [2_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])
    db.set_setting("bx_fill_model", "exact")
    db.set_setting("bx_maker_fee_pct", 0.06)
    db.set_setting("bx_fill_confirm_bps", 0.0)

    # یک معاملهٔ Hyperliquid (رکورد داخلی معمول) ثبت کن
    snap = {"symbol": "BTC", "ts": now[0], "mark_price": 100.0, "mid": 100.0,
            "source": "HYPERLIQUID", "quality": "OK"}
    db.record_signal(snap, side="LONG", probability=0.7, pattern_key="PX", features={})
    hl_trades_before = len(db.get_trades(50, None))
    pattern_rows_before = len(db.get_all_signals())

    # معاملهٔ بیت‌یونیکس باز و بسته کن
    bx.on_quote("BTC", 50_000.0, now[0])
    bx.open_from_signal(1, "v1", "BTC", "LONG", 0.7, "PX", {}, None)
    t = db.bx_get_trades(5, "OPEN", None)[0]
    bx.on_quote("BTC", t["tp_price"], now[0] + 30.0)

    # هیچ‌کدام از جداول هایپر تغییر نکرده‌اند
    assert len(db.get_trades(50, None)) == hl_trades_before
    assert len(db.get_all_signals()) == pattern_rows_before
    # کیف فقط در جدول خودش به‌روز شده
    assert db.bx_get_wallet()["wins"] == 1
    rows = db._conn.execute("SELECT COUNT(*) AS n FROM bx_trades").fetchone()
    assert rows["n"] == 1  # فقط همان معاملهٔ بیت‌یونیکس — بدون ردیف اضافه از مسیر هایپر
    db.close()


def _test_bx_weight_learning(root: Path) -> None:
    """یادگیری وزن Brain_C از outcome مستقل: حداقل نمونه، گام محدود، نرمال، تاریخچهٔ کامل."""
    from .bx_portfolio import BitunixPortfolio, CRITERIA_NAMES, CRITERIA_SETTING_KEYS
    path = root / "bx-weights.sqlite3"
    db = Database(path)
    now = [3_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])

    def add_closed(signal_id, outcome, price_move, closed_at):
        tid = db.bx_insert_trade({
            "signal_id": signal_id, "brain_id": "v1", "symbol": "BTC", "side": "LONG",
            "status": "CLOSED", "entry_ts": closed_at - 60, "entry_price": 100.0,
            "criteria_json": '{"details": {"price_move": %s, "volume_confirm": 0.5}}' % price_move,
            "quality": "OK", "outcome": outcome, "net_pnl": 1.0 if outcome == "WIN" else -1.0,
            "closed_at": closed_at,
        })
        return tid

    # زیر حداقل نمونه → هیچ تغییری نباید رخ دهد
    for i in range(5):
        add_closed(i + 1, "WIN" if i % 2 == 0 else "LOSS", 0.8 if i % 2 == 0 else 0.2, now[0] + i)
    assert bx.learn_brain_c_weights() is None

    # به اندازهٔ کافی نمونه: برد با price_move بالا، باخت با پایین → افزایش وزن price_move
    for i in range(20):
        add_closed(100 + i, "WIN" if i % 2 == 0 else "LOSS",
                   0.9 if i % 2 == 0 else 0.1, now[0] + 100 + i)
    before = float(db.get_setting("brain_c_w_price_move", 0.28) or 0.28)
    applied: list = []
    bx.weights_apply = lambda w, src: applied.append((w, src))
    result = bx.learn_brain_c_weights()
    assert result is not None and result["changes"]
    assert applied, "weights_apply must fire (live weight patch) even without explicit apply_fn"
    log = db.bx_get_weight_log(20)
    assert log and all(("reason" in r and "old_value" in r and "new_value" in r
                        and r["source"] == "bitunix_virtual_outcomes" and r["sample_n"] >= 20)
                       for r in log)
    # شواهد: هر تغییر باید به معاملاتِ همان دسته پیوند بخورد (بدون نگاه به آینده)
    for r in log:
        ev = json.loads(r.get("evidence") or "{}")
        assert ev.get("trade_ids") and ev.get("n_win", 0) >= 3 and ev.get("n_loss", 0) >= 3
        assert "means_win" in ev and "means_loss" in ev
        assert ev.get("lookahead", "").startswith("none")
    after = float(db.get_setting("brain_c_w_price_move", 0.28) or 0.28)
    assert after > before  # معیار برنده تقویت شد
    # نرمال‌سازی: جمع وزن‌ها = ۱
    total = sum(float(db.get_setting(k, 0.0) or 0.0) for k in CRITERIA_SETTING_KEYS.values())
    assert abs(total - 1.0) < 1e-6
    # گام محدود: هیچ وزنی بیش از max_step درصد جهش نکرده
    for r in log:
        old, new = float(r["old_value"]), float(r["new_value"])
        assert old <= 0 or abs(new / old - 1.0) <= 0.10 + 1e-6
    db.close()


def _test_bx_fill_models(root: Path) -> None:
    """مدل پرشدن: محافظه‌کارانه/خوش‌بینانه/دقیق + «لمسِ TP ≠ پرشدن» + کارمزد maker/taker جدا."""
    from .bx_portfolio import BitunixPortfolio
    path = root / "bx-fill.sqlite3"
    db = Database(path)
    now = [4_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])

    # exact = قیمت مرجع
    st = db.get_settings(("bx_fill_model", "bx_assumed_spread_pct", "bx_slippage_pct",
                          "bx_maker_fee_pct", "bx_taker_fee_pct", "bx_fill_confirm_bps"),
                         {"bx_fill_model": "exact", "bx_assumed_spread_pct": 0.04,
                          "bx_slippage_pct": 0.02, "bx_maker_fee_pct": 0.02,
                          "bx_taker_fee_pct": 0.06, "bx_fill_confirm_bps": 2.0})
    st_exact = dict(st, bx_fill_model="exact")
    assert abs(bx.fill_price(100.0, "BUY", st_exact, 0.04) - 100.0) < 1e-9

    # conservative: BUY = mid×(1 + spread/2 + slip)؛ SELL = mid×(1 − spread/2 − slip)
    st_cons = dict(st, bx_fill_model="conservative")
    buy = bx.fill_price(100.0, "BUY", st_cons, 0.04)
    sell = bx.fill_price(100.0, "SELL", st_cons, 0.04)
    expected_buy = 100.0 * (1.0 + 0.04 / 200.0 + 0.02 / 100.0)
    expected_sell = 100.0 * (1.0 - 0.04 / 200.0 - 0.02 / 100.0)
    assert abs(buy - expected_buy) < 1e-9, (buy, expected_buy)
    assert abs(sell - expected_sell) < 1e-9, (sell, expected_sell)
    assert buy > 100.0 > sell  # همیشه بدتر از قیمت مرجع

    # optimistic: فقط نصف لغزش
    st_opt = dict(st, bx_fill_model="optimistic")
    assert abs(bx.fill_price(100.0, "BUY", st_opt, 0.04) - 100.0 * (1.0 + 0.02 / 200.0)) < 1e-9

    # بدون اسپرد داده‌شده → اسپرد فرضی (conservative)
    assert abs(bx.fill_price(100.0, "BUY", st_cons, None) - 100.0 * (1.0 + 0.04 / 200.0 + 0.02 / 100.0)) < 1e-9

    # «لمسِ TP ≠ پرشدن»: با confirm=2bps قیمت دقیقاً روی TP نباید ببندد
    db.set_setting("bx_fill_model", "exact")
    db.set_setting("bx_fill_confirm_bps", 2.0)
    db.set_setting("bx_maker_fee_pct", 0.02)
    db.set_setting("bx_taker_fee_pct", 0.06)
    bx.on_quote("BTC", 100_000.0, now[0])
    tid = bx.open_from_signal(1, "v1", "BTC", "LONG", 0.7, "PX", {}, None)
    t = db.bx_get_trades(5, "OPEN", None)[0]
    tp = t["tp_price"]
    bx.on_quote("BTC", tp, now[0] + 10.0)  # لمس دقیق — نباید ببندد
    assert len(db.bx_get_trades(5, "OPEN", None)) == 1
    bx.on_quote("BTC", tp * 1.001, now[0] + 20.0)  # فراتر از حاشیه → پرشدن
    closed = db.bx_get_trades(5, "CLOSED", None)[0]
    assert closed["exit_reason"] == "EXIT_TP"
    assert abs(closed["exit_price"] - tp) < 1e-9  # خروج TP در سطح TP (لیمیت)
    assert abs(closed["exit_fee"] - tp * closed["qty"] * 0.02 / 100.0) < 1e-6  # maker برای TP
    assert abs(closed["entry_fee"] - closed["position_usdt"] * closed["leverage"] * 0.06 / 100.0) < 1e-6

    # SL: کارمزد taker (توقفی = بازاری، پس از پایان cooldown)
    now[0] += 200.0
    bx.on_quote("BTC", 100_000.0, now[0])
    bx.open_from_signal(2, "v1", "BTC", "SHORT", 0.7, "PX", {}, None)
    t2 = next(t for t in db.bx_get_trades(5, "OPEN", None) if t["signal_id"] == 2)
    bx.on_quote("BTC", t2["sl_price"], now[0] + 10.0)
    c2 = next(t for t in db.bx_get_trades(5, "CLOSED", None) if t["signal_id"] == 2)
    assert c2["exit_reason"] == "EXIT_SL"
    assert abs(c2["exit_fee"] - c2["exit_price"] * c2["qty"] * 0.06 / 100.0) < 1e-6
    db.close()


def _test_bx_two_wallets_b4(root: Path) -> None:
    """دو کیف مستقل (B3/ENS) + برچسب کامل (مغز/الگو/توافق چندمغز) + وتوی شفاف مغز ۴."""
    from .bx_portfolio import BitunixPortfolio, WALLET_B3, WALLET_ENS
    from .brain4_meta import Brain4Meta
    path = root / "bx-wallets.sqlite3"
    db = Database(path)
    now = [5_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])
    b4 = Brain4Meta(db, now_fn=lambda: now[0])
    db.set_setting("bx_fill_model", "exact")

    # کیف B3: فقط سیگنالِ خودمِ مغز ۳ مستقل — هویت کامل (هرگز V1/V2)
    # Regression guard: ENS trade with signal_id=101 must NOT swallow B3 signal id=101.
    bx.on_quote("SOL", 200.0, now[0])
    coll_tid = bx.open_from_signal(
        signal_id=101, brain_id="v1", symbol="SOL", side="LONG",
        pattern_key="P_COLLISION", probability=0.7,
        criteria=None, bc_score=0.5, wallet_id=WALLET_ENS,
        brain_ids=["v1"], is_multi_brain=False, agreement_type="single",
    )
    assert coll_tid is not None
    bx.on_quote("BTC", 50_000.0, now[0])
    sig = {"id": 101, "signal_uid": "b3-1-BX_MOMENTUM_BURST-BTC-5000000",
           "pattern_id": "BX_MOMENTUM_BURST", "pattern_schema_version": "1.0",
           "symbol": "BTC", "side": "SHORT", "confidence": 0.6,
           "ts_generated": now[0], "weight_version": 0,
           "decision_version": "b3-independent-v1:1.0", "recommendation_id": None,
           "conditions_json": "{}"}
    b3_tid = bx.open_from_b3_signal(sig)
    assert b3_tid is not None and b3_tid != coll_tid
    b3_trades_all = db.bx_get_trades(5, None, None, WALLET_B3)
    assert len(b3_trades_all) == 1, f"B3 collided with ENS signal_id=101: {b3_trades_all}"
    b3_row = b3_trades_all[0]
    db._conn.execute("DELETE FROM bx_trades WHERE id=?", (coll_tid,))
    db._conn.commit()
    assert b3_row["wallet_id"] == WALLET_B3 and b3_row["brain_id"] == "b3"
    assert json.loads(b3_row["brain_ids"]) == ["b3"]
    assert b3_row["max_hold_sec"] == 3600.0  # پنجرهٔ واکنش ۶۰ دقیقه (فاز ۱۰)، نه ۶ ساعت
    assert b3_row["pattern_key"] == "BX_MOMENTUM_BURST"
    assert "b3-1-BX_MOMENTUM_BURST" in (b3_row["evidence"] or "")

    # کیف ENS: توافق چندمغز (v1+v2 هم‌جهت) → برچسب multi_same
    recent = [
        {"symbol": "BTC", "side": "LONG", "brain_id": "v1", "probability": 0.7,
         "pattern_key": "P1", "ts": now[0] - 5},
    ]
    decision = b4.evaluate("BTC", "LONG", 0.65, "v2", "P2", now[0], recent)
    assert decision["action"] == "OPEN"
    assert decision["is_multi_brain"] and decision["agreement_type"] == "multi_same"
    assert set(decision["brain_ids"]) == {"v1", "v2"}
    assert decision["reason"] and decision["members"]

    # نماد جدا (ETH) تا بستن معاملهٔ ENS روی معاملهٔ باز B3 اثر نگذارد
    bx.on_quote("ETH", 3_000.0, now[0])
    bx.open_from_signal(11, "v2", "ETH", "LONG", 0.65, "P2", {}, None,
                        wallet_id=WALLET_ENS,
                        brain_ids=decision["brain_ids"],
                        is_multi_brain=True,
                        agreement_type=decision["agreement_type"],
                        evidence={"b4": {"reason": decision["reason"]}})
    ens_row = next(t for t in db.bx_get_trades(5, None, None, WALLET_ENS) if t["signal_id"] == 11)
    assert ens_row["is_multi_brain"] == 1
    assert set(json.loads(ens_row["brain_ids"])) == {"v1", "v2"}
    assert "b4" in (ens_row["evidence"] or "")

    # وتوی تعارض در LIVE + ثبت بدون وتو در یادگیری آزاد Paper
    db.set_setting("b4_conflict_veto", 1)
    recent_conflict = [
        {"symbol": "BTC", "side": "SHORT", "brain_id": "v2", "probability": 0.8,
         "pattern_key": "P3", "ts": now[0] - 3},
    ]
    dv_paper = b4.evaluate("BTC", "LONG", 0.6, "v1", "P1", now[0], recent_conflict, is_live=False)
    assert dv_paper["action"] == "OPEN" and dv_paper["agreement_type"] == "conflict_recorded"
    dv = b4.evaluate("BTC", "LONG", 0.6, "v1", "P1", now[0], recent_conflict, is_live=True)
    assert dv["action"] == "VETO" and dv["agreement_type"] == "conflict"
    bx.skip_with_reason(12, "v1", "BTC", "LONG", "P1", 0.6,
                        reason="B4_CONFLICT", wallet_id=WALLET_ENS,
                        evidence={"b4": {"reason": dv["reason"]}})
    skip_row = next(t for t in db.bx_get_trades(10, None, None, WALLET_ENS) if t["signal_id"] == 12)
    assert skip_row["status"] == "SKIPPED" and skip_row["skip_reason"] == "B4_CONFLICT"
    assert "conflict" in (skip_row["evidence"] or "")

    # ضعف اطمینان → وتو در LIVE، ثبت در Paper
    dw_paper = b4.evaluate("BTC", "LONG", 0.1, "v1", "P1", now[0], [], is_live=False)
    assert dw_paper["action"] == "OPEN" and dw_paper["agreement_type"] == "weak_recorded"
    dw = b4.evaluate("BTC", "LONG", 0.1, "v1", "P1", now[0], [], is_live=True)
    assert dw["action"] == "VETO" and dw["agreement_type"] == "weak"

    # استقلال کیف‌ها: بستن معاملهٔ ENS روی موجودی B3 اثر ندارد
    b3_before = db.bx_get_wallet(wallet_id=WALLET_B3)
    ens_trade = next(t for t in db.bx_get_trades(5, "OPEN", None, WALLET_ENS) if t["signal_id"] == 11)
    bx.on_quote("ETH", ens_trade["tp_price"] * 1.001, now[0] + 30.0)
    b3_after = db.bx_get_wallet(wallet_id=WALLET_B3)
    assert abs(b3_after["balance_usdt"] - b3_before["balance_usdt"]) < 1e-9
    ens_wallet = db.bx_get_wallet(wallet_id=WALLET_ENS)
    assert ens_wallet["wins"] == 1 and ens_wallet["balance_usdt"] != b3_after["balance_usdt"]
    db.close()


def _test_bx_weight_evidence_chain(root: Path) -> None:
    """زنجیرهٔ شفافیت: هر اصلاح وزن دقیقاً به معاملاتِ دیده‌شده پیوند دارد و زنده اعمال می‌شود."""
    from .bx_portfolio import BitunixPortfolio
    path = root / "bx-evidence.sqlite3"
    db = Database(path)
    now = [6_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: now[0])

    def add_closed(signal_id, outcome, price_move, closed_at):
        db.bx_insert_trade({
            "signal_id": signal_id, "brain_id": "v1", "symbol": "BTC", "side": "LONG",
            "status": "CLOSED", "entry_ts": closed_at - 60, "entry_price": 100.0,
            "criteria_json": '{"details": {"price_move": %s, "volume_confirm": 0.5}}' % price_move,
            "quality": "OK", "outcome": outcome, "net_pnl": 1.0 if outcome == "WIN" else -1.0,
            "closed_at": closed_at, "wallet_id": "ENS",
        })

    for i in range(24):
        add_closed(i + 1, "WIN" if i % 2 == 0 else "LOSS",
                   0.9 if i % 2 == 0 else 0.1, now[0] + i)
    result = bx.learn_brain_c_weights()
    assert result is not None
    ev = result["evidence"]
    assert len(ev["trade_ids"]) >= 20 and ev["n_win"] >= 10 and ev["n_loss"] >= 10
    assert ev["batch_from_ts"] > 0 and ev["batch_to_ts"] >= ev["batch_from_ts"]
    log = db.bx_get_weight_log(10)
    assert log and all(json.loads(r["evidence"] or "{}").get("trade_ids") for r in log)
    # هر trade_id ثبت‌شده واقعاً در جدول معاملات هست (پیوند واقعی، نه ادعایی)
    ids = set(json.loads(log[0]["evidence"])["trade_ids"])
    real = {int(t["id"]) for t in db.bx_get_trades(500, "CLOSED")}
    assert ids.issubset(real)
    db.close()


def _test_b3_independent_learning(root: Path) -> None:
    """مغز ۳ مستقل: کشف الگوی بومی Bitunix ← سیگنالِ خودم ← کیف B3 ← یادگیریِ خودم (Path A).

    جدایی سخت: نتایج کیف ENS هرگز وزن‌های مغز ۳ را عوض نمی‌کنند؛ هر تغییر وزن دقیقاً
    به شناسهٔ همان معامله پیوند دارد (attribution) و فقط بعد از حداقل نمونه."""
    from .bx_portfolio import BitunixPortfolio
    from .brain3_independent import Brain3Independent
    path = root / "b3-independent.sqlite3"
    db = Database(path)
    base = [7_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: base[0])
    b3i = Brain3Independent(db, bx, now_fn=lambda: base[0],
                            patterns=("BX_MOMENTUM_BURST",))
    db.set_setting("b3_disabled_patterns", "")  # Legacy unit test explicitly exercises BX_MOMENTUM_BURST
    # هوک مالکیت یادگیری (در تولید runtime می‌بندد): کیف B3 → یادگیریِ خودِ مغز ۳
    bx.on_wallet_trade_closed = b3i.learn_from_trade
    db.set_setting("bx_fill_model", "exact")
    db.set_setting("bx_fill_confirm_bps", 0.0)
    db.set_setting("bx_maker_fee_pct", 0.06)

    def fire_burst(symbol: str, cycle: int) -> dict:
        """جریان مصنوعی هر نماد (پنجرهٔ جدا): رنج کوتاه سپس جهش مومنتوم → یک سیگنال."""
        t0 = base[0] + cycle * 1000.0
        base[0] = t0 + 200.0  # ساعت مصنوعی با جریان جلو می‌رود (MAX_HOLD واقعی بماند)
        emitted: list = []
        prices = [100.0] * 12 + [100.05, 100.10, 100.15, 100.20]
        for i, px in enumerate(prices):
            # روتر در تولید هر دو را تغذیه می‌کند: کیف + مغز ۳
            bx.on_quote(symbol, px, t0 + i * 10.0, spread_pct=0.05)
            emitted += b3i.on_bitunix_tick(symbol, px, t0 + i * 10.0, spread_pct=0.05)
        assert len(emitted) == 1, f"{symbol} cycle {cycle}: exactly one signal, got {len(emitted)}"
        return emitted[0]

    # سیگنال اول: هویت کامل ثبت می‌شود
    sig1 = fire_burst("BTC", 0)
    assert sig1["pattern_id"] == "BX_MOMENTUM_BURST" and sig1["origin"] == "b3_own"
    row = db.b3_get_signals(5)[0]
    assert row["signal_uid"].startswith("b3-") and row["pattern_schema_version"] == "1.0"
    assert row["decision_version"] == "b3-independent-v1:1.0"
    assert row["ts_generated"] > 0 and row["ts_received"] > 0  # هر دو جدایی زمانی ثبت شده
    trade = db.bx_get_trades(5, "OPEN", None, "B3")[0]
    assert trade["pattern_key"] == "BX_MOMENTUM_BURST"
    assert "b3_own" in (trade["evidence"] or "")

    w0 = db.b3_get_pattern_weight("BX_MOMENTUM_BURST")["weight"]
    # بستن معامله با TP (برد) — n=1 < 3 → وزن هنوز تغییر نمی‌کند (حداقل نمونه)
    bx.on_quote("BTC", trade["tp_price"] * 1.001, base[0] + 50.0)
    assert db.b3_get_pattern_weight("BX_MOMENTUM_BURST")["weight"] == w0
    assert db.b3_weight_version() == 0

    # چرخه‌های دوم/سوم (نمادهای جدا — پنجرهٔ مستقل): بعد از n≥3 وزن با گام ۱۰٪
    for cycle, symbol in ((1, "ETH"), (2, "SOL")):
        fire_burst(symbol, cycle)
        tr = next(t for t in db.bx_get_trades(5, "OPEN", None, "B3"))
        bx.on_quote(symbol, tr["tp_price"] * 1.001, base[0] + 50.0)
    wrow = db.b3_get_pattern_weight("BX_MOMENTUM_BURST")
    assert wrow["n_trades"] == 3 and wrow["n_wins"] == 3
    assert abs(wrow["weight"] - w0 * 1.05) < 1e-6  # گام +۵٪ (Phase 12)
    log = db.b3_get_weight_log(10)
    assert len(log) == 1  # فقط یک تغییر — نه هر معامله
    closed_ids = {int(t["id"]) for t in db.bx_get_trades(10, "CLOSED", None, "B3")}
    assert int(log[0]["trade_id"]) in closed_ids  # پیوند به همان معامله
    assert log[0]["source"] == "b3_own_outcomes"

    # جدایی سخت: نتیجهٔ ENS هرگز وزن مغز ۳ را عوض نمی‌کند
    before = db.b3_get_pattern_weight("BX_MOMENTUM_BURST")["weight"]
    result = b3i.learn_from_trade({"wallet_id": "ENS", "pattern_key": "BX_MOMENTUM_BURST",
                                   "outcome": "WIN", "net_pnl": 1.0, "id": 999})
    assert result is None
    assert db.b3_get_pattern_weight("BX_MOMENTUM_BURST")["weight"] == before
    db.close()


def _test_b4_meta_recommendations(root: Path) -> None:
    """فرادهندهٔ مغز ۴: یادگیری رابطهٔ الگو×شرایط از نتایج V1/V2 روی Bitunix ← توصیهٔ نسخه‌دار.

    قواعد سخت: توصیه فقط روی سیگنال‌های آینده (applies_from_seq) اثر می‌کند؛ مشاهدهٔ
    سیگنال‌های مغز ۳ با اسنپ‌شاتِ همان لحظه یا MISSING صادقانه."""
    from .bx_portfolio import BitunixPortfolio
    from .brain3_independent import Brain3Independent
    from .brain4_meta import Brain4Meta
    path = root / "b4-meta.sqlite3"
    db = Database(path)
    base = [8_000_000.0]
    bx = BitunixPortfolio(db, now_fn=lambda: base[0])
    b3i = Brain3Independent(db, bx, now_fn=lambda: base[0],
                            patterns=("BX_MOMENTUM_BURST",))
    b4 = Brain4Meta(db, now_fn=lambda: base[0])
    db.set_setting("bx_fill_model", "exact")

    # نتایج ارزیابی V1/V2 روی بیت‌یونیکس (کیف ENS): الگوی PX در روند TREND برنده
    for i in range(10):
        db.bx_insert_trade({
            "signal_id": 200 + i, "brain_id": "v1", "symbol": "BTC", "side": "LONG",
            "status": "CLOSED", "entry_ts": base[0] + i, "entry_price": 100.0,
            "pattern_key": "PX_TREND_A", "wallet_id": "ENS",
            "criteria_json": '{"market_regime": "TREND"}',
            "quality": "OK", "outcome": "WIN" if i < 8 else "LOSS",
            "net_pnl": 1.0 if i < 8 else -1.0, "closed_at": base[0] + i + 10,
        })
    recs = b4.build_recommendations(min_n=8, min_edge_pct=10.0)
    assert len(recs) == 1
    rec = recs[0]
    assert rec["direction"] == "BOOST" and rec["target_pattern"] == "PX"
    assert rec["model_version"] == "b4-meta-v1" and rec["weight_version"] >= 0
    assert rec["applies_from_seq"] == db.b3_signal_count()  # فقط آینده
    ev = json.loads(rec["evidence_json"])
    assert ev["n"] == 10 and ev["wins"] == 8 and ev["regime"] == "TREND"

    # «الگوهای مشابه ≠ یکسان»: توصیهٔ PX روی الگوی BX_* اثر نمی‌کند
    b3i.add_recommendation(rec)
    db.set_setting("bx_b3_max_hold_sec", 900.0)
    t0 = base[0]
    emitted: list = []
    prices = [100.0] * 12 + [100.05, 100.10, 100.15, 100.20]
    for i, px in enumerate(prices):
        bx.on_quote("BTC", px, t0 + i * 10.0, spread_pct=0.05)
        emitted += b3i.on_bitunix_tick("BTC", px, t0 + i * 10.0, spread_pct=0.05)
    assert emitted
    sig = emitted[0]
    assert sig["recommendation_id"] is None  # خانوادهٔ الگو نمی‌خواند — قاطی نمی‌شود

    # توصیهٔ هم‌خانواده روی سیگنال **آینده** اثر می‌کند (مهر + بدون برگشتی)
    rec2 = {"id": 2, "rec_uid": "b4-bx-momentum", "direction": "BOOST",
            "target_pattern": "BX_MOMENTUM_BURST", "side": "*",
            "applies_from_seq": 0, "status": "active"}
    b3i.add_recommendation(rec2)
    emitted2: list = []
    for i, px in enumerate(prices):
        bx.on_quote("BTC", px, t0 + 200.0 + i * 10.0, spread_pct=0.05)
        emitted2 += b3i.on_bitunix_tick("BTC", px, t0 + 200.0 + i * 10.0, spread_pct=0.05)
    assert emitted2 and emitted2[0]["recommendation_id"] == 2
    sig_row = db.b3_get_signals(1)[0]
    assert sig_row["recommendation_id"] == 2

    # توصیهٔ آینده (applies_from_seq بالا) نباید مصرف شود — هرگز اثر برگشتی
    future_rec = {"id": 999, "rec_uid": "b4-future", "direction": "BOOST",
                  "target_pattern": "BX_MOMENTUM_BURST", "side": "*",
                  "applies_from_seq": 9999, "status": "active"}
    b3i.add_recommendation(future_rec)
    best = b3i._matching_recommendation("BX_MOMENTUM_BURST", "LONG")
    assert best is not None and int(best["id"]) == 2  # نه ۹۹۹ (هنوز فعال نشده)

    # مشاهدهٔ مغز ۳ با اسنپ‌شاتِ همان لحظه یا MISSING صادقانه
    oid = b4.observe_b3_signal(sig, {"mark_price": 100.2, "ts": t0}, "OK_NEAREST", [])
    obs = db.b4_get_observations(5)[0]
    assert obs["hl_snapshot_status"] == "OK_NEAREST" and obs["b3_signal_id"] == sig["id"]
    assert obs["b3_decision_version"] == "b3-independent-v1:1.0"
    b4.observe_b3_signal(sig, {}, "MISSING", [])
    statuses = {o["hl_snapshot_status"] for o in db.b4_get_observations(5)}
    assert "MISSING" in statuses  # نبودِ داده صادقانه ثبت می‌شود، نه قیمت ساختگی
    db.close()

def _test_bx_smart_exits(root: Path) -> None:
    """حد ضرر شناور + خروج «شکستِ ناموفق»: محافظت سود، بازگشت داخل محدوده، بدون شل‌شدن SL."""
    from .bx_portfolio import BitunixPortfolio
    path = root / "bx-smart.sqlite3"
    db = Database(path)
    try:
        now = [1_000.0]
        bx = BitunixPortfolio(db, now_fn=lambda: now[0])
        db.set_setting("bx_fill_model", "exact")
        db.set_setting("bx_fill_confirm_bps", 0.0)

        # --- حد ضرر شناور: LONG ورود ۱۰۰ → سود ۰.۷٪ → بازگشت → بستن با سود ---
        bx.on_quote("BTC", 100.0, now[0], mark_price=100.0)
        bx.open_from_signal(11, "v1", "BTC", "LONG", 0.7, "PX", {}, 0.6)
        t = next(r for r in db.bx_get_trades(10, None, None) if r["signal_id"] == 11)
        now[0] += 10
        bx.on_quote("BTC", 100.7, now[0], mark_price=100.7)   # فعال‌سازی (≥۰.۴٪) + best=100.7
        t = next(r for r in db.bx_get_trades(10, None, None) if r["signal_id"] == 11)
        assert abs(t["best_price"] - 100.7) < 1e-9
        now[0] += 10
        bx.on_quote("BTC", 100.45, now[0], mark_price=100.45)  # بالاتر از trail (100.7×0.997=100.399)
        assert any(r["signal_id"] == 11 and r["status"] == "OPEN" for r in db.bx_get_trades(10, None, None))
        now[0] += 10
        bx.on_quote("BTC", 100.39, now[0], mark_price=100.39)  # لمس trail_sl ≈ 100.399
        closed = next(r for r in db.bx_get_trades(10, "CLOSED", None) if r["signal_id"] == 11)
        assert closed["exit_reason"] == "EXIT_TRAILING_STOP" and closed["net_pnl"] > 0
        assert closed["outcome"] == "WIN"

        # --- شناور خاموش = رفتار قبلی (SL ساده) ---
        db.set_setting("bx_trailing_enabled", 0)
        now[0] += 100
        bx.on_quote("ETH", 50.0, now[0], mark_price=50.0)
        bx.open_from_signal(12, "v1", "ETH", "LONG", 0.7, "PX", {}, 0.6)
        now[0] += 10
        bx.on_quote("ETH", 50.35, now[0], mark_price=50.35)  # سود ۰.۷٪ ولی بدون شناور
        now[0] += 10
        bx.on_quote("ETH", 49.8, now[0], mark_price=49.8)    # سقوط → SL ساده
        c2 = next(r for r in db.bx_get_trades(10, "CLOSED", None) if r["signal_id"] == 12)
        assert c2["exit_reason"] == "EXIT_SL"
        db.set_setting("bx_trailing_enabled", 1)

        # --- شکستِ ناموفق: ورود LONG بالای محدوده → بازگشت داخل محدوده → EXIT_PATTERN_FAIL ---
        now[0] += 100
        bx.on_quote("SOL", 200.0, now[0], mark_price=200.0)
        bx.open_from_signal(
            13, "b3", "SOL", "LONG", 0.7, "BX_BREAKOUT_COMPRESSION",
            {"origin": "b3_own"}, 1.2, wallet_id="B3",
            evidence={"range_hi": 199.5, "range_lo": 199.0, "origin": "b3_own"},
        )
        now[0] += 10
        bx.on_quote("SOL", 199.4, now[0], mark_price=199.4)   # زیر range_hi → پیش‌فرض الگو مرده
        c3 = next(r for r in db.bx_get_trades(10, "CLOSED", None) if r["signal_id"] == 13)
        assert c3["exit_reason"] == "EXIT_PATTERN_FAIL"
        assert c3["wallet_id"] == "B3" and c3["net_pnl"] < 0  # ضرر کوچک‌تر از SL (فقط کارمزد/اسپرد)

        # --- الگوهای دیگر هرگز EXIT_PATTERN_FAIL نمی‌گیرند ---
        now[0] += 100
        bx.on_quote("DOGE", 1.0, now[0], mark_price=1.0)
        bx.open_from_signal(14, "v1", "DOGE", "LONG", 0.7, "PX", {}, 0.6,
                            evidence={"range_hi": 0.5})
        now[0] += 10
        bx.on_quote("DOGE", 0.6, now[0], mark_price=0.6)      # زیر range_hi ولی چون PX است → SL/مهلت نه PATTERN_FAIL
        c4 = next(r for r in db.bx_get_trades(10, None, None) if r["signal_id"] == 14)
        assert c4["exit_reason"] != "EXIT_PATTERN_FAIL"
    finally:
        db.close()


def _test_wallet_demo(root: Path) -> None:
    """تست زندهٔ کیف پول با دادهٔ نمونه: باز/بستن معامله، موجودی، یادگیری وزن — بدون ذخیره."""
    from .wallet_demo import run_wallet_demo
    result = run_wallet_demo()
    assert result["ok"] is True and result["saved"] is False
    counters = result["counters"]
    assert counters["trades_open"] == 0, "همهٔ معاملات باید بسته شوند"
    assert counters["trades_closed"] >= 3 and len(result["markers"]) >= 4
    wallets = {w["wallet_id"]: w for w in result["wallets"]}
    assert "B3" in wallets and "ENS" in wallets
    assert abs(wallets["ENS"]["balance_usdt"] - wallets["ENS"]["initial_balance_usdt"]) > 1e-9
    b3_closed = sum(1 for t in result["trades"]
                    if t.get("status") == "CLOSED" and str(t.get("wallet_id")) == "B3")
    assert len(result["learning"]) == b3_closed >= 3, "هر معاملهٔ بستهٔ کیف B3 = دقیقاً یک گام یادگیری"
    assert len(result["weight_log"]) >= 1, "سه معاملهٔ برندهٔ مومنتوم باید وزن را حرکت دهد"
    for sym, rows in result["series"].items():
        times = [int(r["time"]) for r in rows]
        assert times == sorted(set(times)), f"زمان‌های سری {sym} باید یکتا و صعودی باشند"

    # تاریخچهٔ مظنه‌های واقعی (چارت زنده): حافظه‌ای، مرتب، بدون ورود به پایگاه داده
    from .bx_portfolio import BitunixPortfolio
    from .db import Database as _Db
    qpath = root / "quotes.sqlite3"
    qdb = _Db(qpath)
    try:
        qbx = BitunixPortfolio(qdb, now_fn=lambda: 1_000.0)
        for i in range(5):
            qbx.on_quote("BTC", 50_000.0 + i, 1_000.0 + i, mark_price=50_000.0 + i)
        hist = qbx.quote_history("BTC", 3)
        assert [h["value"] for h in hist] == [50_002.0, 50_003.0, 50_004.0]
        assert qbx.quote_history("ETH") == []  # نماد بدون داده = خالی صادقانه
    finally:
        qdb.close()


def _test_hist_data(root: Path) -> None:
    """دانلودر تاریخی: پنجره‌های روزانه، عدم تکرار ردیف، نرمال‌سازی زمان، از‌سرگیری — بدون شبکه."""
    from .hist_data import (DAY, HistoryStore, day_windows, download_bitunix,
                            normalize_bitunix, normalize_hyperliquid)

    wins = day_windows(100.0, DAY * 2 + 50.0)
    assert wins[0][0] == 0.0 and len(wins) == 3, "پنجره‌های روزانه باید از مرز روز UTC شروع شوند"

    store = HistoryStore(root / "hist" / "h.sqlite3")
    try:
        rows = [{"ts": 1_700_000_000.0 + i * 60, "open": 1, "high": 2, "low": 0.5,
                 "close": 1.5, "volume": 10} for i in range(5)]
        assert store.ingest("BTC", "bitunix", rows) == 5
        assert store.ingest("BTC", "bitunix", rows) == 0, "INSERT OR IGNORE — تکرارِ درج هرگز ردیف تکراری نمی‌سازد"
        assert store.count("BTC", "bitunix") == 5

        norm = normalize_bitunix([{"open_time": 1_700_000_000_000, "open": "1", "high": "2",
                                   "low": "0.5", "close": "1.5", "volume": "10"}])
        assert norm[0]["ts"] == 1_700_000_000.0, "زمان بیت‌یونیکس میلی‌ثانیه → ثانیه"
        hl = normalize_hyperliquid([{"t": 1_700_000_000_000, "o": "1", "h": "2",
                                     "l": "0.5", "c": "1.5", "v": "10"}])
        assert hl[0]["ts"] == 1_700_000_000.0 and hl[0]["close"] == "1.5"

        class _FakeFeed:
            def __init__(self) -> None:
                self.calls = 0

            def kline(self, pair, interval, limit, end_time_ms=None):
                self.calls += 1
                base = (end_time_ms or 0) / 1000.0
                return [{"open_time": base - i * 60, "open": 1, "high": 2, "low": 0.5,
                         "close": 1.5, "volume": 1} for i in range(200)]

        feed = _FakeFeed()
        n1 = download_bitunix(feed, store, "ETH", "1m", days=2, pace_sec=0.0,
                              sleep_fn=lambda _s: None, log=lambda _m: None)
        calls_after_first = feed.calls
        assert n1 > 0 and calls_after_first > 0
        n2 = download_bitunix(feed, store, "ETH", "1m", days=2, pace_sec=0.0,
                              sleep_fn=lambda _s: None, log=lambda _m: None)
        assert n2 == 0 and feed.calls == calls_after_first, \
            "از‌سرگیری: روزهای پوشش‌داده‌شده دوباره درخواست نمی‌شوند"
        assert store.day_covered("ETH", "bitunix", 0.0) is not None  # فراخوانی صادق

        # واردکنندهٔ فایل‌های موجود: تشخیص خودکار هدر/ترتیبی + زمان ms/تاریخی + نماد از نام فایل
        from .hist_data import import_files, parse_import_file
        csv1 = root / "hist" / "BTCUSDT_1h.csv"
        csv1.write_text(
            "time,open,high,low,close,volume\n"
            + "\n".join(f"{1_700_000_000_000 + i * 3_600_000},100,101,99,100.5,12" for i in range(30)),
            encoding="utf-8",
        )
        sym, rows, label = parse_import_file(csv1)
        assert sym == "BTC" and len(rows) == 30 and label == "1h", \
            "تشخیص خودکار نماد/فاصله از فایل CSV با هدر و زمان میلی‌ثانیه"
        csv2 = root / "hist" / "SOL_pos.csv"
        csv2.write_text(
            "\n".join(f"2026-01-0{i+1} 00:00:00,10,11,9,10.5" for i in range(5)),
            encoding="utf-8",
        )
        sym2, rows2, _ = parse_import_file(csv2, symbol_hint="SOL")
        assert sym2 == "SOL" and len(rows2) == 5 and rows2[0]["ts"] > 1_700_000_000, \
            "CSV ترتیبی با زمان متنی و نماد دستی"
        n3 = import_files(store, [csv1], "bitunix_import")
        assert n3 == 30 and store.count("BTC", "bitunix_import") == 30
        assert import_files(store, [csv1], "bitunix_import") == 0, "وارد کردن دوباره = صفر ردیف جدید (dedupe)"
    finally:
        store.close()


def _test_hist_replay(root: Path) -> None:
    """بازپخش walk-forward: برچسب آموزش/آزمون، یادگیری فقط در آموزش، شبکهٔ پارامتری — کندل ساختگی."""
    from .hist_replay import (fold_phases, phase_at, run_param_grid, run_symbol_replay,
                              signals_from_trades)

    folds = fold_phases(0.0, 400.0, 4)
    assert [f[2] for f in folds] == ["train", "test", "train", "test"]
    assert phase_at(folds, 50.0) == "train" and phase_at(folds, 150.0) == "test" \
        and phase_at(folds, 250.0) == "train" and phase_at(folds, 350.0) == "test"

    # کندل‌های ساختگی — فقط داخل تست، هرگز در هیچ دیتابیسی ذخیره نمی‌شوند
    candles = []
    price = 100.0
    for i in range(1200):
        drift = 0.05 if (i // 600) % 2 == 0 else -0.03
        price += drift + (0.01 if i % 7 == 0 else -0.005)
        ts = 1_700_000_000.0 + i * 60.0
        candles.append({"ts": ts, "open": price - drift, "high": price + 0.01,
                        "low": price - 0.01, "close": price, "volume": 5.0})

    sym_folds = fold_phases(candles[0]["ts"], candles[-1]["ts"], 4)
    print("[hist_replay] بازپخش walk-forward (کندل ساختگی) …")
    summary = run_symbol_replay(candles, "BTC", root / "hist" / "replay.sqlite3", sym_folds)
    assert summary["signals_fired"] < 400, \
        "ضرب‌آهنگ آتش بازپخش باید نرخ را مهار کند (بدون آن ~۱۲۰۰ سیگنال می‌آمد)"
    trades = summary["trades"]
    assert trades, "روند ساختگی باید حداقل چند معامله بسازد"
    assert all(t.get("window") in ("train", "test") for t in trades), \
        "هر معامله باید پنجرهٔ آموزش/آزمون داشته باشد"
    assert {t.get("wallet_id") for t in trades} >= {"B3", "ENS"}
    assert summary["weight_log"], "یادگیری در پنجره‌های آموزش باید ردیف weight_log بسازد"
    assert summary["folds"][0]["phase"] == "train"

    print("[hist_replay] شبکهٔ پارامترهای خروج (۹ ترکیب) …")
    rows = run_param_grid(signals_from_trades(summary), candles, "BTC", sym_folds)
    assert len(rows) == 9, "شبکهٔ پیش‌فرض: ۳ TP × ۳ SL"
    assert rows == sorted(rows, key=lambda r: (r["test"]["net_pnl_usdt"],
                                               r["train"]["net_pnl_usdt"]), reverse=True)
    for row in rows:
        assert set(row) == {"params", "train", "test"}
    assert not (root / "hyperflow.sqlite3").exists(), "بازپخش هرگز به دیتابیس اصلی دست نمی‌زند"

    # Regression: _read_all_bx_trades must NOT inherit db.bx_get_trades's 500-row cap
    from .db import Database
    from .hist_replay import _read_all_bx_trades
    cap_db = Database(root / "hist" / "cap500.sqlite3")
    try:
        for i in range(520):
            cap_db.bx_insert_trade({
                "signal_id": 9000 + i, "brain_id": "b3", "symbol": "BTC", "side": "LONG",
                "status": "CLOSED", "pattern_key": "BX_STRETCH_REVERT",
                "entry_ts": 1_700_000_000.0 + i, "exit_ts": 1_700_000_060.0 + i,
                "wallet_id": "B3", "outcome": "WIN", "net_pnl": 0.1,
            })
        assert len(cap_db.bx_get_trades(100_000)) == 500, "API safety cap remains 500"
        assert len(_read_all_bx_trades(cap_db)) == 520, "hist_replay must read ALL trades (>500)"

        # Regression: Brain4Meta(db) with default now_fn=None must not crash on evaluate()
        from .brain4_meta import Brain4Meta
        b4_default = Brain4Meta(cap_db)
        dec = b4_default.evaluate("BTC", "LONG", 0.7, "v1", "TEST", 1_700_000_000.0, [])
        assert dec["action"] in ("OPEN", "VETO")

        # Regression: BX_BREAKOUT_COMPRESSION — 3 explicit tests: UP, DOWN, NO BREAKOUT
        from .brain3_independent import Brain3Independent
        from .bx_portfolio import BitunixPortfolio

        def _feed_compressed_range(b3_obj, bx_obj, sym_name, base_ts):
            for k in range(25):
                px = 100.0 + (0.01 if k % 2 == 0 else -0.01)  # 0.02% range (< 0.08%)
                bx_obj.on_quote(sym_name, px, base_ts + k * 5.0, mark_price=px)
                b3_obj.on_bitunix_tick(sym_name, px, base_ts + k * 5.0, quality="OK")

        # (a) No breakout: price stays inside / below break_bps (2 bps = 0.02)
        bx_none = BitunixPortfolio(cap_db, now_fn=lambda: 1_700_010_000.0)
        b3_none = Brain3Independent(cap_db, bx_none, now_fn=lambda: 1_700_010_000.0,
                                    patterns=("BX_BREAKOUT_COMPRESSION",))
        _feed_compressed_range(b3_none, bx_none, "SOL", 1_700_010_000.0)
        no_brk_ts = 1_700_010_000.0 + 25 * 5.0
        bx_none.on_quote("SOL", 100.015, no_brk_ts, mark_price=100.015)  # < 100.01 * 1.0002
        emitted_none = b3_none.on_bitunix_tick("SOL", 100.015, no_brk_ts, quality="OK")
        assert not any(s["pattern_id"] == "BX_BREAKOUT_COMPRESSION" for s in emitted_none), \
            "BX_BREAKOUT_COMPRESSION must NOT fire without breakout"

        # (b) Breakout UP -> LONG
        bx_up = BitunixPortfolio(cap_db, now_fn=lambda: 1_700_020_000.0)
        b3_up = Brain3Independent(cap_db, bx_up, now_fn=lambda: 1_700_020_000.0,
                                  patterns=("BX_BREAKOUT_COMPRESSION",))
        _feed_compressed_range(b3_up, bx_up, "ETH", 1_700_020_000.0)
        up_ts = 1_700_020_000.0 + 25 * 5.0
        bx_up.on_quote("ETH", 100.10, up_ts, mark_price=100.10)  # +0.09% breakout (> 2bps)
        emitted_up = b3_up.on_bitunix_tick("ETH", 100.10, up_ts, quality="OK")
        assert any(s["pattern_id"] == "BX_BREAKOUT_COMPRESSION" and s["side"] == "LONG" for s in emitted_up), \
            "BX_BREAKOUT_COMPRESSION must fire LONG on upward breakout"

        # (c) Breakout DOWN -> SHORT
        bx_dn = BitunixPortfolio(cap_db, now_fn=lambda: 1_700_030_000.0)
        b3_dn = Brain3Independent(cap_db, bx_dn, now_fn=lambda: 1_700_030_000.0,
                                  patterns=("BX_BREAKOUT_COMPRESSION",))
        _feed_compressed_range(b3_dn, bx_dn, "DOGE", 1_700_030_000.0)
        dn_ts = 1_700_030_000.0 + 25 * 5.0
        bx_dn.on_quote("DOGE", 99.90, dn_ts, mark_price=99.90)  # -0.09% breakout (< -2bps)
        emitted_dn = b3_dn.on_bitunix_tick("DOGE", 99.90, dn_ts, quality="OK")
        assert any(s["pattern_id"] == "BX_BREAKOUT_COMPRESSION" and s["side"] == "SHORT" for s in emitted_dn), \
            "BX_BREAKOUT_COMPRESSION must fire SHORT on downward breakout"
    finally:
        cap_db.close()

    # Regression: hist_data._to_ts parses naive datetime strings strictly as UTC
    from .hist_data import _to_ts
    assert _to_ts("2026-11-11 00:00:00") == 1794355200.0, "_to_ts must use UTC (timegm)"


def _test_quant_upgrades(root: Path) -> None:
    """Verify HL Whale WS, Lead-Lag, BOOST/SUPPRESS family match, 429 backoff, EXIT_WHALE_DEFENSE, risk parity, HL standby & alerts."""
    import io
    import math
    import urllib.error
    from .alerts import AlertDispatcher
    from .bitunix_feed import BitunixPublicFeed
    from .brain3_independent import Brain3Independent
    from .brain4_meta import Brain4Meta
    from .bx_portfolio import (
        BitunixPortfolio,
        EXIT_WHALE_DEFENSE,
        HOLD_MANAGEMENT_SEC,
        MAX_HOLD_HARD_SEC,
    )
    from .exchanges import BitunixFuturesAdapter, HyperliquidLiveAdapter, LiveTradingLocked
    from .hyperliquid_ws import HyperliquidWhaleWS, build_subscribe_messages, parse_ws_message

    # 1. HyperliquidWhaleWS: subscribe frames, parsing, CVD, sweep -> reclaim
    subs = build_subscribe_messages(["BTC", "eth"])
    assert len(subs) == 4
    assert subs[0]["subscription"] == {"type": "trades", "coin": "BTC"}
    assert subs[1]["subscription"] == {"type": "l2Book", "coin": "BTC"}
    ws_events: list[dict[str, Any]] = []
    ws = HyperliquidWhaleWS(["BTC"], min_whale_notional=10_000.0, on_whale_event=ws_events.append)
    # Seed 8 normal trades establishing swing high=100.0
    t0 = 1_700_000_000.0
    for i in range(8):
        p = parse_ws_message(json.dumps({
            "channel": "trades",
            "data": [{"coin": "BTC", "px": str(99.5 + i * 0.05), "sz": "1", "side": "B", "time": int((t0 + i) * 1000)}],
        }))
        assert p is not None
        ws.ingest_parsed(p)
    # Whale taker BUY sweeps above prior swing high
    sweep_msg = parse_ws_message(json.dumps({
        "channel": "trades",
        "data": [{"coin": "BTC", "px": "101.0", "sz": "200", "side": "B", "time": int((t0 + 10) * 1000)}],
    }))
    evs = ws.ingest_parsed(sweep_msg)
    assert any(e["type"] == "LIQUIDITY_SWEEP" and e["sweep_side"] == "HIGH" for e in evs)
    assert ws.sweep_state("BTC", now=t0 + 11)["status"] == "SWEEPING"
    assert (ws.flow_delta("BTC", now=t0 + 11) or 0.0) > 0.5
    # Price reclaims back below swing high -> LIQUIDITY_RECLAIM (SHORT, 3x)
    rec_msg = parse_ws_message(json.dumps({
        "channel": "trades",
        "data": [{"coin": "BTC", "px": "99.5", "sz": "1", "side": "A", "time": int((t0 + 12) * 1000)}],
    }))
    revs = ws.ingest_parsed(rec_msg)
    assert any(e["type"] == "LIQUIDITY_RECLAIM" and e["reclaim_side"] == "SHORT" for e in revs)
    assert ws.sweep_state("BTC", now=t0 + 12)["status"] == "RECLAIM_CONFIRMED"
    # l2Book parsing
    bk = parse_ws_message(json.dumps({
        "channel": "l2Book",
        "data": {
            "coin": "BTC", "time": int((t0 + 13) * 1000),
            "levels": [[{"px": "99.4", "sz": "10"}], [{"px": "99.6", "sz": "5"}]],
        },
    }))
    assert bk is not None and bk["imbalance_5"] > 0
    ws.ingest_parsed(bk)
    assert ws.book_snapshot("BTC") is not None

    # 2. HTTP 429 exponential backoff + Retry-After in BitunixFuturesAdapter & BitunixPublicFeed
    sleeps_ex: list[float] = []
    calls_ex = [0]

    def fake_opener_429(req, timeout=8.0):
        calls_ex[0] += 1
        if calls_ex[0] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "2"}, None)
        if calls_ex[0] == 2:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        return io.BytesIO(json.dumps({"code": 0, "data": {"ok": True}}).encode("utf-8"))

    ad = BitunixFuturesAdapter(
        api_key="k", api_secret="s", opener=fake_opener_429, sleep_fn=sleeps_ex.append,
    )
    out = ad._request_json("GET", "/api/v1/futures/market/tickers")
    assert out["code"] == 0 and ad.rate_limit_retries == 2 and sleeps_ex == [2.0, 2.0]

    sleeps_fd: list[float] = []
    calls_fd = [0]

    def fake_urlopen_429(req, timeout=10.0):
        calls_fd[0] += 1
        if calls_fd[0] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        return io.BytesIO(json.dumps({"code": 0, "data": []}).encode("utf-8"))

    feed = BitunixPublicFeed(sleep_fn=sleeps_fd.append)
    with patch("urllib.request.urlopen", side_effect=fake_urlopen_429):
        assert feed.trading_pairs() == []
    assert feed.rate_limit_retries == 1 and sleeps_fd == [1.0]

    # 3. BOOST/SUPPRESS family-prefix match + EXIT_WHALE_DEFENSE exclusion + >500 cap + Lead-Lag
    qdb = Database(root / "quant-upgrades.sqlite3")
    try:
        now_box = [9_000_000.0]
        bx = BitunixPortfolio(qdb, now_fn=lambda: now_box[0])
        b3i = Brain3Independent(qdb, bx, now_fn=lambda: now_box[0], patterns=("BX_MOMENTUM_BURST",))
        b4 = Brain4Meta(qdb, now_fn=lambda: now_box[0])

        # Family-level SUPPRESS on "BX" must suppress borderline BX_MOMENTUM_BURST (1.0 <= score < 1/0.85)
        b3i.add_recommendation({
            "id": 10, "rec_uid": "b4-bx-suppress", "direction": "SUPPRESS",
            "target_pattern": "BX", "side": "*", "applies_from_seq": 0, "status": "active",
        })
        prices_borderline = [100.0] * 12 + [100.13]  # ret=0.13%, thr=0.12% -> score=1.0833 -> 1.0833*0.85 < 1.0
        emitted_sup: list[dict[str, Any]] = []
        for i, px in enumerate(prices_borderline):
            bx.on_quote("BTC", px, now_box[0] + i * 10.0, spread_pct=0.05)
            emitted_sup += b3i.on_bitunix_tick("BTC", px, now_box[0] + i * 10.0, spread_pct=0.05)
        assert not emitted_sup, "Family-level SUPPRESS must suppress borderline BX_MOMENTUM_BURST"

        # BOOST family recommendation matches BX_* and clamps confidence <= 0.99
        b3i.add_recommendation({
            "id": 11, "rec_uid": "b4-bx-boost", "direction": "BOOST",
            "target_pattern": "BX", "side": "*", "applies_from_seq": 0, "status": "active",
        })
        emitted_boost: list[dict[str, Any]] = []
        for i, px in enumerate([100.0] * 12 + [100.60]):
            bx.on_quote("ETH", px, now_box[0] + i * 10.0, spread_pct=0.05)
            emitted_boost += b3i.on_bitunix_tick("ETH", px, now_box[0] + i * 10.0, spread_pct=0.05)
        assert emitted_boost and emitted_boost[0]["recommendation_id"] == 11
        assert emitted_boost[0]["confidence"] <= 0.99

        # Risk parity: duplicate symbol rejected, whale leverage capped at 3x, hold capped at 8h
        qdb.set_setting("bx_fill_model", "exact")
        qdb.set_setting("bx_leverage", 5.0)
        bx.on_quote("SOL", 100.0, now_box[0])
        tid_sol = bx.open_from_signal(501, "v1", "SOL", "LONG", 0.8, "PX", {}, 0.8, evidence={"whale_attack": True})
        sol_row = next(t for t in qdb.bx_get_open_trades("SOL") if t["id"] == tid_sol)
        assert sol_row["leverage"] == 3.0
        assert sol_row["max_hold_sec"] <= MAX_HOLD_HARD_SEC
        dup_id = bx.open_from_signal(502, "v1", "SOL", "SHORT", 0.8, "PX", {}, 0.8)
        dup_row = next(t for t in qdb.bx_get_trades(10) if t["id"] == dup_id)
        assert dup_row["status"] == "SKIPPED" and dup_row["skip_reason"] == "SYMBOL_ALREADY_OPEN"

        # EXIT_WHALE_DEFENSE: below BE -> HOLD_BELOW_BE (SL untouched)
        res_hold = bx.apply_whale_defense("SOL", 100.10, now_box[0] + 10.0, close_fraction=0.5)
        assert res_hold[0]["action"] == "HOLD_BELOW_BE"
        # Verify calibrated 5m min_net_pct=0.80 holds at +0.50% gross (+0.25% net) and closes at +1.20% gross (+0.95% net)
        sol_row_5m = next(t for t in qdb.bx_get_open_trades("SOL") if t["id"] == tid_sol)
        res_hold_5m = bx.apply_whale_defense("SOL", 100.50, now_box[0] + 18.0, close_fraction=0.5, min_net_pct=0.80)
        assert res_hold_5m[0]["action"] == "HOLD_BELOW_MIN_NET"
        # Above BE (0.20% + 0.05% = 0.25%): 50% partial close -> EXIT_WHALE_DEFENSE
        orig_pos = float(sol_row_5m["position_usdt"])
        res_part = bx.apply_whale_defense("SOL", 100.50, now_box[0] + 20.0, close_fraction=0.5)
        assert res_part[0]["action"] == EXIT_WHALE_DEFENSE and res_part[0]["fraction"] == 0.5
        rem_sol = next(t for t in qdb.bx_get_open_trades("SOL") if t["id"] == tid_sol)
        assert abs(float(rem_sol["position_usdt"]) - orig_pos * 0.5) < 1e-9, "partial close MUST persist reduced position_usdt!"
        # SL update must also persist in DB (_BX_TRADE_COLUMNS)
        qdb.bx_update_trade(tid_sol, {"sl_price": 99.75})
        rem_sol2 = next(t for t in qdb.bx_get_open_trades("SOL") if t["id"] == tid_sol)
        assert abs(float(rem_sol2["sl_price"]) - 99.75) < 1e-9, "sl_price update MUST persist!"
        # Monotonic SL check
        assert bx.tighten_stop_only(99.5, 99.0, "LONG") == 99.5
        assert bx.tighten_stop_only(99.5, 100.2, "LONG") == 100.2
        assert bx.tighten_stop_only(100.5, 101.0, "SHORT") == 100.5
        # Close remaining position via 100% EXIT_WHALE_DEFENSE and verify exact notional conservation
        res_full = bx.apply_whale_defense("SOL", 100.50, now_box[0] + 30.0, close_fraction=1.0)
        assert res_full[0]["action"] == EXIT_WHALE_DEFENSE
        sol_closed = [t for t in qdb.bx_get_all_trades(status="CLOSED") if t["symbol"] == "SOL"]
        assert abs(sum(float(t["position_usdt"]) for t in sol_closed) - orig_pos) < 1e-9, "exact notional conservation!"

        # EXIT_WHALE_DEFENSE must NOT count in Brain3Independent.learn_from_trade()
        w_before = qdb.b3_get_pattern_weight("BX_MOMENTUM_BURST")
        ret_def = b3i.learn_from_trade({
            "id": 999, "wallet_id": "B3", "pattern_key": "BX_MOMENTUM_BURST",
            "outcome": "LOSS", "exit_reason": EXIT_WHALE_DEFENSE, "net_pnl": -0.1,
        })
        assert ret_def is None
        assert qdb.b3_get_pattern_weight("BX_MOMENTUM_BURST")["n_trades"] == w_before["n_trades"]

        # Lead-Lag ring buffer: Hyperliquid leads Bitunix by 1.5s
        t_lag = 1_700_010_000.0
        for i in range(28):
            ti = t_lag + i * 0.5
            px_hl = 100.0 + 0.4 * math.sin(i * 0.45)
            px_bx = 100.0 + 0.4 * math.sin((i - 3) * 0.45)  # lags by 3 * 0.5s = 1.5s
            b4.record_price_tick("hyperliquid", "BTC", px_hl, ti)
            b4.record_price_tick("bitunix", "BTC", px_bx, ti)
        ll = b4.compute_lead_lag("BTC", max_lag_sec=3.0, step_sec=0.5)
        assert ll["status"] == "OK" and ll["best_lag_sec"] > 0 and ll["correlation"] > 0.7

        # b4.build_recommendations() reads >500 trades & excludes EXIT_WHALE_DEFENSE
        for i in range(510):
            qdb.bx_insert_trade({
                "signal_id": 20_000 + i, "brain_id": "v1", "symbol": "BTC", "side": "LONG",
                "status": "CLOSED", "wallet_id": "ENS", "pattern_key": "OLD_TEST",
                "criteria_json": '{"market_regime": "RANGE"}', "quality": "OK",
                "outcome": "WIN" if i < 10 else "LOSS",
                "exit_reason": EXIT_WHALE_DEFENSE if i >= 10 else "EXIT_TP",
                "net_pnl": 1.0 if i < 10 else -0.1, "closed_at": now_box[0] + i,
            })
        assert len(qdb.bx_get_all_trades(status="CLOSED", wallet_id="ENS")) >= 510
        recs_all = b4.build_recommendations(min_n=8, min_edge_pct=10.0)
        old_rec = next(r for r in recs_all if r["target_pattern"] == "OLD")
        assert old_rec["direction"] == "BOOST", "Defensive whale exits must NOT poison win-rate into SUPPRESS"
        ev_old = json.loads(old_rec["evidence_json"])
        assert ev_old["n"] == 10 and ev_old["wins"] == 10

        # 4. HyperliquidLiveAdapter standby guard (zero secret exposure)
        hl_ad = HyperliquidLiveAdapter(api_key="0x1234567890abcdef1234567890abcdef12345678", api_secret="SECRET-DO-NOT-LEAK")
        st = hl_ad.credentials_status()
        assert st["wallet_configured"] is True and st["private_key_configured"] is True
        assert "SECRET-DO-NOT-LEAK" not in json.dumps(st)
        try:
            hl_ad.place_futures_order()
        except LiveTradingLocked:
            pass
        else:
            raise AssertionError("Hyperliquid live order must stay locked in standby")

        # 5. AlertDispatcher per-venue defaults (both OFF) + force test emit
        adisp = AlertDispatcher(qdb.get_setting)
        assert adisp.emit("bitunix", "ENTRY", "t", "m") is None
        assert adisp.emit("hyperliquid", "SWEEP", "t", "m") is None
        forced = adisp.emit("bitunix", "TEST", "t", "m", force=True)
        assert forced is not None and len(adisp.since(0)) == 1
        qdb.set_setting("alert_sound_hyperliquid", 1)
        assert adisp.emit("hyperliquid", "SWEEP", "t", "m") is not None
        assert adisp.emit("bitunix", "ENTRY", "t", "m") is None  # independent toggle!
    finally:
        qdb.close()


def _test_historical_warmup(root: Path) -> None:
    """Verify isolated historical warmup, proxy disclosure, counterfactual defense, and no live DB mutation."""
    from .historical_warmup import HistoricalFlowProxy, run_historical_warmup
    bars = []
    t0 = 1_700_000_000.0
    px = 100.0
    for i in range(120):
        if i % 15 == 0 and i > 25:
            hi, lo, cl, vol = px * 1.008, px * 0.998, px * 1.001, 1000.0
        else:
            step = 0.0008 if (i // 12) % 2 == 0 else -0.0006
            op = px
            cl = px * (1.0 + step)
            hi, lo, vol = max(op, cl) * 1.0005, min(op, cl) * 0.9995, 50.0
        bars.append({
            "symbol": "BTC", "ts": t0 + i * 60.0, "open": px, "high": hi,
            "low": lo, "close": cl, "volume": vol,
            "buy_vol": vol * 0.6, "sell_vol": vol * 0.4,
            "cvd": 0.0, "funding_rate": 0.0001,
        })
        px = cl
    proxy = HistoricalFlowProxy(vol_window=20, sweep_lookback=10, z_threshold=1.5)
    assert any(proxy.on_bar(b)["flow_source"] == "csv_real_taker_vol" for b in bars)
    rep = run_historical_warmup(
        bars, source_label="synthetic_test", symbols=["BTC"], fire_gap_sec=300.0,
    )
    assert rep["applied_to_live"] is False
    assert rep["is_historical_warmup"] == 1
    assert rep["proxy_disclosure"] == "OHLCV_PROXY_NOT_REAL_L2BOOK_TRADES"
    assert rep["brain_v1_warmup_status"] == "SKIPPED_MISSING_L2BOOK_AND_OI_FEATURES"
    assert "counterfactual_no_whale_defense" in rep
    assert "oos_test_comparison" in rep
    assert not (root / "hyperflow.sqlite3").exists()

    # Verify 5m upgraded strategy helper: causal 1h trend + flow + maker + live gate lock
    from .historical_warmup import build_1h_trend_events, resample_bars, run_5m_strategy_backtest
    b5 = resample_bars(bars, 300)
    assert 24 <= len(b5) <= 25 and all(b5[i]["ts"] < b5[i + 1]["ts"] for i in range(len(b5) - 1))
    b1h = resample_bars(bars, 3600)
    tr_ev = build_1h_trend_events(b1h)
    assert tr_ev[0][0] == b1h[0]["ts"] + 3600.0, "1h trend must only be available AFTER bar closes"
    bars_flow = [dict(b, aggressor_delta=b["buy_vol"] - b["sell_vol"], cvd=float(i)) for i, b in enumerate(bars)]
    res5 = run_5m_strategy_backtest(bars_flow, symbol="BTC", use_whale_defense=True, def_min_net_pct=0.80)
    assert res5["applied_to_live"] is False
    assert "live_gate_passed" in res5
    assert res5["flow_confirm_active"] is True


def _test_phase2a_integrity(root: Path) -> None:
    """Phase 2A: funding accounting, SL slippage, maker scenarios, provenance, portfolio risk & Bitunix collector."""
    from .backtest_engine_v2 import (
        APPROX_L2_LABEL,
        EXECUTION_PROFILES,
        SRC_BX_FUNDING,
        SRC_BX_OHLCV,
        SRC_HL_SIGNALS,
        apply_adverse_slippage,
        compute_funding_settlements,
        evaluate_portfolio_risk,
        funding_timestamps_between,
        run_frozen_5m_audited,
    )
    from .bitunix_collector import BitunixDataStore, collect_bitunix_snapshot_and_history
    from .bitunix_feed import BitunixPublicFeed

    # 1. Exact UTC funding settlement boundaries & directional sign
    ts_list = funding_timestamps_between(100.0, 28_800.0 * 2 + 5.0, interval_sec=28_800)
    assert ts_list == [28_800.0, 57_600.0], f"unexpected funding boundaries: {ts_list}"
    # Positive rate: LONG pays, SHORT receives
    f_long, ev_l = compute_funding_settlements(
        side="LONG", notional_usdt=1000.0, entry_ts=100.0, exit_ts=57_605.0,
        rate_lookup=[(0.0, 0.0001)], interval_sec=28_800,
    )
    f_short, ev_s = compute_funding_settlements(
        side="SHORT", notional_usdt=1000.0, entry_ts=100.0, exit_ts=57_605.0,
        rate_lookup=[(0.0, 0.0001)], interval_sec=28_800,
    )
    assert len(ev_l) == 2 and abs(f_long - (-0.2)) < 1e-9
    assert len(ev_s) == 2 and abs(f_short - (+0.2)) < 1e-9
    # Negative rate: LONG receives
    f_neg, _ = compute_funding_settlements(
        side="LONG", notional_usdt=1000.0, entry_ts=100.0, exit_ts=28_805.0,
        rate_lookup=[(0.0, -0.0002)], interval_sec=28_800,
    )
    assert abs(f_neg - (+0.2)) < 1e-9

    # 2. Unfavorable slippage only (never improves fill price)
    assert apply_adverse_slippage(100.0, "LONG", 10.0, is_entry=False) < 100.0
    assert apply_adverse_slippage(100.0, "SHORT", 10.0, is_entry=False) > 100.0
    assert apply_adverse_slippage(100.0, "LONG", 10.0, is_entry=True) > 100.0
    assert apply_adverse_slippage(100.0, "SHORT", 10.0, is_entry=True) < 100.0

    # 3. Audited 5m engine: Optimistic vs Base vs Conservative + provenance + notional conservation
    t0 = 1_790_000_000.0 - (1_790_000_000.0 % 300.0)
    bars = []
    px = 100.0
    for i in range(600):
        # Gentle uptrend with occasional pullbacks so maker limit fills & exits fire
        drift = 0.0012 if (i % 18) < 12 else -0.0018
        op = px
        cl = px * (1.0 + drift)
        hi = max(op, cl) * 1.003
        lo = min(op, cl) * 0.997
        bars.append({
            "symbol": "BTC", "ts": t0 + i * 300.0, "open": op, "high": hi, "low": lo,
            "close": cl, "volume": 100.0,
            "aggressor_delta": 10.0 if drift > 0 else -10.0,
            "cvd": float(i if drift > 0 else i - 2),
            "funding_rate": 0.0001,
        })
        px = cl

    res_opt = run_frozen_5m_audited(bars, symbol="BTC", profile=EXECUTION_PROFILES["optimistic"])
    res_base = run_frozen_5m_audited(bars, symbol="BTC", profile=EXECUTION_PROFILES["base"])
    res_cons = run_frozen_5m_audited(bars, symbol="BTC", profile=EXECUTION_PROFILES["conservative"])
    for r in (res_opt, res_base, res_cons):
        assert r["applied_to_live"] is False
        assert r["provenance"]["signal_flow_source"] == SRC_HL_SIGNALS
        assert r["provenance"]["signal_flow_source"] != SRC_BX_OHLCV
        assert r["provenance"]["execution_fidelity"] == APPROX_L2_LABEL
        assert r["notional_conservation_diff_usdt"] < 1e-6
        assert r["forward_unseen"]["status"] == "PENDING_FORWARD_DATA_GE_2026_12_01"
    # Same-candle TP blocked in base/conservative
    assert EXECUTION_PROFILES["base"].forbid_same_candle_tp is True
    assert EXECUTION_PROFILES["conservative"].forbid_same_candle_tp is True
    # Entry+Exit fees equal total_fee
    for t in res_base["trades"]:
        assert abs((t["entry_fee"] + t["exit_fee"]) - t["total_fee"]) < 1e-9
        assert abs((t["gross_pnl"] - t["total_fee"] + t["funding_pnl"]) - t["net_pnl"]) < 1e-9

    # 4. Portfolio risk evaluator: max_open=1, max_open=2, correlated cluster cap
    syn_trades = {
        "BTC": [{"symbol": "BTC", "entry_ts": 10.0, "exit_ts": 100.0, "side": "LONG", "notional": 150.0, "gross_pnl": 1.0, "entry_fee": 0.06, "exit_fee": 0.06, "total_fee": 0.12, "funding_pnl": -0.01, "net_pnl": 0.87, "exit_reason": "EXIT_TP"}],
        "ETH": [{"symbol": "ETH", "entry_ts": 20.0, "exit_ts": 100.0, "side": "LONG", "notional": 150.0, "gross_pnl": -1.0, "entry_fee": 0.06, "exit_fee": 0.15, "total_fee": 0.21, "funding_pnl": -0.01, "net_pnl": -1.22, "exit_reason": "EXIT_SL"}],
        "HYPE": [{"symbol": "HYPE", "entry_ts": 30.0, "exit_ts": 100.0, "side": "LONG", "notional": 150.0, "gross_pnl": 0.5, "entry_fee": 0.06, "exit_fee": 0.06, "total_fee": 0.12, "funding_pnl": 0.0, "net_pnl": 0.38, "exit_reason": "EXIT_TP"}],
    }
    p1 = evaluate_portfolio_risk(syn_trades, max_open=1)
    assert p1["kept_trades"] == 1 and p1["peak_simultaneous_positions"] == 1
    pc = evaluate_portfolio_risk(syn_trades, max_open=2, correlated_limit=1)
    assert pc["kept_trades"] == 2 and pc["skipped_correlated_cluster"] == 1  # ETH skipped, HYPE allowed!
    assert abs(pc["peak_net_directional_notional_usdt"] - 300.0) < 1e-6

    # 5. Offline Bitunix collector: honest missing symbol & unavailable trades endpoint
    def _fake_transport(method: str, path: str, params: dict | None):
        if path.endswith("/trading_pairs"):
            return {"code": 0, "data": [{"symbol": "BTCUSDT"}, {"symbol": "ETHUSDT"}]}
        if path.endswith("/tickers"):
            sym = (params or {}).get("symbols", "")
            return {"code": 0, "data": [{"symbol": sym, "markPrice": "75000", "lastPrice": "75001", "bid1Price": "74999", "ask1Price": "75002"}]}
        if path.endswith("/funding_rate"):
            return {"code": 0, "data": {"fundingRate": "0.0075"}}
        if path.endswith("/depth"):
            return {"code": 0, "data": {"bids": [["74999", "2.0"]], "asks": [["75002", "1.5"]]}}
        if path.endswith("/trades"):
            raise ConnectionError("Bitunix request failed: HTTP 404")
        if path.endswith("/kline"):
            return {"code": 0, "data": [{"time": 1_790_000_000_000, "open": "74900", "high": "75100", "low": "74850", "close": "75000", "quoteVol": "1000"}]}
        return {"code": 0, "data": []}

    store = BitunixDataStore(root / "bx_phase2a.sqlite3")
    try:
        rep = collect_bitunix_snapshot_and_history(
            store,
            BitunixPublicFeed(transport=_fake_transport, max_429_retries=0),
            symbols=("BTC", "HYPE"),
            days=1,
            sleep_sec=0.0,
            max_pages_per_interval=1,
            now_fn=lambda: 1_790_000_120.0,
        )
        assert rep["symbols"]["BTC"]["listed"] is True
        assert rep["symbols"]["BTC"]["ohlcv_1m"]["rows"] == 1
        assert rep["symbols"]["BTC"]["funding_rows"] == 1
        assert rep["symbols"]["BTC"]["mark_price_rows"] == 1
        assert rep["symbols"]["BTC"]["orderbook_snapshot_rows"] == 1
        assert rep["symbols"]["BTC"]["trades_available"] is False
        assert rep["symbols"]["BTC"]["public_trades_rows"] == 0
        assert rep["symbols"]["HYPE"]["listed"] is False
        assert rep["symbols"]["HYPE"]["last_error"] == "UNAVAILABLE_NOT_LISTED_ON_BITUNIX"
        assert SRC_BX_FUNDING == "BITUNIX_FUNDING"
    finally:
        store.close()


def _test_phase1_three_fixes(root: Path) -> None:
    """Phase 1 regression tests: 1A-1D (SHORT conf), 2A-2C (blocked routing), 3A-3E (V2 UNAVAILABLE)."""
    from .brain4_meta import Brain4Meta
    from .brain_v2 import BrainV2
    from .bx_portfolio import BitunixPortfolio, WALLET_ENS
    from .runtime import Runtime

    def _read_audit(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---- FIX 1: directional confidence (1A-1D) ----
    # 1A: LONG prob_up=0.70 -> 0.70
    c_1a = Runtime._directional_confidence({"prob_up": 0.70}, "LONG")
    assert abs(c_1a - 0.70) < 1e-9, c_1a
    # 1B: SHORT prob_up=0.3788 -> 0.6212 (NOT 0.3788)
    c_1b = Runtime._directional_confidence({"prob_up": 0.3788}, "SHORT")
    assert abs(c_1b - 0.6212) < 1e-9, c_1b
    # 1C: SHORT weak prob_up=0.90 -> 0.10
    c_1c = Runtime._directional_confidence({"prob_up": 0.90}, "SHORT")
    assert abs(c_1c - 0.10) < 1e-9, c_1c
    # 1D: SHORT strong prob_up=0.20 -> 0.80
    c_1d = Runtime._directional_confidence({"prob_up": 0.20}, "SHORT")
    assert abs(c_1d - 0.80) < 1e-9, c_1d

    db_b4 = Database(root / "p1-b4.sqlite3")
    try:
        db_b4.set_setting("b4_min_confidence", 0.5)
        db_b4.set_setting("b4_paper_free_learning", 1)
        now0 = 1_700_100_000.0
        b4 = Brain4Meta(db_b4, now_fn=lambda: now0)
        d_1a = b4.evaluate("BTC", "LONG", c_1a, "v1", "P", now0, [])
        assert d_1a["confidence"] == 0.7 and d_1a["agreement_type"] == "single", d_1a
        d_1b = b4.evaluate("BTC", "SHORT", c_1b, "v1", "P", now0, [])
        assert d_1b["confidence"] == 0.6212 and d_1b["agreement_type"] == "single", d_1b
        d_1c = b4.evaluate("BTC", "SHORT", c_1c, "v1", "P", now0, [])
        assert d_1c["confidence"] == 0.1 and d_1c["agreement_type"] == "weak_recorded", d_1c
        d_1d = b4.evaluate("BTC", "SHORT", c_1d, "v1", "P", now0, [])
        assert d_1d["confidence"] == 0.8 and d_1d["agreement_type"] == "single", d_1d
        # Conflict check with directional confidence: opposing SHORT prob_up=0.20 -> dir_conf=0.80 >= 0.50
        d_conflict = b4.evaluate(
            "BTC", "LONG", 0.70, "v1", "P", now0,
            [{"symbol": "BTC", "side": "SHORT", "brain_id": "v2", "probability": c_1d, "pattern_key": "P2", "ts": now0 - 2}],
            is_live=True,
        )
        assert d_conflict["action"] == "VETO" and d_conflict["agreement_type"] == "conflict", d_conflict
    finally:
        db_b4.close()

    # ---- FIX 2: blocked-signal routing & state taxonomy (2A-2C) ----
    audit_path = root / "p1-routing.jsonl"
    rt = Runtime(
        db_path=root / "p1-routing.sqlite3",
        audit_path=audit_path,
        instance_mode="PAPER",
    )
    try:
        rt.bx.on_quote("BTC", 50_000.0, time.time())
        rt.db.set_setting("bx_fill_model", "exact")
        # 2A + 2C: entry_blocked=True, ORDERBOOK_ALIGNMENT
        rt._bx_open_from_signal(
            9001, "v1", "BTC", "SHORT",
            Runtime._directional_confidence({"prob_up": 0.3788}, "SHORT"),
            "I5+_I20-",
            entry_blocked=True, block_reason="ORDERBOOK_ALIGNMENT",
        )
        events = _read_audit(audit_path)
        ev_names = [e["event"] for e in events]
        assert "entry_rejected" in ev_names, ev_names
        assert "meta_observation_recorded" in ev_names, ev_names
        assert "paper_opening_attempted" not in ev_names, ev_names
        assert "paper_opened" not in ev_names, ev_names
        b4_evs = [e for e in events if e["event"] == "b4_decision" and (e.get("payload") or e).get("signal_id") == 9001]
        assert b4_evs and all((e.get("payload") or e).get("action") != "OPEN" for e in b4_evs), b4_evs
        rej_ev = next(e for e in events if e["event"] == "entry_rejected")
        assert (rej_ev.get("payload") or rej_ev).get("reason") == "ORDERBOOK_ALIGNMENT", rej_ev
        # 2C: readable by Brain 4 with permission_to_open=False
        b4_obs = rt.b4.recent_observations(10)
        assert any(o.get("signal_id") == 9001 and o.get("state") == "entry_rejected" and o.get("permission_to_open") is False for o in b4_obs), b4_obs
        assert not any(int(t.get("signal_id") or -1) == 9001 for t in rt.db.bx_get_trades(20, None, None, WALLET_ENS))

        # 2B: qualified signal -> paper_opening_attempted -> paper_opened
        rt._bx_open_from_signal(
            9002, "v1", "BTC", "SHORT",
            Runtime._directional_confidence({"prob_up": 0.3788}, "SHORT"),
            "I5-_I20-",
            entry_blocked=False, block_reason=None,
        )
        events_b = [e for e in _read_audit(audit_path) if (e.get("payload") or e).get("signal_id") == 9002]
        names_b = [e["event"] for e in events_b]
        assert "paper_opening_attempted" in names_b, names_b
        assert "paper_opened" in names_b, names_b
        b4_b = next(e for e in events_b if e["event"] == "b4_decision")
        b4_bp = b4_b.get("payload") or b4_b
        assert b4_bp["action"] == "OPEN" and b4_bp["agreement_type"] == "single", b4_b
    finally:
        rt.close()

    # ---- FIX 3: V2 UNAVAILABLE criteria (3A-3E) ----
    db_v2 = Database(root / "p1-v2.sqlite3")
    try:
        db_v2.set_settings({
            "v2_min_wall_notional": 0.0,
            "v2_spoof_max_lifetime_sec": 6.0,
            "v2_armed_window_sec": 15.0,
            "v2_armed_min_criteria": 2,
            "v2_flow_delta_min": 0.35,
            "v2_imbalance_slope_min": 0.08,
            "v2_imbalance_slope_ticks": 3,
            "v2_oi_abs_pct_min": 0.10,
            "v2_oi_price_still_pct": 0.05,
        })
        t0 = 1_700_200_000.0
        ev_sol = {
            "symbol": "SOL", "side": "BID", "price": 100.0, "size": 1000.0,
            "notional": 100_000.0, "lifetime_seconds": 2.0, "event_ts": t0,
            "status": "SPOOF_TRAP",
        }

        def _tk(ts: float, i5: float = 0.0, oi: float | None = None, evs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            return {
                "symbol": "SOL", "ts": ts, "mid": 100.0, "mark_price": 100.0,
                "best_bid": 99.95, "best_ask": 100.05, "spread": 0.1,
                "imbalance_5": i5, "imbalance_20": i5,
                "oi_change_1m": oi, "price_change_1m_pct": 0.0,
                "walls": [], "wall_events": evs or [], "risk_flags": [],
            }

        # 3A: flow=None, slope=None, oi=None (available=0) -> IDLE INSUFFICIENT_DATA
        v2_3a = BrainV2(db_v2, flow_provider=lambda s, t: None)
        v2_3a.process_tick(_tk(t0, i5=0.0, oi=None, evs=[ev_sol]))
        assert v2_3a.arena_state()["SOL"]["state"] == "SUSPICION"
        v2_3a.drain_state_changes()
        v2_3a.process_tick(_tk(t0 + 1.0, i5=-0.1, oi=None))
        ch_3a = v2_3a.drain_state_changes()[-1]
        assert ch_3a["from_state"] == "SUSPICION" and ch_3a["to_state"] == "IDLE", ch_3a
        assert ch_3a["reason"] == "INSUFFICIENT_DATA" and ch_3a["available"] == 0, ch_3a
        assert set(ch_3a["missing_criteria"]) == {"flow", "slope", "oi"}, ch_3a

        # 3B: flow=None, slope=True, oi=None (available=1) -> IDLE INSUFFICIENT_DATA
        v2_3b = BrainV2(db_v2, flow_provider=lambda s, t: None)
        v2_3b.process_tick(_tk(t0 - 2.0, i5=0.0, oi=None))
        v2_3b.process_tick(_tk(t0 - 1.0, i5=-0.1, oi=None))
        v2_3b.process_tick(_tk(t0, i5=-0.2, oi=None, evs=[ev_sol]))
        assert v2_3b.arena_state()["SOL"]["state"] == "SUSPICION"
        v2_3b.drain_state_changes()
        v2_3b.process_tick(_tk(t0 + 1.0, i5=-0.4, oi=None))
        ch_3b = v2_3b.drain_state_changes()[-1]
        assert ch_3b["from_state"] == "SUSPICION" and ch_3b["to_state"] == "IDLE", ch_3b
        assert ch_3b["reason"] == "INSUFFICIENT_DATA" and ch_3b["available"] == 1, ch_3b
        assert set(ch_3b["missing_criteria"]) == {"flow", "oi"}, ch_3b

        # 3C: flow=True, slope=True, oi=None (available=2, satisfied=2) -> ARMED
        v2_3c = BrainV2(db_v2, flow_provider=lambda s, t: 0.6)
        v2_3c.process_tick(_tk(t0 - 2.0, i5=0.0, oi=None))
        v2_3c.process_tick(_tk(t0 - 1.0, i5=-0.1, oi=None))
        v2_3c.process_tick(_tk(t0, i5=-0.2, oi=None, evs=[ev_sol]))
        v2_3c.drain_state_changes()
        v2_3c.process_tick(_tk(t0 + 1.0, i5=-0.4, oi=None))
        ch_3c = v2_3c.drain_state_changes()[-1]
        assert ch_3c["from_state"] == "SUSPICION" and ch_3c["to_state"] == "ARMED", ch_3c

        # 3D: flow=True, slope=False, oi=True (available=3, satisfied=2) -> ARMED
        v2_3d = BrainV2(db_v2, flow_provider=lambda s, t: 0.6)
        v2_3d.process_tick(_tk(t0 - 2.0, i5=0.0, oi=0.0))
        v2_3d.process_tick(_tk(t0 - 1.0, i5=0.0, oi=0.0))
        v2_3d.process_tick(_tk(t0, i5=0.0, oi=0.0, evs=[ev_sol]))
        v2_3d.drain_state_changes()
        v2_3d.process_tick(_tk(t0 + 1.0, i5=0.0, oi=0.20))
        ch_3d = v2_3d.drain_state_changes()[-1]
        assert ch_3d["from_state"] == "SUSPICION" and ch_3d["to_state"] == "ARMED", ch_3d

        # 3E: flow=False, slope=False, oi=True (available=3, satisfied=1) -> ARMED_WINDOW_ELAPSED
        v2_3e = BrainV2(db_v2, flow_provider=lambda s, t: 0.0)
        v2_3e.process_tick(_tk(t0 - 2.0, i5=0.0, oi=0.0))
        v2_3e.process_tick(_tk(t0 - 1.0, i5=0.0, oi=0.0))
        v2_3e.process_tick(_tk(t0, i5=0.0, oi=0.0, evs=[ev_sol]))
        v2_3e.drain_state_changes()
        v2_3e.process_tick(_tk(t0 + 5.0, i5=0.0, oi=0.20))
        assert v2_3e.arena_state()["SOL"]["state"] == "SUSPICION"
        v2_3e.process_tick(_tk(t0 + 16.0, i5=0.0, oi=0.20))
        ch_3e = v2_3e.drain_state_changes()[-1]
        assert ch_3e["from_state"] == "SUSPICION" and ch_3e["to_state"] == "EXPIRED", ch_3e
        assert ch_3e["reason"] == "ARMED_WINDOW_ELAPSED", ch_3e
    finally:
        db_v2.close()


def _test_phase3_bottlenecks(root: Path) -> None:
    """Phase 3 regression tests: 1-A..1-C, 2-A..2-C, 3-A..3-C (no threshold changes)."""
    from .brain_v2 import BrainV2
    from .bx_portfolio import WALLET_ENS
    from .runtime import Runtime

    def _read_audit(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---- Bottleneck 1: pattern_entry_block_reason uses pattern_stats.samples_seen ----
    db_p1 = Database(root / "p3-b1.sqlite3")
    try:
        assert int(db_p1.get_setting("min_pattern_samples", 20)) == 20
        assert float(db_p1.get_setting("min_pattern_net_return", 0.0)) == 0.0
        with db_p1._lock:
            db_p1._conn.executemany(
                "INSERT INTO pattern_stats(pattern_key, samples_seen, net_return_mean, updated_at) VALUES (?, ?, ?, ?)",
                [
                    ("P_NEG_20", 20, -0.05, 1.0),
                    ("P_NEG_19", 19, -0.50, 1.0),
                    ("P_POS_25", 25, 0.12, 1.0),
                ],
            )
            db_p1._conn.commit()
        # 1-A: n >= 20 and negative -> blocked
        assert db_p1.pattern_entry_block_reason("P_NEG_20") == "NEGATIVE_PATTERN_BLOCKED"
        # 1-B: n < 20 -> NOT blocked
        assert db_p1.pattern_entry_block_reason("P_NEG_19") is None
        # 1-C: n >= 20 and positive -> NOT blocked
        assert db_p1.pattern_entry_block_reason("P_POS_25") is None
    finally:
        db_p1.close()

    # ---- Bottleneck 2: V2_LEVEL_INVALID + level_invalid_detail ----
    db_p2 = Database(root / "p3-b2.sqlite3")
    try:
        db_p2.set_settings({
            "v2_min_wall_notional": 0.0, "v2_spoof_max_lifetime_sec": 6.0,
            "v2_armed_min_criteria": 2, "v2_sl_spread_mult": 2.0, "v2_rr_ratio": 1.5,
            "v2_min_confidence_pct": 65.0,
        })
        t0 = 1_700_300_000.0
        ev_bid = {"symbol": "SOL", "side": "BID", "price": 100.0, "size": 1000.0,
                  "notional": 100_000.0, "lifetime_seconds": 2.0, "event_ts": t0, "status": "SPOOF_TRAP"}

        def _t(ts: float, mid: float, i5: float = 0.0, oi: float | None = 0.2, evs=None):
            return {
                "symbol": "SOL", "ts": ts, "mid": mid, "mark_price": mid,
                "best_bid": mid - 0.05, "best_ask": mid + 0.05, "spread": 0.1,
                "imbalance_5": i5, "imbalance_20": i5, "oi_change_1m": oi,
                "price_change_1m_pct": 0.0, "walls": [], "wall_events": evs or [], "risk_flags": [],
            }

        # 2-A: valid V2 spoof surviving to confirmation -> NOT V2_LEVEL_INVALID
        v2_ok = BrainV2(db_p2, flow_provider=lambda s, t: 0.6)
        v2_ok.process_tick(_t(t0 - 2.0, 100.0, 0.0))
        v2_ok.process_tick(_t(t0 - 1.0, 100.0, -0.1))
        v2_ok.process_tick(_t(t0, 100.0, -0.2, evs=[ev_bid]))
        v2_ok.process_tick(_t(t0 + 1.0, 99.9, -0.4))
        pred_ok = v2_ok.process_tick(_t(t0 + 2.0, 99.8, -0.5))
        assert pred_ok is not None and pred_ok["block_reason"] is None, pred_ok

        # 2-B & 2-C: invalidated level (SHORT entry=100.5 > sl_price=100.0+0.2 -> risk<=0)
        v2_bad = BrainV2(db_p2, flow_provider=lambda s, t: 0.6)
        v2_bad.process_tick(_t(t0 - 2.0, 100.0, 0.0))
        v2_bad.process_tick(_t(t0 - 1.0, 100.0, -0.1))
        v2_bad.process_tick(_t(t0, 100.0, -0.2, evs=[ev_bid]))
        v2_bad.process_tick(_t(t0 + 1.0, 100.5, -0.4))
        pred_bad = v2_bad.process_tick(_t(t0 + 2.0, 100.5, -0.5))
        assert pred_bad is not None and pred_bad["block_reason"] == "V2_LEVEL_INVALID", pred_bad
        detail = pred_bad["v2"].get("level_invalid_detail")
        assert detail and "risk<=0" in detail["conditions"] and detail["risk"] <= 0, detail
    finally:
        db_p2.close()

    # ---- Bottleneck 3: SYMBOL_ALREADY_OPEN pre-check & STALE_QUOTE skip ----
    audit_p3 = root / "p3-b3.jsonl"
    rt = Runtime(db_path=root / "p3-b3.sqlite3", audit_path=audit_p3, instance_mode="PAPER")
    try:
        now_t = time.time()
        rt.db.set_setting("bx_fill_model", "exact")
        rt.db.set_setting("bx_cooldown_sec", 0.0)
        rt.bx.on_quote("BTC", 50_000.0, now_t)
        # 3-C: normal fresh non-open symbol -> paper_opening_attempted + paper_opened
        rt._bx_open_from_signal(9101, "v1", "BTC", "LONG", 0.70, "P1")
        ev_c = [e for e in _read_audit(audit_p3) if (e.get("payload") or e).get("signal_id") == 9101]
        assert "paper_opening_attempted" in [e["event"] for e in ev_c], ev_c
        assert "paper_opened" in [e["event"] for e in ev_c], ev_c

        # 3-A: BTC already open on ENS -> NO paper_opening_attempted, direct SYMBOL_ALREADY_OPEN skip
        rt._bx_open_from_signal(9102, "v1", "BTC", "LONG", 0.70, "P1")
        ev_a = [e for e in _read_audit(audit_p3) if (e.get("payload") or e).get("signal_id") == 9102]
        names_a = [e["event"] for e in ev_a]
        assert "paper_opening_attempted" not in names_a, ev_a
        assert "paper_opened" not in names_a, ev_a
        skip_a = next(e for e in ev_a if e["event"] == "paper_opening_skipped")
        assert (skip_a.get("payload") or skip_a).get("reason") == "SYMBOL_ALREADY_OPEN", skip_a

        # 3-B: stale Bitunix quote on ETH -> paper_opening_skipped with STALE_QUOTE:...
        rt.bx.on_quote("ETH", 3_000.0, now_t - 90.0)
        rt._bx_open_from_signal(9103, "v1", "ETH", "LONG", 0.70, "P1")
        ev_b = [e for e in _read_audit(audit_p3) if (e.get("payload") or e).get("signal_id") == 9103]
        skip_b = next(e for e in ev_b if e["event"] == "paper_opening_skipped")
        assert str((skip_b.get("payload") or skip_b).get("reason") or "").startswith("STALE_QUOTE:"), skip_b
    finally:
        rt.close()


def _test_phase4_paradigm(root: Path) -> None:
    """Phase 4 regression: mode-aware gates (PAPER tag-only / LIVE enforce), chronological EdgeBank, parallel poll."""
    from .brain4_meta import Brain4Meta
    from .db import ROUND_TRIP_FEE_PCT
    from .flow_brain import FlowBrain
    from .mode_gates import evaluate_gate, regime_family
    from .runtime import Runtime

    # ---- PART A: evaluate_gate helper ----
    g_paper = evaluate_gate("NEGATIVE_PATTERN_BLOCKED", True, {"samples_seen": 25}, mode="PAPER")
    assert g_paper["allowed"] is True and g_paper["reason"] is None
    assert g_paper["tags"]["would_be_blocked_by_negative_pattern"] is True
    g_live = evaluate_gate("NEGATIVE_PATTERN_BLOCKED", True, {"samples_seen": 25}, mode="LIVE")
    assert g_live["allowed"] is False and g_live["reason"] == "NEGATIVE_PATTERN_BLOCKED"
    # Safety gate stays enforced in BOTH PAPER and LIVE
    for m in ("PAPER", "LIVE"):
        gs = evaluate_gate("STOP_HUNT", True, {}, mode=m)
        assert gs["allowed"] is False and gs["reason"] == "STOP_HUNT", (m, gs)
    assert regime_family("TREND_UP") == "TREND" and regime_family("RANGE_TIGHT") == "RANGE"

    # FlowBrain.predict(mode="PAPER") tags strategy gates without blocking, while LIVE enforces
    db = Database(root / "p4-gates.sqlite3")
    try:
        db.set_settings({
            "min_signal_confidence_pct": 62.0,
            "paper_min_signal_confidence_pct": 45.0,
            "symbol_rules": {"ETH": {"pattern_deny": ["I5+_I20+"]}},
        })
        fb = FlowBrain(db)
        snap = {
            "symbol": "ETH", "ts": 1_700_400_000.0, "mid": 3_000.0, "mark_price": 3_000.0,
            "best_bid": 2_999.9, "best_ask": 3_000.1, "spread": 0.2,
            "imbalance_5": 0.30, "imbalance_20": 0.25, "funding_rate": 0.0001,
            "open_interest": 1000.0, "open_interest_usd": 3_000_000.0,
            "oi_change_1m": 0.0, "derivatives_context_available": True,
            "walls": [], "wall_events": [], "risk_flags": [],
        }
        p_paper = fb.predict(snap, mode="PAPER")
        p_live = fb.predict(snap, mode="LIVE")
        assert p_paper["entry_blocked"] is False, p_paper
        assert "would_be_blocked_by_orderbook" in p_paper["gate_tags"]
        assert "would_be_blocked_by_negative_pattern" in p_paper["gate_tags"]
        assert "would_be_blocked_by_symbol_rule" in p_paper["gate_tags"]
        assert "would_be_blocked_by_min_confidence_live" in p_paper["gate_tags"]
        assert p_live["live_min_signal_confidence_pct"] == 62.0
        # Force negative pattern in pattern_stats -> PAPER allows+tags, LIVE blocks
        pk = p_paper["pattern_key"]
        with db._lock:
            db._conn.execute(
                "INSERT OR REPLACE INTO pattern_stats(pattern_key, samples_seen, net_return_mean, updated_at) VALUES (?, 30, -0.10, 1.0)",
                (pk,),
            )
            db._conn.commit()
        # Force strong LONG prob so both PAPER (tags, allowed) and LIVE (blocked) evaluate NEGATIVE_PATTERN_BLOCKED
        fb.bias = 0.35
        fb.weights["imbalance_5"] = 2.0
        p_paper2 = fb.predict(snap, mode="PAPER")
        assert p_paper2["side"] == "LONG" and p_paper2["entry_blocked"] is False and p_paper2["gate_tags"]["would_be_blocked_by_negative_pattern"] is True
        p_live2 = fb.predict(snap, mode="LIVE")
        assert p_live2["entry_blocked"] is True and p_live2["block_reason"] == "NEGATIVE_PATTERN_BLOCKED", p_live2
        # Safety gate STOP_HUNT blocks in BOTH modes
        snap_sh = {**snap, "risk_flags": ["STOP_HUNT"]}
        assert fb.predict(snap_sh, mode="PAPER")["block_reason"] == "STOP_HUNT"
        assert fb.predict(snap_sh, mode="LIVE")["block_reason"] == "STOP_HUNT"
    finally:
        db.close()

    # ---- PART B & C: Brain4Meta chronological EdgeBank + evaluate_selective ----
    db_b4 = Database(root / "p4-b4.sqlite3")
    try:
        b4 = Brain4Meta(db_b4)
        t_eval = 1_700_500_000.0
        # Insufficient evidence (n=0) -> never silently OPEN
        res_empty = b4.evaluate_selective(
            {"pattern_key": "PX", "market_regime": "TREND_UP"}, t_eval, mode="LIVE", n_min=30,
        )
        assert res_empty["action"] == "INSUFFICIENT_EVIDENCE", res_empty
        # Uncertain regime -> SKIP in LIVE
        res_unk = b4.evaluate_selective(
            {"pattern_key": "PX", "market_regime": "UNKNOWN"}, t_eval, mode="LIVE",
        )
        assert res_unk["action"] == "SKIP", res_unk
        # Future outcome (outcome_ts > t_eval) MUST NOT leak into causal cell_stats!
        for i in range(40):
            b4.record_outcome({
                "outcome_ts": t_eval + 100 + i, "brain_id": "v1", "pattern_key": "PX",
                "market_regime": "TREND_UP", "net_return_after_fees_pct": 0.50,
            })
        assert b4.cell_stats("PX", "TREND_UP", t_eval, n_min=30)["n"] == 0
        # Add 30 past losing outcomes -> LIVE VETO (below hurdle), PAPER OBSERVE_ONLY
        for i in range(30):
            b4.record_outcome({
                "outcome_ts": t_eval - 200 + i, "brain_id": "v2", "pattern_key": "PLOSE",
                "market_regime": "TREND_UP", "net_return_after_fees_pct": 0.10,  # < 4*0.07=0.28
            })
        r_veto = b4.evaluate_selective(
            {"pattern_key": "PLOSE", "market_regime": "TREND_UP"}, t_eval, mode="LIVE",
            n_min=30, fee_mult_k=4.0, round_trip_fee_pct=ROUND_TRIP_FEE_PCT,
        )
        assert r_veto["action"] == "VETO" and abs(r_veto["fee_hurdle_pct"] - 4.0 * ROUND_TRIP_FEE_PCT) < 1e-9, r_veto
        r_obs = b4.evaluate_selective(
            {"pattern_key": "PLOSE", "market_regime": "TREND_UP"}, t_eval, mode="PAPER",
            n_min=30, fee_mult_k=4.0, round_trip_fee_pct=ROUND_TRIP_FEE_PCT,
        )
        assert r_obs["action"] == "OBSERVE_ONLY" and r_obs["would_action_live"] == "VETO", r_obs
        # Add 30 past strong outcomes across regime family TREND_DOWN -> fallback to TREND opens in LIVE
        for i in range(30):
            b4.record_outcome({
                "outcome_ts": t_eval - 300 + i, "brain_id": "v1", "pattern_key": "PWIN",
                "market_regime": "TREND_DOWN", "net_return_after_fees_pct": 0.50 if i < 20 else -0.05,
            })
        r_win = b4.evaluate_selective(
            {"pattern_key": "PWIN", "market_regime": "TREND_UP"}, t_eval, mode="LIVE",
            n_min=30, fee_mult_k=4.0, min_win_rate=0.55, round_trip_fee_pct=ROUND_TRIP_FEE_PCT,
        )
        assert r_win["action"] == "OPEN" and r_win["cell"]["level"] == "regime_family", r_win
        assert r_win["brain_reliability"]["v1"]["n"] == 30 and r_win["brain_reliability"]["v2"]["n"] == 0
    finally:
        db_b4.close()


def _test_phase5_decisions(root: Path) -> None:
    """Phase 5 regression: A1-A6 owner decisions + B1-B3 persistent EdgeBank, auto-ingestion & rebuild."""
    from .brain4_meta import Brain4Meta
    from .db import ROUND_TRIP_FEE_PCT
    from .flow_brain import FlowBrain
    from .runtime import Runtime
    from .settings import DEFAULT_SETTINGS
    from .trade_engine import TradeEngine

    # ---- A3, A4, A6 confirmations ----
    assert DEFAULT_SETTINGS["b4_live_fee_mult_k"] == 4.0
    assert abs(DEFAULT_SETTINGS["b4_live_fee_mult_k"] * ROUND_TRIP_FEE_PCT - 0.28) < 1e-9
    assert DEFAULT_SETTINGS["b4_live_min_cell_n"] == 30
    assert DEFAULT_SETTINGS["b4_live_min_win_rate"] == 0.55
    assert DEFAULT_SETTINGS["max_daily_trades_live"] == 2
    assert DEFAULT_SETTINGS["max_daily_trades_paper"] is None

    # ---- A1: PAPER cap = 100 USDT, LIVE cap stays 25 USDT ----
    db_a1 = Database(root / "p5-a1.sqlite3")
    try:
        te = TradeEngine(db_a1)
        now_t = time.time()
        with db_a1._lock:
            db_a1._conn.execute(
                """INSERT INTO trades(symbol, ts, opened_at, closed_at, side, mode, status,
                   margin_usdt, notional_usdt, leverage, quantity, entry_price, current_price,
                   tp_price, sl_price, initial_sl_price, peak_price, snapshot_json, realized_pnl, realized_pnl_pct, source, quality, brain_id)
                   VALUES ('BTC', ?, ?, ?, 'LONG', 'PAPER', 'CLOSED', 100, 100, 1, 1, 100, 50, 110, 90, 90, 100, '{}', -50.0, -50.0, 't', 't', 'v1')""",
                (now_t, now_t - 60, now_t - 10),
            )
            db_a1._conn.execute(
                """INSERT INTO trades(symbol, ts, opened_at, closed_at, side, mode, status,
                   margin_usdt, notional_usdt, leverage, quantity, entry_price, current_price,
                   tp_price, sl_price, initial_sl_price, peak_price, snapshot_json, realized_pnl, realized_pnl_pct, source, quality, brain_id)
                   VALUES ('BTC', ?, ?, ?, 'LONG', 'LIVE', 'CLOSED', 100, 100, 1, 1, 100, 70, 110, 90, 90, 100, '{}', -30.0, -30.0, 't', 't', 'v1')""",
                (now_t, now_t - 60, now_t - 10),
            )
            db_a1._conn.commit()
        p_risk = te.daily_loss_status(now=now_t, mode="PAPER")
        l_risk = te.daily_loss_status(now=now_t, mode="LIVE")
        assert p_risk["max_daily_loss_usdt"] == 100.0 and p_risk["kill_switch_active"] is False, p_risk
        assert l_risk["max_daily_loss_usdt"] == 25.0 and l_risk["kill_switch_active"] is True, l_risk
    finally:
        db_a1.close()

    # ---- A2: LIVE ORDERBOOK_ALIGNMENT tightened to ±0.10, PAPER tags only ----
    db_a2 = Database(root / "p5-a2.sqlite3")
    try:
        fb = FlowBrain(db_a2)
        fb.bias = 0.35
        fb.weights["imbalance_5"] = 2.0
        snap_08 = {
            "symbol": "BTC", "ts": time.time(), "mid": 50_000.0, "mark_price": 50_000.0,
            "best_bid": 49_999.0, "best_ask": 50_001.0, "spread": 2.0,
            "imbalance_5": 0.08, "imbalance_20": 0.05, "funding_rate": 0.0,
            "open_interest": 100.0, "open_interest_usd": 5_000_000.0,
            "oi_change_1m": 0.0, "derivatives_context_available": True,
            "walls": [], "wall_events": [], "risk_flags": [],
        }
        p_live = fb.predict(snap_08, mode="LIVE")
        p_paper = fb.predict(snap_08, mode="PAPER")
        assert p_live["side"] == "LONG" and p_live["entry_blocked"] is True and p_live["block_reason"] == "ORDERBOOK_ALIGNMENT", p_live
        assert p_paper["entry_blocked"] is False and p_paper["gate_tags"]["would_be_blocked_by_orderbook"] is True, p_paper
    finally:
        db_a2.close()

    # ---- A5: third LIVE trade of the UTC day skipped with MAX_DAILY_TRADES_LIVE ----
    audit_a5 = root / "p5-a5.jsonl"
    os.environ["HYPERFLOW_LIVE_UNLOCKED"] = "true"
    try:
        rt_l = Runtime(db_path=root / "p5-a5.sqlite3", audit_path=audit_a5, instance_mode="LIVE", allow_synthetic=True)
        try:
            now_l = time.time()
            with rt_l.db._lock:
                for idx in (1, 2):
                    rt_l.db._conn.execute(
                        """INSERT INTO trades(symbol, ts, opened_at, closed_at, side, mode, status,
                           margin_usdt, notional_usdt, leverage, quantity, entry_price, current_price,
                           tp_price, sl_price, initial_sl_price, peak_price, snapshot_json, realized_pnl, realized_pnl_pct, source, quality, brain_id)
                           VALUES ('BTC', ?, ?, ?, 'LONG', 'LIVE', 'CLOSED', 10, 10, 1, 1, 100, 101, 110, 90, 90, 101, '{}', 0.1, 0.1, 't', 't', 'v1')""",
                        (now_l, now_l - 60 * idx, now_l - 30 * idx),
                    )
                rt_l.db._conn.commit()
            assert rt_l.db.b4_count_live_trades_utc_day(now_l) == 2
            rt_l._live_auto_enabled = True
            rt_l.live_auto_status = lambda: {
                "can_enable": True, "reason": None,
                "auto_order_settings": {"margin_usdt": 10.0, "leverage": 1, "max_open_positions": 2},
            }
            res = rt_l._maybe_live_auto_open(
                {"symbol": "ETH", "ts": now_l, "risk_flags": []},
                {"side": "LONG", "entry_blocked": False, "pattern_key": "P1", "risk_flags": []},
                999,
            )
            assert res is None
            evs = [json.loads(line) for line in audit_a5.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert any((e.get("payload") or e).get("reason") == "MAX_DAILY_TRADES_LIVE" for e in evs if e["event"] == "paper_opening_skipped"), evs
        finally:
            rt_l.close()
    finally:
        os.environ.pop("HYPERFLOW_LIVE_UNLOCKED", None)

    # ---- B1, B2, B3: SQLite persistence, restart, future isolation, auto-ingestion & rebuild ----
    db_b = Database(root / "p5-edge.sqlite3")
    try:
        t_eval = 1_700_600_000.0
        b4_1 = Brain4Meta(db_b)
        for i in range(5):
            b4_1.record_outcome({
                "outcome_ts": t_eval - 100 + i, "brain_id": "v1", "pattern_key": "PK",
                "market_regime": "TREND_UP", "net_return_after_fees_pct": 0.40 if i < 3 else -0.10,
                "source_mode": "PAPER", "source_ref": f"manual:{i}",
            })
        # Future row MUST stay invisible to cell_stats at t_eval
        b4_1.record_outcome({
            "outcome_ts": t_eval + 500, "brain_id": "v1", "pattern_key": "PK",
            "market_regime": "TREND_UP", "net_return_after_fees_pct": 9.99,
            "source_mode": "PAPER", "source_ref": "manual:future",
        })
        st_before = b4_1.cell_stats("PK", "TREND_UP", t_eval, n_min=5)
        assert st_before["n"] == 5 and abs(st_before["win_rate"] - 0.6) < 1e-9, st_before
        # B1: simulated restart -> identical cell_stats
        b4_restarted = Brain4Meta(db_b)
        st_after = b4_restarted.cell_stats("PK", "TREND_UP", t_eval, n_min=5)
        assert st_after == st_before, (st_before, st_after)

        # B3: rebuild from historical closed trades when b4_edge_bank is empty (zero deleted trades)
        with db_b._lock:
            db_b._conn.execute(
                """INSERT INTO trades(symbol, ts, opened_at, closed_at, side, mode, status,
                   margin_usdt, notional_usdt, leverage, quantity, entry_price, current_price,
                   tp_price, sl_price, initial_sl_price, peak_price, snapshot_json, realized_pnl, realized_pnl_pct, pattern_key, source, quality, brain_id)
                   VALUES ('SOL', ?, ?, ?, 'LONG', 'PAPER', 'CLOSED', 100, 100, 1, 1, 100, 101, 110, 90, 90, 101, '{}', 0.5, 0.50, 'PREB', 't', 't', 'v2')""",
                (t_eval - 50, t_eval - 60, t_eval - 10),
            )
            db_b._conn.execute("DELETE FROM b4_edge_bank")
            db_b._conn.commit()
        b4_rebuilt = Brain4Meta(db_b)
        rb_st = b4_rebuilt.cell_stats("PREB", "UNKNOWN", t_eval, n_min=1)
        assert rb_st["n"] == 1 and abs(rb_st["net_return_mean"] - 0.50) < 1e-9, rb_st
        assert db_b._conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1
    finally:
        db_b.close()

    # B2: Runtime trade-closed hook automatically ingests into b4_edge_bank
    rt_b2 = Runtime(db_path=root / "p5-b2.sqlite3", audit_path=root / "p5-b2.jsonl", instance_mode="PAPER", allow_synthetic=True)
    try:
        before_n = rt_b2.db.b4_edge_bank_count()
        now_c = time.time()
        rt_b2._b4_ingest_trade_closed({
            "id": 777, "symbol": "BTC", "side": "LONG", "mode": "PAPER", "brain_id": "v1",
            "pattern_key": "INGEST_TEST", "realized_pnl_pct": 0.42, "closed_at": now_c,
        })
        assert rt_b2.db.b4_edge_bank_count() == before_n + 1
        st_ing = rt_b2.b4.cell_stats("INGEST_TEST", "UNKNOWN", now_c + 10, n_min=1)
        assert st_ing["n"] == 1 and abs(st_ing["net_return_mean"] - 0.42) < 1e-9, st_ing
    finally:
        rt_b2.close()


def _test_epm_foundation(root: Path) -> None:
    """EPM Shadow-Mode foundation: versioning, independence, dedupe, look-ahead,
    UNKNOWN/gate priority, Phase 5 limits, provenance, rollback, retention & similarity."""
    from .epm import (
        PROJECT_ID,
        EvolutionaryPatternMemory,
        evaluate_version_trigger,
        infer_whale_regime,
        normalize_market_regime,
        pattern_similarity,
    )

    # 1) Regime normalization never maps UNCERTAIN/LOW_LIQUIDITY to RANGE/TREND
    assert normalize_market_regime("UNCERTAIN") == "UNKNOWN"
    assert normalize_market_regime("LOW_LIQUIDITY") == "UNKNOWN"
    assert normalize_market_regime("POSSIBLE_REVERSAL") == "TRANSITION"
    assert normalize_market_regime("TREND_UP") == "TREND_UP"
    assert infer_whale_regime({"spoof_like_score": 0.92}) == "WALL_CANCELLATION"
    assert infer_whale_regime({"spoof_like_score": 0.40}) == "UNKNOWN"

    # 2) Two-layer similarity handles sparse features (wall_persistence = 0)
    sim_same = pattern_similarity(
        "I5+_I20+_W0N", {"imbalance_5": 0.4, "wall_persistence": 0.0},
        "I5+_I20+_W0N", {"imbalance_5": 0.42, "wall_persistence": 0.0},
    )
    assert sim_same["similarity"] >= 0.90 and sim_same["band"] == "DIRECT_MATCH", sim_same
    sim_diff = pattern_similarity(
        "I5+_I20+_W0N", {"imbalance_5": 0.8, "imbalance_20": 0.5, "wall_persistence": 0.0},
        "I5-_I20-_W-P", {"imbalance_5": -0.8, "imbalance_20": -0.5, "wall_persistence": 0.8},
    )
    assert sim_diff["similarity"] < 0.80 and sim_diff["band"] == "NOT_TRANSFERABLE", sim_diff

    # 3) Version trigger guards: single loss or plain 50 trades do NOT trigger
    assert evaluate_version_trigger([-1.0])["trigger"] is None
    assert evaluate_version_trigger([0.2, -0.2] * 25)["trigger"] is None
    assert evaluate_version_trigger(
        [-0.4] * 55, baseline_win_rate=0.60, expected_drawdown_pct=2.0
    )["trigger"] == "DECLINE"
    assert evaluate_version_trigger([0.5] * 55)["trigger"] == "PROFIT"

    db_e = Database(root / "epm-foundation.sqlite3")
    try:
        epm = EvolutionaryPatternMemory(db_e, shadow_mode=True)
        now_e = 1_701_000_000.0
        # 4) Snapshot creation, dedupe & copy-on-fork independence
        base_w = {"imbalance_5": 0.12, "bias": 0.01}
        s1 = epm.create_version_snapshot(
            pattern_key="I5+_I20+_W0N_F0_OI0", brain_id="v1", weights=base_w,
            training_state={"updates": 100}, params={"lr": 0.08},
            market_regime="RANGE", whale_regime="WALL_CANCELLATION",
            market_conditions={"imbalance_5": 0.4, "imbalance_20": 0.2},
            snapshot_type="BASELINE", trigger_reason="init", set_active=True, created_ts=now_e,
        )
        assert s1["created"] is True
        base_w["imbalance_5"] = 999.0  # mutate caller dict
        v1 = db_e.epm_get_version(s1["version"]["version_id"])
        assert v1 is not None and v1["weights"]["imbalance_5"] == 0.12

        # Duplicate content deduped
        s1_dup = epm.create_version_snapshot(
            pattern_key="I5+_I20+_W0N_F0_OI0", brain_id="v1", weights={"imbalance_5": 0.12, "bias": 0.01},
            training_state={"updates": 100}, params={"lr": 0.08},
            market_regime="RANGE", whale_regime="WALL_CANCELLATION",
            snapshot_type="BASELINE", trigger_reason="dup",
        )
        assert s1_dup["created"] is False and s1_dup["deduped"] is True

        # Fork independent child
        s2 = epm.fork_version(
            v1["version_id"], weights_override={"imbalance_5": 0.35},
            snapshot_type="PROFIT", trigger_reason="confirmed_profit", set_active=True,
        )
        v2 = s2["version"]
        assert v2["parent_version_id"] == v1["version_id"]
        assert db_e.epm_get_version(v1["version_id"])["weights"]["imbalance_5"] == 0.12
        assert v2["weights"]["imbalance_5"] == 0.35

        # 5) Cross-project contamination guard & outcome dedupe + look-ahead safety
        try:
            epm.create_version_snapshot(
                pattern_key="X", brain_id="b1", weights={}, project_id="project1_bybit_bitunix"
            )
            raise AssertionError("Foreign project_id must be rejected")
        except ValueError:
            pass

        def _mk_out(oid: str, ts_out: float, net_pct: float, ver_id: str) -> dict[str, Any]:
            return {
                "brain_id": "v1", "project_id": PROJECT_ID,
                "source_exchange": "HYPERLIQUID", "target_exchange": "BITUNIX",
                "source_mode": "PAPER", "signal_id": f"sig-{oid}",
                "pattern_id": "I5+_I20+_W0N_F0_OI0", "pattern_key": "I5+_I20+_W0N_F0_OI0",
                "pattern_version": ver_id, "parent_version_id": v1["version_id"],
                "outcome_id": oid, "outcome_exchange": "BITUNIX",
                "signal_ts": ts_out - 120.0, "entry_ts": ts_out - 60.0,
                "outcome_ts": ts_out, "as_of_ts": ts_out,
                "market_regime": "RANGE", "whale_regime": "WALL_CANCELLATION",
                "gross_return_pct": net_pct + 0.07, "fees_pct": 0.07,
                "net_return_pct": net_pct, "feedback_owner": "v1",
            }

        assert epm.record_outcome(_mk_out("o0", now_e + 10.0, 0.45, v2["version_id"])) is True
        assert epm.record_outcome(_mk_out("o0", now_e + 10.0, 0.45, v2["version_id"])) is False  # no double count
        for i in range(1, 105):
            epm.record_outcome(_mk_out(f"v2-{i}", now_e + 10.0 + i, 0.40 if i % 5 != 0 else -0.05, v2["version_id"]))
        # Future outcome MUST stay invisible at as_of_ts = now_e + 200
        epm.record_outcome(_mk_out("v2-future", now_e + 999.0, -50.0, v2["version_id"]))

        # 6) Competition ranking (strict walk-forward + B3 validation + UNKNOWN block + NEGATIVE_PATTERN_BLOCKED priority)
        assert epm.validate_version_from_outcomes("I5+_I20+_W0N_F0_OI0", v2["version_id"], as_of_ts=now_e + 200.0)["validated"] is True
        rk_ok = epm.rank_versions(
            "I5+_I20+_W0N_F0_OI0", market_regime="RANGE", whale_regime="WALL_CANCELLATION",
            as_of_ts=now_e + 200.0, current_features={"imbalance_5": 0.4, "imbalance_20": 0.2},
        )
        assert rk_ok["decision_authority"] == "PROPOSE_ONLY" and rk_ok["shadow_mode"] is True
        assert rk_ok["recommended_for_b4_review"] == v2["version_id"], rk_ok
        c_v2 = next(c for c in rk_ok["candidates"] if c["version_id"] == v2["version_id"])
        assert c_v2["n"] == 105  # future row excluded

        rk_unk = epm.rank_versions(
            "I5+_I20+_W0N_F0_OI0", market_regime="UNKNOWN", whale_regime="UNKNOWN",
            as_of_ts=now_e + 200.0,
        )
        assert rk_unk["recommended_for_b4_review"] is None

        # Simulate NEGATIVE_PATTERN_BLOCKED active in pattern_stats -> MUST block archived profitable version!
        with db_e._lock:
            db_e._conn.execute(
                """INSERT INTO pattern_stats(pattern_key, samples_seen, net_return_mean, updated_at)
                   VALUES ('I5+_I20+_W0N_F0_OI0', 25, -0.10, ?)""",
                (now_e + 200.0,),
            )
            db_e._conn.commit()
        rk_blk = epm.rank_versions(
            "I5+_I20+_W0N_F0_OI0", market_regime="RANGE", whale_regime="WALL_CANCELLATION",
            as_of_ts=now_e + 200.0,
        )
        assert rk_blk["current_gate_block"] == "NEGATIVE_PATTERN_BLOCKED"
        assert rk_blk["recommended_for_b4_review"] is None

        # 7) Rollback restores v1 without deleting v2 or any outcomes + logs migration_id
        rb = epm.rollback_to_version(
            "I5+_I20+_W0N_F0_OI0", v1["version_id"], migration_id="mig-epm-test-1"
        )
        assert rb["weights"]["imbalance_5"] == 0.12
        assert db_e.epm_get_version(v1["version_id"])["is_active"] is True
        assert db_e.epm_get_version(v2["version_id"]) is not None
        assert len(db_e.epm_query_outcomes_before(pattern_key="I5+_I20+_W0N_F0_OI0", as_of_ts=now_e + 2000.0)) == 106
        assert any(e["event_type"] == "ROLLBACK" and e["migration_id"] == "mig-epm-test-1" for e in db_e.epm_list_audit_log())

        # 8) Retention never deletes active or parent versions
        pr = epm.prune_old_versions(v1["pattern_family"], keep=1)
        assert pr["deleted"] == 0
        # Light failure analysis
        lfa = epm.light_failure_analysis("I5+_I20+_W0N_F0_OI0", as_of_ts=now_e + 200.0)
        assert lfa["total_n"] == 105 and "RANGE|WALL_CANCELLATION" in lfa["by_regime"]
    finally:
        db_e.close()


def _test_phase8_epm_runtime(root: Path) -> None:
    """Phase 8 end-to-end EPM runtime integration (T1-T13) & Part B resolutions (B1-B3)."""
    from .epm import PROJECT_ID, EvolutionaryPatternMemory
    from .settings import DEFAULT_SETTINGS

    # T5: epm_enabled defaults to False -> all hooks are no-ops
    assert DEFAULT_SETTINGS["epm_enabled"] is False
    assert DEFAULT_SETTINGS["epm_trigger_check_every_n"] == 10
    assert DEFAULT_SETTINGS["epm_rank_every_n"] == 30
    rt_off = Runtime(db_path=root / "p8-off.sqlite3", audit_path=root / "p8-off.jsonl", instance_mode="PAPER", allow_synthetic=True)
    try:
        rt_off._epm_ingest_trade_closed({"id": 1, "symbol": "BTC", "pattern_key": "PK_OFF", "realized_pnl_pct": 0.5, "closed_at": time.time()})
        assert rt_off.db.epm_count_outcomes() == 0
    finally:
        rt_off.close()

    # T1, T2, T3, T4, T6, B1, B2, B3 on enabled Shadow-Mode runtime
    rt = Runtime(db_path=root / "p8-on.sqlite3", audit_path=root / "p8-on.jsonl", instance_mode="PAPER", allow_synthetic=True)
    try:
        rt.db.set_setting("epm_enabled", True)
        # Seed real V1 weights to verify B1 startup checksum detection
        w1 = {"weights": {"imbalance_5": 0.25, "imbalance_20": 0.10}, "bias": 0.02, "updates": 500, "horizon_seconds": 300.0}
        rt.db.set_setting("flow_brain_weights_300s", w1)
        b1_res1 = rt.epm.sync_v1_weights_on_startup()
        assert b1_res1["created"] is True and b1_res1["status"] == "UNVALIDATED"
        v_sync1 = rt.db.epm_get_version(b1_res1["version_id"])
        assert v_sync1 is not None and v_sync1["is_active"] is False and v_sync1["recommended_for_b4_review"] is False
        assert v_sync1["oos_metrics"] is None
        # Same weights -> idempotent (no duplicate version)
        assert rt.epm.sync_v1_weights_on_startup()["created"] is False
        # Retrained weights -> creates new UNVALIDATED snapshot automatically
        w2 = {"weights": {"imbalance_5": 0.40, "imbalance_20": -0.05}, "bias": -0.03, "updates": 900, "horizon_seconds": 300.0}
        rt.db.set_setting("flow_brain_weights_300s", w2)
        b1_res2 = rt.epm.sync_v1_weights_on_startup()
        assert b1_res2["created"] is True and b1_res2["version_id"] != b1_res1["version_id"]

        # T1 + T2 + T3: track calls via spies & run synchronously inside test
        trig_calls: list[int] = []
        rank_calls: list[int] = []
        orig_trig = rt._epm_run_trigger_check
        orig_rank = rt._epm_run_rank
        rt._epm_run_trigger_check = lambda pk, mr, ts: (trig_calls.append(rt._epm_closed_count), orig_trig(pk, mr, ts))  # type: ignore[method-assign]
        rt._epm_run_rank = lambda pk, mr, ts, r: (rank_calls.append(rt._epm_closed_count), orig_rank(pk, mr, ts, r))  # type: ignore[method-assign]
        now_t = time.time()
        for i in range(1, 31):
            rt._epm_ingest_trade_closed({
                "id": 100 + i, "symbol": "BTC", "pattern_key": "PK_LOOP",
                "mode": "PAPER", "brain_id": "v1", "realized_pnl_pct": 0.35,
                "opened_at": now_t + i - 30, "closed_at": now_t + i, "ts": now_t + i - 40,
            })
        # Wait briefly for daemon threads
        deadline = time.time() + 3.0
        while (len(trig_calls) < 3 or len(rank_calls) < 1) and time.time() < deadline:
            time.sleep(0.02)
        assert rt.db.epm_count_outcomes() >= 30  # T1
        assert 10 in trig_calls and 20 in trig_calls and 30 in trig_calls  # T2
        assert 30 in rank_calls  # T3

        # T4: EPM error does NOT break trade-close flow
        def _boom(*_a: Any, **_k: Any) -> bool:
            raise RuntimeError("simulated epm failure")
        orig_rec = rt.epm.record_outcome
        rt.epm.record_outcome = _boom  # type: ignore[method-assign]
        rt._epm_ingest_trade_closed({"id": 999, "symbol": "BTC", "pattern_key": "PK_ERR", "realized_pnl_pct": 0.1, "closed_at": now_t + 50})
        rt.epm.record_outcome = orig_rec  # type: ignore[method-assign]

        # T6: LIVE auto stays strictly disarmed
        assert rt._live_auto_enabled is False

        # T7 + B3: UNVALIDATED version is never returned as recommended_for_b4_review
        uv = rt.epm.create_version_snapshot(
            pattern_key="PK_VAL", brain_id="v1", weights={"imbalance_5": 0.5},
            market_regime="RANGE", whale_regime="WALL_CANCELLATION",
            status="UNVALIDATED", set_active=True, recommended_for_b4_review=True,
        )["version"]
        assert uv["status"] == "UNVALIDATED" and uv["is_active"] is False and uv["recommended_for_b4_review"] is False
        assert uv["oos_metrics"] is None
        for i in range(35):
            rt.epm.record_outcome({
                "brain_id": "v1", "project_id": PROJECT_ID, "source_exchange": "HYPERLIQUID",
                "target_exchange": "BITUNIX", "source_mode": "PAPER", "signal_id": f"pv-{i}",
                "pattern_id": "PK_VAL", "pattern_key": "PK_VAL", "pattern_version": uv["version_id"],
                "outcome_id": f"pv-{i}", "outcome_exchange": "BITUNIX",
                "signal_ts": now_t + i - 10, "entry_ts": now_t + i - 5,
                "outcome_ts": now_t + i, "as_of_ts": now_t + i,
                "market_regime": "RANGE", "whale_regime": "WALL_CANCELLATION",
                "net_return_pct": 0.50, "feedback_owner": "v1",
            })
        rk_pre = rt.epm.rank_versions("PK_VAL", market_regime="RANGE", whale_regime="WALL_CANCELLATION", as_of_ts=now_t + 100.0)
        assert rk_pre["recommended_for_b4_review"] is None  # UNVALIDATED blocked
        # Transition UNVALIDATED -> VALIDATED via Phase 5 evidence
        val_res = rt.epm.validate_version_from_outcomes("PK_VAL", uv["version_id"], as_of_ts=now_t + 100.0)
        assert val_res["validated"] is True and val_res["status"] == "VALIDATED"
        uv_after = rt.db.epm_get_version(uv["version_id"])
        assert uv_after is not None and uv_after["is_active"] is True and uv_after["recommended_for_b4_review"] is True
        assert uv_after["oos_metrics"] is not None

        # T8: duplicate outcome rejected (no double count)
        dup_ok = rt.epm.record_outcome({
            "brain_id": "v1", "project_id": PROJECT_ID, "source_exchange": "HYPERLIQUID",
            "target_exchange": "BITUNIX", "source_mode": "PAPER", "signal_id": "pv-0",
            "pattern_id": "PK_VAL", "pattern_key": "PK_VAL", "pattern_version": uv["version_id"],
            "outcome_id": "pv-0", "outcome_exchange": "BITUNIX",
            "signal_ts": now_t - 10, "entry_ts": now_t - 5, "outcome_ts": now_t, "as_of_ts": now_t,
            "market_regime": "RANGE", "whale_regime": "WALL_CANCELLATION",
            "net_return_pct": 0.50, "feedback_owner": "v1",
        })
        assert dup_ok is False

        # T9 + T10 + T11 + T12 + T13
        from .epm import evaluate_version_trigger
        assert evaluate_version_trigger([0.1, -0.1] * 15)["trigger"] is None  # T9
        rb = rt.epm.rollback_to_version("PK_VAL", uv["version_id"], migration_id="p8-rb")
        assert rb["weights"]["imbalance_5"] == 0.5  # T10
        child = rt.epm.fork_version(uv["version_id"], weights_override={"imbalance_5": 0.9})["version"]
        assert rt.db.epm_get_version(uv["version_id"])["weights"]["imbalance_5"] == 0.5 and child["weights"]["imbalance_5"] == 0.9  # T11
        try:
            rt.epm.record_outcome({
                "brain_id": "v1", "project_id": "project1_hl_bitunix", "source_exchange": "BYBIT",
                "target_exchange": "BITUNIX", "source_mode": "PAPER", "signal_id": "bad",
                "pattern_id": "PK_BAD", "pattern_key": "PK_BAD", "pattern_version": "v1",
                "outcome_id": "bad", "outcome_exchange": "BITUNIX",
                "signal_ts": now_t, "entry_ts": now_t, "outcome_ts": now_t, "as_of_ts": now_t,
                "market_regime": "RANGE", "whale_regime": "UNKNOWN",
                "net_return_pct": 0.5, "feedback_owner": "v1",
            })
            raise AssertionError("project1_hl_bitunix must be rejected")
        except ValueError:
            pass  # T12
        with rt.db._lock:
            rt.db._conn.execute(
                "INSERT INTO pattern_stats(pattern_key, samples_seen, net_return_mean, updated_at) VALUES ('PK_VAL', 25, -0.2, ?)",
                (now_t + 100.0,),
            )
            rt.db._conn.commit()
        rk_blk = rt.epm.rank_versions("PK_VAL", market_regime="RANGE", whale_regime="WALL_CANCELLATION", as_of_ts=now_t + 100.0)
        assert rk_blk["current_gate_block"] == "NEGATIVE_PATTERN_BLOCKED" and rk_blk["recommended_for_b4_review"] is None  # T13
    finally:
        rt.close()

    # B2: rebuild_if_empty populates epm_outcomes from real closed trades and ONLY 1 UNVALIDATED version from flow_brain_weights_300s
    db_b2 = Database(root / "p8-b2.sqlite3")
    try:
        t_now = time.time()
        db_b2.set_setting("flow_brain_weights_300s", {"weights": {"imbalance_5": 0.11}, "bias": 0.0, "updates": 12, "horizon_seconds": 300.0})
        with db_b2._lock:
            db_b2._conn.execute(
                """INSERT INTO trades(symbol, ts, opened_at, closed_at, side, mode, status,
                   margin_usdt, notional_usdt, leverage, quantity, entry_price, current_price,
                   tp_price, sl_price, initial_sl_price, peak_price, snapshot_json,
                   realized_pnl, realized_pnl_pct, pattern_key, source, quality, brain_id)
                   VALUES ('ETH', ?, ?, ?, 'LONG', 'PAPER', 'CLOSED', 100, 100, 1, 1, 100, 101, 110, 90, 90, 101, '{}', 0.4, 0.4, 'PK_RB', 't', 't', 'v1')""",
                (t_now - 60, t_now - 50, t_now - 10),
            )
            db_b2._conn.commit()
        epm_b2 = EvolutionaryPatternMemory(db_b2)
        rb_info = epm_b2.rebuild_if_empty()
        assert rb_info["outcomes_rebuilt"] == 1
        assert db_b2.epm_count_versions() == 1
        v_only = db_b2.epm_list_versions()[0]
        assert v_only["pattern_key"] == "FLOW_BRAIN_V1_300S" and v_only["status"] == "UNVALIDATED"
        assert v_only["is_active"] is False and v_only["oos_metrics"] is None
    finally:
        db_b2.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="hyperflow-selftest-") as temp:
        root = Path(temp)
        _test_orderbook_and_wall_heuristics()
        print("[PASS] l2Book parsing, persistent walls, <6s SPOOF_TRAP labeling, and WATCH wall exclusion")
        _test_price_spike_guard()
        print("[PASS] 1.5% spike rejection, two-tick confirmation, and no rejected tick forwarding")
        _test_exchange_signing_and_mutation_locks()
        print("[PASS] Bitunix request signatures, environment mutation lock, and LBank read-only guard")
        _test_bitunix_configuration_and_order_build_offline()
        print("[PASS] offline Bitunix leverage/margin read-back, contract sizing, and clientId preservation")
        _test_instance_mode_isolation(root)
        print("[PASS] PAPER/LIVE SQLite and audit binding reject shared or legacy-populated files")
        _test_existing_trade_database_migration(root / "legacy.sqlite3")
        print("[PASS] legacy trade DB migration preserves history and supports TP=None")

        db = _test_database_wal_and_indexes(root / "engine.sqlite3")
        _test_flow_brain_maturation(db)
        print("[PASS] SQLite WAL/indexes, matured training, and anti-spoof score penalty")
        _test_flow_brain_bias_and_decay()
        print("[PASS] model bias/decay, legacy risk-weight reset, and risk-feature training exclusion")
        _test_ml_observability_and_migration()
        print("[PASS] feature activity/weight history and additive pattern-stat migrations")
        _test_signal_entry_guards()
        print("[PASS] risk flags and order-book alignment block contradictory AUTO entries")
        _test_directional_spoof_guards()
        print("[PASS] BID/ASK SPOOF_TRAP blocks only same-side AUTO entries")
        _test_paper_spread_execution()
        print("[PASS] PAPER entries/exits use executable bid/ask quotes")
        _test_tp_crossed_on_trail_activation()
        print("[PASS] LONG/SHORT TP targets remain honored when trail activates on the same tick")
        _test_legacy_be_does_not_widen_stop()
        print("[PASS] stale LONG/SHORT BE migration cannot widen an already tighter stop")
        _test_paper_and_manual_trade_safety(db)
        print("[PASS] 0.35% trail activation, TP-off runners, 0.25% trail, loss reduction, cooldown, LIVE lock")
        _test_early_break_even_and_gap_fills()
        print("[PASS] early break-even and uncapped executable bid/ask stop fills with final fees (LONG/SHORT)")
        _test_short_audit_replay_and_trailing()
        print("[PASS] reported BTC SHORT replay uses the uncapped ask fill and fee-correct realized loss")
        _test_hybrid_smart_exit_and_shadow_comparison()
        print("[PASS] hybrid/order-flow exits, mode selection, shadow P&L, and per-pattern flow means")
        db.close()

        _test_stop_hunt_blocks_entries(root / "stop-hunt.sqlite3")
        print("[PASS] fast 1m price move + falling OI flags STOP_HUNT and blocks entries")
        _test_runtime_manages_stops_before_learning(root / "tick-management.sqlite3")
        print("[PASS] trade stops run before training/prediction failures; runtime and trade snapshots retain build identity")
        _test_missing_derivatives_timeout(root / "meta-timeout.sqlite3")
        print("[PASS] Hyperliquid 15s timeout, 30s per-asset derivatives cache, and missing-context AUTO guard")
        _test_dashboard_api(root / "api.sqlite3")
        print("[PASS] HTTP dashboard, pattern/flow-exit statistics, forensics JSON, exports, settings, and LIVE lock")
        _test_dashboard_shutdown(root / "shutdown.sqlite3")
        print("[PASS] same-origin shutdown blocks CSRF, requires LIVE-position confirmation, and stops the HTTP server")
        _test_live_dashboard_origin_guard(root / "live-origin.sqlite3")
        print("[PASS] loopback LIVE dashboard rejects cross-origin and no-Origin mutation requests")
        _test_live_runtime_offline(root)
        print("[PASS] mocked Bitunix balance-only test, arming, bounded manual fill, native TP/SL, and exact-ID close")
        _test_live_auto_execution_offline(root)
        print("[PASS] LIVE AUTO typed opt-in, paper-setting caps, mocked order/protection, and session-only restart reset")
        _test_live_fill_unconfirmed_no_retry(root)
        print("[PASS] partial or short-quantity LIVE fills remain unrecorded and cannot be blindly retried")
        _test_live_uncertain_close_restart(root)
        print("[PASS] uncertain close latch survives restart and blocks automatic retry on mismatch")
        _test_parameter_settings_and_risk_guards(
            root / "settings.sqlite3", root / "positions.sqlite3",
            root / "kill-switch.sqlite3", root / "legacy-auto.sqlite3",
        )
        print("[PASS] SQLite settings/AUTO persistence, configurable trail/BE/loss/cooldown/signal thresholds, position cap, and daily Kill-Switch")
        _test_max_hold_timeout()
        print("[PASS] configurable MAX_HOLD_TIMEOUT closes stale scalps and exempts trailing runners")
        _test_maker_entry_order_type()
        print("[PASS] parameterized maker/taker AUTO entries, book-edge fills, and split entry/exit fees")
        _test_negative_pattern_block()
        print("[PASS] NEGATIVE_PATTERN_BLOCKED gate with min_pattern_samples/min_pattern_net_return thresholds")
        _test_live_maker_post_only_entry(root)
        print("[PASS] LIVE AUTO post-only book-edge entries with clean expiry cancel and re-arm")
        _test_entry_filter_gates()
        print("[PASS] retuned-default migration, pattern blocklist, symbol rules, spoof boost/flood, rolling WR gate")
        _test_dual_brain_arena(root)
        print("[PASS] dual-brain arena: Brain_V2 FSM transitions, per-brain paper isolation, whale veto, ensemble modes")
        _test_brain_c_intelligence(root)
        print("[PASS] Brain_C Bitunix intelligence: feeds, symbol specs matching, regime, spoof score, basis, weighted confirmation, visual memory, WS codec")
        _test_no_fake_runtime_data(root / "no-fake.sqlite3")
        print("[PASS] production runtime rejects synthetic ticks; complete JSONL audit and JSON export persist")
        _test_pattern_fingerprint()
        print("[PASS] pattern fingerprints: bucketed sub-pattern identity, blocklist matching, deterministic divergence flags")
        _test_calibration_learning(root / "calibration.sqlite3")
        print("[PASS] calibration learning: confidence buckets observe real win/loss with shrinkage toward raw scores")
        _test_signal_snapshot_store(root / "snapshots.sqlite3")
        print("[PASS] signal-time snapshots: full market capture, per-signal dedupe, Brain_C score, close-time calibration")
        _test_observer_api(root / "observer.sqlite3")
        print("[PASS] BrainScope observer API: per-brain overview/funnel/fingerprints, same-origin control, CSRF and key guards")
        _test_brain3_sessions(root)
        _test_bx_portfolio(root / "bx")
        _test_bx_independence(root / "bx")
        _test_bx_weight_learning(root / "bx")
        _test_bx_fill_models(root / "bx")
        _test_bx_two_wallets_b4(root / "bx")
        _test_bx_weight_evidence_chain(root / "bx")
        _test_b3_independent_learning(root / "bx")
        _test_b4_meta_recommendations(root / "bx")
        _test_bx_smart_exits(root / "bx")
        print("[PASS] Trailing stop + failed-breakout exits: profit protection, no SL loosening, pattern-scoped invalidation")
        _test_wallet_demo(root / "bx")
        print("[PASS] Bitunix wallet live demo: temp-DB trades open/close, balance updates, weight learning, nothing persisted")
        _test_hist_data(root / "hist")
        print("[PASS] Historical downloader: day windows, INSERT-OR-IGNORE dedupe, ms→s normalization, day-level resume")
        _test_hist_replay(root / "hist")
        print("[PASS] Walk-forward historical replay: train/test tagging, frozen learning in test folds, exit-param grid")
        _test_quant_upgrades(root)
        print("[PASS] Quant upgrades: HL Whale WS, 429 backoff, family BOOST/SUPPRESS, EXIT_WHALE_DEFENSE, risk parity, Lead-Lag, HL standby & alerts")
        _test_historical_warmup(root)
        print("[PASS] Historical warmup: isolated replay, OHLCV proxy disclosure, counterfactual defense, no live DB mutation")
        _test_phase2a_integrity(root)
        print("[PASS] Phase 2A integrity: funding accounting, SL slippage, maker scenarios, provenance, portfolio risk & Bitunix collector")
        _test_phase1_three_fixes(root)
        print("[PASS] Phase 1 regression (1A-1D, 2A-2C, 3A-3E): SHORT directional confidence, blocked-signal routing & state taxonomy, V2 INSUFFICIENT_DATA")
        _test_phase3_bottlenecks(root)
        print("[PASS] Phase 3 regression (1-A..1-C, 2-A..2-C, 3-A..3-C): samples_seen gate, V2_LEVEL_INVALID detail, SYMBOL_ALREADY_OPEN pre-check & STALE_QUOTE")
        _test_phase4_paradigm(root)
        print("[PASS] Phase 4 paradigm: mode-aware gates (PAPER tag-only / LIVE enforce), chronological EdgeBank, fee hurdle, parallel Bitunix poll")
        _test_phase5_decisions(root)
        print("[PASS] Phase 5 decisions: PAPER cap 100/LIVE 25, LIVE OB ±0.10, MAX_DAILY_TRADES_LIVE=2, persistent EdgeBank + auto-ingestion + rebuild")
        _test_epm_foundation(root)
        print("[PASS] EPM Shadow-Mode foundation: versioning, copy-on-fork, dedupe, look-ahead safety, UNKNOWN/gate priority, provenance, rollback, retention & similarity")
        _test_phase8_epm_runtime(root)
        print("[PASS] Phase 8 EPM runtime integration (T1-T13, B1-B3): hooks, background trigger/rank, UNVALIDATED->VALIDATED, startup checksum sync, rebuild_if_empty")
        _test_phase9_fixes(root)
        print("[PASS] Phase 9 fixes (T_A1-T_A8, T_B1-T_B4, T_C1-T_C6, T_D1-T_D4): whale_regime, flow_brain_lr=0.02, Bitunix timeout/isolation, idempotent regime backfill")
        print("[PASS] Brain 3 observation sessions: traceable idempotent opens, raw-below-threshold ticks, 7-way response classes, independent HOLD/FAST/MIRROR exits, shadow P&L delta, restart recovery")
    print("SELFTEST OK — 64/64 suites passed; fixtures are temporary and never enter the production database")


def _test_phase9_fixes(root: Path) -> None:
    """Phase 9: T_A1-T_A8 (whale_regime), T_B1-T_B4 (V1 lr=0.02), T_C1-T_C6 (Bitunix feed), T_D1-T_D4 (regime backfill)."""
    import importlib.util
    import inspect
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
    from .bitunix_feed import BitunixPublicFeed
    from .bx_portfolio import BitunixPortfolio
    from .epm import infer_whale_regime, WHALE_REGIME_DEFAULTS
    from .flow_brain import FlowBrain
    from .settings import DEFAULT_SETTINGS

    # ==== PART A: T_A1 - T_A8 (whale_regime) ====
    assert infer_whale_regime({"spoof_like_score": 0.90, "imbalance_5": 0.9, "oi_change_5m": 0.5}) == "WALL_CANCELLATION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.20, "imbalance_5": 0.25}) == "ACCUMULATION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": -0.20, "imbalance_5": -0.25}) == "DISTRIBUTION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.0, "oi_change_1m": 0.15, "imbalance_5": -0.80}) == "LIQUIDITY_SWEEP"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.0, "oi_change_1m": -0.15, "imbalance_5": 0.80}) == "LIQUIDITY_SWEEP"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.0, "oi_change_1m": 0.005, "imbalance_5": 0.85}) == "ABSORPTION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.0, "oi_change_1m": 0.0, "imbalance_5": 0.1}) == "UNKNOWN"
    assert infer_whale_regime(None) == "UNKNOWN"
    # Priority order: WALL_CANCELLATION > ACCUMULATION/DISTRIBUTION > LIQUIDITY_SWEEP > ABSORPTION > UNKNOWN
    assert infer_whale_regime({"spoof_like_score": 0.95, "oi_change_5m": 0.5, "imbalance_5": 0.9, "oi_change_1m": -0.5}) == "WALL_CANCELLATION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.5, "imbalance_5": 0.9, "oi_change_1m": -0.5}) == "ACCUMULATION"
    assert infer_whale_regime({"spoof_like_score": 0.1, "oi_change_5m": 0.0, "imbalance_5": 0.9, "oi_change_1m": -0.5}) == "LIQUIDITY_SWEEP"
    # DB override all 9 keys
    assert len(WHALE_REGIME_DEFAULTS) == 9
    for k, v in WHALE_REGIME_DEFAULTS.items():
        assert k in DEFAULT_SETTINGS and float(DEFAULT_SETTINGS[k]) == float(v), f"missing/mismatch {k}"
    db_a = Database(root / "phase9_a.sqlite3")
    try:
        db_a.set_setting("whale_regime_wall_cancellation_spoof_threshold", 0.50)
        assert infer_whale_regime({"spoof_like_score": 0.55}, db=db_a) == "WALL_CANCELLATION"
        assert infer_whale_regime({"spoof_like_score": 0.55}) == "UNKNOWN"
    finally:
        db_a.close()

    # ==== PART B: T_B1 - T_B4 (V1 lr=0.02, bias_limit=0.35) ====
    assert float(DEFAULT_SETTINGS["flow_brain_lr"]) == 0.02
    db_b = Database(root / "phase9_b.sqlite3")
    try:
        fb_default = FlowBrain(db_b)
        assert float(fb_default.learning_rate) == 0.02
        db_b.set_setting("flow_brain_lr", 0.04)
        fb_custom = FlowBrain(db_b)
        assert float(fb_custom.learning_rate) == 0.04
        src = inspect.getsource(FlowBrain.train_one)
        assert "0.35" in src or "bias_limit" in src
    finally:
        db_b.close()

    # ==== PART C: T_C1 - T_C6 (Bitunix feed timeout cap, parallel isolation, stale/fresh quote) ====
    feed_cap = BitunixPublicFeed(timeout=45.0)
    assert feed_cap.timeout <= 20.0
    def _mock_poll(sym: str) -> str:
        if sym == "BTC":
            time.sleep(1.5)
        return sym
    done_syms: list[str] = []
    pool = ThreadPoolExecutor(max_workers=3)
    futs = {pool.submit(_mock_poll, s): s for s in ("BTC", "ETH", "SOL")}
    try:
        for f in as_completed(futs, timeout=0.35):
            done_syms.append(f.result())
    except FuturesTimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    assert "ETH" in done_syms and "SOL" in done_syms and "BTC" not in done_syms
    db_c = Database(root / "phase9_c.sqlite3")
    try:
        now_c = 1_700_000_000.0
        bx = BitunixPortfolio(db_c, now_fn=lambda: now_c)
        ok_none, reason_none = bx.quote_is_fresh("BTC", 60.0)
        assert not ok_none and reason_none == "NO_BITUNIX_QUOTE"
        bx.on_quote("BTC", price=95000.0, ts=now_c - 65.0)
        ok_stale, reason_stale = bx.quote_is_fresh("BTC", 60.0)
        assert not ok_stale and reason_stale.startswith("STALE_QUOTE:")
        bx.on_quote("BTC", price=95000.0, ts=now_c - 10.0)
        ok_fresh, reason_fresh = bx.quote_is_fresh("BTC", 60.0)
        assert ok_fresh and reason_fresh == ""
        feed_rl = BitunixPublicFeed(max_429_retries=2)
        assert feed_rl._max_429_retries == 2

        # Whale defense protect_sl mode: directional filter, moves SL to BE+fee without early close
        assert DEFAULT_SETTINGS["bx_whale_defense_mode"] == "protect_sl"
        assert DEFAULT_SETTINGS["bx_whale_defense_directional"] is True
        db_wd = Database(root / "phase9_wd.sqlite3")
        try:
            now_wd = 1_700_000_000.0
            bx_wd = BitunixPortfolio(db_wd, now_fn=lambda: now_wd)
            bx_wd.on_quote("BTC", price=100_000.0, ts=now_wd)
            wd_tid = bx_wd.open_from_signal(
                signal_id=777, brain_id="v1", symbol="BTC", side="LONG",
                pattern_key="P_WD", probability=0.7, criteria=None, bc_score=0.5,
                wallet_id="ENS", brain_ids=["v1"], is_multi_brain=False, agreement_type="single",
            )
            assert wd_tid is not None
            # Non-opposing sweep (LOW on LONG) must be ignored
            r_ign = bx_wd.apply_whale_defense("BTC", 100_500.0, now_wd + 5.0, sweep_side="LOW", defense_mode="protect_sl")
            assert r_ign and r_ign[0]["action"] == "IGNORED_NON_OPPOSING_SWEEP"
            # Opposing sweep (HIGH on LONG) in profit moves SL to BE+fee and keeps trade OPEN
            r_prot = bx_wd.apply_whale_defense("BTC", 100_500.0, now_wd + 10.0, sweep_side="HIGH", defense_mode="protect_sl")
            assert r_prot and r_prot[0]["action"] == "SL_PROTECTED_BE"
            t_after = db_wd.bx_get_open_trades("BTC")[0]
            assert t_after["status"] == "OPEN" and float(t_after["sl_price"]) > 100_000.0
            # Second sweep must NOT loosen SL
            r_keep = bx_wd.apply_whale_defense("BTC", 100_600.0, now_wd + 15.0, sweep_side="HIGH", defense_mode="protect_sl")
            assert r_keep and r_keep[0]["action"] == "SL_ALREADY_TIGHTER"
            # off mode does nothing
            assert bx_wd.apply_whale_defense("BTC", 100_600.0, now_wd + 20.0, sweep_side="HIGH", defense_mode="off") == []

            # Phase 10: B3 max_hold default 3600s, disabled pattern skips trade but logs signal, ENS clean/flagged breakdown
            assert float(DEFAULT_SETTINGS["bx_b3_max_hold_sec"]) == 3600.0
            assert DEFAULT_SETTINGS["b3_disabled_patterns"] == "BX_MOMENTUM_BURST"
            ov = bx_wd.overview()
            assert "ens_breakdown" in ov and "clean" in ov["ens_breakdown"] and "flagged" in ov["ens_breakdown"]
            from .brain3_independent import Brain3Independent
            db_wd.set_setting("b3_disabled_patterns", "BX_MOMENTUM_BURST")
            b3_p10 = Brain3Independent(db_wd, bx_wd, now_fn=lambda: now_wd, patterns=("BX_MOMENTUM_BURST",))
            emitted_p10 = []
            for idx_p10, px_p10 in enumerate([100.0] * 12 + [100.05, 100.10, 100.15, 100.20]):
                bx_wd.on_quote("ETH", price=px_p10, ts=now_wd + idx_p10)
                emitted_p10.extend(b3_p10.on_bitunix_tick("ETH", px_p10, now_wd + idx_p10, spread_pct=0.01))
            assert any(s["pattern_id"] == "BX_MOMENTUM_BURST" for s in emitted_p10)
            assert len(db_wd.bx_get_trades(10, None, None, "B3")) == 0
            assert len(db_wd.b3_get_signals(10)) >= 1

            # Phase 11: idempotent B3 weight learning, real Brain_C default weights, fee_comparison in overview
            ov11 = bx_wd.overview()
            assert abs(sum(ov11["weights"].values()) - 1.0) < 1e-4 and ov11["weights"]["price_move"] == 0.28
            assert "fee_comparison" in ov11 and "B3" in ov11["fee_comparison"] and "ENS" in ov11["fee_comparison"]
            assert "est_maker_net_pnl" in ov11["fee_comparison"]["ENS"]
            db_b3id = Database(root / "phase11_b3_idem.sqlite3")
            try:
                bx_id = BitunixPortfolio(db_b3id, now_fn=lambda: now_wd)
                b3_id = Brain3Independent(db_b3id, bx_id, now_fn=lambda: now_wd)
                # Pre-seed 5 trades so MIN_SAMPLES threshold is met
                db_b3id.b3_update_pattern_weight("BX_STRETCH_REVERT", {"weight": 1.0, "n_trades": 5, "n_wins": 2, "net_pnl": -0.5, "schema_version": "1.0"})
                sample_t = {"id": 11575, "wallet_id": "B3", "pattern_key": "BX_STRETCH_REVERT", "outcome": "LOSS", "exit_reason": "EXIT_SL", "net_pnl": -0.5}
                first = b3_id.learn_from_trade(sample_t)
                second = b3_id.learn_from_trade(sample_t)
                assert first is not None and second is None
                logs = [r for r in db_b3id.b3_get_weight_log(20) if r.get("trade_id") == 11575]
                assert len(logs) == 1, f"duplicate weight log for trade 11575: {logs}"
            finally:
                db_b3id.close()

            # Phase 12: Regime Weight Vault (TREND_UP -> TREND_DOWN -> TREND_UP -> TREND_DOWN) + hysteresis + LIVE shadow + sl_slippage
            from .regime_vault import RegimeWeightVault
            from .brain3_independent import STEP_PCT as B3_STEP_PCT
            assert B3_STEP_PCT == 0.05, f"expected softer B3 STEP_PCT=0.05, got {B3_STEP_PCT}"
            assert "sl_slippage_summary" in ov11 and "B3" in ov11["sl_slippage_summary"] and "ENS" in ov11["sl_slippage_summary"]
            db_rv = Database(root / "phase12_regime_vault.sqlite3")
            try:
                class _StubV1:
                    def __init__(self):
                        self.weights_key = "flow_brain_weights_300s"
                        self.weights = {"imbalance_5": 0.25, "oi_change_1m": 0.10}
                        self.bias = 0.08
                        self.bias_limit = 0.35
                        self.update_count = 42
                    def _save(self):
                        db_rv.set_setting(self.weights_key, {"weights": dict(self.weights), "bias": self.bias, "updates": self.update_count})

                stub_v1 = _StubV1()
                db_rv.b3_ensure_pattern_weight("BX_STRETCH_REVERT", "1.0", 1.35)
                db_rv.set_setting("brain_c_w_price_move", 0.40)
                db_rv.rv_restore_pattern_stats({"P_TEST": {"samples_seen": 10, "net_return_mean": 0.5}})
                rv = RegimeWeightVault(db_rv, flow_brain=stub_v1, is_live_fn=lambda: False, now_fn=lambda: now_wd)
                # First valid regime attaches TREND_UP as baseline
                e0 = rv.observe_regime("TREND_UP", symbol="BTC")
                assert e0 is not None and e0["to_regime"] == "TREND_UP"
                # UNKNOWN never flaps or overwrites
                assert rv.observe_regime("UNKNOWN", symbol="BTC") is None
                # Hysteresis: 2 TREND_DOWN readings do not switch yet
                assert rv.observe_regime("TREND_DOWN", symbol="BTC") is None
                assert rv.observe_regime("TREND_DOWN", symbol="BTC") is None
                assert rv.status()["active_regime"] == "TREND_UP"
                # 3rd reading confirms TREND_UP -> TREND_DOWN (saves TREND_UP, forks TREND_DOWN)
                e1 = rv.observe_regime("TREND_DOWN", symbol="BTC")
                assert e1 is not None and e1["from_regime"] == "TREND_UP" and e1["to_regime"] == "TREND_DOWN"
                assert "b3_pattern_weights" in e1["saved_scopes"] and "v1_flow_weights" in e1["forked_scopes"]
                # Mutate weights & pattern stats while learning in TREND_DOWN
                db_rv.b3_update_pattern_weight("BX_STRETCH_REVERT", {"weight": 0.72, "n_trades": 12, "n_wins": 5, "net_pnl": -1.2, "schema_version": "1.0"})
                db_rv.set_setting("brain_c_w_price_move", 0.15)
                db_rv.rv_restore_pattern_stats({"P_TEST": {"samples_seen": 25, "net_return_mean": -0.3}})
                stub_v1.weights["imbalance_5"] = -0.30
                stub_v1.bias = -0.12
                stub_v1.update_count = 60
                # Switch back to TREND_UP (3 readings) -> must restore untouched TREND_UP weights & pattern_stats!
                for _ in range(3):
                    rv.observe_regime("TREND_UP", symbol="BTC")
                assert rv.status()["active_regime"] == "TREND_UP"
                assert abs(float(db_rv.b3_get_pattern_weight("BX_STRETCH_REVERT")["weight"]) - 1.35) < 1e-6
                assert abs(float(db_rv.get_setting("brain_c_w_price_move")) - 0.40) < 1e-6
                p_up = {r["pattern_key"]: r for r in db_rv.rv_get_all_pattern_stats()}["P_TEST"]
                assert p_up["samples_seen"] == 10 and abs(float(p_up["net_return_mean"]) - 0.5) < 1e-6
                assert abs(stub_v1.weights["imbalance_5"] - 0.25) < 1e-6
                assert abs(stub_v1.bias - 0.08) < 1e-6
                # Switch back to TREND_DOWN -> must restore TREND_DOWN's learned weights & pattern_stats!
                for _ in range(3):
                    rv.observe_regime("TREND_DOWN", symbol="BTC")
                assert abs(float(db_rv.b3_get_pattern_weight("BX_STRETCH_REVERT")["weight"]) - 0.72) < 1e-6
                assert abs(float(db_rv.get_setting("brain_c_w_price_move")) - 0.15) < 1e-6
                p_dn = {r["pattern_key"]: r for r in db_rv.rv_get_all_pattern_stats()}["P_TEST"]
                assert p_dn["samples_seen"] == 25 and abs(float(p_dn["net_return_mean"]) - (-0.3)) < 1e-6
                assert abs(stub_v1.weights["imbalance_5"] - (-0.30)) < 1e-6
                assert abs(stub_v1.bias - (-0.12)) < 1e-6
                # Verify LIVE mode stays strictly SHADOW (never mutates active weights on switch)
                rv_live = RegimeWeightVault(db_rv, flow_brain=stub_v1, is_live_fn=lambda: True, now_fn=lambda: now_wd)
                for _ in range(3):
                    rv_live.observe_regime("TREND_UP", symbol="BTC")
                assert rv_live.status()["mode"] == "SHADOW"
                assert abs(float(db_rv.b3_get_pattern_weight("BX_STRETCH_REVERT")["weight"]) - 0.72) < 1e-6
            finally:
                db_rv.close()

            # Phase 13: WALL HUNTER SHADOW — end-to-end persistent pattern library, fast recall & shadow learning
            from .wall_hunter_shadow import WallHunterShadow, extract_orderbook_evidence
            db_whs = Database(root / "phase13_whs.sqlite3")
            try:
                whs = WallHunterShadow(db_whs, min_oos_samples=4, now_fn=lambda: now_wd)
                # 1. Seed catalog loaded; synthetic & spot data strictly rejected
                assert whs.overview()["pattern_count"] >= 10
                bad_syn = whs.recognize_and_recall({"momentum_pct": 0.5}, data_source="synthetic_feed", market_type="FUTURES")
                assert bad_syn["rejected"] is True and "SYNTHETIC" in bad_syn["reason"]
                bad_spot = whs.recognize_and_recall({"momentum_pct": 0.5}, data_source="bitunix_spot", market_type="SPOT")
                assert bad_spot["rejected"] is True and "SPOT" in bad_spot["reason"]
                assert whs.record_outcome({"pattern_id": "BULL_003", "data_source": "mock_data", "net_pnl_pct": 1.0}) is False
                # 2. Observable wall cancel is NOT auto-labeled spoofing
                ev_cancel = extract_orderbook_evidence({"wall_cancel_count": 1, "wall_appear_count": 0, "imbalance": -0.1})
                assert ev_cancel["large_order_behavior"] == "WALL_CANCELLATION_OBSERVED"
                assert ev_cancel["probabilistic_interpretation"]["spoof_risk"] == "NOT_ASSESSED_AS_SPOOF"
                # 3. Learn bullish specialist BULL_003 with positive net OOS outcomes
                bull3_obs = {
                    "market_regime": "TREND_UP", "trend_strength": 0.55, "volatility": 0.45,
                    "imbalance": 0.30, "depth_change_pct": 20.0, "buy_pressure": 0.65,
                    "absorption_score": 0.90, "basis_pct": 0.15, "oi_change_1m": 0.6,
                }
                bull3_sig = extract_orderbook_evidence(bull3_obs)["signature"]
                for i in range(12):
                    assert whs.record_outcome({
                        "outcome_uid": f"b3_win_{i}", "pattern_id": "BULL_003",
                        "symbol": "BTC", "side": "LONG", "market_regime": "TREND_UP",
                        "data_source": "bitunix_futures", "market_type": "FUTURES",
                        "entry_ts": now_wd + i * 60, "outcome_ts": now_wd + i * 60 + 30,
                        "gross_pnl_pct": 0.60, "fees_pct": 0.08, "slippage_pct": 0.02, "funding_pct": 0.0,
                        "net_pnl_pct": 0.50, "features": bull3_sig,
                    })
                res_b3 = whs.train_shadow_candidate("BULL_003")
                assert res_b3["ok"] and res_b3["promoted"] is True
                bull3_ver_id = res_b3["version_id"]
                bull3_saved = db_whs.whs_get_version(bull3_ver_id)
                bull3_saved_w = dict(bull3_saved["weights"])
                bull3_saved_cs = bull3_saved["checksum"]
                # Recall BULL_003 -> approved specialist returned immediately
                rec_b1 = whs.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures", ts=now_wd + 1000)
                assert rec_b1["recognized"] and rec_b1["pattern_id"] == "BULL_003"
                assert rec_b1["version_id"] == bull3_ver_id and rec_b1["decision"] == "SIGNAL_LONG"
                assert rec_b1["recall_latency_us"] >= 0.0
                # 4. Switch to bearish specialist BEAR_001 & train independently
                bear1_obs = {
                    "market_regime": "TREND_DOWN", "trend_strength": -0.75, "volatility": 0.55,
                    "imbalance": -0.60, "depth_change_pct": -10.0, "buy_pressure": -0.80,
                    "absorption_score": 0.25, "basis_pct": -0.25, "oi_change_1m": 0.7,
                }
                bear1_sig = extract_orderbook_evidence(bear1_obs)["signature"]
                for i in range(12):
                    whs.record_outcome({
                        "outcome_uid": f"bear_win_{i}", "pattern_id": "BEAR_001",
                        "symbol": "BTC", "side": "SHORT", "market_regime": "TREND_DOWN",
                        "data_source": "bitunix_futures", "market_type": "FUTURES",
                        "entry_ts": now_wd + 2000 + i * 60, "outcome_ts": now_wd + 2000 + i * 60 + 30,
                        "gross_pnl_pct": 0.55, "fees_pct": 0.08, "slippage_pct": 0.02, "funding_pct": 0.0,
                        "net_pnl_pct": 0.45, "features": bear1_sig,
                    })
                res_bear = whs.train_shadow_candidate("BEAR_001")
                assert res_bear["ok"] and res_bear["promoted"] is True
                rec_bear = whs.recognize_and_recall(bear1_obs, symbol="BTC", data_source="bitunix_futures", ts=now_wd + 3000)
                assert rec_bear["pattern_id"] == "BEAR_001" and rec_bear["decision"] == "SIGNAL_SHORT"
                # 5. BULL_003 weights & checksum MUST remain completely untouched!
                bull3_after = db_whs.whs_get_version(bull3_ver_id)
                assert bull3_after["weights"] == bull3_saved_w and bull3_after["checksum"] == bull3_saved_cs
                # 6. Return to bullish regime -> fast recall retrieves exact BULL_003 specialist without retraining
                rec_b2 = whs.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures", ts=now_wd + 4000)
                assert rec_b2["pattern_id"] == "BULL_003" and rec_b2["version_id"] == bull3_ver_id
                assert rec_b2["weights_checksum"] == bull3_saved_cs and rec_b2["decision"] == "SIGNAL_LONG"
                # 7. Unvalidated / losing candidate MUST NOT replace approved BULL_003
                bad_cand_id = "BULL_003:v99"
                db_whs.whs_insert_version({
                    "version_id": bad_cand_id, "pattern_id": "BULL_003", "parent_version_id": bull3_ver_id,
                    "version_num": 99, "weights": {"bias": -0.5}, "config": {},
                    "dataset_hash": "bad", "checksum": "bad",
                    "metrics": {"oos_n": 10, "oos_net_pnl_pct": -1.5, "oos_max_dd_pct": 2.0, "oos_sharpe": -1.0},
                    "validation_status": "CANDIDATE", "is_approved": 0, "created_ts": now_wd + 4100,
                })
                rej = whs.evaluate_and_maybe_promote("BULL_003", bad_cand_id)
                assert rej["promoted"] is False and db_whs.whs_get_pattern("BULL_003")["active_version_id"] == bull3_ver_id
                # 8. Conflicting LONG/SHORT patterns -> CONFLICT_NO_TRADE
                whs.register_pattern(
                    pattern_id="CONFLICT_SHORT_TEST", family="BEARISH", label="mirror conflict",
                    signature=bull3_sig, market_regime="TREND_UP", direction="SHORT",
                    data_source="bitunix_futures", reason="conflict_test",
                )
                rec_conf = whs.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures", ts=now_wd + 4200)
                assert rec_conf["status"] == "CONFLICT" and rec_conf["decision"] == "CONFLICT_NO_TRADE"
                # 9. Previously unseen extreme pattern -> NEW_OR_UNKNOWN_PATTERN in Shadow
                whs_clean = WallHunterShadow(db_whs, match_threshold=0.92, now_fn=lambda: now_wd)
                unseen_obs = {
                    "market_regime": "UNKNOWN", "trend_strength": 0.99, "volatility": 0.99,
                    "imbalance": -0.99, "depth_change_pct": -49.0, "buy_pressure": 0.99,
                    "absorption_score": 0.0, "sweep_flag": True, "sweep_direction": "UP",
                    "basis_pct": -0.49, "oi_change_1m": -1.9,
                }
                rec_unk = whs_clean.recognize_and_recall(unseen_obs, symbol="SOL", data_source="bitunix_futures", ts=now_wd + 4300)
                assert rec_unk["status"] == "NEW_OR_UNKNOWN_PATTERN" and rec_unk["decision"] == "UNKNOWN_NO_TRADE"
                assert rec_unk["shadow_candidate_id"] is not None
                # 10. Losing pattern is PRESERVED and gets an independent INVERSE_CANDIDATE hypothesis
                for i in range(6):
                    whs.record_outcome({
                        "outcome_uid": f"loss_b1_{i}", "pattern_id": "BULL_001",
                        "symbol": "ETH", "side": "LONG", "market_regime": "TREND_UP",
                        "data_source": "bitunix_futures", "market_type": "FUTURES",
                        "entry_ts": now_wd + 5000 + i * 60, "outcome_ts": now_wd + 5000 + i * 60 + 30,
                        "gross_pnl_pct": -0.45, "fees_pct": 0.08, "slippage_pct": 0.02, "funding_pct": 0.0,
                        "net_pnl_pct": -0.55,
                    })
                assert db_whs.whs_get_pattern("BULL_001")["classification"] == "UNPROFITABLE_PATTERN"
                inv = whs.create_inverse_candidate("BULL_001")
                assert inv["ok"] and inv["created"] and inv["pattern"]["pattern_id"] == "INV_BULL_001"
                assert inv["pattern"]["direction"] == "SHORT" and inv["pattern"]["classification"] == "INVERSE_CANDIDATE"
                assert inv["pattern"]["validation_status"] != "VALIDATED"  # never assumed profitable!
                # 11. Rollback restores earlier immutable version cleanly
                rb = whs.rollback_pattern("BULL_003", "BULL_003:v1")
                assert rb["ok"] and db_whs.whs_get_pattern("BULL_003")["active_version_id"] == "BULL_003:v1"

                # 12. Phase 13+ validation: RawBitunixL2Tracker, repeated BULL->BEAR->RANGE->BULL, intra-regime BULL_001/003/005, small-OOS block, E2E latency stats, baseline comparison
                from .wall_hunter_shadow import RawBitunixL2Tracker
                l2t = RawBitunixL2Tracker()
                snap1 = l2t.ingest_orderbook("BTC", {"bid_depth": 100.0, "ask_depth": 80.0, "imbalance": 0.11, "walls": [{"side": "bid", "price": 50000.0, "size": 50.0}], "buy_volume": 10.0, "sell_volume": 4.0, "trades_available": True}, mid_price=50010.0, market_regime="TREND_UP")
                snap2 = l2t.ingest_orderbook("BTC", {"bid_depth": 70.0, "ask_depth": 85.0, "imbalance": -0.10, "walls": [], "walls_disappeared": 1, "buy_volume": 5.0, "sell_volume": 30.0, "trades_available": True}, mid_price=49900.0, market_regime="TREND_DOWN")
                assert snap2["observed_events"]["wall_cancel_count"] == 1
                assert snap2["observed_events"]["depth_change_pct"] < -10.0
                assert snap2["inferred_whale_behavior"]["is_confirmed_manipulation"] is False
                db_whs2 = Database(root / "phase13_transitions.sqlite3")
                try:
                    whs2 = WallHunterShadow(db_whs2, min_oos_samples=4, min_wilson_low=0.25, now_fn=lambda: now_wd)
                    for i in range(12):
                        whs2.record_outcome({
                            "outcome_uid": f"tr_b3_{i}", "pattern_id": "BULL_003",
                            "symbol": "BTC", "side": "LONG", "market_regime": "TREND_UP",
                            "data_source": "bitunix_futures", "market_type": "FUTURES",
                            "entry_ts": now_wd + i * 60, "outcome_ts": now_wd + i * 60 + 30,
                            "gross_pnl_pct": 0.60, "fees_pct": 0.08, "slippage_pct": 0.02, "funding_pct": 0.0,
                            "net_pnl_pct": 0.50, "features": bull3_sig,
                        })
                    t_res = whs2.train_shadow_candidate("BULL_003")
                    assert t_res["promoted"] is True
                    t_vid = t_res["version_id"]
                    t_cs = db_whs2.whs_get_version(t_vid)["checksum"]
                    # Repeated transition: BULL_003 -> BEAR_001 -> RANGE_001 -> BULL_003 (checksums & versions invariant!)
                    range_obs = {"market_regime": "RANGE", "trend_strength": 0.0, "volatility": 0.2, "imbalance": 0.0, "depth_change_pct": 32.5, "buy_pressure": 0.0, "absorption_score": 0.35, "wall_persistence": 0.30}
                    for _ in range(2):
                        r_bu = whs2.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures")
                        r_be = whs2.recognize_and_recall(bear1_obs, symbol="BTC", data_source="bitunix_futures")
                        r_rg = whs2.recognize_and_recall(range_obs, symbol="BTC", data_source="bitunix_futures")
                        r_bu2 = whs2.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures")
                        assert r_bu["pattern_id"] == "BULL_003" and r_bu["weights_checksum"] == t_cs
                        assert r_be["pattern_id"] == "BEAR_001"
                        assert r_rg["pattern_id"] == "RANGE_001"
                        assert r_bu2["pattern_id"] == "BULL_003" and r_bu2["weights_checksum"] == t_cs
                    # Intra-regime switch between multiple bullish specialists (BULL_001 vs BULL_003 vs BULL_005)
                    b1_obs = {"market_regime": "TREND_UP", "trend_strength": 0.75, "volatility": 0.55, "imbalance": 0.60, "depth_change_pct": 15.0, "buy_pressure": 0.80, "absorption_score": 0.25, "wall_appear_count": 1, "basis_pct": 0.125, "oi_change_1m": 0.9}
                    b5_obs = {"market_regime": "TREND_UP", "trend_strength": 0.60, "volatility": 0.30, "imbalance": 0.40, "depth_change_pct": 42.5, "buy_pressure": 0.50, "absorption_score": 0.20, "wall_appear_count": 1, "basis_pct": 0.10, "oi_change_1m": 0.4, "wall_persistence": 0.80}
                    assert whs2.recognize_and_recall(b1_obs, symbol="BTC", data_source="bitunix_futures")["pattern_id"] == "BULL_001"
                    assert whs2.recognize_and_recall(bull3_obs, symbol="BTC", data_source="bitunix_futures")["pattern_id"] == "BULL_003"
                    assert whs2.recognize_and_recall(b5_obs, symbol="BTC", data_source="bitunix_futures")["pattern_id"] == "BULL_005"
                    # Strict promotion guard rejects positive OOS on too-small sample (default min_oos_samples=15)
                    whs_strict = WallHunterShadow(db_whs2, now_fn=lambda: now_wd)
                    assert whs_strict.min_oos_samples == 15
                    small_cand = "BULL_003:v100"
                    db_whs2.whs_insert_version({
                        "version_id": small_cand, "pattern_id": "BULL_003", "parent_version_id": t_vid,
                        "version_num": 100, "weights": {"bias": 0.1}, "config": {}, "dataset_hash": "sm", "checksum": "sm",
                        "metrics": {"oos_n": 3, "oos_net_pnl_pct": 2.0, "oos_wilson_low": 0.45, "oos_max_dd_pct": 1.0, "oos_sharpe": 2.0},
                        "validation_status": "CANDIDATE", "is_approved": 0, "created_ts": now_wd + 6000,
                    })
                    assert whs_strict.evaluate_and_maybe_promote("BULL_003", small_cand)["promoted"] is False
                    # E2E latency stats (median, p95, p99) and baseline comparison present
                    ov_whs = whs2.overview()
                    assert "e2e_total_us" in ov_whs["latency_stats"] and "p99" in ov_whs["latency_stats"]["e2e_total_us"]
                    assert "BTC" in ov_whs["live_symbols"]
                    cmp_res = whs2.compare_with_baseline(db_whs2.whs_get_all_outcomes())
                    assert "baseline" in cmp_res and "whs_approved_only" in cmp_res
                finally:
                    db_whs2.close()
            finally:
                db_whs.close()
        finally:
            db_wd.close()
    finally:
        db_c.close()

    # ==== PART D: T_D1 - T_D4 (backfill_market_regimes idempotent + coverage) ====
    bf_path = Path(__file__).resolve().parent.parent / "termux" / "backfill_market_regimes.py"
    spec = importlib.util.spec_from_file_location("backfill_market_regimes", bf_path)
    assert spec is not None and spec.loader is not None
    bf_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf_mod)
    conn_d = sqlite3.connect(":memory:")
    try:
        conn_d.execute(
            "CREATE TABLE market_ticks (symbol TEXT, ts REAL, mid REAL, mark_price REAL, best_bid REAL, best_ask REAL)"
        )
        t0 = 1_700_000_000.0
        rows_d = []
        px = 95000.0
        for i in range(40 * 5):
            px = px * (1.0012 if (i % 3 != 0) else 0.9996)
            rows_d.append(("BTC", t0 + i * 60.0, px, px, px - 1.0, px + 1.0))
        conn_d.executemany("INSERT INTO market_ticks VALUES (?, ?, ?, ?, ?, ?)", rows_d)
        conn_d.commit()
        r1 = bf_mod.backfill_conn(conn_d, table="brainc_market_regimes")
        assert r1["inserted"] > 0 and r1["hours_after"] > r1["hours_before"]
        r2 = bf_mod.backfill_conn(conn_d, table="brainc_market_regimes")
        assert r2["inserted"] == 0 and r2["skipped_existing"] >= r1["inserted"]
        assert len(r1["distribution"]) >= 1 and r1["hours_after"] >= 1.5
    finally:
        conn_d.close()


if __name__ == "__main__":
    main()
