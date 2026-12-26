"""Public Hyperliquid Info API polling and order-book microstructure parsing.

Only Python's standard library is used. The REST Info API is polled on a
2.5-second cadence; requests have a 15-second timeout and the worker backs
off/retries automatically when connectivity is lost.
"""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from collections import deque
import re
from typing import Any, Callable

INFO_URL = "https://api.hyperliquid.xyz/info"
SOURCE_TAG = "hyperliquid_public_rest"
SYMBOLS = ("BTC", "ETH", "SOL")
MAX_WATCHLIST_SYMBOLS = 30
SYMBOL_RE = re.compile(r"^[A-Z0-9:_-]{1,32}$")
REQUEST_TIMEOUT = 15.0
DERIVATIVES_CACHE_TTL_SECONDS = 30.0
POLL_INTERVAL = 2.5
PRICE_SPIKE_THRESHOLD_PCT = 1.5
PRICE_SPIKE_CONFIRMATION_PCT = 1.5
PRICE_SPIKE_MAX_INTERVAL_SECONDS = 5.0
PRICE_GUARD_FIELDS = ("mark_price", "mid", "best_bid", "best_ask")


def _number(value: Any, default: float | None = None) -> float | None:
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def _level_parts(level: Any) -> tuple[float, float] | None:
    if isinstance(level, dict):
        px = _number(level.get("px"))
        sz = _number(level.get("sz"))
    elif isinstance(level, (list, tuple)) and len(level) >= 2:
        px, sz = _number(level[0]), _number(level[1])
    else:
        return None
    if px is None or sz is None or px <= 0 or sz < 0:
        return None
    return px, sz


def _imbalance(bid_size: float, ask_size: float) -> float:
    total = bid_size + ask_size
    return (bid_size - ask_size) / total if total > 0 else 0.0


class PriceSpikeGuard:
    """Reject one-off >1.5% price jumps seen within a normal polling window.

    A similar second outlier tick within five seconds confirms a genuine move.
    Price fields are tracked independently so a bad L2 quote cannot bypass a
    healthy mark price and become a simulated fill.
    """

    def __init__(self) -> None:
        self._last_healthy: dict[tuple[str, str], tuple[float, float]] = {}
        self._pending: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _change_pct(price: float, reference: float) -> float:
        return abs(price / reference - 1.0) * 100.0

    def inspect(self, snapshot: dict[str, Any]) -> tuple[bool, list[str], list[str]]:
        """Return (accepted, rejected-field details, confirmed fields).

        A rejected snapshot never advances the healthy baseline. Pending outlier
        prices are retained only long enough for the next matching tick to
        confirm them; normal returns to the healthy range clear that candidate.
        """
        symbol = str(snapshot.get("symbol", "")).strip().upper()
        timestamp = _number(snapshot.get("ts"))
        if not symbol or timestamp is None:
            return True, [], []
        prices: dict[str, float] = {}
        for field in PRICE_GUARD_FIELDS:
            value = _number(snapshot.get(field))
            if value is not None and value > 0:
                prices[field] = value
        if not prices:
            return True, [], []

        with self._lock:
            proposals: dict[tuple[str, str], tuple[float, float]] = {}
            pending_updates: dict[tuple[str, str], tuple[float, float]] = {}
            clear_pending: set[tuple[str, str]] = set()
            rejected: list[str] = []
            confirmed: list[str] = []

            for field, price in prices.items():
                key = (symbol, field)
                healthy = self._last_healthy.get(key)
                if healthy is None:
                    proposals[key] = (price, timestamp)
                    clear_pending.add(key)
                    continue

                healthy_price, healthy_ts = healthy
                elapsed = timestamp - healthy_ts
                healthy_change = self._change_pct(price, healthy_price)
                outside_healthy_band = healthy_change > PRICE_SPIKE_THRESHOLD_PCT
                pending = self._pending.get(key)
                if outside_healthy_band and pending is not None:
                    pending_price, pending_ts = pending
                    confirmation_elapsed = timestamp - pending_ts
                    if (
                        0.0 < confirmation_elapsed <= PRICE_SPIKE_MAX_INTERVAL_SECONDS
                        and self._change_pct(price, pending_price) <= PRICE_SPIKE_CONFIRMATION_PCT
                    ):
                        proposals[key] = (price, timestamp)
                        confirmed.append(field)
                        continue

                in_spike_window = 0.0 < elapsed <= PRICE_SPIKE_MAX_INTERVAL_SECONDS
                if outside_healthy_band and in_spike_window:
                    pending_updates[key] = (price, timestamp)
                    rejected.append(
                        f"{field} {healthy_change:.3f}% in {elapsed:.2f}s"
                    )
                    continue

                proposals[key] = (price, timestamp)
                clear_pending.add(key)

            if rejected:
                for key in clear_pending:
                    self._pending.pop(key, None)
                self._pending.update(pending_updates)
                return False, rejected, []

            self._last_healthy.update(proposals)
            for field in prices:
                self._pending.pop((symbol, field), None)
            return True, [], confirmed


class WallTracker:
    """Tracks unusually large L2 levels and short-lived spoof-like walls.

    A wall is a level at least five times the mean size of its side's first 20
    levels. A wall seen for eight seconds is marked persistent; disappearance
    before six seconds is labeled SPOOF_TRAP. This is a heuristic, not proof of
    intent: a legitimate order can be cancelled and a spoof can persist.
    """

    def __init__(self, real_after: float = 8.0, spoof_before: float = 6.0) -> None:
        self.real_after = float(real_after)
        self.spoof_before = float(spoof_before)
        self._active: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._events: deque[dict[str, Any]] = deque(maxlen=300)

    @staticmethod
    def _price_key(price: float) -> str:
        return format(float(price), ".12g")

    def update(
        self,
        symbol: str,
        candidates: list[dict[str, Any]],
        now: float | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        now = float(time.time() if now is None else now)
        found: set[tuple[str, str, str]] = set()
        visible: list[dict[str, Any]] = []

        for candidate in candidates:
            side = str(candidate["side"]).upper()
            price = float(candidate["price"])
            size = float(candidate["size"])
            key = (symbol, side, self._price_key(price))
            found.add(key)
            tracked = self._active.get(key)
            if tracked is None:
                tracked = {
                    "symbol": symbol,
                    "side": side,
                    "price": price,
                    "first_seen": now,
                    "initial_size": size,
                }
                self._active[key] = tracked
            age = max(0.0, now - float(tracked["first_seen"]))
            tracked["size"] = size
            tracked["ratio"] = float(candidate.get("ratio", 0.0))
            tracked["notional"] = float(candidate.get("notional", price * size))
            visible.append({
                "symbol": symbol,
                "side": side,
                "price": price,
                "size": size,
                "notional": tracked["notional"],
                "ratio": tracked["ratio"],
                "first_seen": float(tracked["first_seen"]),
                "age_seconds": age,
                "status": "REAL" if age >= self.real_after else "WATCH",
            })

        for key, tracked in list(self._active.items()):
            if key[0] != symbol or key in found:
                continue
            age = max(0.0, now - float(tracked["first_seen"]))
            event = {
                "symbol": symbol,
                "side": tracked["side"],
                "price": float(tracked["price"]),
                "size": float(tracked.get("size", 0.0)),
                "notional": float(tracked.get("notional", 0.0)),
                "lifetime_seconds": age,
                "event_ts": now,
                "status": "SPOOF_TRAP" if age < self.spoof_before else "PULLED",
            }
            self._events.append(event)
            del self._active[key]

        cutoff = now - 60.0
        recent_events = [
            dict(event) for event in self._events
            if event["symbol"] == symbol and float(event["event_ts"]) >= cutoff
        ]
        visible.sort(key=lambda wall: wall["notional"], reverse=True)
        return visible, recent_events


def parse_l2_book(
    symbol: str,
    book: dict[str, Any],
    wall_tracker: WallTracker | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Convert a Hyperliquid ``l2Book`` response to a normalized market tick."""
    ts = float(time.time() if now is None else now)
    raw_levels = book.get("levels") if isinstance(book, dict) else None
    if not isinstance(raw_levels, list) or len(raw_levels) < 2:
        raise ValueError("Malformed l2Book response: expected bid and ask levels")

    sides: list[list[dict[str, float]]] = []
    for raw_side in raw_levels[:2]:
        normalized: list[dict[str, float]] = []
        if isinstance(raw_side, list):
            for raw_level in raw_side[:20]:
                parts = _level_parts(raw_level)
                if parts is not None:
                    px, sz = parts
                    normalized.append({"px": px, "sz": sz})
        sides.append(normalized)

    bids, asks = sides
    bid5 = sum(level["sz"] for level in bids[:5])
    ask5 = sum(level["sz"] for level in asks[:5])
    bid20 = sum(level["sz"] for level in bids[:20])
    ask20 = sum(level["sz"] for level in asks[:20])
    best_bid = bids[0]["px"] if bids else None
    best_ask = asks[0]["px"] if asks else None
    mid = (best_bid + best_ask) / 2.0 if best_bid and best_ask else (best_bid or best_ask)

    candidates: list[dict[str, Any]] = []
    for side_name, side_levels in (("BID", bids), ("ASK", asks)):
        sizes = [level["sz"] for level in side_levels if level["sz"] > 0]
        average = sum(sizes) / len(sizes) if sizes else 0.0
        if average <= 0:
            continue
        for level in side_levels:
            size = level["sz"]
            ratio = size / average if average else 0.0
            if size > 0 and ratio >= 5.0:
                candidates.append({
                    "side": side_name,
                    "price": level["px"],
                    "size": size,
                    "ratio": ratio,
                    "notional": level["px"] * size,
                })

    walls: list[dict[str, Any]] = []
    wall_events: list[dict[str, Any]] = []
    if wall_tracker is not None:
        walls, wall_events = wall_tracker.update(symbol, candidates, now=ts)

    spread = (best_ask - best_bid) if best_ask is not None and best_bid is not None else None
    spread_pct = (spread / mid * 100.0) if spread is not None and mid else None
    return {
        "symbol": symbol,
        "ts": ts,
        "mid": mid,
        "mark_price": mid,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
        "spread_pct": spread_pct,
        "bid_size_5": bid5,
        "ask_size_5": ask5,
        "imbalance_5": _imbalance(bid5, ask5),
        "imbalance_20": _imbalance(bid20, ask20),
        "funding_rate": None,
        "open_interest": None,
        "open_interest_usd": None,
        "oi_change_1m": None,
        "oi_change_5m": None,
        "walls": walls,
        "wall_events": wall_events,
        "book_levels": {"bids": bids, "asks": asks},
    }


class HyperliquidStream:
    """Concurrent REST poller for selected Hyperliquid perpetual markets."""

    def __init__(
        self,
        on_snapshot: Callable[[dict[str, Any]], None],
        on_status: Callable[[str, str], None] | None = None,
        symbols: tuple[str, ...] = SYMBOLS,
        interval: float = POLL_INTERVAL,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self.on_snapshot = on_snapshot
        self.on_status = on_status or (lambda _state, _detail: None)
        self._symbols_lock = threading.RLock()
        self.symbols = self._validate_symbols(symbols)
        self.interval = max(2.0, min(float(interval), 3.0))
        self.timeout = float(timeout)
        self.wall_tracker = WallTracker()
        self.price_spike_guard = PriceSpikeGuard()
        self._derivatives_cache_lock = threading.RLock()
        self._derivatives_cache: dict[str, dict[str, float]] = {}
        self._executor = ThreadPoolExecutor(max_workers=MAX_WATCHLIST_SYMBOLS + 1)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "STOPPED"

    @staticmethod
    def _validate_symbols(symbols: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        normalized = tuple(dict.fromkeys(str(symbol).strip().upper() for symbol in symbols))
        if not normalized or len(normalized) > MAX_WATCHLIST_SYMBOLS:
            raise ValueError(f"watchlist must contain 1 to {MAX_WATCHLIST_SYMBOLS} symbols")
        if any(not SYMBOL_RE.fullmatch(symbol) for symbol in normalized):
            raise ValueError("watchlist contains an invalid symbol")
        return normalized

    def set_symbols(self, symbols: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        normalized = self._validate_symbols(symbols)
        with self._symbols_lock:
            self.symbols = normalized
        return normalized

    def fetch_available_symbols(self) -> list[str]:
        """Return currently listed Hyperliquid perpetuals from public metadata."""
        response = self._post_info({"type": "metaAndAssetCtxs"})
        if not isinstance(response, list) or not response or not isinstance(response[0], dict):
            raise ValueError("Malformed Hyperliquid metaAndAssetCtxs response")
        universe = response[0].get("universe", [])
        if not isinstance(universe, list):
            raise ValueError("Malformed Hyperliquid perpetual universe")
        symbols = []
        for asset in universe:
            if not isinstance(asset, dict) or not asset.get("name") or asset.get("isDelisted"):
                continue
            name = str(asset["name"]).upper()
            if SYMBOL_RE.fullmatch(name):
                symbols.append(name)
        return sorted(set(symbols))

    def add_symbol(self, symbol: str) -> tuple[str, ...]:
        normalized = str(symbol).strip().upper()
        if not SYMBOL_RE.fullmatch(normalized):
            raise ValueError("Invalid perpetual symbol")
        available = set(self.fetch_available_symbols())
        if normalized not in available:
            raise ValueError(f"{normalized} is not an active Hyperliquid perpetual")
        with self._symbols_lock:
            if normalized in self.symbols:
                return self.symbols
            if len(self.symbols) >= MAX_WATCHLIST_SYMBOLS:
                raise ValueError(f"The watchlist is limited to {MAX_WATCHLIST_SYMBOLS} symbols")
            self.symbols = (*self.symbols, normalized)
            return self.symbols

    def _emit_status(self, state: str, detail: str) -> None:
        self._status = state
        try:
            self.on_status(state, detail)
        except Exception:
            # Status reporting must never kill the market worker.
            pass

    def _post_info(self, payload: dict[str, Any]) -> Any:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            INFO_URL,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "HyperFlowDesk/1.0 (stdlib-python)",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            raw = response.read(4 * 1024 * 1024)
        return json.loads(raw.decode("utf-8"))

    @staticmethod
    def _contexts_map(response: Any) -> dict[str, dict[str, Any]]:
        """Parse the documented [meta, asset-contexts] response shape."""
        if not isinstance(response, list) or len(response) < 2:
            raise ValueError("Malformed metaAndAssetCtxs response")
        meta, contexts = response[0], response[1]
        universe = meta.get("universe", []) if isinstance(meta, dict) else []
        result: dict[str, dict[str, Any]] = {}
        if not isinstance(universe, list) or not isinstance(contexts, list):
            return result
        for asset, context in zip(universe, contexts):
            if isinstance(asset, dict) and isinstance(context, dict) and asset.get("name"):
                result[str(asset["name"]).upper()] = {
                    "asset_meta": dict(asset),
                    "asset_context": dict(context),
                }
        return result

    def _derivatives_values(
        self, symbol: str, context: dict[str, Any], now: float | None = None
    ) -> tuple[float | None, float | None, bool, float | None]:
        """Use a per-asset healthy funding/OI pair for at most 30 seconds."""
        timestamp = time.time() if now is None else float(now)
        funding_raw = context.get("funding")
        interest_raw = context.get("openInterest")
        funding_rate = None if isinstance(funding_raw, bool) else _number(funding_raw)
        open_interest = None if isinstance(interest_raw, bool) else _number(interest_raw)
        if funding_rate is not None and open_interest is not None and open_interest >= 0:
            with self._derivatives_cache_lock:
                self._derivatives_cache[symbol] = {
                    "funding_rate": funding_rate,
                    "open_interest": open_interest,
                    "cached_at": timestamp,
                }
            return funding_rate, open_interest, False, 0.0

        with self._derivatives_cache_lock:
            cached = dict(self._derivatives_cache.get(symbol, {}))
        if cached:
            age = timestamp - float(cached.get("cached_at", 0.0))
            if 0.0 <= age < DERIVATIVES_CACHE_TTL_SECONDS:
                return (
                    cached["funding_rate"], cached["open_interest"], True, age
                )
            with self._derivatives_cache_lock:
                current = self._derivatives_cache.get(symbol)
                if current and current.get("cached_at") == cached.get("cached_at"):
                    self._derivatives_cache.pop(symbol, None)
            expired_age = age if age >= DERIVATIVES_CACHE_TTL_SECONDS else None
            return funding_rate, open_interest, False, expired_age
        return funding_rate, open_interest, False, None

    def poll_once(self) -> int:
        """Perform one concurrent poll; exposed for deterministic integration tests."""
        with self._symbols_lock:
            symbols = self.symbols
        futures = {
            symbol: self._executor.submit(self._post_info, {"type": "l2Book", "coin": symbol})
            for symbol in symbols
        }
        meta_future = self._executor.submit(self._post_info, {"type": "metaAndAssetCtxs"})
        contexts: dict[str, dict[str, Any]] = {}
        meta_error = ""
        try:
            contexts = self._contexts_map(meta_future.result(timeout=self.timeout + 1.0))
        except Exception as exc:
            meta_error = f"derivatives context unavailable: {type(exc).__name__}"

        successful = 0
        received = 0
        spike_rejected = 0
        spike_details: list[str] = []
        errors: list[str] = []
        for symbol, future in futures.items():
            try:
                response = future.result(timeout=self.timeout + 1.0)
                # Parse prices without mutating wall/derivatives state until the
                # snapshot passes the spike filter.
                snapshot = parse_l2_book(symbol, response)
                market_context = contexts.get(symbol, {})
                context = market_context.get("asset_context", {})
                mark = _number(context.get("markPx"))
                if mark is not None and mark > 0:
                    snapshot["mark_price"] = mark
                snapshot["source"] = SOURCE_TAG
                snapshot["raw_json"] = {
                    "request_l2Book": {"type": "l2Book", "coin": symbol},
                    "l2Book": response,
                    "request_metaAndAssetCtxs": {"type": "metaAndAssetCtxs"},
                    "metaAndAssetCtxs_relevant_asset": [
                        {"universe": [market_context["asset_meta"]]} if market_context.get("asset_meta") else {"universe": []},
                        [context] if context else [],
                    ],
                }
                received += 1
                accepted, rejected_fields, confirmed_fields = self.price_spike_guard.inspect(snapshot)
                if not accepted:
                    spike_rejected += 1
                    spike_details.append(f"{symbol}: {', '.join(rejected_fields)}")
                    continue
                if confirmed_fields:
                    snapshot["price_spike_confirmed"] = confirmed_fields

                tracked_snapshot = parse_l2_book(
                    symbol, response, self.wall_tracker, now=float(snapshot["ts"])
                )
                snapshot["walls"] = tracked_snapshot["walls"]
                snapshot["wall_events"] = tracked_snapshot["wall_events"]

                funding_rate, open_interest, derivatives_cached, context_age = (
                    self._derivatives_values(symbol, context)
                )
                snapshot["funding_rate"] = funding_rate
                snapshot["open_interest"] = open_interest
                snapshot["derivatives_context_available"] = (
                    funding_rate is not None and open_interest is not None and open_interest >= 0
                )
                snapshot["derivatives_context_cached"] = derivatives_cached
                snapshot["derivatives_context_expired"] = bool(
                    context_age is not None and not derivatives_cached
                    and context_age >= DERIVATIVES_CACHE_TTL_SECONDS
                )
                if context_age is not None:
                    snapshot["derivatives_context_age_seconds"] = context_age
                if derivatives_cached:
                    snapshot["derivatives_context_error"] = (
                        meta_error or "using last healthy cached funding/open-interest values"
                    )
                elif not snapshot["derivatives_context_available"]:
                    snapshot["derivatives_context_error"] = (
                        meta_error or "asset funding/open-interest context unavailable"
                    )
                price = snapshot.get("mark_price") or snapshot.get("mid")
                if price and snapshot.get("open_interest") is not None:
                    snapshot["open_interest_usd"] = float(price) * float(snapshot["open_interest"])
                self.on_snapshot(snapshot)
                successful += 1
            except Exception as exc:
                errors.append(f"{symbol}: {type(exc).__name__}")

        if received == 0 or (successful == 0 and spike_rejected != received):
            raise RuntimeError("No market books received; " + ", ".join(errors or [meta_error]))
        detail = f"{successful}/{len(symbols)} books updated"
        if spike_rejected:
            detail += f"; PRICE_SPIKE_REJECTED {spike_rejected} snapshot(s)"
            if spike_details:
                detail += ": " + " | ".join(spike_details[:4])
        if meta_error:
            detail += f"; {meta_error}"
        if errors:
            detail += "; " + ", ".join(errors)
        self._emit_status("ONLINE", detail)
        return successful

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._emit_status("CONNECTING", "Connecting to Hyperliquid public Info API")
        self._thread = threading.Thread(target=self._run, name="hyperliquid-rest-poller", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        backoff = self.interval
        while not self._stop.is_set():
            started = time.monotonic()
            succeeded = False
            try:
                self.poll_once()
                succeeded = True
                backoff = self.interval
            except Exception as exc:
                detail = str(exc).strip().replace("\\n", " ")[:180]
                self._emit_status("OFFLINE", f"{type(exc).__name__}: {detail}; retrying automatically")
                backoff = min(30.0, max(self.interval, backoff * 2.0))
            elapsed = time.monotonic() - started
            wait_for = max(0.0, self.interval - elapsed) if succeeded else backoff
            self._stop.wait(wait_for)
        self._emit_status("STOPPED", "Market polling stopped")

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=self.timeout + 2.0)
        self._executor.shutdown(wait=True, cancel_futures=True)
