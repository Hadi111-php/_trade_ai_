"""Per-venue alert dispatcher (dashboard queue + optional Telegram env hook).

Zero external dependencies. Keeps a bounded in-memory ring buffer of alert
events tagged with ``venue`` (``"bitunix"`` or ``"hyperliquid"``) so the
browser dashboard plays a Web Audio API beep and shows a notification only when
that venue's toggle (``alert_sound_bitunix`` / ``alert_sound_hyperliquid``) is
enabled (both default OFF).

Telegram credentials (``TELEGRAM_BOT_TOKEN`` and ``TELEGRAM_CHAT_ID``) are read
ONLY from environment variables and are NEVER written to SQLite, JSON, logs, or
HTTP responses.
"""
from __future__ import annotations

import collections
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable


class AlertDispatcher:
    def __init__(
        self,
        get_setting: Callable[[str, Any], Any] | None = None,
        *,
        maxlen: int = 100,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._get_setting = get_setting
        self._now = now_fn
        self._lock = threading.Lock()
        self._events: collections.deque[dict[str, Any]] = collections.deque(maxlen=maxlen)
        self._seq = 0

    def _venue_enabled(self, venue: str) -> bool:
        if self._get_setting is None:
            return False
        key = "alert_sound_bitunix" if venue == "bitunix" else "alert_sound_hyperliquid"
        try:
            return bool(int(self._get_setting(key, 0) or 0))
        except (TypeError, ValueError):
            return False

    def emit(
        self,
        venue: str,
        kind: str,
        title: str,
        message: str,
        *,
        symbol: str = "",
        extra: dict[str, Any] | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        v = str(venue or "").strip().lower()
        if v not in ("bitunix", "hyperliquid"):
            return None
        if not force and not self._venue_enabled(v):
            return None
        with self._lock:
            self._seq += 1
            ev = {
                "id": self._seq,
                "ts": round(float(self._now()), 3),
                "venue": v,
                "kind": str(kind or "INFO").upper(),
                "symbol": str(symbol or "").upper(),
                "title": str(title or ""),
                "message": str(message or ""),
                "extra": dict(extra or {}),
            }
            self._events.append(ev)
        self._send_telegram_async(ev)
        return ev

    def since(self, last_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._events if int(e["id"]) > int(last_id)]

    def telegram_configured(self) -> bool:
        return bool(
            os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            and os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        )

    def _send_telegram_async(self, ev: dict[str, Any]) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            return
        text = f"[{ev['venue'].upper()} · {ev['kind']}] {ev['title']}\n{ev['message']}"
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        body = json.dumps({"chat_id": chat_id, "text": text[:3800]}).encode("utf-8")

        def _post() -> None:
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=5.0):
                    pass
            except (urllib.error.URLError, TimeoutError, OSError):
                pass

        threading.Thread(target=_post, name="alert-telegram", daemon=True).start()
