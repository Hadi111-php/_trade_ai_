"""Public Hyperliquid WebSocket stream (trades + l2Book) — zero-dependency core.

Connects to ``wss://api.hyperliquid.xyz/ws`` using only Python's standard
library (RFC 6455 client over TLS socket). Requires NO wallet address or API
key; strictly read-only market intelligence for ``Brain_V1``, ``Brain_V2``,
and ``Brain4Meta``'s Lead-Lag ring buffer.

Signals produced per symbol:
* ``flow_delta(symbol, now)``   — taker buy/sell rotation in ``[-1, +1]`` from
  recent ``trades`` (rolling window, default 15 s).
* ``cvd(symbol, window_sec)``   — cumulative signed USD notional delta.
* ``whale_trades(symbol)``      — taker trades above the dynamic notional
  threshold (``max(min_notional, median * mult)``).
* ``sweep_state(symbol, now)``  — detects liquidity sweeps past rolling
  swing high/low driven by whale taker flow and subsequent price reclaim.
* ``book_snapshot(symbol)``     — latest ``l2Book`` best bid/ask, spread,
  ``imbalance_5``, ``imbalance_20``.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import json
import math
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from typing import Any, Callable

HL_WS_URL = "wss://api.hyperliquid.xyz/ws"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if math.isfinite(out) else default


def build_subscribe_messages(symbols: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    """Build Hyperliquid public subscribe frames for ``trades`` and ``l2Book``."""
    msgs: list[dict[str, Any]] = []
    for raw in symbols:
        coin = str(raw or "").strip().upper()
        if not coin:
            continue
        msgs.append({"method": "subscribe", "subscription": {"type": "trades", "coin": coin}})
        msgs.append({"method": "subscribe", "subscription": {"type": "l2Book", "coin": coin}})
    return msgs


def parse_ws_message(raw_text: str) -> dict[str, Any] | None:
    """Parse one Hyperliquid WS JSON message into a normalized dict or None."""
    try:
        payload = json.loads(raw_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    channel = str(payload.get("channel") or "")
    data = payload.get("data")
    if channel == "trades" and isinstance(data, list):
        trades: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            coin = str(item.get("coin") or "").upper()
            px = _f(item.get("px"))
            sz = _f(item.get("sz"))
            side_raw = str(item.get("side") or "").upper()
            ts_ms = _f(item.get("time"))
            if not coin or px is None or px <= 0 or sz is None or sz <= 0:
                continue
            side = "BUY" if side_raw in ("B", "BUY") else "SELL"
            ts = (ts_ms / 1000.0) if (ts_ms is not None and ts_ms > 1e11) else (ts_ms or time.time())
            trades.append({
                "symbol": coin,
                "price": px,
                "size": sz,
                "notional": px * sz,
                "side": side,
                "ts": ts,
            })
        return {"channel": "trades", "trades": trades} if trades else None
    if channel == "l2Book" and isinstance(data, dict):
        coin = str(data.get("coin") or "").upper()
        levels = data.get("levels")
        if not coin or not isinstance(levels, list) or len(levels) < 2:
            return None

        def _parse_side(rows: Any) -> list[tuple[float, float]]:
            out: list[tuple[float, float]] = []
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict):
                    p = _f(row.get("px"))
                    s = _f(row.get("sz"))
                elif isinstance(row, (list, tuple)) and len(row) >= 2:
                    p = _f(row[0])
                    s = _f(row[1])
                else:
                    continue
                if p is not None and s is not None and p > 0 and s >= 0:
                    out.append((p, s))
            return out

        bids = sorted(_parse_side(levels[0]), key=lambda x: x[0], reverse=True)
        asks = sorted(_parse_side(levels[1]), key=lambda x: x[0])
        if not bids or not asks:
            return None
        best_bid, best_ask = bids[0][0], asks[0][0]
        mid = (best_bid + best_ask) / 2.0
        spread = max(0.0, best_ask - best_bid)

        def _imb(n: int) -> float:
            b = sum(p * s for p, s in bids[:n])
            a = sum(p * s for p, s in asks[:n])
            tot = b + a
            return ((b - a) / tot) if tot > 0 else 0.0

        ts_ms = _f(data.get("time"))
        ts = (ts_ms / 1000.0) if (ts_ms is not None and ts_ms > 1e11) else time.time()
        return {
            "channel": "l2Book",
            "symbol": coin,
            "ts": ts,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid": mid,
            "spread": spread,
            "spread_pct": (spread / mid * 100.0) if mid > 0 else 0.0,
            "imbalance_5": _imb(5),
            "imbalance_20": _imb(20),
        }
    return None


class _MinimalWSClient:
    """Minimal RFC 6455 TLS client (text/ping/pong/close frames, stdlib only)."""

    def __init__(self, url: str, timeout: float = 15.0) -> None:
        self.url = url
        self.timeout = float(timeout)
        self._sock: ssl.SSLSocket | None = None
        self._buf = bytearray()

    def connect(self) -> None:
        parsed = urllib.parse.urlparse(self.url)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        if parsed.scheme == "wss":
            ctx = ssl.create_default_context()
            self._sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            self._sock = raw_sock  # type: ignore[assignment]
        self._sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "User-Agent: HyperFlowDesk/1.0\r\n\r\n"
        )
        self._sock.sendall(handshake.encode("ascii"))
        header_buf = b""
        while b"\r\n\r\n" not in header_buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed prematurely")
            header_buf += chunk
            if len(header_buf) > 16384:
                raise ConnectionError("WebSocket handshake headers too large")
        head, leftover = header_buf.split(b"\r\n\r\n", 1)
        head_text = head.decode("latin-1", errors="replace")
        if "101" not in head_text.splitlines()[0]:
            raise ConnectionError(f"WebSocket handshake rejected: {head_text.splitlines()[0][:80]}")
        if expected.lower() not in head_text.lower():
            raise ConnectionError("WebSocket handshake accept key mismatch")
        self._buf.extend(leftover)

    def _read_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._sock is None:
            raise ConnectionError("WebSocket not connected")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_json(self, obj: dict[str, Any]) -> None:
        self._send_frame(0x1, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def recv_text(self) -> str | None:
        while True:
            b0, b1 = self._read_exact(2)
            opcode = b0 & 0x0F
            masked = (b1 & 0x80) != 0
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            if length > 4 * 1024 * 1024:
                raise ConnectionError("WebSocket frame too large")
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:  # close
                raise ConnectionError("WebSocket closed by remote")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x1:
                return data.decode("utf-8", errors="replace")
            return None

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


class HyperliquidWhaleWS:
    """Thread-safe public Hyperliquid WS collector for trades + l2Book."""

    def __init__(
        self,
        symbols: list[str] | tuple[str, ...],
        *,
        ws_url: str = HL_WS_URL,
        min_whale_notional: float = 50_000.0,
        dynamic_mult: float = 12.0,
        flow_window_sec: float = 15.0,
        sweep_window_sec: float = 120.0,
        reclaim_hold_sec: float = 20.0,
        on_price_tick: Callable[[str, float, float], None] | None = None,
        on_whale_event: Callable[[dict[str, Any]], None] | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.symbols = tuple(sorted({str(s).strip().upper() for s in symbols if str(s).strip()}))
        self.ws_url = ws_url
        self.min_whale_notional = max(1_000.0, float(min_whale_notional))
        self.dynamic_mult = max(2.0, float(dynamic_mult))
        self.flow_window_sec = max(2.0, float(flow_window_sec))
        self.sweep_window_sec = max(15.0, float(sweep_window_sec))
        self.reclaim_hold_sec = max(3.0, float(reclaim_hold_sec))
        self.on_price_tick = on_price_tick
        self.on_whale_event = on_whale_event
        self._now = now_fn

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: _MinimalWSClient | None = None

        self._trades: dict[str, collections.deque[dict[str, Any]]] = {}
        self._prices: dict[str, collections.deque[tuple[float, float]]] = {}
        self._books: dict[str, dict[str, Any]] = {}
        self._whale_events: dict[str, collections.deque[dict[str, Any]]] = {}
        self._sweep_state: dict[str, dict[str, Any]] = {}

        self.connected = False
        self.last_error = ""
        self.last_message_ts = 0.0
        self.messages_received = 0
        self.whale_events_count = 0

    # ------------------------------------------------------------ ingestion

    def ingest_parsed(self, msg: dict[str, Any]) -> list[dict[str, Any]]:
        """Process a parsed WS message (also used directly in offline tests)."""
        events: list[dict[str, Any]] = []
        price_ticks: list[tuple[str, float, float]] = []
        ch = msg.get("channel")
        with self._lock:
            self.last_message_ts = self._now()
            self.messages_received += 1
            if ch == "l2Book":
                sym = str(msg["symbol"]).upper()
                self._books[sym] = dict(msg)
                mid = _f(msg.get("mid"))
                if mid is not None and mid > 0:
                    ts = float(msg.get("ts") or self._now())
                    self._prices.setdefault(sym, collections.deque(maxlen=600)).append((ts, mid))
                    price_ticks.append((sym, mid, ts))
            elif ch == "trades":
                for t in msg.get("trades") or []:
                    ev = self._record_trade_locked(t)
                    if ev is not None:
                        events.append(ev)
                    price_ticks.append((t["symbol"], t["price"], t["ts"]))
        for sym, px, ts in price_ticks:
            if self.on_price_tick is not None:
                try:
                    self.on_price_tick(sym, px, ts)
                except Exception:
                    pass
        for ev in events:
            if self.on_whale_event is not None:
                try:
                    self.on_whale_event(ev)
                except Exception:
                    pass
        return events

    def _dynamic_threshold_locked(self, sym: str) -> float:
        buf = self._trades.get(sym)
        if not buf or len(buf) < 10:
            return self.min_whale_notional
        notionals = sorted(float(t["notional"]) for t in buf)
        median = notionals[len(notionals) // 2]
        return max(self.min_whale_notional, median * self.dynamic_mult)

    def _record_trade_locked(self, trade: dict[str, Any]) -> dict[str, Any] | None:
        sym = str(trade["symbol"]).upper()
        ts = float(trade["ts"])
        px = float(trade["price"])
        notional = float(trade["notional"])
        side = str(trade["side"])

        pbuf = self._prices.setdefault(sym, collections.deque(maxlen=600))
        # Compute prior swing high/low strictly BEFORE appending current trade
        cutoff = ts - self.sweep_window_sec
        prior_prices = [p for t_s, p in pbuf if cutoff <= t_s < ts]
        prev_hi = max(prior_prices) if len(prior_prices) >= 5 else None
        prev_lo = min(prior_prices) if len(prior_prices) >= 5 else None

        buf = self._trades.setdefault(sym, collections.deque(maxlen=500))
        threshold = self._dynamic_threshold_locked(sym)
        buf.append(trade)
        pbuf.append((ts, px))

        # Check reclaim on an active sweep
        state = self._sweep_state.get(sym)
        if state and state.get("status") == "SWEEPING":
            if ts - float(state["ts"]) > self.reclaim_hold_sec:
                self._sweep_state[sym] = {"status": "IDLE", "ts": ts}
            elif state["sweep_side"] == "HIGH" and px < float(state["level"]):
                ev = {
                    "type": "LIQUIDITY_RECLAIM",
                    "venue": "hyperliquid",
                    "symbol": sym,
                    "ts": ts,
                    "price": px,
                    "sweep_side": "HIGH",
                    "reclaim_side": "SHORT",
                    "level": float(state["level"]),
                    "whale_notional": float(state["whale_notional"]),
                    "recommended_leverage": 3.0,
                }
                self._sweep_state[sym] = {
                    "status": "RECLAIM_CONFIRMED", "ts": ts,
                    "reclaim_side": "SHORT", "level": float(state["level"]),
                }
                self._whale_events.setdefault(sym, collections.deque(maxlen=50)).append(ev)
                self.whale_events_count += 1
                return ev
            elif state["sweep_side"] == "LOW" and px > float(state["level"]):
                ev = {
                    "type": "LIQUIDITY_RECLAIM",
                    "venue": "hyperliquid",
                    "symbol": sym,
                    "ts": ts,
                    "price": px,
                    "sweep_side": "LOW",
                    "reclaim_side": "LONG",
                    "level": float(state["level"]),
                    "whale_notional": float(state["whale_notional"]),
                    "recommended_leverage": 3.0,
                }
                self._sweep_state[sym] = {
                    "status": "RECLAIM_CONFIRMED", "ts": ts,
                    "reclaim_side": "LONG", "level": float(state["level"]),
                }
                self._whale_events.setdefault(sym, collections.deque(maxlen=50)).append(ev)
                self.whale_events_count += 1
                return ev

        if notional >= threshold:
            swept_high = prev_hi is not None and px >= prev_hi and side == "BUY"
            swept_low = prev_lo is not None and px <= prev_lo and side == "SELL"
            if swept_high or swept_low:
                sweep_side = "HIGH" if swept_high else "LOW"
                level = prev_hi if swept_high else prev_lo
                ev = {
                    "type": "LIQUIDITY_SWEEP",
                    "venue": "hyperliquid",
                    "symbol": sym,
                    "ts": ts,
                    "price": px,
                    "side": side,
                    "sweep_side": sweep_side,
                    "level": float(level),
                    "whale_notional": round(notional, 2),
                    "threshold": round(threshold, 2),
                    "cvd_15s": round(self._cvd_locked(sym, ts, 15.0), 2),
                }
                self._sweep_state[sym] = {
                    "status": "SWEEPING", "ts": ts,
                    "sweep_side": sweep_side, "level": float(level),
                    "whale_notional": notional,
                }
                self._whale_events.setdefault(sym, collections.deque(maxlen=50)).append(ev)
                self.whale_events_count += 1
                return ev
            ev = {
                "type": "WHALE_TAKER_TRADE",
                "venue": "hyperliquid",
                "symbol": sym,
                "ts": ts,
                "price": px,
                "side": side,
                "whale_notional": round(notional, 2),
                "threshold": round(threshold, 2),
                "cvd_15s": round(self._cvd_locked(sym, ts, 15.0), 2),
            }
            self._whale_events.setdefault(sym, collections.deque(maxlen=50)).append(ev)
            self.whale_events_count += 1
            return ev
        return None

    def _cvd_locked(self, sym: str, now: float, window_sec: float) -> float:
        buf = self._trades.get(sym)
        if not buf:
            return 0.0
        cutoff = now - window_sec
        return sum(
            float(t["notional"]) if t["side"] == "BUY" else -float(t["notional"])
            for t in buf if float(t["ts"]) >= cutoff
        )

    # -------------------------------------------------------------- readers

    def flow_delta(self, symbol: str, now: float | None = None) -> float | None:
        """Signed taker flow rotation in ``[-1, +1]`` (buy positive) for Brain_V2."""
        sym = str(symbol or "").upper()
        ref = self._now() if now is None else float(now)
        with self._lock:
            buf = self._trades.get(sym)
            if not buf:
                return None
            cutoff = ref - self.flow_window_sec
            buy_vol = sum(float(t["notional"]) for t in buf if t["ts"] >= cutoff and t["side"] == "BUY")
            sell_vol = sum(float(t["notional"]) for t in buf if t["ts"] >= cutoff and t["side"] == "SELL")
            total = buy_vol + sell_vol
            if total <= 0:
                return None
            return max(-1.0, min(1.0, (buy_vol - sell_vol) / total))

    def cvd(self, symbol: str, window_sec: float = 15.0, now: float | None = None) -> float:
        sym = str(symbol or "").upper()
        ref = self._now() if now is None else float(now)
        with self._lock:
            return self._cvd_locked(sym, ref, window_sec)

    def sweep_state(self, symbol: str, now: float | None = None) -> dict[str, Any]:
        sym = str(symbol or "").upper()
        ref = self._now() if now is None else float(now)
        with self._lock:
            state = dict(self._sweep_state.get(sym) or {"status": "IDLE", "ts": 0.0})
            if state.get("status") in ("SWEEPING", "RECLAIM_CONFIRMED"):
                if ref - float(state.get("ts") or 0.0) > self.reclaim_hold_sec:
                    return {"status": "IDLE", "ts": ref}
            return state

    def book_snapshot(self, symbol: str) -> dict[str, Any] | None:
        sym = str(symbol or "").upper()
        with self._lock:
            row = self._books.get(sym)
            return dict(row) if row else None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "url": self.ws_url,
                "symbols": list(self.symbols),
                "connected": self.connected,
                "last_error": self.last_error,
                "last_message_ts": self.last_message_ts,
                "messages_received": self.messages_received,
                "whale_events_count": self.whale_events_count,
                "active_sweeps": {
                    sym: st.get("status")
                    for sym, st in self._sweep_state.items()
                    if st.get("status") in ("SWEEPING", "RECLAIM_CONFIRMED")
                },
            }

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="hl-whale-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        client, self._client = self._client, None
        if client is not None:
            client.close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self.connected = False

    def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            client = _MinimalWSClient(self.ws_url, timeout=20.0)
            self._client = client
            try:
                client.connect()
                for msg in build_subscribe_messages(self.symbols):
                    client.send_json(msg)
                self.connected = True
                self.last_error = ""
                backoff = 1.0
                while not self._stop.is_set():
                    raw = client.recv_text()
                    if raw is None:
                        continue
                    parsed = parse_ws_message(raw)
                    if parsed is not None:
                        self.ingest_parsed(parsed)
            except Exception as exc:
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            finally:
                client.close()
                if self._client is client:
                    self._client = None
            if self._stop.wait(timeout=backoff):
                break
            backoff = min(30.0, backoff * 2.0)
