"""Zero-dependency multi-user Auth, RBAC, Sessions & isolated PAPER Wallets.

Security guarantees (Phase 1 — Backend/Frontend split + Android-ready API v1):
  - Passwords hashed with stdlib `hashlib.scrypt` + 16-byte random salt (`secrets.token_bytes`).
  - Constant-time comparison via `secrets.compare_digest`.
  - Session tokens are 256-bit random values; ONLY their SHA-256 hash is stored in SQLite.
  - Supports BOTH:
      * Web / PWA: `HttpOnly; SameSite=Lax` cookie (`hf_session`)
      * Android / API clients: `Authorization: Bearer <token>`
  - Brute-force protection: sliding-window rate-limit (5 failures / 300s per (username, ip)).
  - Database hard constraints on `user_paper_wallets`:
      * `CHECK(mode = 'PAPER')`
      * `CHECK(live_enabled = 0)`
    No real exchange API keys or live orders are stored or permitted in this phase.
  - Zero passwords are ever hardcoded or logged.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from typing import Any

SESSION_COOKIE_NAME = "hf_session"
DEFAULT_SESSION_TTL_SEC = 7 * 86400  # 7 days (safe for family PWA / Android)
MAX_FAILS_PER_WINDOW = 5
FAIL_WINDOW_SEC = 300.0
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash:
        return False
    try:
        parts = str(stored_hash).split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def normalize_username(username: str) -> str:
    u = str(username or "").strip().lower()
    if not _USERNAME_RE.match(u):
        raise ValueError("Username must be 3-32 chars (letters, digits, _, ., -)")
    return u


def _public_user(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    r = dict(row)
    return {
        "id": int(r["id"]),
        "username": str(r["username"]),
        "display_name": str(r["display_name"]),
        "role": str(r["role"]),
        "is_active": bool(r["is_active"]),
        "permissions": {
            "can_view_reports": bool(r["can_view_reports"]),
            "can_view_brains": bool(r["can_view_brains"]),
            "can_manage_wallets": bool(r["can_manage_wallets"]),
            "is_admin": str(r["role"]) == "admin",
        },
        "created_ts": float(r["created_ts"]),
        "last_login_ts": float(r["last_login_ts"]) if r.get("last_login_ts") else None,
    }


def _public_wallet(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    r = dict(row)
    return {
        "id": int(r["id"]),
        "user_id": int(r["user_id"]),
        "wallet_name": str(r["wallet_name"]),
        "mode": "PAPER",
        "live_enabled": False,
        "exchange": str(r["exchange"]),
        "initial_balance_usdt": round(float(r["initial_balance_usdt"]), 4),
        "current_balance_usdt": round(float(r["current_balance_usdt"]), 4),
        "realized_pnl_usdt": round(float(r["realized_pnl_usdt"]), 4),
        "max_daily_loss_pct": round(float(r["max_daily_loss_pct"]), 2),
        "max_leverage": round(float(r["max_leverage"]), 2),
        "is_active": bool(r["is_active"]),
        "created_ts": float(r["created_ts"]),
        "updated_ts": float(r["updated_ts"]),
    }


class AuthService:
    """Thread-safe additive auth & isolated PAPER wallet store on the existing SQLite DB."""

    def __init__(self, db_path: str, *, now_fn=time.time) -> None:
        self._db_path = str(db_path)
        self._now = now_fn
        self._lock = threading.RLock()
        self._fails: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'member')),
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    can_view_reports INTEGER NOT NULL DEFAULT 1,
                    can_view_brains INTEGER NOT NULL DEFAULT 1,
                    can_manage_wallets INTEGER NOT NULL DEFAULT 1,
                    created_ts REAL NOT NULL,
                    last_login_ts REAL
                );
                CREATE TABLE IF NOT EXISTS app_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                    client_type TEXT NOT NULL DEFAULT 'web',
                    created_ts REAL NOT NULL,
                    expires_ts REAL NOT NULL,
                    revoked_ts REAL,
                    ip TEXT,
                    user_agent TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_app_sessions_user ON app_sessions(user_id);
                CREATE TABLE IF NOT EXISTS user_paper_wallets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                    wallet_name TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'PAPER' CHECK(mode = 'PAPER'),
                    live_enabled INTEGER NOT NULL DEFAULT 0 CHECK(live_enabled = 0),
                    exchange TEXT NOT NULL DEFAULT 'BITUNIX_FUTURES',
                    initial_balance_usdt REAL NOT NULL CHECK(initial_balance_usdt > 0),
                    current_balance_usdt REAL NOT NULL,
                    realized_pnl_usdt REAL NOT NULL DEFAULT 0.0,
                    max_daily_loss_pct REAL NOT NULL DEFAULT 3.0 CHECK(max_daily_loss_pct > 0 AND max_daily_loss_pct <= 25.0),
                    max_leverage REAL NOT NULL DEFAULT 3.0 CHECK(max_leverage >= 1.0 AND max_leverage <= 20.0),
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_ts REAL NOT NULL,
                    updated_ts REAL NOT NULL,
                    UNIQUE(user_id, wallet_name)
                );
                CREATE TABLE IF NOT EXISTS app_auth_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    username TEXT,
                    event_type TEXT NOT NULL,
                    ip TEXT,
                    detail TEXT
                );
                CREATE TABLE IF NOT EXISTS price_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER REFERENCES app_users(id) ON DELETE CASCADE,
                    exchange TEXT NOT NULL CHECK(exchange IN ('BITUNIX_FUTURES', 'HYPERLIQUID')),
                    symbol TEXT NOT NULL,
                    condition TEXT NOT NULL CHECK(condition IN ('inside_range', 'above', 'below')),
                    min_price REAL,
                    max_price REAL,
                    note TEXT DEFAULT '',
                    repeat_enabled INTEGER NOT NULL DEFAULT 0,
                    cooldown_sec REAL NOT NULL DEFAULT 60.0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    triggered_count INTEGER NOT NULL DEFAULT 0,
                    last_triggered_ts REAL,
                    last_price REAL,
                    created_ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_price_alerts_active ON price_alerts(is_active, exchange, symbol);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _audit(self, username: str | None, event_type: str, ip: str | None = None, detail: str = "") -> None:
        self._conn.execute(
            "INSERT INTO app_auth_events (ts, username, event_type, ip, detail) VALUES (?, ?, ?, ?, ?)",
            (float(self._now()), username, event_type, ip, str(detail)[:300]),
        )

    def _check_rate_limit(self, username: str, ip: str) -> bool:
        now = float(self._now())
        key = (username, ip or "unknown")
        q = self._fails[key]
        while q and (now - q[0]) > FAIL_WINDOW_SEC:
            q.popleft()
        return len(q) < MAX_FAILS_PER_WINDOW

    def _record_fail(self, username: str, ip: str) -> None:
        self._fails[(username, ip or "unknown")].append(float(self._now()))

    def _clear_fails(self, username: str, ip: str) -> None:
        self._fails.pop((username, ip or "unknown"), None)

    def has_any_user(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM app_users LIMIT 1").fetchone()
            return row is not None

    def create_user(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
        role: str = "member",
        can_view_reports: bool = True,
        can_view_brains: bool = True,
        can_manage_wallets: bool = True,
        initial_wallet_usdt: float | None = 1000.0,
        actor: str = "cli",
    ) -> dict[str, Any]:
        u = normalize_username(username)
        disp = str(display_name or u).strip()[:64] or u
        r = str(role or "member").strip().lower()
        if r not in ("admin", "member"):
            raise ValueError("role must be 'admin' or 'member'")
        pw_hash = hash_password(password)
        now = float(self._now())
        with self._lock:
            try:
                cur = self._conn.execute(
                    """INSERT INTO app_users (
                         username, display_name, role, password_hash, is_active,
                         can_view_reports, can_view_brains, can_manage_wallets, created_ts
                       ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (
                        u, disp, r, pw_hash,
                        1 if can_view_reports else 0,
                        1 if can_view_brains else 0,
                        1 if can_manage_wallets else 0,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"User '{u}' already exists") from exc
            uid = int(cur.lastrowid)
            if initial_wallet_usdt is not None and float(initial_wallet_usdt) > 0:
                bal = float(initial_wallet_usdt)
                self._conn.execute(
                    """INSERT OR IGNORE INTO user_paper_wallets (
                         user_id, wallet_name, mode, live_enabled, exchange,
                         initial_balance_usdt, current_balance_usdt, realized_pnl_usdt,
                         max_daily_loss_pct, max_leverage, is_active, created_ts, updated_ts
                       ) VALUES (?, ?, 'PAPER', 0, 'BITUNIX_FUTURES', ?, ?, 0.0, 3.0, 3.0, 1, ?, ?)""",
                    (uid, f"{disp} PAPER #1", bal, bal, now, now),
                )
            self._audit(u, "USER_CREATED", detail=f"role={r} by={actor}")
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM app_users WHERE id=?", (uid,)).fetchone()
            return _public_user(row)

    def reset_password(self, username: str, new_password: str, *, actor: str = "cli") -> None:
        u = normalize_username(username)
        pw_hash = hash_password(new_password)
        now = float(self._now())
        with self._lock:
            row = self._conn.execute("SELECT id FROM app_users WHERE username=?", (u,)).fetchone()
            if not row:
                raise ValueError(f"User '{u}' not found")
            uid = int(row["id"])
            self._conn.execute("UPDATE app_users SET password_hash=? WHERE id=?", (pw_hash, uid))
            # Revoke all active sessions on password reset
            self._conn.execute(
                "UPDATE app_sessions SET revoked_ts=? WHERE user_id=? AND revoked_ts IS NULL",
                (now, uid),
            )
            self._audit(u, "PASSWORD_RESET", detail=f"by={actor}")
            self._conn.commit()

    def set_user_active(self, user_id: int, is_active: bool, *, actor: str = "admin") -> dict[str, Any]:
        now = float(self._now())
        with self._lock:
            row = self._conn.execute("SELECT * FROM app_users WHERE id=?", (int(user_id),)).fetchone()
            if not row:
                raise ValueError("User not found")
            self._conn.execute(
                "UPDATE app_users SET is_active=? WHERE id=?",
                (1 if is_active else 0, int(user_id)),
            )
            if not is_active:
                self._conn.execute(
                    "UPDATE app_sessions SET revoked_ts=? WHERE user_id=? AND revoked_ts IS NULL",
                    (now, int(user_id)),
                )
            self._audit(row["username"], "USER_TOGGLED", detail=f"active={is_active} by={actor}")
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM app_users WHERE id=?", (int(user_id),)).fetchone()
            return _public_user(updated)

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM app_users ORDER BY id ASC").fetchall()
            out = []
            for r in rows:
                u = _public_user(r)
                u["wallet_count"] = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM user_paper_wallets WHERE user_id=?",
                        (int(r["id"]),),
                    ).fetchone()[0]
                )
                out.append(u)
            return out

    def login(
        self,
        username: str,
        password: str,
        *,
        ip: str = "",
        user_agent: str = "",
        client_type: str = "web",
        ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
    ) -> dict[str, Any]:
        try:
            u = normalize_username(username)
        except ValueError:
            return {"ok": False, "status": 401, "error": "Invalid credentials"}

        with self._lock:
            if not self._check_rate_limit(u, ip):
                self._audit(u, "LOGIN_RATE_LIMITED", ip=ip)
                self._conn.commit()
                return {"ok": False, "status": 429, "error": "Too many failed attempts; try again in 5 minutes"}

            row = self._conn.execute("SELECT * FROM app_users WHERE username=?", (u,)).fetchone()
            if not row or not bool(row["is_active"]) or not verify_password(password, str(row["password_hash"])):
                self._record_fail(u, ip)
                self._audit(u, "LOGIN_FAILED", ip=ip)
                self._conn.commit()
                return {"ok": False, "status": 401, "error": "Invalid credentials"}

            self._clear_fails(u, ip)
            now = float(self._now())
            expires = now + max(300.0, float(ttl_sec))
            raw_token = secrets.token_urlsafe(32)
            ct = str(client_type or "web").lower()
            if ct not in ("web", "android", "api"):
                ct = "web"
            self._conn.execute(
                """INSERT INTO app_sessions (token_hash, user_id, client_type, created_ts, expires_ts, ip, user_agent)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (_token_hash(raw_token), int(row["id"]), ct, now, expires, str(ip)[:64], str(user_agent)[:200]),
            )
            self._conn.execute("UPDATE app_users SET last_login_ts=? WHERE id=?", (now, int(row["id"])))
            self._audit(u, "LOGIN_OK", ip=ip, detail=f"client={ct}")
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM app_users WHERE id=?", (int(row["id"]),)).fetchone()
            return {
                "ok": True,
                "token": raw_token,
                "expires_ts": expires,
                "user": _public_user(updated),
            }

    def authenticate_token(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token or len(raw_token) < 16:
            return None
        th = _token_hash(raw_token.strip())
        now = float(self._now())
        with self._lock:
            row = self._conn.execute(
                """SELECT u.*, s.expires_ts, s.revoked_ts, s.client_type
                   FROM app_sessions s
                   JOIN app_users u ON u.id = s.user_id
                   WHERE s.token_hash=?""",
                (th,),
            ).fetchone()
            if not row:
                return None
            if row["revoked_ts"] is not None or float(row["expires_ts"]) <= now or not bool(row["is_active"]):
                return None
            return _public_user(row)

    def logout(self, raw_token: str | None, *, ip: str = "") -> bool:
        if not raw_token:
            return False
        th = _token_hash(raw_token.strip())
        now = float(self._now())
        with self._lock:
            row = self._conn.execute(
                """SELECT u.username FROM app_sessions s JOIN app_users u ON u.id = s.user_id WHERE s.token_hash=?""",
                (th,),
            ).fetchone()
            cur = self._conn.execute(
                "UPDATE app_sessions SET revoked_ts=? WHERE token_hash=? AND revoked_ts IS NULL",
                (now, th),
            )
            if cur.rowcount:
                self._audit(row["username"] if row else None, "LOGOUT", ip=ip)
                self._conn.commit()
                return True
            return False

    # ==== Isolated per-user PAPER wallets (live_enabled strictly locked to 0) ====

    def list_wallets(self, user: dict[str, Any], *, all_for_admin: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if all_for_admin and user["permissions"]["is_admin"]:
                rows = self._conn.execute(
                    """SELECT w.*, u.username, u.display_name
                       FROM user_paper_wallets w JOIN app_users u ON u.id = w.user_id
                       ORDER BY w.user_id ASC, w.id ASC"""
                ).fetchall()
                out = []
                for r in rows:
                    d = _public_wallet(r)
                    d["owner_username"] = str(r["username"])
                    d["owner_display_name"] = str(r["display_name"])
                    out.append(d)
                return out
            rows = self._conn.execute(
                "SELECT * FROM user_paper_wallets WHERE user_id=? ORDER BY id ASC",
                (int(user["id"]),),
            ).fetchall()
            return [_public_wallet(r) for r in rows]

    def create_paper_wallet(
        self,
        *,
        user_id: int,
        wallet_name: str,
        initial_balance_usdt: float = 1000.0,
        max_daily_loss_pct: float = 3.0,
        max_leverage: float = 3.0,
        actor: str = "user",
    ) -> dict[str, Any]:
        name = str(wallet_name or "").strip()[:64]
        if len(name) < 2:
            raise ValueError("wallet_name must be at least 2 characters")
        bal = float(initial_balance_usdt)
        if bal <= 0 or bal > 10_000_000:
            raise ValueError("initial_balance_usdt must be between 0 and 10,000,000")
        loss_pct = float(max_daily_loss_pct)
        if loss_pct <= 0 or loss_pct > 25.0:
            raise ValueError("max_daily_loss_pct must be between 0.1 and 25")
        lev = float(max_leverage)
        if lev < 1.0 or lev > 20.0:
            raise ValueError("max_leverage must be between 1 and 20")
        now = float(self._now())
        with self._lock:
            u = self._conn.execute("SELECT username FROM app_users WHERE id=?", (int(user_id),)).fetchone()
            if not u:
                raise ValueError("Target user not found")
            try:
                cur = self._conn.execute(
                    """INSERT INTO user_paper_wallets (
                         user_id, wallet_name, mode, live_enabled, exchange,
                         initial_balance_usdt, current_balance_usdt, realized_pnl_usdt,
                         max_daily_loss_pct, max_leverage, is_active, created_ts, updated_ts
                       ) VALUES (?, ?, 'PAPER', 0, 'BITUNIX_FUTURES', ?, ?, 0.0, ?, ?, 1, ?, ?)""",
                    (int(user_id), name, bal, bal, loss_pct, lev, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Wallet '{name}' already exists for this user") from exc
            self._audit(u["username"], "PAPER_WALLET_CREATED", detail=f"name={name} bal={bal} by={actor}")
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM user_paper_wallets WHERE id=?", (int(cur.lastrowid),)).fetchone()
            return _public_wallet(row)

    def recent_auth_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, ts, username, event_type, ip, detail FROM app_auth_events ORDER BY id DESC LIMIT ?",
                (max(1, min(500, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ==== Per-user Price Range Alerts (BITUNIX_FUTURES / HYPERLIQUID, alert-only) ====

    @staticmethod
    def _public_alert(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        r = dict(row)
        return {
            "id": int(r["id"]),
            "user_id": int(r["user_id"]) if r.get("user_id") is not None else None,
            "exchange": str(r["exchange"]),
            "symbol": str(r["symbol"]),
            "condition": str(r["condition"]),
            "min_price": float(r["min_price"]) if r.get("min_price") is not None else None,
            "max_price": float(r["max_price"]) if r.get("max_price") is not None else None,
            "note": str(r.get("note") or ""),
            "repeat_enabled": bool(r["repeat_enabled"]),
            "cooldown_sec": float(r["cooldown_sec"]),
            "is_active": bool(r["is_active"]),
            "triggered_count": int(r["triggered_count"] or 0),
            "last_triggered_ts": float(r["last_triggered_ts"]) if r.get("last_triggered_ts") else None,
            "last_price": float(r["last_price"]) if r.get("last_price") is not None else None,
            "created_ts": float(r["created_ts"]),
        }

    def create_alert(
        self,
        *,
        user_id: int | None,
        exchange: str,
        symbol: str,
        condition: str = "inside_range",
        min_price: float | None = None,
        max_price: float | None = None,
        note: str = "",
        repeat_enabled: bool = False,
        cooldown_sec: float = 60.0,
    ) -> dict[str, Any]:
        ex = str(exchange or "BITUNIX_FUTURES").strip().upper()
        if ex in ("BITUNIX", "BX", "BITUNIX_PERP"):
            ex = "BITUNIX_FUTURES"
        elif ex in ("HL", "HYPERLIQUID_PERP"):
            ex = "HYPERLIQUID"
        if ex not in ("BITUNIX_FUTURES", "HYPERLIQUID"):
            raise ValueError("exchange must be BITUNIX_FUTURES or HYPERLIQUID")
        sym = str(symbol or "").strip().upper().replace("USDT", "").replace("-PERP", "")
        if not sym or not sym.isalnum() or len(sym) > 12:
            raise ValueError("Invalid symbol")
        cond = str(condition or "inside_range").strip().lower()
        if cond not in ("inside_range", "above", "below"):
            raise ValueError("condition must be inside_range, above, or below")
        lo = float(min_price) if (min_price is not None and str(min_price) != "") else None
        hi = float(max_price) if (max_price is not None and str(max_price) != "") else None
        if cond == "inside_range":
            if lo is None or hi is None or lo <= 0 or hi <= 0:
                raise ValueError("inside_range requires positive min_price and max_price")
            if lo > hi:
                lo, hi = hi, lo
        elif cond == "above":
            if lo is None or lo <= 0:
                raise ValueError("above requires positive min_price (target price)")
            hi = None
        elif cond == "below":
            if hi is None or hi <= 0:
                hi = lo
            if hi is None or hi <= 0:
                raise ValueError("below requires positive max_price (target price)")
            lo = None
        cd = max(5.0, min(86400.0, float(cooldown_sec or 60.0)))
        now = float(self._now())
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO price_alerts (
                     user_id, exchange, symbol, condition, min_price, max_price,
                     note, repeat_enabled, cooldown_sec, is_active, created_ts
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (user_id, ex, sym, cond, lo, hi, str(note or "")[:160], 1 if repeat_enabled else 0, cd, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM price_alerts WHERE id=?", (int(cur.lastrowid),)).fetchone()
            return self._public_alert(row)

    def list_alerts(self, *, user_id: int | None = None, include_all: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if include_all:
                rows = self._conn.execute("SELECT * FROM price_alerts ORDER BY is_active DESC, id DESC").fetchall()
            elif user_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM price_alerts WHERE user_id IS NULL ORDER BY is_active DESC, id DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM price_alerts WHERE user_id=? ORDER BY is_active DESC, id DESC",
                    (int(user_id),),
                ).fetchall()
            return [self._public_alert(r) for r in rows]

    def delete_alert(self, alert_id: int, *, user_id: int | None = None, is_admin: bool = False) -> bool:
        with self._lock:
            if is_admin:
                cur = self._conn.execute("DELETE FROM price_alerts WHERE id=?", (int(alert_id),))
            elif user_id is None:
                cur = self._conn.execute("DELETE FROM price_alerts WHERE id=? AND user_id IS NULL", (int(alert_id),))
            else:
                cur = self._conn.execute(
                    "DELETE FROM price_alerts WHERE id=? AND user_id=?",
                    (int(alert_id), int(user_id)),
                )
            self._conn.commit()
            return bool(cur.rowcount)

    def reset_alert(self, alert_id: int, *, user_id: int | None = None, is_admin: bool = False) -> dict[str, Any] | None:
        with self._lock:
            if is_admin:
                cur = self._conn.execute("UPDATE price_alerts SET is_active=1 WHERE id=?", (int(alert_id),))
            elif user_id is None:
                cur = self._conn.execute("UPDATE price_alerts SET is_active=1 WHERE id=? AND user_id IS NULL", (int(alert_id),))
            else:
                cur = self._conn.execute(
                    "UPDATE price_alerts SET is_active=1 WHERE id=? AND user_id=?",
                    (int(alert_id), int(user_id)),
                )
            self._conn.commit()
            if not cur.rowcount:
                return None
            row = self._conn.execute("SELECT * FROM price_alerts WHERE id=?", (int(alert_id),)).fetchone()
            return self._public_alert(row) if row else None

    def evaluate_alerts(
        self,
        prices: dict[tuple[str, str], float],
        *,
        user_id: int | None = None,
        include_all: bool = False,
    ) -> list[dict[str, Any]]:
        """Evaluate active alerts against real (exchange, symbol) -> price quotes.

        Never fabricates prices; skips any alert whose live exchange price is missing or <= 0.
        """
        now = float(self._now())
        fired: list[dict[str, Any]] = []
        with self._lock:
            if include_all:
                rows = self._conn.execute("SELECT * FROM price_alerts WHERE is_active=1").fetchall()
            elif user_id is None:
                rows = self._conn.execute("SELECT * FROM price_alerts WHERE is_active=1 AND user_id IS NULL").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM price_alerts WHERE is_active=1 AND user_id=?",
                    (int(user_id),),
                ).fetchall()
            for r in rows:
                ex = str(r["exchange"])
                sym = str(r["symbol"]).upper()
                px = prices.get((ex, sym))
                if px is None or float(px) <= 0:
                    continue
                px_f = float(px)
                cond = str(r["condition"])
                lo = float(r["min_price"]) if r["min_price"] is not None else None
                hi = float(r["max_price"]) if r["max_price"] is not None else None
                hit = (
                    (cond == "inside_range" and lo is not None and hi is not None and lo <= px_f <= hi)
                    or (cond == "above" and lo is not None and px_f >= lo)
                    or (cond == "below" and hi is not None and px_f <= hi)
                )
                if not hit:
                    continue
                last_ts = float(r["last_triggered_ts"] or 0.0)
                cd = float(r["cooldown_sec"] or 60.0)
                if last_ts > 0 and (now - last_ts) < cd:
                    continue
                next_active = 1 if bool(r["repeat_enabled"]) else 0
                new_cnt = int(r["triggered_count"] or 0) + 1
                self._conn.execute(
                    """UPDATE price_alerts
                       SET is_active=?, triggered_count=?, last_triggered_ts=?, last_price=?
                       WHERE id=?""",
                    (next_active, new_cnt, now, px_f, int(r["id"])),
                )
                row_u = self._conn.execute("SELECT * FROM price_alerts WHERE id=?", (int(r["id"]),)).fetchone()
                if row_u:
                    fired.append(self._public_alert(row_u))
            if fired:
                self._conn.commit()
        return fired
