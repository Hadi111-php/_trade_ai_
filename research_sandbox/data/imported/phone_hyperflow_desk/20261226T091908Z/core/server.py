"""Zero-dependency HTTP API and dashboard server for HyperFlow Desk."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import mimetypes
import os
import re
import signal
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from typing import Any

from .auth import AuthService, SESSION_COOKIE_NAME
from .runtime import Runtime
from .settings import instance_mode as resolve_instance_mode
from .exchanges import ExchangeError, LiveTradingLocked
from .trade_engine import TradeError
from .wallet_demo import run_wallet_demo

PROJECT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_DIR / "web"
MAX_BODY_BYTES = 16 * 1024
SOURCE_POLICY = (
    "production runtime accepts only hyperliquid_public_rest; "
    "fixtures are opt-in and test-only"
)


def _startup_error(stage: str, exc: BaseException) -> None:
    """Print a searchable startup error without hiding the original traceback."""
    print(
        f"[STARTUP ERROR] stage={stage} error={type(exc).__name__}: {exc}",
        file=sys.stderr,
        flush=True,
    )
    if sys.exc_info()[0] is not None:
        traceback.print_exc()
    else:
        print(f"  {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


class HyperFlowHTTPServer(ThreadingHTTPServer):
    # Drain active API handlers before Runtime closes SQLite during shutdown.
    daemon_threads = False
    block_on_close = True

    def _auth_service(self) -> AuthService:
        svc = getattr(self, "_auth_svc", None)
        if svc is None:
            rt_db = getattr(getattr(self, "runtime", None), "db", None)
            db_path = str(getattr(rt_db, "path", None) or ":memory:")
            svc = AuthService(db_path)
            self._auth_svc = svc
        return svc
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler], runtime: Runtime):
        super().__init__(address, handler)
        self.runtime = runtime


def _compact_export_data(runtime: Runtime) -> dict[str, Any]:
    """Build a bounded, payload-free diagnostic summary for lightweight sharing."""
    health = runtime.health()
    risk = health.get("risk", {})
    execution = health.get("execution_status", {})
    trades = runtime.db.get_trades(20)
    signals = runtime.db.get_signals(20)
    patterns = runtime.db.get_patterns(40)
    observability = runtime.brain.observability_state()
    audit_events = runtime.audit_events(20)
    setting_keys = (
        "execution_venue", "margin_mode", "exit_mode", "live_max_margin_usdt",
        "live_max_leverage", "live_max_daily_loss_usdt", "max_open_positions",
        "max_hold_minutes", "entry_order_type", "entry_maker_fee_pct",
        "min_pattern_samples", "min_pattern_net_return", "pattern_blocklist",
        "min_pattern_recent_win_rate_pct", "pattern_recent_window",
        "spoof_trap_confidence_boost_pct", "spoof_trap_event_block_count",
        "spoof_trap_event_window_sec", "symbol_rules",
        "v2_enabled", "v2_min_confidence_pct", "v2_cooldown_sec",
        "v2_max_daily_trades", "v2_max_open_positions",
        "v2_whale_enabled", "v2_whale_addresses",
        "ensemble_mode", "ensemble_v1_weight", "ensemble_v2_weight",
        "ensemble_min_confidence_pct",
    )
    saved_settings = runtime.db.get_settings(setting_keys)
    trade_fields = (
        "id", "symbol", "side", "mode", "status", "opened_at", "closed_at",
        "entry_price", "current_price", "realized_price", "realized_pnl",
        "realized_pnl_pct", "unrealized_pnl", "trail_activated_at",
        "trail_activation_price",
        "flow_exit_ts", "flow_exit_price", "flow_exit_pnl_pct",
        "margin_usdt", "leverage", "close_reason", "pattern_key", "brain_id",
    )
    signal_fields = ("id", "symbol", "ts", "side", "probability", "pattern_key", "status", "outcome", "brain_id")
    pattern_fields = (
        "pattern_key", "occurrences", "resolved", "wins", "losses", "win_rate",
        "samples_seen", "net_return_mean", "flow_exit_samples", "flow_exit_mean",
        "is_blocked", "last_seen", "last_side",
    )
    balance = execution.get("balance") if isinstance(execution.get("balance"), dict) else {}
    summary = {
        "format": "hyperflow-compact-summary-v1",
        "exported_at": time.time(),
        "instance_mode": runtime.instance_mode,
        "watchlist": list(runtime.symbols),
        "market": {
            "connection": health.get("connection"),
            "online": health.get("online"),
            "last_update": health.get("last_update"),
            "age_seconds": health.get("age_seconds"),
        },
        "risk": {
            key: risk.get(key) for key in (
                "daily_pnl_usdt", "max_daily_loss_usdt", "kill_switch_active",
                "threshold_breached", "utc_date", "lockout_date",
            )
        },
        "execution": {
            key: execution.get(key) for key in (
                "venue", "balance_verified", "checked_at", "armed",
                "live_unlocked", "live_trading_supported", "reconciliation_required",
                "last_test_ok",
            )
        },
        "balance_summary": {
            key: balance.get(key) for key in ("asset", "available", "equity") if key in balance
        },
        "settings": saved_settings,
        "brain_arena": {
            "v2_states": runtime.brain_v2.arena_state(),
            "brain_stats": runtime.db.brain_stats(),
        },
        "feature_active_count": observability["feature_active_count"],
        "feature_weight_history": observability["feature_weight_history"],
        "counts": {
            "open_trades": len(runtime.db.get_open_trades()),
            "recent_trades_included": len(trades),
            "recent_signals_included": len(signals),
            "patterns_included": len(patterns),
            "audit_events_included": len(audit_events),
        },
        "recent_trades": [
            {key: trade.get(key) for key in trade_fields if key in trade}
            for trade in trades
        ],
        "recent_signals": [
            {key: signal.get(key) for key in signal_fields if key in signal}
            for signal in signals
        ],
        "patterns": [
            {key: pattern.get(key) for key in pattern_fields if key in pattern}
            for pattern in patterns
        ],
        # Keep audit payloads out of this lightweight file; event names/times
        # are enough to orient support without copying raw snapshots or logs.
        "recent_audit_events": [
            {"ts": event.get("ts"), "event": event.get("event")}
            for event in audit_events
        ],
    }
    runtime.audit_event("compact_export", {
        "format": summary["format"], "included_counts": summary["counts"],
    })
    return summary


def _brains_export_data(runtime: Runtime, count: int) -> dict[str, Any]:
    """Brains-review JSON: V1/V2/ensemble/Brain_C outputs + the last N trades.

    ``count`` (1..5000) bounds only the trades list so the reviewer decides how
    many recent trades to download; brain states, signals and patterns come in
    at their standard review sizes.
    """
    count = max(1, min(int(count), 5000))
    trades = runtime.db.get_trades(count, max_limit=5000)
    signals = runtime.db.get_signals(250)
    patterns = runtime.db.get_patterns(250)
    brain_c = runtime.brain_c
    export = {
        "format": "hyperflow-brains-export-v1",
        "exported_at": time.time(),
        "instance_mode": runtime.instance_mode,
        "trade_count_requested": count,
        "brains": {
            "v1": {
                "trained_samples": runtime.brain.update_count,
                "horizon_seconds": runtime.brain.horizon_seconds,
                "state": runtime.brain.export_state(),
            },
            "v2": {
                "enabled": int(runtime.db.get_setting("v2_enabled", 1) or 0) != 0,
                "states": runtime.brain_v2.arena_state(),
                "last_predictions": copy.deepcopy(getattr(runtime, "_v2_predictions", {})),
            },
            "ensemble": {
                "mode": str(runtime.db.get_setting("ensemble_mode", "off") or "off"),
                "v1_weight": runtime.db.get_setting("ensemble_v1_weight", 0.5),
                "v2_weight": runtime.db.get_setting("ensemble_v2_weight", 0.5),
                "min_confidence_pct": runtime.db.get_setting("ensemble_min_confidence_pct", 65.0),
            },
            "brain_c": {
                **runtime.brain_c_state(),
                "recent_cycles": (
                    brain_c.store.recent_cycles(limit=20) if brain_c is not None else []
                ),
            },
        },
        "brain_stats": runtime.db.brain_stats(),
        "signals": signals,
        "trades": trades,
        "patterns": patterns,
        "counts": {
            "trades_included": len(trades),
            "signals_included": len(signals),
            "patterns_included": len(patterns),
            "open_trades": len(runtime.db.get_open_trades()),
        },
    }
    runtime.audit_event("brains_export", {
        "trade_count_requested": count, "trades_included": len(trades),
    })
    return export


class DashboardHandler(BaseHTTPRequestHandler):
    server: HyperFlowHTTPServer
    server_version = "HyperFlowDesk/1.0"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep logs useful on Termux without echoing request bodies or secrets.
        print(f"[http] {self.address_string()} - {fmt % args}")

    def _headers(self, content_type: str, length: int, cache: str = "no-store") -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'",
        )

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        cache: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self._headers(content_type, len(data), cache)
            for key, value in self._cors_headers().items():
                self.send_header(key, value)
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            # Browser refreshed or backgrounded the tab before receiving the response — safe to ignore.
            return

    def _cors_headers(self) -> dict[str, str]:
        origin = (self.headers.get("Origin") or "").strip()
        allowed_raw = os.environ.get("HYPERFLOW_CORS_ORIGINS", "")
        if not origin or not allowed_raw:
            return {}
        allowed = {o.strip().rstrip("/") for o in allowed_raw.split(",") if o.strip()}
        if origin.rstrip("/") not in allowed:
            return {}
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Vary": "Origin",
        }

    def _auth_required(self) -> bool:
        return str(os.environ.get("HYPERFLOW_AUTH_REQUIRED", "0")).strip().lower() in ("1", "true", "yes")

    def _extract_token(self) -> str | None:
        auth_hdr = (self.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:].strip()
            if tok:
                return tok
        cookie_hdr = self.headers.get("Cookie") or ""
        if cookie_hdr:
            try:
                c = SimpleCookie()
                c.load(cookie_hdr)
                m = c.get(SESSION_COOKIE_NAME)
                if m and m.value:
                    return m.value
            except Exception:
                return None
        return None

    def _current_user(self) -> dict[str, Any] | None:
        tok = self._extract_token()
        if not tok:
            return None
        return self.server._auth_service().authenticate_token(tok)

    def _live_prices_map(self) -> dict[tuple[str, str], float]:
        """Real latest exchange quotes from runtime only (never fabricates prices)."""
        rt = self.server.runtime
        out: dict[tuple[str, str], float] = {}

        def price_of(row: Any) -> float:
            """Read the price field names used by each persisted quote shape."""
            if not isinstance(row, dict):
                return 0.0
            for key in ("price", "mark_price", "last", "value", "mid"):
                try:
                    price = float(row.get(key) or 0.0)
                except (TypeError, ValueError, OverflowError):
                    continue
                if price > 0:
                    return price
            return 0.0

        # Bitunix Futures latest quotes. BitunixPortfolio exposes the singular
        # _last_quote mapping and quote_history rows use value/mark_price.
        try:
            bx = getattr(rt, "bx", None)
            if bx is not None:
                for sym in rt.symbols:
                    last_quote = getattr(bx, "last_quote", None)
                    q = last_quote(sym) if callable(last_quote) else None
                    if not isinstance(q, dict):
                        quotes = getattr(bx, "_last_quote", None)
                        if not isinstance(quotes, dict):
                            quotes = getattr(bx, "_last_quotes", {})
                        q = (quotes or {}).get(sym) if isinstance(quotes, dict) else None
                    px = price_of(q)
                    if px <= 0 and hasattr(bx, "quote_history"):
                        qh = bx.quote_history(sym, limit=1)
                        if qh:
                            px = price_of(qh[-1])
                    if px > 0:
                        out[("BITUNIX_FUTURES", sym.upper())] = px
        except Exception:
            pass
        # Hyperliquid latest ticks from DB history (get_history returns
        # mark_price/mid, not a field named price).
        try:
            for sym in rt.symbols:
                hist = rt.db.get_history(sym, 1)
                if hist:
                    px = price_of(hist[-1])
                    if px > 0:
                        out[("HYPERLIQUID", sym.upper())] = px
        except Exception:
            pass
        return out

    def _send_json_with_headers(self, status: int, value: Any, extra_headers: dict[str, str]) -> None:
        try:
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            data = b'{"ok":false,"error":"Response serialization failed"}'
            status = 500
        self._send_bytes(status, data, "application/json; charset=utf-8", extra_headers=extra_headers)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_bytes(204, b"", "text/plain")

    def do_DELETE(self) -> None:  # noqa: N802
        path, _query = self._query(self.path)
        m = re.fullmatch(r"/api/v1/alerts/(\d+)", path)
        if not m:
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        user = self._current_user()
        if self._auth_required() and user is None:
            self._send_json(401, {"ok": False, "error": "Authentication required"})
            return
        aid = int(m.group(1))
        ok = self.server._auth_service().delete_alert(
            aid,
            user_id=user["id"] if user else None,
            is_admin=bool(user and user["permissions"]["is_admin"]),
        )
        self._send_json(200 if ok else 404, {"ok": ok, "deleted_id": aid if ok else None})

    def _send_json(self, status: int, value: Any, download_name: str | None = None) -> None:
        try:
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            data = b'{"ok":false,"error":"Response serialization failed","error_code":"RESPONSE_SERIALIZATION_ERROR","error_stage":"response"}'
            status = 500
        headers = {"Content-Disposition": f'attachment; filename="{download_name}"'} if download_name else None
        self._send_bytes(
            status,
            data,
            "application/json; charset=utf-8",
            extra_headers=headers,
        )

    def _send_error(
        self,
        status: int,
        exc: BaseException,
        *,
        code: str | None = None,
        stage: str | None = None,
        message: str | None = None,
    ) -> None:
        """Return a stable, diagnosable API error instead of a bare 500.

        The existing ``error`` field remains a string for old clients. The
        additional fields identify the failing layer for the new dashboards.
        """
        if code is None or stage is None:
            if isinstance(exc, sqlite3.Error):
                inferred_code, inferred_stage = "DATABASE_ERROR", "database"
            elif isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError, socket.gaierror)):
                inferred_code, inferred_stage = "CONNECTION_ERROR", "exchange"
            elif isinstance(exc, OSError):
                inferred_code, inferred_stage = "IO_ERROR", "io"
            elif isinstance(exc, (ValueError, TypeError)):
                inferred_code, inferred_stage = "INVALID_REQUEST", "request"
            else:
                inferred_code, inferred_stage = "INTERNAL_ERROR", "server"
            code = code or inferred_code
            stage = stage or inferred_stage
        detail = f"{type(exc).__name__}: {exc}"[:500]
        request_path = urlsplit(getattr(self, "path", "/")).path or "/"
        next_steps = {
            "database": "Check the configured SQLite path, disk space, and logs/server.log before restarting.",
            "exchange": "Check the market-feed/network connection; no live order is being sent by this error.",
            "network": "Check the browser/server network connection and the listening port.",
            "request": "Check the request parameters against API.md.",
            "observer": "Check BrainScope build time, port 8081, and logs/server.log.",
            "live_guard": "Keep LIVE disabled and review the guard message before changing modes.",
        }
        self._send_json(status, {
            "ok": False,
            "error": (message or str(exc) or type(exc).__name__)[:500],
            "error_code": code,
            "error_stage": stage,
            "error_type": type(exc).__name__,
            "error_detail": detail,
            "error_source": self.__class__.__name__,
            "error_location": request_path,
            "error_next_step": next_steps.get(
                stage, "Inspect the HTTP endpoint, process RSS, and logs/server.log before retrying."
            ),
        })

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Request body is too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Body must be valid JSON")
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return value

    def _shutdown_origin_allowed(self) -> bool:
        """Require same-origin browser intent for the destructive shutdown action."""
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            request_host = urlsplit(f"//{self.headers.get('Host', '')}")
            if origin.scheme.lower() not in {"http", "https"} or not origin.hostname:
                return False
            origin_port = origin.port or (443 if origin.scheme.lower() == "https" else 80)
            request_port = request_host.port or origin_port
            return (
                origin.hostname == request_host.hostname
                and origin_port == request_port
                and not origin.username and not origin.password
                and not request_host.username and not request_host.password
                and origin.path in ("", "/") and not origin.query and not origin.fragment
                and request_host.path in ("", "/") and not request_host.query and not request_host.fragment
            )
        except (TypeError, ValueError):
            return False

    def _live_post_origin_allowed(self) -> bool:
        """Block browser-based CSRF against the unauthenticated loopback LIVE UI."""
        if self.server.runtime.instance_mode != "LIVE":
            return True
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            request_host = urlsplit(f"//{self.headers.get('Host', '')}")
            origin_port = origin.port if origin.port is not None else 80
            request_port = request_host.port if request_host.port is not None else 80
            allowed_hosts = {"127.0.0.1", "localhost"}
            allowed = (
                origin.scheme.lower() == "http"
                and origin.hostname in allowed_hosts
                and request_host.hostname == origin.hostname
                and origin_port == request_port == int(self.server.server_port)
                and not origin.username and not origin.password
                and not request_host.username and not request_host.password
                and origin.path in ("", "/") and not origin.query and not origin.fragment
                and request_host.path in ("", "/") and not request_host.query and not request_host.fragment
            )
        except (TypeError, ValueError):
            allowed = False
        if not allowed:
            self.server.runtime.audit_event("live_cross_origin_request_blocked", {
                "method": "POST", "path": self._query(self.path)[0],
            })
            self._send_json(403, {
                "ok": False,
                "error": "LIVE dashboard mutations require a same-origin loopback request",
            })
        return allowed

    @staticmethod
    def _query(path: str) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(path)
        return parsed.path, parse_qs(parsed.query)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler method name
        path, query = self._query(self.path)
        runtime = self.server.runtime
        try:
            # ==== Public pages & PWA assets ====
            if path in ("/login", "/login.html"):
                self._send_bytes(200, (WEB_DIR / "login.html").read_bytes(), "text/html; charset=utf-8", "no-cache")
                return
            if path == "/login.js":
                self._send_bytes(200, (WEB_DIR / "login.js").read_bytes(), "application/javascript; charset=utf-8", "no-cache")
                return
            if path == "/manifest.json":
                self._send_bytes(200, (WEB_DIR / "manifest.json").read_bytes(), "application/manifest+json; charset=utf-8", "no-cache")
                return
            if path in ("/alerts", "/alerts.html"):
                if self._auth_required() and self._current_user() is None:
                    self._send_bytes(302, b"", "text/plain", extra_headers={"Location": "/login"})
                    return
                self._send_bytes(200, (WEB_DIR / "alerts.html").read_bytes(), "text/html; charset=utf-8", "no-cache")
                return
            if path == "/alerts.js":
                self._send_bytes(200, (WEB_DIR / "alerts.js").read_bytes(), "application/javascript; charset=utf-8", "no-cache")
                return

            # ==== Versioned API v1 (Android / PWA ready) ====
            if path == "/api/v1/health":
                self._send_json(200, {"ok": True, "api_version": "v1", "mode": "PAPER", **runtime.health()})
                return
            if path == "/api/v1/auth/me":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                auth_svc = self.server._auth_service()
                self._send_json(200, {"ok": True, "user": user, "wallets": auth_svc.list_wallets(user)})
                return
            if path == "/api/v1/overview":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                auth_svc = self.server._auth_service()
                resp: dict[str, Any] = {
                    "ok": True,
                    "mode": "PAPER",
                    "live_enabled": False,
                    "user": user,
                    "wallets": auth_svc.list_wallets(user),
                }
                if user["permissions"]["can_view_reports"]:
                    resp["health"] = runtime.health()
                    resp["bx_closed_count"] = len(runtime.db.bx_get_all_trades(status="CLOSED"))
                if user["permissions"]["can_view_brains"] and getattr(runtime, "whs", None) is not None:
                    resp["whs"] = runtime.whs.overview()
                self._send_json(200, resp)
                return
            if path == "/api/v1/whs/overview":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["can_view_brains"]:
                    self._send_json(403, {"ok": False, "error": "Forbidden"})
                    return
                whs = getattr(runtime, "whs", None)
                self._send_json(200, {"ok": True, "whs": whs.overview() if whs else None})
                return
            if path == "/api/v1/reports/trades":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["can_view_reports"]:
                    self._send_json(403, {"ok": False, "error": "Forbidden"})
                    return
                limit = max(1, min(500, int(query.get("limit", ["100"])[0])))
                closed = runtime.db.bx_get_all_trades(status="CLOSED")
                closed.sort(key=lambda t: float(t.get("exit_ts") or t.get("entry_ts") or 0.0), reverse=True)
                self._send_json(200, {"ok": True, "trades": closed[:limit], "total_closed": len(closed)})
                return
            if path == "/api/v1/wallets":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                show_all = query.get("all", ["0"])[0] in ("1", "true")
                self._send_json(200, {"ok": True, "wallets": self.server._auth_service().list_wallets(user, all_for_admin=show_all)})
                return
            if path == "/api/v1/admin/users":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["is_admin"]:
                    self._send_json(403, {"ok": False, "error": "Admin only"})
                    return
                auth_svc = self.server._auth_service()
                self._send_json(200, {"ok": True, "users": auth_svc.list_users(), "auth_events": auth_svc.recent_auth_events(30)})
                return
            if path in ("/api/v1/alerts", "/api/v1/alerts/check"):
                user = self._current_user()
                if self._auth_required() and user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                auth_svc = self.server._auth_service()
                uid = user["id"] if user else None
                inc_all = bool(user and user["permissions"]["is_admin"] and query.get("all", ["0"])[0] in ("1", "true"))
                if path == "/api/v1/alerts/check":
                    pmap = self._live_prices_map()
                    triggered = auth_svc.evaluate_alerts(pmap, user_id=uid, include_all=inc_all)
                    alerts = auth_svc.list_alerts(user_id=uid, include_all=inc_all)
                    prices_json = {f"{ex}:{sym}": px for (ex, sym), px in pmap.items()}
                    feed_status = {
                        ex: {
                            "status": "ONLINE" if any(venue == ex for venue, _sym in pmap) else "NO_DATA",
                            "online": any(venue == ex for venue, _sym in pmap),
                            "symbols": sorted(sym for venue, sym in pmap if venue == ex),
                        }
                        for ex in ("BITUNIX_FUTURES", "HYPERLIQUID")
                    }
                    missing_venues = [ex for ex, feed in feed_status.items() if not feed["online"]]
                    connection = {
                        "status": "ONLINE" if not missing_venues else ("PARTIAL" if pmap else "NO_DATA"),
                        "online": not missing_venues,
                        "missing_venues": missing_venues,
                        "detail": (
                            "All configured price feeds have at least one live quote"
                            if not missing_venues
                            else "No live quote for: " + ", ".join(missing_venues)
                        ),
                    }
                    self._send_json(200, {
                        "ok": True,
                        "prices": prices_json,
                        "alerts": alerts,
                        "triggered": triggered,
                        "price_feeds": feed_status,
                        "connection": connection,
                    })
                    return
                self._send_json(200, {"ok": True, "alerts": auth_svc.list_alerts(user_id=uid, include_all=inc_all)})
                return

            # Optional auth gate for legacy dashboard/API routes when HYPERFLOW_AUTH_REQUIRED=1
            if self._auth_required() and path != "/api/health":
                if self._current_user() is None:
                    if path.startswith("/api/"):
                        self._send_json(401, {"ok": False, "error": "Authentication required"})
                    else:
                        self._send_bytes(302, b"", "text/plain", extra_headers={"Location": "/login"})
                    return

            if path == "/api/health":
                payload = runtime.health()
                payload["http"] = {
                    "dashboard": "main",
                    "main_port": self.server.server_port,
                    "observer_port": getattr(runtime, "observer_http_port", None),
                    "pid": os.getpid(),
                }
                self._send_json(200, payload)
                return
            if path == "/api/state":
                symbol = query.get("symbol", ["BTC"])[0].upper()
                self._send_json(200, runtime.state(symbol))
                return
            if path == "/api/history":
                symbol = query.get("symbol", ["BTC"])[0].upper()
                if symbol not in runtime.symbols:
                    raise ValueError("Unsupported symbol")
                limit = int(query.get("limit", ["240"])[0])
                self._send_json(200, {"symbol": symbol, "ticks": runtime.db.get_history(symbol, limit)})
                return
            if path == "/api/trades":
                status = query.get("status", [None])[0]
                if status is not None and status.upper() not in ("OPEN", "CLOSED"):
                    raise ValueError("status must be OPEN or CLOSED")
                limit = int(query.get("limit", ["100"])[0])
                self._send_json(200, {"trades": runtime.db.get_trades(limit, status)})
                return
            if path == "/api/signals":
                limit = int(query.get("limit", ["50"])[0])
                symbol = query.get("symbol", [None])[0]
                if symbol and symbol.upper() not in runtime.symbols:
                    raise ValueError("Unsupported symbol")
                self._send_json(200, {"signals": runtime.db.get_signals(limit, symbol.upper() if symbol else None)})
                return
            # ==== مغز سوم (Brain 3): API فقط-خواندنی — API-first ====
            # همین JSONها منبع داشبورد و هر اپ آینده (مثلاً موبایل) هستند؛
            # frontend فقط مصرف‌کننده است (جداسازی backend/frontend).
            if path == "/api/b3/sessions":
                status = query.get("status", [None])[0]
                if status is not None and status.upper() not in ("OPEN", "CLOSED"):
                    raise ValueError("status must be OPEN or CLOSED")
                symbol = query.get("symbol", [None])[0]
                limit = int(query.get("limit", ["100"])[0])
                sessions = runtime.db.get_observation_sessions(
                    limit,
                    status.upper() if status else None,
                    symbol.upper() if symbol else None,
                )
                self._send_json(200, {"sessions": sessions})
                return
            match = re.fullmatch(r"/api/b3/sessions/(\d+)", path)
            if match:
                session = runtime.db.get_observation_session(int(match.group(1)))
                if session is None:
                    self._send_json(404, {"error": "session not found"})
                    return
                events = runtime.db.get_observation_events(session["id"], limit=2000)
                self._send_json(200, {"session": session, "events": events})
                return
            if path == "/api/bx/overview":
                ov = runtime.bx.overview()
                rv = getattr(runtime, "regime_vault", None)
                if rv is not None:
                    ov["regime_vault"] = rv.status(switch_limit=10)
                self._send_json(200, {"ok": True, **ov},
                                download_name="hyperflow-bx-overview.json")
                return
            if path == "/api/regime-vault":
                rv = getattr(runtime, "regime_vault", None)
                limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
                payload = rv.status(switch_limit=limit) if rv is not None else {"enabled": False, "active_regime": "UNKNOWN"}
                self._send_json(200, {"ok": True, **payload},
                                download_name="hyperflow-regime-vault.json")
                return
            if path == "/api/whs/overview":
                whs = getattr(runtime, "whs", None)
                payload = whs.overview(event_limit=25) if whs is not None else {"enabled": False, "patterns": []}
                self._send_json(200, {"ok": True, **payload},
                                download_name="hyperflow-whs-overview.json")
                return
            if path == "/api/whs/events":
                whs = getattr(runtime, "whs", None)
                limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
                events = runtime.db.whs_get_events(limit=limit) if whs is not None else []
                self._send_json(200, {"ok": True, "events": events},
                                download_name="hyperflow-whs-events.json")
                return
            if path == "/api/bx/trades":
                limit = int((query.get("limit") or ["50"])[0])
                status = (query.get("status") or [None])[0]
                brain = (query.get("brain") or [None])[0]
                wallet = (query.get("wallet") or [None])[0]
                self._send_json(200, {
                    "ok": True,
                    "trades": runtime.db.bx_get_trades(limit, status, brain, wallet),
                }, download_name="hyperflow-bx-trades.json")
                return
            if path == "/api/bx/signals":
                self._send_json(200, {
                    "ok": True,
                    "signals": runtime.db.b3_get_signals(50),
                    "pattern_weights": [
                        runtime.db.b3_get_pattern_weight(pid) or {}
                        for pid in ("BX_MOMENTUM_BURST", "BX_STRETCH_REVERT", "BX_BREAKOUT_COMPRESSION")
                    ],
                    "weight_log": runtime.db.b3_get_weight_log(30),
                }, download_name="hyperflow-bx-b3-signals.json")
                return
            if path == "/api/bx/recommendations":
                self._send_json(200, {
                    "ok": True,
                    "recommendations": runtime.db.b4_get_recommendations(50),
                    "observations": runtime.db.b4_get_observations(50),
                }, download_name="hyperflow-bx-b4-recommendations.json")
                return
            if path == "/api/bx/wallet-demo":
                self._send_json(200, run_wallet_demo(),
                                download_name="hyperflow-bx-wallet-demo.json")
                return
            if path == "/api/bx/quotes":
                symbol = (query.get("symbol") or ["BTC"])[0].upper()
                limit = int((query.get("limit") or ["500"])[0])
                self._send_json(200, {
                    "ok": True, "symbol": symbol,
                    "quotes": runtime.bx.quote_history(symbol, limit),
                }, download_name=f"hyperflow-bx-quotes-{symbol}.json")
                return
            if path == "/api/bx/weights":
                self._send_json(200, {
                    "ok": True,
                    "weights": runtime.bx.overview().get("weights"),
                    "log": runtime.db.bx_get_weight_log(100),
                    "before_after": runtime.db.bx_before_after_weight_changes(),
                }, download_name="hyperflow-bx-weights.json")
                return
            if path == "/api/b3/overview":
                open_sessions = runtime.db.get_observation_sessions(limit=500, status="OPEN")
                closed_sessions = runtime.db.get_observation_sessions(limit=500, status="CLOSED")
                outcomes: dict[str, int] = {}
                delta_sum = 0.0
                delta_n = 0
                for session in closed_sessions:
                    outcome = str(session.get("outcome_class") or "UNCLASSIFIED")
                    outcomes[outcome] = outcomes.get(outcome, 0) + 1
                    delta = session.get("pnl_delta_pct")
                    if isinstance(delta, (int, float)):
                        delta_sum += float(delta)
                        delta_n += 1
                self._send_json(200, {
                    "enabled": bool(runtime.db.get_setting("b3_enabled", True)),
                    "open_count": len(open_sessions),
                    "closed_count": len(closed_sessions),
                    "outcomes": outcomes,
                    "pnl_delta_mean_pct": (delta_sum / delta_n) if delta_n else None,
                    "recent": (open_sessions + closed_sessions)[:20],
                })
                return
            if path == "/api/b3/relationships":
                min_n = int(query.get("min_n", ["0"])[0])
                limit = int(query.get("limit", ["100"])[0])
                brain = query.get("origin_brain_id", [None])[0]
                self._send_json(200, {
                    "relationships": runtime.db.get_b3_relationships(
                        min_n=min_n, limit=limit,
                        origin_brain_id=brain.upper() if brain else None,
                    )
                })
                return
            if path == "/api/patterns":
                self._send_json(200, {"patterns": runtime.db.get_patterns(100)})
                return
            if path == "/api/settings":
                self._send_json(200, runtime.settings())
                return
            if path == "/api/alerts":
                since = int(query.get("since", [0])[0] or 0)
                self._send_json(200, {
                    "alerts": runtime.alerts.since(since),
                    "alert_sound_bitunix": bool(int(runtime.db.get_setting("alert_sound_bitunix", 0) or 0)),
                    "alert_sound_hyperliquid": bool(int(runtime.db.get_setting("alert_sound_hyperliquid", 0) or 0)),
                    "telegram_configured": runtime.alerts.telegram_configured(),
                })
                return
            if path == "/api/hl/status":
                self._send_json(200, {
                    "hl_live": runtime.hl_live_status(),
                    "hl_ws": runtime.hl_ws.status() if runtime.hl_ws is not None else {"connected": False, "enabled": False},
                    "lead_lag": runtime.b4.lead_lag_snapshot(),
                })
                return
            if path == "/api/brain-c":
                limit = int(query.get("limit", [20])[0])
                brain = runtime.brain_c
                payload = {
                    "state": runtime.brain_c_state(),
                    "cycles": brain.store.recent_cycles(limit=limit) if brain is not None else [],
                }
                self._send_json(200, payload)
                return
            if path == "/api/digest":
                # دایجست مختصر-مفید برای تحلیل سریع (لاگ کامل در JSONL است).
                self._send_json(200, runtime.digest(), download_name="hyperflow-digest.json")
                return
            if path == "/api/market-price":
                symbol = query.get("symbol", [""])[0].upper()
                venue = query.get("venue", [runtime.db.get_setting("execution_venue", "paper")])[0].lower()
                self._send_json(200, runtime.market_price(venue, symbol))
                return
            if path == "/api/forensics":
                limit = int(query.get("limit", ["100"])[0])
                brain = runtime.brain.export_state()
                self._send_json(200, {
                    "trades": runtime.db.get_trades(limit),
                    "patterns": runtime.db.get_patterns(250),
                    "feature_active_count": brain["feature_active_count"],
                    "feature_weight_history": brain["feature_weight_history"],
                    "brain": brain,
                })
                return
            if path == "/api/audit":
                limit = int(query.get("limit", ["200"])[0])
                self._send_json(200, {"events": runtime.audit_events(limit)}, download_name="hyperflow-audit.json")
                return
            if path == "/api/audit/download":
                requested_limit = query.get("limit", [None])[0]
                if requested_limit is not None:
                    limit = int(requested_limit)
                    if not 1 <= limit <= 1000:
                        raise ValueError("audit download limit must be from 1 to 1000")
                    runtime.audit_event("audit_download", {"format": "json", "limit": limit})
                    self._send_json(
                        200,
                        {"events": runtime.audit_events(limit)},
                        download_name=f"hyperflow-audit-last-{limit}.json",
                    )
                    return
                runtime.audit_event("audit_download", {"format": "jsonl", "scope": "full"})
                audit_bytes = runtime.audit.read_all_bytes()
                self._send_bytes(
                    200,
                    audit_bytes,
                    "application/x-ndjson; charset=utf-8",
                    extra_headers={"Content-Disposition": 'attachment; filename="hyperflow-audit.jsonl"'},
                )
                return
            if path == "/api/compact-export":
                self._send_json(200, _compact_export_data(runtime), download_name="hyperflow-compact-summary.json")
                return
            if path == "/api/brains/export":
                count = int(query.get("count", [100])[0])
                if count < 1 or count > 5000:
                    raise ValueError("count must be between 1 and 5000")
                export = _brains_export_data(runtime, count)
                self._send_json(200, export, download_name=f"hyperflow-brains-last-{count}.json")
                return
            if path == "/api/export":
                symbol = query.get("symbol", [None])[0]
                if symbol:
                    symbol = symbol.upper()
                    if symbol not in runtime.symbols:
                        raise ValueError("Unsupported symbol")
                limit = int(query.get("limit", ["500"])[0])
                export = {
                    "schema_version": 1,
                    "service": "hyperflow-desk",
                    "exported_at": time.time(),
                    "source_policy": SOURCE_POLICY,
                    "symbol_filter": symbol,
                    "market_snapshots": runtime.db.get_full_ticks(symbol, limit),
                    "signals": runtime.db.get_signals(250, symbol),
                    "trades": runtime.db.get_trades(500, symbol=symbol),
                    "patterns": runtime.db.get_patterns(250),
                    "brain": runtime.brain.export_state(),
                    "audit_events": runtime.audit_events(min(max(limit, 1), 2000)),
                }
                runtime.audit_event("data_export", {
                    "symbol": symbol or "ALL",
                    "tick_limit": limit,
                    "tick_count": len(export["market_snapshots"]),
                })
                filename = f"hyperflow-{symbol or 'all'}-export.json"
                self._send_json(200, export, download_name=filename)
                return
            if path == "/api/estimate-export":
                symbol = query.get("symbol", [None])[0]
                if symbol:
                    symbol = symbol.upper()
                    if symbol not in runtime.symbols:
                        raise ValueError("Unsupported symbol")
                tick_limit = int(query.get("limit", ["5000"])[0])
                exported_at = time.time()
                export = {
                    "schema_version": 1,
                    "dataset_type": "hyperflow-estimate-dataset",
                    "service": "hyperflow-desk",
                    "exported_at": exported_at,
                    "source_policy": SOURCE_POLICY,
                    "symbol_filter": symbol,
                    "market_snapshots": runtime.db.get_full_ticks(symbol, tick_limit),
                    "signals": runtime.db.get_all_signals(symbol),
                    "training_samples": runtime.db.get_all_training_samples(symbol),
                    "trades": runtime.db.get_all_trades(symbol),
                    "patterns": runtime.db.get_patterns(250),
                    "settings": runtime.settings(),
                    "brain": runtime.brain.export_state(),
                }
                runtime.audit_event("data_export", {
                    "kind": "estimate_dataset",
                    "symbol": symbol or "ALL",
                    "tick_limit": tick_limit,
                    "tick_count": len(export["market_snapshots"]),
                    "signal_count": len(export["signals"]),
                    "training_sample_count": len(export["training_samples"]),
                })
                filename = f"hyperflow-{symbol or 'all'}-estimate-dataset.json"
                self._send_json(200, export, download_name=filename)
                return
            if path == "/api/backup":
                settings = runtime.settings()
                runtime.audit_event("full_backup", {
                    "format": "zip",
                    "scope": "database_audit_and_brain_state",
                })
                files = {
                    "hyperflow.sqlite3": runtime.db.backup_bytes(),
                    "hyperflow-audit.jsonl": runtime.audit.read_all_bytes(),
                    "brain-state.json": json.dumps(
                        runtime.brain.export_state(), ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8"),
                    "settings.json": json.dumps(
                        settings, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8"),
                }
                # ==== یادگیری مغز سوم (IntelStore) هم در بک‌آپ — «تا از بین نروند» ====
                intel_path = os.path.join(
                    os.path.dirname(os.path.abspath(runtime.db.path)), "brain_c_intel.sqlite3"
                )
                if os.path.isfile(intel_path):
                    with open(intel_path, "rb") as intel_handle:
                        files["brain_c_intel.sqlite3"] = intel_handle.read()
                manifest = {
                    "schema_version": 1,
                    "service": "hyperflow-desk",
                    "created_at": time.time(),
                    "files": {
                        name: {
                            "size_bytes": len(contents),
                            "sha256": hashlib.sha256(contents).hexdigest(),
                        }
                        for name, contents in files.items()
                    },
                }
                archive_buffer = io.BytesIO()
                with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    for name, contents in files.items():
                        archive.writestr(name, contents)
                    archive.writestr(
                        "manifest.json",
                        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
                    )
                filename = f"hyperflow-backup-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.zip"
                self._send_bytes(
                    200,
                    archive_buffer.getvalue(),
                    "application/zip",
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return
            if path == "/":
                self._serve_static("index.html")
                return
            if path == "/b3":
                # صفحهٔ مغز سوم — frontend فقط مصرف‌کنندهٔ همان /api/b3/* است.
                self._serve_static("b3.html")
                return
            if path in ("/app.js", "/assets/app.js"):
                self._serve_static("app.js")
                return
            if path in ("/theme-boot.js", "/assets/theme-boot.js"):
                self._serve_static("theme-boot.js")
                return
            if path in ("/b3.js", "/assets/b3.js"):
                self._serve_static("b3.js")
                return
            if path in ("/style.css", "/assets/style.css"):
                self._serve_static("style.css")
                return
            if path == "/vendor/lightweight-charts.standalone.production.js":
                self._serve_static("vendor/lightweight-charts.standalone.production.js")
                return
            if path in ("/wallet-demo.html", "/assets/wallet-demo.html"):
                self._serve_static("wallet-demo.html")
                return
            if path in ("/wallet-demo.js", "/assets/wallet-demo.js"):
                self._serve_static("wallet-demo.js")
                return
            self._send_json(404, {"ok": False, "error": "Not found"})
        except LiveTradingLocked as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(423, exc, code="LIVE_LOCKED", stage="live_guard")
        except ExchangeError as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="EXCHANGE_ERROR", stage="exchange")
        except urllib.error.URLError as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="CONNECTION_ERROR", stage="exchange")
        except (ValueError, TypeError) as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(400, exc, code="INVALID_REQUEST", stage="request")
        except sqlite3.Error as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc, code="DATABASE_ERROR", stage="database")
        except Exception as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc)

    def _serve_static(self, filename: str) -> None:
        allowed = {
            "index.html", "app.js", "style.css", "b3.html", "b3.js", "theme-boot.js",
            "wallet-demo.html", "wallet-demo.js",
            "vendor/lightweight-charts.standalone.production.js",
        }
        if filename not in allowed:
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        path = WEB_DIR / filename
        if not path.is_file():
            self._send_json(404, {"ok": False, "error": f"Missing web asset: {filename}"})
            return
        data = path.read_bytes()
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript",):
            content_type += "; charset=utf-8"
        self._send_bytes(200, data, content_type, "no-cache")

    def do_POST(self) -> None:  # noqa: N802
        path, _query = self._query(self.path)
        runtime = self.server.runtime
        if not self._live_post_origin_allowed():
            return
        if path == "/api/shutdown" and not self._shutdown_origin_allowed():
            runtime.audit_event("shutdown_origin_blocked", {"method": "POST"})
            self._send_json(403, {
                "ok": False,
                "error": "Dashboard shutdown requires a same-origin request",
            })
            return
        try:
            body = self._read_json()

            # ==== Versioned API v1 POST endpoints (Auth / Wallets / Admin / Alerts) ====
            if path == "/api/v1/auth/login":
                auth_svc = self.server._auth_service()
                ip = self.client_address[0] if self.client_address else ""
                ua = self.headers.get("User-Agent") or ""
                res = auth_svc.login(
                    str(body.get("username") or ""),
                    str(body.get("password") or ""),
                    ip=ip,
                    user_agent=ua,
                    client_type=str(body.get("client_type") or "web"),
                )
                if not res.get("ok"):
                    self._send_json(int(res.get("status") or 401), {"ok": False, "error": res.get("error") or "Invalid credentials"})
                    return
                tok = res["token"]
                cookie_val = f"{SESSION_COOKIE_NAME}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={7 * 86400}"
                self._send_json_with_headers(
                    200,
                    {"ok": True, "token": tok, "expires_ts": res["expires_ts"], "user": res["user"]},
                    {"Set-Cookie": cookie_val},
                )
                return
            if path == "/api/v1/auth/logout":
                tok = self._extract_token()
                ip = self.client_address[0] if self.client_address else ""
                self.server._auth_service().logout(tok, ip=ip)
                clear_cookie = f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                self._send_json_with_headers(200, {"ok": True}, {"Set-Cookie": clear_cookie})
                return
            if path == "/api/v1/wallets":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["can_manage_wallets"] and not user["permissions"]["is_admin"]:
                    self._send_json(403, {"ok": False, "error": "Forbidden"})
                    return
                target_uid = int(body.get("user_id") or user["id"])
                if target_uid != int(user["id"]) and not user["permissions"]["is_admin"]:
                    self._send_json(403, {"ok": False, "error": "Cannot create wallets for another user"})
                    return
                w = self.server._auth_service().create_paper_wallet(
                    user_id=target_uid,
                    wallet_name=str(body.get("wallet_name") or ""),
                    initial_balance_usdt=float(body.get("initial_balance_usdt") or 1000.0),
                    max_daily_loss_pct=float(body.get("max_daily_loss_pct") or 3.0),
                    max_leverage=float(body.get("max_leverage") or 3.0),
                    actor=user["username"],
                )
                self._send_json(201, {"ok": True, "wallet": w})
                return
            if path == "/api/v1/admin/users":
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["is_admin"]:
                    self._send_json(403, {"ok": False, "error": "Admin only"})
                    return
                created = self.server._auth_service().create_user(
                    username=str(body.get("username") or ""),
                    display_name=str(body.get("display_name") or ""),
                    password=str(body.get("password") or ""),
                    role=str(body.get("role") or "member"),
                    can_view_reports=bool(body.get("can_view_reports", True)),
                    can_view_brains=bool(body.get("can_view_brains", True)),
                    can_manage_wallets=bool(body.get("can_manage_wallets", True)),
                    initial_wallet_usdt=float(body.get("initial_wallet_usdt") or 1000.0),
                    actor=user["username"],
                )
                self._send_json(201, {"ok": True, "user": created})
                return
            m_tog = re.fullmatch(r"/api/v1/admin/users/(\d+)/toggle", path)
            if m_tog:
                user = self._current_user()
                if user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                if not user["permissions"]["is_admin"]:
                    self._send_json(403, {"ok": False, "error": "Admin only"})
                    return
                updated_u = self.server._auth_service().set_user_active(
                    int(m_tog.group(1)),
                    bool(body.get("is_active", True)),
                    actor=user["username"],
                )
                self._send_json(200, {"ok": True, "user": updated_u})
                return
            if path == "/api/v1/alerts":
                user = self._current_user()
                if self._auth_required() and user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                alert = self.server._auth_service().create_alert(
                    user_id=user["id"] if user else None,
                    exchange=str(body.get("exchange") or "BITUNIX_FUTURES"),
                    symbol=str(body.get("symbol") or ""),
                    condition=str(body.get("condition") or "inside_range"),
                    min_price=body.get("min_price"),
                    max_price=body.get("max_price"),
                    note=str(body.get("note") or ""),
                    repeat_enabled=bool(body.get("repeat_enabled", False)),
                    cooldown_sec=float(body.get("cooldown_sec") or 60.0),
                )
                self._send_json(201, {"ok": True, "alert": alert})
                return
            m_ar = re.fullmatch(r"/api/v1/alerts/(\d+)/reset", path)
            if m_ar:
                user = self._current_user()
                if self._auth_required() and user is None:
                    self._send_json(401, {"ok": False, "error": "Authentication required"})
                    return
                alert = self.server._auth_service().reset_alert(
                    int(m_ar.group(1)),
                    user_id=user["id"] if user else None,
                    is_admin=bool(user and user["permissions"]["is_admin"]),
                )
                self._send_json(200 if alert else 404, {"ok": bool(alert), "alert": alert})
                return

            if self._auth_required() and self._current_user() is None:
                self._send_json(401, {"ok": False, "error": "Authentication required"})
                return

            if path == "/api/settings":
                updated = runtime.update_settings(body)
                self._send_json(200, {"ok": True, "settings": updated})
                return
            if path == "/api/live/auto":
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                status = runtime.set_live_auto_enabled(
                    enabled, confirmation=body.get("confirmation")
                )
                self._send_json(200, {"ok": True, "live_auto": status})
                return
            if path == "/api/shutdown":
                if body.get("confirm_shutdown") is not True:
                    raise ValueError("explicit shutdown confirmation is required")
                confirm_live_positions = body.get("confirm_live_positions", False)
                if not isinstance(confirm_live_positions, bool):
                    raise ValueError("confirm_live_positions must be true or false")
                shutdown_state = runtime.request_shutdown(confirm_live_positions)
                self._send_json(200, {
                    "ok": True, "shutting_down": True,
                    "shutdown_state": shutdown_state,
                    "message": "Server and dashboard are stopping; restart from the terminal.",
                })
                threading.Thread(
                    target=self.server.shutdown,
                    name="hyperflow-dashboard-shutdown",
                    daemon=True,
                ).start()
                return
            if path == "/api/auto":
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                self._send_json(200, {"ok": True, "auto_enabled": runtime.set_auto_enabled(enabled)})
                return
            if path == "/api/exchange/test":
                venue = str(body.get("venue", "")).lower()
                result = runtime.test_exchange_connection(venue)
                self._send_json(200, result)
                return
            if path == "/api/alerts/test":
                venue = str(body.get("venue", "")).lower()
                if venue not in ("bitunix", "hyperliquid"):
                    raise ValueError("venue must be bitunix or hyperliquid")
                ev = runtime.alerts.emit(
                    venue, "TEST",
                    f"تست بوق و نوتیفیکیشن {venue.upper()}",
                    "این یک پیام آزمایشی برای تایید صدا و نوتیفیکیشن است.",
                    force=True,
                )
                self._send_json(200, {"ok": True, "alert": ev})
                return
            if path == "/api/live/arm":
                venue = str(body.get("venue", "")).lower()
                enabled = body.get("enabled", True)
                if not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                self._send_json(200, {"ok": True, "execution_status": runtime.arm_live(venue, enabled)})
                return
            if path == "/api/watchlist":
                symbol = str(body.get("symbol", ""))
                symbols = runtime.add_symbol(symbol)
                self._send_json(200, {"ok": True, "symbols": symbols})
                return
            if path == "/api/watchlist/remove":
                symbol = str(body.get("symbol", ""))
                symbols = runtime.remove_symbol(symbol)
                self._send_json(200, {"ok": True, "symbols": symbols})
                return
            if path == "/api/trades":
                mode = str(body.get("mode", runtime.instance_mode)).upper()
                trade = runtime.open_manual(body, mode=mode)
                self._send_json(201, {"ok": True, "trade": trade})
                return
            if path == "/api/close-all":
                trades = runtime.close_all()
                self._send_json(200, {"ok": True, "closed": trades})
                return
            if path == "/api/patterns/block":
                key = str(body.get("pattern_key", ""))
                if not re.fullmatch(r"[A-Za-z0-9_+\-]{1,128}", key):
                    raise ValueError("Invalid pattern_key")
                blocked = body.get("blocked")
                if not isinstance(blocked, bool):
                    raise ValueError("blocked must be true or false")
                reason = str(body.get("reason", ""))[:200]
                runtime.set_pattern_block(key, blocked, reason)
                self._send_json(200, {"ok": True, "pattern_key": key, "blocked": blocked})
                return
            if path in ("/api/live", "/api/mode/live"):
                runtime.audit_event("live_lock_attempt", {"path": path, "mode": "LIVE"})
                self._send_json(423, {
                    "ok": False,
                    "live_enabled": False,
                    "error": "Global LIVE mode switching is disabled. Use the separate LIVE installation and the explicit Bitunix balance-test, reconciliation, arm, and per-order confirmation flow.",
                })
                return
            match = re.fullmatch(r"/api/trades/(\d+)/close", path)
            if match:
                trade = runtime.close_one(int(match.group(1)))
                self._send_json(200, {"ok": True, "trade": trade})
                return
            self._send_json(404, {"ok": False, "error": "Not found"})
        except LiveTradingLocked as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(423, exc, code="LIVE_LOCKED", stage="live_guard")
        except ExchangeError as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="EXCHANGE_ERROR", stage="exchange")
        except TradeError as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(400, exc, code="TRADE_ERROR", stage="trade_engine")
        except urllib.error.URLError as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="CONNECTION_ERROR", stage="exchange")
        except (ValueError, TypeError) as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(400, exc, code="INVALID_REQUEST", stage="request")
        except sqlite3.Error as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc, code="DATABASE_ERROR", stage="database")
        except Exception as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc)


def make_server(runtime: Runtime, host: str = "127.0.0.1", port: int = 0) -> HyperFlowHTTPServer:
    if runtime.instance_mode == "LIVE" and host != "127.0.0.1":
        raise ValueError("An unauthenticated LIVE dashboard may bind only to 127.0.0.1")
    return HyperFlowHTTPServer((host, int(port)), DashboardHandler, runtime)


# ===================== BrainScope — داشبورد نظارتی مغزها =====================
# داشبورد دوم (پیش‌فرض پورت 8081) روی همان پروسه، همان اتصال Hyperliquid و
# همان دیتابیس: تفکیک عملکرد هر مغز، نمودارهای مقایسه‌ای، قیف سیگنال،
# fingerprint الگوها (جداسازی زیرالگوهای واگرا)، کالیبراسیون، snapshot لحظه
# کشف سیگنال، هشدارها و کنترل کامل امکانات نظارتی. فقط مشاهده/کنترل —
# هیچ داده ساختگی و هیچ سفارشی در کار نیست.

# کلیدهایی که داشبورد نظارتی اجازه تغییرشان را دارد (بقیه در داشبورد اصلی).
OBS_CONTROL_KEYS = {
    "brain_active_v1", "brain_active_v2", "brain_active_ens",
    "brain_c_calibration_enabled",
    "fingerprint_min_samples", "fingerprint_split_list", "fingerprint_blocklist",
    "alert_min_win_rate_pct", "alert_max_drawdown_pct",
    "alert_max_block_rate_pct", "alert_min_dir_acc_pct", "alert_min_n",
}


def _obs_trade_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """شاخص‌های عملکرد یک مجموعه معامله بسته‌شده (واقعی، بدون تخمین)."""
    closed = [t for t in trades if str(t.get("status", "")).upper() == "CLOSED"]
    wins = [t for t in closed if float(t.get("realized_pnl") or 0.0) > 0]
    losses = [t for t in closed if float(t.get("realized_pnl") or 0.0) < 0]
    net = sum(float(t.get("realized_pnl") or 0.0) for t in closed)
    avg_win = (sum(float(t["realized_pnl"]) for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(float(t["realized_pnl"]) for t in losses) / len(losses)) if losses else 0.0
    gross_win = sum(float(t["realized_pnl"]) for t in wins)
    gross_loss = abs(sum(float(t["realized_pnl"]) for t in losses))
    hold_minutes = []
    for t in closed:
        opened, closed_at = t.get("opened_at"), t.get("closed_at")
        if opened and closed_at:
            hold_minutes.append((float(closed_at) - float(opened)) / 60.0)
    return {
        "trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (len(wins) / len(closed) * 100.0) if closed else None,
        "net_pnl": net,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else None,
        "avg_hold_min": (sum(hold_minutes) / len(hold_minutes)) if hold_minutes else None,
    }


def _obs_equity_series(trades: list[dict[str, Any]]) -> list[list[float]]:
    """سری سود/زیان انباشتی از معاملات بسته‌شده به ترتیب زمان بسته‌شدن."""
    closed = sorted(
        (t for t in trades if str(t.get("status", "")).upper() == "CLOSED" and t.get("closed_at")),
        key=lambda t: float(t["closed_at"]),
    )
    series: list[list[float]] = []
    cum = 0.0
    for t in closed:
        cum += float(t.get("realized_pnl") or 0.0)
        series.append([float(t["closed_at"]), round(cum, 4)])
    return series


def _obs_max_drawdown(series: list[list[float]], start_balance: float) -> dict[str, float]:
    """بیشینه افت سرمایه از منحنی انباشتی (دلار و درصد نسبت به اوج سرمایه)."""
    peak = float(start_balance)
    max_dd = 0.0
    for _ts, cum in series:
        equity = float(start_balance) + float(cum)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "max_drawdown_usdt": round(max_dd, 4),
        "max_drawdown_pct": round((max_dd / peak) * 100.0, 4) if peak > 0 else 0.0,
    }


def _obs_rolling_win_rate(trades: list[dict[str, Any]], window: int = 20) -> list[list[float]]:
    """نرخ برد غلتان (پنجره چند معامله اخیر) برای نمودار مقایسه‌ای مغزها."""
    closed = sorted(
        (t for t in trades if str(t.get("status", "")).upper() == "CLOSED" and t.get("closed_at")),
        key=lambda t: float(t["closed_at"]),
    )
    series: list[list[float]] = []
    for index in range(len(closed)):
        chunk = closed[max(0, index - window + 1): index + 1]
        wins = sum(1 for t in chunk if float(t.get("realized_pnl") or 0.0) > 0)
        series.append([float(closed[index]["closed_at"]), round(wins / len(chunk), 4)])
    return series


_OBS_CACHE_LOCK = threading.Lock()
# Building a snapshot is intentionally serialized across filters.  Browsers
# abort fetches on timeout, but Python handlers cannot be cancelled that way;
# without this lock every poll can start another full SQLite/JSON scan.
_OBS_BUILD_LOCK = threading.Lock()
_OBS_BUILD_TIMEOUT_SEC = 15.0
_OBS_CACHE: dict[tuple[int, str | None, float], tuple[float, dict[str, Any]]] = {}
_OBS_CACHE_TTL_SEC = 10.0
_OBS_CACHE_GENERATION = 0


def _clear_obs_cache() -> None:
    global _OBS_CACHE_GENERATION
    with _OBS_CACHE_LOCK:
        _OBS_CACHE.clear()
        # A build already in flight must not repopulate stale data after a
        # control change.  Its caller may still receive that one response.
        _OBS_CACHE_GENERATION += 1


def _obs_all_cached(runtime: Runtime, symbol: str | None, days: float) -> dict[str, Any]:
    key = (id(runtime), symbol.upper() if symbol else None, round(float(days), 2))
    with _OBS_CACHE_LOCK:
        hit = _OBS_CACHE.get(key)
        if hit is not None and (time.monotonic() - hit[0]) < _OBS_CACHE_TTL_SEC:
            return hit[1]
    if not _OBS_BUILD_LOCK.acquire(timeout=_OBS_BUILD_TIMEOUT_SEC):
        raise TimeoutError(
            "BrainScope snapshot build is still busy; retry or narrow the days/symbol filter"
        )
    try:
        # The first builder may have populated the cache while we waited.
        with _OBS_CACHE_LOCK:
            hit = _OBS_CACHE.get(key)
            if hit is not None and (time.monotonic() - hit[0]) < _OBS_CACHE_TTL_SEC:
                return hit[1]
            generation = _OBS_CACHE_GENERATION
        data = _obs_all(runtime, symbol, days)
        with _OBS_CACHE_LOCK:
            if generation == _OBS_CACHE_GENERATION:
                _OBS_CACHE[key] = (time.monotonic(), data)
                if len(_OBS_CACHE) > 16:
                    oldest = min(_OBS_CACHE.items(), key=lambda kv: kv[1][0])[0]
                    _OBS_CACHE.pop(oldest, None)
        return data
    finally:
        _OBS_BUILD_LOCK.release()


def _obs_all(runtime: Runtime, symbol: str | None, days: float) -> dict[str, Any]:
    """کل بار داده داشبورد نظارتی در یک پاسخ (فیلتر نماد + بازه روز)."""
    from .calibration import curve_from_rows
    from .pattern_fingerprint import detect_divergent, split_fingerprint

    now = time.time()
    since = now - max(1.0, float(days)) * 86_400.0 if days > 0 else 0.0
    # Filter in SQLite so old, large snapshot payloads never enter memory.
    trades = runtime.db.get_all_trades(symbol, since=since)
    signals = runtime.db.get_all_signals(symbol, since=since)
    snapshots = runtime.db.get_signal_snapshots(limit=120, symbol=symbol)
    calib_rows = runtime.db.calibration_rows()
    settings = runtime.db.get_settings_by_prefix("")
    start_balance = float(getattr(runtime, "start_balance", 10_000.0))

    brains = ("v1", "v2", "ens")
    brain_trades = {b: [t for t in trades if str(t.get("brain_id", "v1")) == b] for b in brains}
    brain_signals = {b: [s for s in signals if str(s.get("brain_id", "v1")) == b] for b in brains}

    overview: dict[str, Any] = {}
    equity: dict[str, Any] = {}
    rolling: dict[str, Any] = {}
    funnel: dict[str, Any] = {}
    max_dd: dict[str, Any] = {}
    for brain in brains:
        overview[brain] = {
            **_obs_trade_stats(brain_trades[brain]),
            "signals": len(brain_signals[brain]),
            "open_trades": sum(
                1 for t in brain_trades[brain] if str(t.get("status", "")).upper() == "OPEN"
            ),
            "active": bool(settings.get(f"brain_active_{brain}", True)),
        }
        series = _obs_equity_series(brain_trades[brain])
        equity[brain] = series
        rolling[brain] = _obs_rolling_win_rate(brain_trades[brain])
        max_dd[brain] = _obs_max_drawdown(series, start_balance)
        blocked_reasons: dict[str, int] = {}
        blocked = 0
        for s in brain_signals[brain]:
            prediction = (s.get("snapshot") or {}).get("prediction") or {}
            if prediction.get("entry_blocked") or prediction.get("block_reason"):
                blocked += 1
                reason = str(prediction.get("block_reason") or "UNKNOWN")
                blocked_reasons[reason] = blocked_reasons.get(reason, 0) + 1
        funnel[brain] = {
            "signals": len(brain_signals[brain]),
            "blocked_at_signal": blocked,
            "blocked_reasons": blocked_reasons,
            "opened": len(brain_trades[brain]),
            "won": overview[brain]["wins"],
            "lost": overview[brain]["losses"],
        }

    # ---- الگو × مغز (الگوهای جهانی به تفکیک) ----
    pattern_rows: dict[tuple[str, str], dict[str, Any]] = {}
    for t in trades:
        key = str(t.get("pattern_key") or "—")
        brain = str(t.get("brain_id", "v1"))
        row = pattern_rows.setdefault(
            (key, brain), {"pattern_key": key, "brain": brain, "n": 0, "wins": 0, "net_pnl": 0.0}
        )
        if str(t.get("status", "")).upper() == "CLOSED":
            pnl = float(t.get("realized_pnl") or 0.0)
            row["n"] += 1
            row["net_pnl"] += pnl
            if pnl > 0:
                row["wins"] += 1
    patterns = []
    for row in pattern_rows.values():
        row["win_rate_pct"] = (row["wins"] / row["n"] * 100.0) if row["n"] else None
        row["net_pnl"] = round(row["net_pnl"], 4)
        patterns.append(row)
    patterns.sort(key=lambda r: r["net_pnl"])

    # ---- fingerprint: زیرالگوها + پرچم واگرایی (تغییر رفتار نهنگ‌ها) ----
    fp_of_signal = {int(s["id"]): str(s.get("fingerprint") or "") for s in signals}
    fp_rows: dict[str, dict[str, Any]] = {}
    base_rows: dict[str, dict[str, Any]] = {}
    for t in trades:
        if str(t.get("status", "")).upper() != "CLOSED":
            continue
        fingerprint = fp_of_signal.get(int(t.get("signal_id") or -1), "")
        if not fingerprint:
            continue
        base_key, _parts = split_fingerprint(fingerprint)
        pnl = float(t.get("realized_pnl") or 0.0)
        for table, key in ((fp_rows, fingerprint), (base_rows, base_key)):
            row = table.setdefault(key, {"n": 0, "wins": 0, "net": 0.0})
            row["n"] += 1
            row["net"] += pnl
            if pnl > 0:
                row["wins"] += 1
    min_samples = int(settings.get("fingerprint_min_samples", 8) or 8)
    split_entries = [
        item.strip() for item in str(settings.get("fingerprint_split_list", "") or "").split(",")
        if item.strip()
    ]
    blocked_fps = str(settings.get("fingerprint_blocklist", "") or "")
    fingerprints = []
    for fingerprint, row in fp_rows.items():
        base_key, parts = split_fingerprint(fingerprint)
        parent = base_rows.get(base_key, {"n": 0, "wins": 0, "net": 0.0})
        child_stats = {"n": row["n"], "mean": (row["net"] / row["n"]) if row["n"] else None}
        parent_stats = {"n": parent["n"], "mean": (parent["net"] / parent["n"]) if parent["n"] else None}
        fingerprints.append({
            "fingerprint": fingerprint,
            "base_key": base_key,
            "parts": parts,
            "n": row["n"],
            "wins": row["wins"],
            "win_rate_pct": (row["wins"] / row["n"] * 100.0) if row["n"] else None,
            "mean_return": child_stats["mean"],
            "parent_mean_return": parent_stats["mean"],
            "parent_n": parent["n"],
            "divergent": detect_divergent(child_stats, parent_stats, min_samples),
            "split": fingerprint in split_entries or any(
                fingerprint.startswith(item[:-1]) for item in split_entries if item.endswith("*")
            ),
            "blocked": bool(fingerprint) and (
                fingerprint in blocked_fps
                or any(
                    fingerprint.startswith(item[:-1])
                    for item in blocked_fps.split(",") if item.strip().endswith("*")
                )
            ),
        })
    fingerprints.sort(key=lambda r: (not r["divergent"], r["mean_return"] if r["mean_return"] is not None else 0.0))

    # ---- کالیبراسیون (یادگیری: اطمینان ابرازشده × برد واقعی) ----
    calibration = {
        brain: curve_from_rows(calib_rows, brain) for brain in ("v1", "v2", "ens", "brain_c")
    }

    # ---- ماتریس اختلاف V1/V2: وقتی مخالف‌اند کدام درست می‌گوید؟ ----
    from bisect import bisect_left, bisect_right

    def _sig_index(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda s: float(s.get("ts") or 0.0))

    disagreement = {"pairs": 0, "v1_won": 0, "v2_won": 0, "both_lost": 0, "unknown": 0, "recent": []}
    closed_v1 = [t for t in brain_trades["v1"] if str(t.get("status", "")).upper() == "CLOSED"]
    closed_v2 = [t for t in brain_trades["v2"] if str(t.get("status", "")).upper() == "CLOSED"]

    # Index V2 by symbol and side, then by opening time.  The old nested loop
    # scanned every V2 trade for every V1 trade; on a large Termux DB that is
    # quadratic and can starve both HTTP ports.  Candidates outside the
    # 120-second window are never visited.  Sorting the final candidates by
    # their original row index preserves the old "first matching V2" choice.
    v2_groups: dict[str, dict[str, list[tuple[float, int, dict[str, Any]]]]] = {}
    for index, trade in enumerate(closed_v2):
        symbol = str(trade.get("symbol"))
        side = str(trade.get("side"))
        opened = float(trade.get("opened_at") or 0.0)
        v2_groups.setdefault(symbol, {}).setdefault(side, []).append((opened, index, trade))
    v2_index: dict[
        str, dict[str, tuple[list[float], list[tuple[int, dict[str, Any]]]]]
    ] = {}
    for symbol, groups in v2_groups.items():
        v2_index[symbol] = {}
        for side, rows in groups.items():
            rows.sort(key=lambda row: row[0])
            v2_index[symbol][side] = (
                [row[0] for row in rows],
                [(row[1], row[2]) for row in rows],
            )

    for t1 in _sig_index(closed_v1):
        symbol = str(t1.get("symbol"))
        side = str(t1.get("side"))
        center = float(t1.get("opened_at") or 0.0)
        candidates: list[tuple[int, dict[str, Any]]] = []
        for candidate_side, (times, items) in v2_index.get(symbol, {}).items():
            if candidate_side == side:
                continue
            lo = bisect_left(times, center - 120.0)
            hi = bisect_right(times, center + 120.0)
            candidates.extend(items[lo:hi])
        if not candidates:
            continue
        candidates.sort(key=lambda item: item[0])
        t2 = candidates[0][1]
        pnl1 = float(t1.get("realized_pnl") or 0.0)
        pnl2 = float(t2.get("realized_pnl") or 0.0)
        disagreement["pairs"] += 1
        if pnl1 > 0 and pnl2 <= 0:
            disagreement["v1_won"] += 1
        elif pnl2 > 0 and pnl1 <= 0:
            disagreement["v2_won"] += 1
        elif pnl1 <= 0 and pnl2 <= 0:
            disagreement["both_lost"] += 1
        else:
            disagreement["unknown"] += 1
        if len(disagreement["recent"]) < 10:
            disagreement["recent"].append({
                "symbol": t1.get("symbol"), "side_v1": t1.get("side"),
                "pnl_v1": round(pnl1, 4), "pnl_v2": round(pnl2, 4),
                "ts": t1.get("opened_at"),
            })

    # ---- عملکرد هر مغز در رژیم بازار (از snapshot لحظه کشف) ----
    snapshot_by_signal = {
        int(item.get("signal_id") or -1): item for item in snapshots
    }
    regime_rows: dict[tuple[str, str], dict[str, Any]] = {}
    for t in trades:
        if str(t.get("status", "")).upper() != "CLOSED":
            continue
        snap = snapshot_by_signal.get(int(t.get("signal_id") or -1))
        if snap is None:
            continue
        features = snap.get("features") or {}
        regime = str(((features.get("brain_c") or {}).get("market_regime")) or "UNKNOWN").upper()
        brain = str(t.get("brain_id", "v1"))
        row = regime_rows.setdefault(
            (regime, brain), {"regime": regime, "brain": brain, "n": 0, "wins": 0, "net_pnl": 0.0}
        )
        pnl = float(t.get("realized_pnl") or 0.0)
        row["n"] += 1
        row["net_pnl"] += pnl
        if pnl > 0:
            row["wins"] += 1
    regimes = []
    for row in regime_rows.values():
        row["win_rate_pct"] = (row["wins"] / row["n"] * 100.0) if row["n"] else None
        row["net_pnl"] = round(row["net_pnl"], 4)
        regimes.append(row)
    regimes.sort(key=lambda r: r["net_pnl"])

    # ---- مغز سوم: آخرین وضعیت + صحت ادعاهایش (کالیبراسیون روی قیمت بیت‌یونیکس) ----
    brain_c_latest = {}
    for sym, output in getattr(runtime, "_brain_c_latest", {}).items():
        conf = output.get("confirmation") or {}
        brain_c_latest[sym] = {
            "status": conf.get("status"),
            "score": conf.get("score", output.get("confidence")),
            "market_regime": output.get("market_regime"),
            "data_quality": output.get("data_quality"),
            "basis_pct": (output.get("cross_exchange") or {}).get("basis_pct"),
            "spoof_like_score": (output.get("orderbook") or {}).get("spoof_like_score"),
        }
    bc_curve = calibration.get("brain_c") or []
    bc_samples = sum(float(c.get("samples") or 0.0) for c in bc_curve)
    bc_wins = sum(float(c.get("wins") or 0.0) for c in bc_curve)

    # ---- هشدارها (پنل قرمز — قابل تنظیم از همین داشبورد) ----
    alerts: list[dict[str, Any]] = []
    min_n = int(settings.get("alert_min_n", 20) or 20)
    for brain in brains:
        info = overview[brain]
        if info["trades"] >= min_n and info["win_rate_pct"] is not None:
            if info["win_rate_pct"] < float(settings.get("alert_min_win_rate_pct", 35.0)):
                alerts.append({"level": "red", "brain": brain, "kind": "LOW_WIN_RATE",
                               "detail": f"نرخ برد {info['win_rate_pct']:.1f}% زیر آستانه"})
        dd_pct = max_dd[brain]["max_drawdown_pct"]
        if dd_pct > float(settings.get("alert_max_drawdown_pct", 25.0)):
            alerts.append({"level": "red", "brain": brain, "kind": "MAX_DRAWDOWN",
                           "detail": f"افت سرمایه {dd_pct:.1f}%"})
        total = funnel[brain]["signals"]
        if total >= min_n:
            block_rate = funnel[brain]["blocked_at_signal"] / total * 100.0
            if block_rate > float(settings.get("alert_max_block_rate_pct", 80.0)):
                alerts.append({"level": "yellow", "brain": brain, "kind": "HIGH_BLOCK_RATE",
                               "detail": f"{block_rate:.0f}% سیگنال‌ها مسدود می‌شوند — گِیت‌ها را بازبینی کن"})
        if info["trades"] >= min_n:
            resolved = [s for s in brain_signals[brain] if s.get("status") == "RESOLVED" and s.get("outcome") is not None]
            if len(resolved) >= min_n:
                dir_acc = sum(1 for s in resolved if float(s["outcome"]) > 0) / len(resolved) * 100.0
                if dir_acc < float(settings.get("alert_min_dir_acc_pct", 50.0)):
                    alerts.append({"level": "red", "brain": brain, "kind": "LOW_DIR_ACCURACY",
                                   "detail": f"دقت جهت {dir_acc:.1f}%"})
    divergent_count = sum(1 for f in fingerprints if f["divergent"])
    if divergent_count:
        alerts.append({"level": "yellow", "brain": "—", "kind": "DIVERGENT_FINGERPRINT",
                       "detail": f"{divergent_count} زیرالگو عملکرد معکوس والد نشان می‌دهد — تفکیک کن"})

    # ==== شفافیت اتصال‌ها + منشأ سیگنال/معامله (درخواست کاربر: «تا خیالمان راحت باشد») ====
    def _port_open(host: str, port_value: int) -> bool:
        if not port_value:
            return False
        try:
            with socket.create_connection((host, int(port_value)), timeout=0.3):
                return True
        except OSError:
            return False

    main_port = int(getattr(runtime, "main_http_port", 0) or 0)
    obs_port_value = int(getattr(runtime, "observer_http_port", 0) or 0)
    latest_ticks = getattr(runtime, "_latest", {}) or {}
    hyper_last_ts = max(
        (float(t.get("ts") or 0.0) for t in latest_ticks.values() if isinstance(t, dict)),
        default=0.0,
    )
    quotes = runtime.b3.latest_quotes() if getattr(runtime, "b3", None) else {}
    bitunix_last_ts = max(
        (float(q.get("ts") or 0.0) for q in quotes.values()), default=0.0,
    )

    def _age(ts_value: float) -> float | None:
        return round(now - ts_value, 1) if ts_value and ts_value > 0 else None

    connections = {
        "dashboard_main": {
            "port": main_port or None,
            "online": _port_open("127.0.0.1", main_port),
        },
        "dashboard_observer": {"port": obs_port_value or None, "online": True},
        "hyperliquid": {
            "stream_state": getattr(runtime, "_stream_state", "UNKNOWN"),
            "detail": getattr(runtime, "_stream_detail", ""),
            "last_tick_ts": hyper_last_ts or None,
            "age_sec": _age(hyper_last_ts),
        },
        "bitunix": {
            "brain_c_running": getattr(runtime, "brain_c", None) is not None,
            "last_quote_ts": bitunix_last_ts or None,
            "age_sec": _age(bitunix_last_ts),
            "symbols": sorted(quotes),
        },
        "brain3": {
            "enabled": bool(settings.get("b3_enabled", True)),
            "open_sessions": len(runtime.db.get_open_observation_sessions()),
        },
    }
    recent_trades = [
        {
            "id": trade.get("id"), "brain_id": trade.get("brain_id"),
            "signal_id": trade.get("signal_id"), "pattern_key": trade.get("pattern_key"),
            "symbol": trade.get("symbol"), "side": trade.get("side"),
            "mode": trade.get("mode"), "status": trade.get("status"),
            "entry_price": trade.get("entry_price"),
            "current_price": trade.get("current_price"),
            "realized_pnl": trade.get("realized_pnl"),
            "source": trade.get("source"), "quality": trade.get("quality"),
            "opened_at": trade.get("opened_at"), "closed_at": trade.get("closed_at"),
            "close_reason": trade.get("close_reason"),
        }
        for trade in runtime.db.get_trades(8, None)
    ]
    def _signal_price_info(sig: dict) -> dict:
        """قیمت سیگنال + قیمت فعلی + Δ% — برای دیدن عملکرد هر سیگنال در داشبورد ۲.

        قیمت سیگنال از snapshot ثبت‌شده در همان لحظهٔ کشف (هیچ عدد ساختگی نیست)؛
        قیمت فعلی از آخرین تیک همان نماد؛ اگر داده‌ای نباشد None می‌ماند (خط تیره)."""
        snap = sig.get("snapshot") or {}
        signal_price = snap.get("mark_price") or snap.get("mid") or snap.get("price")
        try:
            signal_price = float(signal_price) if signal_price else None
        except (TypeError, ValueError):
            signal_price = None
        bid = snap.get("best_bid") or snap.get("bid")
        ask = snap.get("best_ask") or snap.get("ask")
        current_price = None
        tick = latest_ticks.get(str(sig.get("symbol") or "").upper())
        if isinstance(tick, dict):
            tick_ts = float(tick.get("ts") or 0.0)
            if tick_ts > 0 and now - tick_ts <= 300.0:  # تیک تازه؛ وگرنه صادقانه None
                raw = tick.get("mark_price") or tick.get("mid") or tick.get("price")
                try:
                    current_price = float(raw) if raw else None
                except (TypeError, ValueError):
                    current_price = None
        delta_pct = None
        if signal_price and current_price and signal_price > 0:
            delta_pct = round((current_price - signal_price) / signal_price * 100.0, 4)
        return {
            "signal_price": signal_price,
            "signal_bid": float(bid) if bid not in (None, "") else None,
            "signal_ask": float(ask) if ask not in (None, "") else None,
            "current_price": current_price,
            "delta_pct": delta_pct,
        }

    recent_signals = [
        {
            "id": sig.get("id"), "brain_id": sig.get("brain_id"),
            "pattern_key": sig.get("pattern_key"), "side": sig.get("side"),
            "probability": sig.get("probability"), "ts": sig.get("ts"),
            "symbol": sig.get("symbol"), "status": sig.get("status"),
            "source": sig.get("source"), "quality": sig.get("quality"),
            **_signal_price_info(sig),
        }
        for sig in runtime.db.get_signals(8, None, None)
    ]
    b3_sessions = [
        {
            "id": sess.get("id"), "origin_kind": sess.get("origin_kind"),
            "origin_brain_id": sess.get("origin_brain_id"),
            "origin_signal_id": sess.get("origin_signal_id"),
            "origin_event_id": sess.get("origin_event_id"),
            "pattern_key": sess.get("pattern_key"), "symbol": sess.get("symbol"),
            "opened_ts": sess.get("opened_ts"), "status": sess.get("status"),
            "bitunix_price_at_open": sess.get("bitunix_price_at_open"),
            "outcome_class": sess.get("outcome_class"),
        }
        for sess in runtime.db.get_observation_sessions(6, None, None)
    ]
    chart_symbol = (symbol or "BTC").upper()
    history = [dict(row) for row in runtime.db.get_history(chart_symbol, 240)]
    price_series = [
        [float(row.get("ts")), float(row.get("mark_price") or row.get("mid") or 0.0) or None]
        for row in history
        if row.get("ts") is not None
    ]
    price_markers = [
        {
            "time": float(sig2.get("ts")), "side": sig2.get("side"),
            "brain_id": sig2.get("brain_id"),
            "pattern_key": (sig2.get("pattern_key") or "")[:16],
        }
        for sig2 in runtime.db.get_signals(50, chart_symbol, None)
        if isinstance(sig2, dict) and sig2.get("ts") is not None
    ]
    # سری قیمت واقعی بیت‌یونیکس (بایگانی tickها) — نمودار دوم داشبورد ۲
    try:
        from core.intel_store import bitunix_price_series
        _intel_db = Path(os.path.dirname(os.path.abspath(runtime.db.path))) / "brain_c_intel.sqlite3"
        bitunix_series = bitunix_price_series(_intel_db, chart_symbol, 240)
    except Exception:
        bitunix_series = []

    return {
        "schema": "hyperflow-observer-v1",
        "generated_at": now,
        "filters": {"symbol": symbol, "days": days},
        "stream": {
            "state": getattr(runtime, "_stream_state", "UNKNOWN"),
            "detail": getattr(runtime, "_stream_detail", ""),
        },
        "settings": {
            "brain_active_v1": bool(settings.get("brain_active_v1", True)),
            "brain_active_v2": bool(settings.get("brain_active_v2", True)),
            "brain_active_ens": bool(settings.get("brain_active_ens", True)),
            "brain_c_calibration_enabled": bool(settings.get("brain_c_calibration_enabled", True)),
            "fingerprint_min_samples": min_samples,
            "fingerprint_split_list": settings.get("fingerprint_split_list", ""),
            "fingerprint_blocklist": settings.get("fingerprint_blocklist", ""),
            "alert_min_win_rate_pct": settings.get("alert_min_win_rate_pct", 35.0),
            "alert_max_drawdown_pct": settings.get("alert_max_drawdown_pct", 25.0),
            "alert_max_block_rate_pct": settings.get("alert_max_block_rate_pct", 80.0),
            "alert_min_dir_acc_pct": settings.get("alert_min_dir_acc_pct", 50.0),
            "alert_min_n": min_n,
        },
        "overview": overview,
        "equity": equity,
        "rolling_win_rate": rolling,
        "max_drawdown": max_dd,
        "funnel": funnel,
        "patterns": patterns,
        "fingerprints": fingerprints,
        "calibration": calibration,
        "disagreement": disagreement,
        "regimes": regimes,
        "brain_c": {
            "latest": brain_c_latest,
            "calibration": {
                "samples": bc_samples,
                "wins": bc_wins,
                "accuracy_pct": (bc_wins / bc_samples * 100.0) if bc_samples else None,
            },
        },
        "connections": connections,
        "recent_trades": recent_trades,
        "recent_signals": recent_signals,
        "b3_sessions": b3_sessions,
        "price_series": price_series,
        "price_markers": price_markers,
        "bitunix_series": bitunix_series,
        "whs": (runtime.whs.overview(event_limit=10) if getattr(runtime, "whs", None) is not None else None),
        "bx": {
            "overview": runtime.bx.overview(),
            "recent_trades": runtime.db.bx_get_trades(10, None, None),
            "weight_log": runtime.db.bx_get_weight_log(15),
            "before_after": runtime.db.bx_before_after_weight_changes(),
            "b3_signals": runtime.db.b3_get_signals(10),
            "b3_pattern_weights": [
                runtime.db.b3_get_pattern_weight(pid) or {}
                for pid in ("BX_MOMENTUM_BURST", "BX_STRETCH_REVERT", "BX_BREAKOUT_COMPRESSION")
            ],
            "b3_weight_log": runtime.db.b3_get_weight_log(10),
            "b4_recommendations": runtime.db.b4_get_recommendations(10),
            "b4_observations": runtime.db.b4_get_observations(10),
        },
        "all_brains_status": _collect_all_brains_status(runtime, overview),
        "alerts": alerts,
    }


def _ro_sqlite_stats(path: Path, table: str, pnl_col: str = "net_usdt") -> dict[str, Any]:
    """Read-only summary of a shadow Paper SQLite table (never writes)."""
    if not path.exists():
        return {"exists": False, "closed": 0, "open": 0, "wins": 0, "losses": 0,
                "wr_pct": None, "pf": None, "net_usdt": 0.0}
    try:
        conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                f"SELECT status, COALESCE({pnl_col}, 0.0) FROM {table}"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        return {"exists": True, "error": type(exc).__name__, "closed": 0, "open": 0,
                "wins": 0, "losses": 0, "wr_pct": None, "pf": None, "net_usdt": 0.0}
    open_n = sum(1 for st, _ in rows if st == "OPEN")
    closed = [float(p) for st, p in rows if st == "CLOSED"]
    wins = sum(1 for p in closed if p > 0)
    losses = sum(1 for p in closed if p < 0)
    gross_win = sum(p for p in closed if p > 0)
    gross_loss = -sum(p for p in closed if p < 0)
    return {
        "exists": True,
        "closed": len(closed),
        "open": open_n,
        "wins": wins,
        "losses": losses,
        "wr_pct": round(wins / len(closed) * 100.0, 1) if closed else None,
        "pf": round(gross_win / gross_loss, 3) if gross_loss > 0 else (None if gross_win == 0 else 99.0),
        "net_usdt": round(sum(closed), 3),
    }


def _collect_all_brains_status(runtime: Runtime, overview: dict[str, Any]) -> list[dict[str, Any]]:
    """Unified read-only snapshot of EVERY brain & Paper shadow DB (applied_to_live=false)."""
    data_dir = Path(os.path.dirname(os.path.abspath(runtime.db.path)))
    shadow_dir = data_dir / "shadow"
    items: list[dict[str, Any]] = []

    for bid, title, role in (
        ("v1", "مغز ۱ — FlowBrain (V1)", "اصلی · Paper"),
        ("v2", "مغز ۲ — Spoof Trap (V2)", "فیلتر کمکی VETO · Paper"),
        ("ens", "ترکیبی — Ensemble (ENS)", "توافق چندمغز · Paper"),
    ):
        info = overview.get(bid) or {}
        items.append({
            "id": bid.upper(),
            "title": title,
            "role": role,
            "active": bool(info.get("active")),
            "status_text": "فعال" if info.get("active") else "متوقف",
            "signals": int(info.get("signals") or 0),
            "closed": int(info.get("trades") or 0),
            "open": int(info.get("open_trades") or 0),
            "wins": int(info.get("wins") or 0),
            "losses": int(info.get("losses") or 0),
            "wr_pct": info.get("win_rate_pct"),
            "pf": info.get("profit_factor"),
            "net_usdt": round(float(info.get("net_pnl") or 0.0), 3),
        })

    # Bitunix Brain 3 (B3) wallet + signals
    bx_ov = runtime.bx.overview() or {}
    raw_wallets = bx_ov.get("wallets") or []
    if isinstance(raw_wallets, dict):
        b3_w = raw_wallets.get("B3") or {}
    else:
        b3_w = next(
            (w for w in raw_wallets if isinstance(w, dict) and str(w.get("wallet_id") or w.get("id") or "").upper() == "B3"),
            {},
        )
    b3_sigs = len(runtime.db.b3_get_signals(500) or [])
    items.append({
        "id": "B3",
        "title": "مغز ۳ — Bitunix Native (B3)",
        "role": "بیت‌یونیکس · Paper مستقل",
        "active": bool(runtime.db.get_setting("b3_enabled", True)),
        "status_text": "فعال" if runtime.db.get_setting("b3_enabled", True) else "متوقف",
        "signals": b3_sigs,
        "closed": int(b3_w.get("closed_trades") or b3_w.get("trades") or 0),
        "open": int(b3_w.get("open_trades") or 0),
        "wins": int(b3_w.get("wins") or 0),
        "losses": int(b3_w.get("losses") or 0),
        "wr_pct": b3_w.get("win_rate_pct"),
        "pf": b3_w.get("profit_factor"),
        "net_usdt": round(float(b3_w.get("net_pnl") or 0.0), 3),
    })

    # Brain_C (Bitunix Quote & Funding Observer)
    bc_on = bool(runtime.db.get_setting("brain_c_enabled", False))
    bc_running = runtime.brain_c is not None
    bx_quotes = {}
    try:
        bx_quotes = {s: runtime.bx.last_quote(s) for s in ("BTC", "ETH", "SOL")}
    except Exception:
        pass
    live_q = sum(1 for v in bx_quotes.values() if v and v.get("price"))
    items.append({
        "id": "BRAIN_C",
        "title": "Brain_C — فید و نرخ Bitunix",
        "role": "تغذیهٔ قیمت + رصد اسپرد",
        "active": bc_running or (bc_on and live_q > 0),
        "status_text": f"زنده ({live_q}/3 ارز)" if bc_running else ("روشن" if bc_on else "خاموش"),
        "signals": live_q,
        "closed": 0, "open": 0, "wins": 0, "losses": 0,
        "wr_pct": None, "pf": None, "net_usdt": 0.0,
    })

    # Brain 4 (Meta / Relationship Observer)
    b4_obs = len(runtime.db.b4_get_observations(500) or [])
    b4_rec = len(runtime.db.b4_get_recommendations(500) or [])
    b4_on = bool(runtime.db.get_setting("b4_enabled", 1))
    items.append({
        "id": "B4",
        "title": "مغز ۴ — ناظر روابط (Meta)",
        "role": "ناظر فقط (retrain قفل تا n≥200)",
        "active": b4_on,
        "status_text": f"ناظر ({b4_obs} رصد / {b4_rec} توصیه)",
        "signals": b4_obs,
        "closed": 0, "open": 0, "wins": 0, "losses": 0,
        "wr_pct": None, "pf": None, "net_usdt": 0.0,
    })

    # 3-Mode Roll3F Paper Shadows (C, D, 2F)
    for mode_id, fname, title, role in (
        ("C", "roll3f_shadow_C.sqlite3", "C_HARVEST — فاندینگ Paper", "shadow مستقل (ETH/SOL)"),
        ("D", "roll3f_shadow_D.sqlite3", "D_HYBRID — ترکیبی Paper", "shadow مستقل (ETH/SOL)"),
        ("2F", "roll3f_shadow_2F.sqlite3", "2F_FR_TO — فاندینگ/مومنتوم", "shadow مستقل (BTC/ETH/SOL)"),
    ):
        st = _ro_sqlite_stats(shadow_dir / fname, "roll3f_shadow_trades", "net_usdt")
        items.append({
            "id": mode_id,
            "title": title,
            "role": role,
            "active": st["exists"] and not st.get("error"),
            "status_text": "در حال جمع‌آوری" if st["exists"] else "منتظر اجرا",
            "signals": st["closed"] + st["open"],
            "closed": st["closed"], "open": st["open"],
            "wins": st["wins"], "losses": st["losses"],
            "wr_pct": st["wr_pct"], "pf": st["pf"], "net_usdt": st["net_usdt"],
        })

    # Brain 1 L2 3-DB Bitunix Paper (BTC, ETH, SOL)
    for sym, role in (
        ("BTC", "Maker · VOL 4.2% · 30m (Paper فقط)"),
        ("ETH", "Maker · VOL 5.4% · 30m (زیر KS1)"),
        ("SOL", "Maker · VOL 6.7% · 15m"),
    ):
        st = _ro_sqlite_stats(shadow_dir / f"brain1_l2_{sym}.sqlite3", "brain1_l2_trades", "net_usdt")
        items.append({
            "id": f"B1_L2_{sym}",
            "title": f"مغز ۱ L2 — {sym} (Bitunix Paper)",
            "role": role,
            "active": st["exists"] and not st.get("error"),
            "status_text": "در حال اجرا" if st["exists"] else "منتظر اجرا",
            "signals": st["closed"] + st["open"],
            "closed": st["closed"], "open": st["open"],
            "wins": st["wins"], "losses": st["losses"],
            "wr_pct": st["wr_pct"], "pf": st["pf"], "net_usdt": st["net_usdt"],
        })

    return items


class ObserverHandler(DashboardHandler):
    """کنترلر داشبورد نظارتی BrainScope — همان الگوی امنیتی داشبورد اصلی."""

    OBS_STATIC = {
        "observer.html",
        "observer.js",
        "style.css",
        "theme-boot.js",
        "wallet-demo.html",
        "wallet-demo.js",
        "vendor/lightweight-charts.standalone.production.js",
    }

    def _obs_origin_allowed(self) -> bool:
        """فقط درخواست same-origin (برای POSTهای کنترلی — محافظت CSRF)."""
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            request_host = urlsplit(f"//{self.headers.get('Host', '')}")
            allowed = (
                origin.scheme.lower() in ("http", "https")
                and origin.hostname is not None
                and request_host.hostname == origin.hostname
                and not origin.username and not origin.password
                and not request_host.username and not request_host.password
                and origin.path in ("", "/") and not origin.query and not origin.fragment
            )
        except (TypeError, ValueError):
            allowed = False
        if not allowed:
            self.server.runtime.audit_event("obs_cross_origin_blocked", {
                "method": "POST", "path": self._query(self.path)[0],
            })
            self._send_json(403, {"ok": False, "error": "Control actions require a same-origin request"})
        return allowed

    def _obs_serve_static(self, filename: str) -> None:
        if filename not in self.OBS_STATIC:
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        path = WEB_DIR / filename
        if not path.is_file():
            self._send_json(404, {"ok": False, "error": f"Missing web asset: {filename}"})
            return
        data = path.read_bytes()
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript",):
            content_type += "; charset=utf-8"
        self._send_bytes(200, data, content_type, "no-cache")

    def do_GET(self) -> None:  # noqa: N802
        path, query = self._query(self.path)
        runtime = self.server.runtime
        try:
            if path in ("/", "/observer.html"):
                self._obs_serve_static("observer.html")
                return
            if path == "/observer.js":
                self._obs_serve_static("observer.js")
                return
            if path == "/theme-boot.js":
                self._obs_serve_static("theme-boot.js")
                return
            if path == "/style.css":
                self._obs_serve_static("style.css")
                return
            if path == "/vendor/lightweight-charts.standalone.production.js":
                self._obs_serve_static("vendor/lightweight-charts.standalone.production.js")
                return
            if path == "/wallet-demo.html":
                self._obs_serve_static("wallet-demo.html")
                return
            if path == "/wallet-demo.js":
                self._obs_serve_static("wallet-demo.js")
                return
            if path == "/api/bx/wallet-demo":
                self._send_json(200, run_wallet_demo(),
                                download_name="hyperflow-bx-wallet-demo.json")
                return
            if path == "/api/bx/quotes":
                symbol = (query.get("symbol") or ["BTC"])[0].upper()
                limit = int((query.get("limit") or ["500"])[0])
                self._send_json(200, {
                    "ok": True, "symbol": symbol,
                    "quotes": runtime.bx.quote_history(symbol, limit),
                }, download_name=f"hyperflow-bx-quotes-{symbol}.json")
                return
            if path == "/api/bx/overview":
                ov = runtime.bx.overview()
                rv = getattr(runtime, "regime_vault", None)
                if rv is not None:
                    ov["regime_vault"] = rv.status(switch_limit=10)
                self._send_json(200, ov,
                                download_name="hyperflow-bx-overview.json")
                return
            if path == "/api/regime-vault":
                rv = getattr(runtime, "regime_vault", None)
                limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
                payload = rv.status(switch_limit=limit) if rv is not None else {"enabled": False, "active_regime": "UNKNOWN"}
                self._send_json(200, {"ok": True, **payload},
                                download_name="hyperflow-regime-vault.json")
                return
            if path == "/api/whs/overview":
                whs = getattr(runtime, "whs", None)
                payload = whs.overview(event_limit=25) if whs is not None else {"enabled": False, "patterns": []}
                self._send_json(200, {"ok": True, **payload},
                                download_name="hyperflow-whs-overview.json")
                return
            if path == "/api/whs/events":
                whs = getattr(runtime, "whs", None)
                limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
                events = runtime.db.whs_get_events(limit=limit) if whs is not None else []
                self._send_json(200, {"ok": True, "events": events},
                                download_name="hyperflow-whs-events.json")
                return
            if path == "/api/bx/trades":
                limit = max(1, min(1000, int((query.get("limit") or ["100"])[0])))
                status = (query.get("status") or [None])[0]
                brain = (query.get("brain") or [None])[0]
                wallet = (query.get("wallet") or [None])[0]
                name = f"hyperflow-bx-trades-{wallet.lower()}.json" if wallet else "hyperflow-bx-trades.json"
                self._send_json(200, {
                    "ok": True,
                    "wallet": wallet,
                    "status": status,
                    "limit": limit,
                    "trades": runtime.db.bx_get_trades(limit, status, brain, wallet),
                }, download_name=name)
                return
            if path == "/api/bx/signals":
                limit = max(1, min(1000, int((query.get("limit") or ["100"])[0])))
                self._send_json(200, {
                    "ok": True,
                    "signals": runtime.db.b3_get_signals(limit),
                }, download_name="hyperflow-b3-signals.json")
                return
            if path == "/api/audit/download":
                requested_limit = query.get("limit", [None])[0]
                if requested_limit is not None:
                    limit = int(requested_limit)
                    if not 1 <= limit <= 1000:
                        raise ValueError("audit download limit must be from 1 to 1000")
                    runtime.audit_event("audit_download", {"format": "json", "limit": limit, "port": "observer"})
                    self._send_json(
                        200,
                        {"events": runtime.audit_events(limit)},
                        download_name=f"hyperflow-audit-last-{limit}.json",
                    )
                    return
                runtime.audit_event("audit_download", {"format": "jsonl", "scope": "full", "port": "observer"})
                audit_bytes = runtime.audit.read_all_bytes()
                self._send_bytes(
                    200,
                    audit_bytes,
                    "application/x-ndjson; charset=utf-8",
                    extra_headers={"Content-Disposition": 'attachment; filename="hyperflow-audit.jsonl"'},
                )
                return
            if path == "/api/backup":
                settings = runtime.settings()
                runtime.audit_event("full_backup", {
                    "format": "zip",
                    "scope": "database_audit_and_brain_state",
                    "port": "observer",
                })
                files = {
                    "hyperflow.sqlite3": runtime.db.backup_bytes(),
                    "hyperflow-audit.jsonl": runtime.audit.read_all_bytes(),
                    "brain-state.json": json.dumps(
                        runtime.brain.export_state(), ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8"),
                    "settings.json": json.dumps(
                        settings, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8"),
                }
                intel_path = os.path.join(
                    os.path.dirname(os.path.abspath(runtime.db.path)), "brain_c_intel.sqlite3"
                )
                if os.path.isfile(intel_path):
                    with open(intel_path, "rb") as intel_handle:
                        files["brain_c_intel.sqlite3"] = intel_handle.read()
                manifest = {
                    "schema_version": 1,
                    "service": "hyperflow-desk",
                    "created_at": time.time(),
                    "files": {
                        name: {"size_bytes": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}
                        for name, contents in files.items()
                    },
                }
                archive_buffer = io.BytesIO()
                with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    for name, contents in files.items():
                        archive.writestr(name, contents)
                    archive.writestr(
                        "manifest.json",
                        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
                    )
                filename = f"hyperflow-backup-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.zip"
                self._send_bytes(
                    200,
                    archive_buffer.getvalue(),
                    "application/zip",
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return
            if path == "/api/health":
                payload = runtime.health()
                payload["http"] = {
                    "dashboard": "observer",
                    "main_port": getattr(runtime, "main_http_port", None),
                    "observer_port": self.server.server_port,
                    "pid": os.getpid(),
                }
                self._send_json(200, payload)
                return
            if path == "/api/obs/all":
                symbol = (query.get("symbol") or [None])[0]
                days = float((query.get("days") or ["30"])[0])
                self._send_json(200, _obs_all_cached(runtime, symbol, days),
                                download_name="hyperflow-observer.json")
                return
            if path == "/api/obs/snapshots":
                payload = runtime.db.get_signal_snapshots(
                    limit=int((query.get("limit") or ["100"])[0]),
                    symbol=(query.get("symbol") or [None])[0],
                    fingerprint=(query.get("fingerprint") or [None])[0],
                    brain_id=(query.get("brain") or [None])[0],
                )
                self._send_json(200, {"ok": True, "snapshots": payload},
                                download_name="hyperflow-signal-snapshots.json")
                return
            self._send_json(404, {"ok": False, "error": "Not found"})
        except TimeoutError as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(504, exc, code="OBSERVER_BUILD_TIMEOUT", stage="observer")
        except urllib.error.URLError as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="CONNECTION_ERROR", stage="exchange")
        except (ValueError, TypeError) as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": str(exc)})
            self._send_error(400, exc, code="INVALID_REQUEST", stage="request")
        except sqlite3.Error as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc, code="DATABASE_ERROR", stage="database")
        except Exception as exc:
            runtime.audit_event("api_error", {"method": "GET", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc)

    def do_POST(self) -> None:  # noqa: N802
        path, _query = self._query(self.path)
        runtime = self.server.runtime
        if not self._obs_origin_allowed():
            return
        try:
            body = self._read_json()
            if path != "/api/obs/control":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            action = str(body.get("action", ""))
            result = self._obs_control(runtime, action, body)
            _clear_obs_cache()
            self._send_json(200, {"ok": True, "action": action, "result": result})
        except TimeoutError as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(504, exc, code="OBSERVER_BUILD_TIMEOUT", stage="observer")
        except urllib.error.URLError as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(502, exc, code="CONNECTION_ERROR", stage="exchange")
        except (ValueError, TypeError) as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": str(exc)})
            self._send_error(400, exc, code="INVALID_REQUEST", stage="request")
        except sqlite3.Error as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc, code="DATABASE_ERROR", stage="database")
        except Exception as exc:
            runtime.audit_event("api_error", {"method": "POST", "path": path, "error": f"{type(exc).__name__}: {exc}"})
            self._send_error(500, exc)

    def _obs_control(self, runtime: Runtime, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """اعمال فرمان‌های کنترلی — همه در لاگ می‌نشینند و از فیلتر اعتبارسنجی می‌گذرند."""
        from .settings import validate_settings_patch

        def apply_patch(patch: dict[str, Any]) -> dict[str, Any]:
            current = runtime.db.get_settings_by_prefix("")
            unknown = sorted(set(patch) - OBS_CONTROL_KEYS)
            if unknown:
                raise ValueError(f"Key not controllable from BrainScope: {unknown[0]}")
            validated = validate_settings_patch(current, patch)
            runtime.db.set_settings({key: validated[key] for key in patch})
            return {key: validated[key] for key in patch}

        if action == "set_brain_active":
            brain = str(body.get("brain", ""))
            if brain not in ("v1", "v2", "ens"):
                raise ValueError("brain must be v1, v2, or ens")
            active = bool(body.get("active"))
            applied = apply_patch({f"brain_active_{brain}": active})
            runtime.audit_event("obs_control", {"action": action, "brain": brain, "active": active})
            return applied
        if action == "set_settings":
            patch = body.get("patch")
            if not isinstance(patch, dict) or not patch:
                raise ValueError("patch must be a non-empty object")
            applied = apply_patch(patch)
            runtime.audit_event("obs_control", {"action": action, "patch": applied})
            return applied
        if action in ("block_pattern", "unblock_pattern"):
            pattern_key = str(body.get("pattern_key", "")).strip()
            if not pattern_key or len(pattern_key) > 128:
                raise ValueError("pattern_key is required")
            blocked = action == "block_pattern"
            runtime.db.set_pattern_block(pattern_key, blocked, str(body.get("reason", "BrainScope")[:200]))
            runtime.audit_event("obs_control", {
                "action": action, "pattern_key": pattern_key, "blocked": blocked,
            })
            return {"pattern_key": pattern_key, "blocked": blocked}
        if action in ("block_fingerprint", "unblock_fingerprint"):
            fingerprint = str(body.get("fingerprint", "")).strip()
            if not fingerprint or len(fingerprint) > 128:
                raise ValueError("fingerprint is required")
            current = str(runtime.db.get_setting("fingerprint_blocklist", "") or "")
            entries = [item.strip() for item in current.split(",") if item.strip()]
            if fingerprint not in entries:
                entries.append(fingerprint)
            if action == "unblock_fingerprint":
                entries = [item for item in entries if item != fingerprint]
            applied = apply_patch({"fingerprint_blocklist": ",".join(entries)[:4_000]})
            runtime.audit_event("obs_control", {"action": action, "fingerprint": fingerprint})
            return applied
        if action in ("split_fingerprint", "merge_fingerprint"):
            fingerprint = str(body.get("fingerprint", "")).strip()
            if not fingerprint or len(fingerprint) > 128:
                raise ValueError("fingerprint is required")
            current = str(runtime.db.get_setting("fingerprint_split_list", "") or "")
            entries = [item.strip() for item in current.split(",") if item.strip()]
            if fingerprint not in entries:
                entries.append(fingerprint)
            if action == "merge_fingerprint":
                entries = [item for item in entries if item != fingerprint]
            applied = apply_patch({"fingerprint_split_list": ",".join(entries)[:4_000]})
            runtime.audit_event("obs_control", {"action": action, "fingerprint": fingerprint})
            return applied
        raise ValueError(f"Unknown control action: {action}")


def make_observer_server(runtime: Runtime, host: str = "127.0.0.1", port: int = 0) -> HyperFlowHTTPServer:
    """سرور دوم BrainScope — همان پروسه و اتصال؛ پیش‌فرض 0.0.0.0:8081."""
    if runtime.instance_mode == "LIVE" and host != "127.0.0.1":
        raise ValueError("An unauthenticated LIVE observer may bind only to 127.0.0.1")
    return HyperFlowHTTPServer((host, int(port)), ObserverHandler, runtime)


def main() -> None:
    selected_mode = resolve_instance_mode()
    data_root = PROJECT_DIR / "data"
    paper_db = data_root / "hyperflow.sqlite3"  # keep existing PAPER history intact
    live_db = data_root / "live" / "hyperflow.sqlite3"
    paper_audit = data_root / "logs" / "hyperflow.jsonl"
    live_audit = data_root / "live" / "logs" / "hyperflow.jsonl"
    default_db = paper_db if selected_mode == "PAPER" else live_db
    default_audit = paper_audit if selected_mode == "PAPER" else live_audit
    db_path = os.environ.get("HYPERFLOW_DB", str(default_db))
    audit_path = os.environ.get("HYPERFLOW_AUDIT", str(default_audit))
    resolved_db = Path(db_path).expanduser().resolve() if db_path != ":memory:" else None
    resolved_audit = Path(audit_path).expanduser().resolve()
    other_db = live_db if selected_mode == "PAPER" else paper_db
    other_audit = live_audit if selected_mode == "PAPER" else paper_audit
    paper_db_path = paper_db.resolve()
    live_db_path = live_db.resolve()
    paper_audit_path = paper_audit.resolve()
    live_audit_path = live_audit.resolve()
    if resolved_db is not None and resolved_db == other_db.resolve():
        raise ValueError("PAPER and LIVE must not share an HYPERFLOW_DB file")
    if resolved_audit == other_audit.resolve():
        raise ValueError("PAPER and LIVE must not share an HYPERFLOW_AUDIT JSONL file")
    if resolved_db is not None and resolved_db in {paper_audit_path, live_audit_path}:
        raise ValueError("HYPERFLOW_DB must not point to a PAPER or LIVE audit JSONL file")
    if resolved_audit in {paper_db_path, live_db_path}:
        raise ValueError("HYPERFLOW_AUDIT must not point to a PAPER or LIVE SQLite database")
    host = os.environ.get(
        "HYPERFLOW_HOST", "127.0.0.1" if selected_mode == "LIVE" else "0.0.0.0"
    )
    if selected_mode == "LIVE" and host != "127.0.0.1":
        raise ValueError(
            "LIVE dashboard has no authentication and must bind to 127.0.0.1; "
            "do not expose it to a LAN, reverse proxy, or public network"
        )
    port = int(os.environ.get("PORT", os.environ.get("HYPERFLOW_PORT", "8080")))
    obs_port = int(os.environ.get("HYPERFLOW_OBSERVER_PORT", "8081"))
    if port == obs_port:
        exc = ValueError(
            f"PORT and HYPERFLOW_OBSERVER_PORT must differ; both are {port}. "
            "Set HYPERFLOW_OBSERVER_PORT=8081 (or another free port)."
        )
        _startup_error("port_configuration", exc)
        raise exc
    try:
        runtime = Runtime(
            db_path=db_path, audit_path=audit_path, instance_mode=selected_mode,
        )
    except Exception as exc:
        _startup_error("runtime_initialization", exc)
        raise
    try:
        httpd = make_server(runtime, host=host, port=port)
    except Exception as exc:
        _startup_error(f"dashboard_bind(host={host}, port={port})", exc)
        runtime.close()
        raise
    # ==== BrainScope: داشبورد نظارتی مغزها روی همان پروسه (پیش‌فرض 8081) ====
    try:
        obs_httpd = make_observer_server(runtime, host=host, port=obs_port)
    except Exception as exc:
        _startup_error(f"observer_bind(host={host}, port={obs_port})", exc)
        httpd.server_close()
        runtime.close()
        raise
    # Record the bound ports (not merely the requested values) for health UI.
    runtime.main_http_port = httpd.server_port
    runtime.observer_http_port = obs_httpd.server_port

    def _serve_observer() -> None:
        try:
            obs_httpd.serve_forever(poll_interval=0.5)
        except Exception as exc:
            # A dead 8081 must not leave a apparently healthy 8080 with no
            # explanation.  Stop the main listener too, so the supervisor gets
            # the original traceback and the user sees one explicit fault.
            _startup_error("observer_serve", exc)
            threading.Thread(
                target=httpd.shutdown, name="hyperflow-observer-failure-shutdown", daemon=True,
            ).start()

    threading.Thread(
        target=_serve_observer, name="brainscope-http", daemon=True,
    ).start()
    try:
        runtime.start()
        brain_c_status = runtime.start_brain_c()
    except Exception as exc:
        _startup_error("runtime_start", exc)
        obs_httpd.shutdown()
        obs_httpd.server_close()
        httpd.server_close()
        runtime.close()
        raise
    if brain_c_status.get("started"):
        print(f"Brain_C intelligence running (OBSERVE only): {brain_c_status.get('symbols')}")
    print(f"HyperFlow Desk running — {selected_mode} installation; LIVE AUTO starts OFF and requires explicit Bitunix arming plus session opt-in")
    print(f"Dashboard: http://127.0.0.1:{httpd.server_port}", flush=True)
    print(f"BrainScope (نظارت مغزها): http://127.0.0.1:{obs_httpd.server_port}", flush=True)
    print(
        f"Listening on {host}:{httpd.server_port} and {host}:{obs_httpd.server_port}; "
        f"pid={os.getpid()}; data: {db_path}; audit: {runtime.audit.path}",
        flush=True,
    )
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping HyperFlow Desk...")
    except Exception as exc:
        _startup_error("dashboard_serve", exc)
        raise
    finally:
        obs_httpd.shutdown()
        obs_httpd.server_close()
        httpd.shutdown()
        httpd.server_close()
        runtime.close()


if __name__ == "__main__":
    main()
