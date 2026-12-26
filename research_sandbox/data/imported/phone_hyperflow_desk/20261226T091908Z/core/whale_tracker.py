"""Hyperliquid public whale/sub-wallet tracking for Brain_V2.

Tracks per-address position deltas from the public ``clearinghouseState``
info endpoint (no authentication) and converts them into a signed flow score
per symbol in ``[-1, 1]``: **positive = net selling** (shorts building / longs
reducing), negative = net buying.

This is the integration point the Brain_V2 design calls for: the score feeds
the SUSPICION -> ARMED trigger (whale flow confirms the flow criterion) and
acts as a REVERSAL_CONFIRMED veto when a tracked whale flows against the
candidate side. Data source: Hyperliquid only.

The tracker is fully optional: with ``v2_whale_enabled`` off (default) or an
empty address list, Brain_V2 simply sees ``None`` and stays neutral. The
operator supplies the address list (``v2_whale_addresses``, JSON array) — a
"top wallets" ranking is not published by Hyperliquid, so the list is an
explicit input, not something this module invents.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any

DEFAULT_INFO_URL = "https://api.hyperliquid.xyz/info"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if result == result and result not in (float("inf"), float("-inf")) else default


class HyperliquidWhaleTracker:
    """Polls public position snapshots and derives per-symbol whale flow."""

    def __init__(
        self,
        addresses: list[str],
        info_url: str = DEFAULT_INFO_URL,
        timeout: float = 10.0,
        poll_interval: float = 30.0,
    ) -> None:
        self.addresses = [str(address).strip() for address in addresses if str(address).strip()]
        self.info_url = str(info_url)
        self.timeout = float(timeout)
        self.poll_interval = float(poll_interval)
        self._lock = threading.RLock()
        self._positions: dict[tuple[str, str], float] = {}
        self._flow: dict[str, float] = {}
        self._last_refresh = 0.0
        self.last_error = ""
        self.last_refresh_at: float | None = None

    def _post(self, payload: dict[str, Any]) -> Any:
        request = urllib.request.Request(
            self.info_url,
            data=json.dumps(payload).encode("utf-8"),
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
    def _parse_positions(response: Any) -> dict[str, float]:
        """Map coin -> signed position size from a clearinghouseState reply."""
        positions: dict[str, float] = {}
        entries = response.get("assetPositions") if isinstance(response, dict) else None
        if not isinstance(entries, list):
            return positions
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            position = entry.get("position")
            if not isinstance(position, dict):
                continue
            coin = str(position.get("coin", "")).upper()
            if not coin:
                continue
            positions[coin] = _safe_float(position.get("szi"), 0.0)
        return positions

    def refresh(self, now: float | None = None) -> None:
        """Pull fresh position snapshots and fold the deltas into flow scores."""
        now = float(time.time() if now is None else now)
        if not self.addresses:
            return
        deltas: dict[str, float] = {}
        weights: dict[str, float] = {}
        errors: list[str] = []
        for address in self.addresses:
            try:
                response = self._post({"type": "clearinghouseState", "user": address})
                current = self._parse_positions(response)
            except Exception as exc:  # network/parse failures stay neutral
                errors.append(f"{address[:10]}…: {type(exc).__name__}")
                continue
            with self._lock:
                for coin, size in current.items():
                    previous = self._positions.get((address, coin))
                    self._positions[(address, coin)] = size
                    if previous is None:
                        continue
                    delta = size - previous
                    # szi delta > 0 is buying; flow convention is sell-positive.
                    deltas[coin] = deltas.get(coin, 0.0) - delta
                    weights[coin] = weights.get(coin, 0.0) + max(abs(size), abs(previous))
        with self._lock:
            self._flow = {
                coin: max(-1.0, min(1.0, value / max(weights.get(coin, 0.0), 1e-9)))
                for coin, value in deltas.items()
            }
            self._last_refresh = now
            self.last_refresh_at = now
            self.last_error = "; ".join(errors)[:500]

    def flow_score(self, symbol: str, now: float | None = None) -> float | None:
        """Signed whale flow for ``symbol``; ``None`` when no data exists."""
        symbol = str(symbol).upper()
        now = float(time.time() if now is None else now)
        with self._lock:
            stale = now - self._last_refresh >= self.poll_interval
            has_data = symbol in self._flow
        if stale:
            self.refresh(now)
        with self._lock:
            if symbol in self._flow:
                return float(self._flow[symbol])
        return None if not has_data else None


def parse_address_list(raw: Any) -> list[str]:
    """Normalize the ``v2_whale_addresses`` setting into a clean address list."""
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            items = list(json.loads(text))
        except ValueError:
            return []
    else:
        return []
    cleaned: list[str] = []
    for item in items[:50]:
        address = str(item).strip()
        if 4 <= len(address) <= 64 and address not in cleaned:
            cleaned.append(address)
    return cleaned
