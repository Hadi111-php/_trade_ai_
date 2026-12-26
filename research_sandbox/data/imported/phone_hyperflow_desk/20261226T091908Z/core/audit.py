"""Append-only JSON Lines audit trail for live market and trading evaluation."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any


class AuditLog:
    """Persist complete structured events without rotating or discarding history.

    Each line is a standalone JSON object. Writes are serialized across the
    market worker and HTTP threads and flushed immediately. Critical actions
    (signals, trades, model updates and shutdown) are fsynced as well.
    """

    DURABLE_EVENTS = {
        "runtime_start", "runtime_stop", "connection_status", "signal",
        "training_sample_resolved", "trade_opened", "trade_closed",
        "trade_entry_blocked", "market_risk", "market_risk_cleared",
        "auto_setting", "pattern_block", "live_lock_attempt", "api_error", "data_export", "audit_download",
        "full_backup", "prediction_generated", "prediction_qualified",
        "entry_rejected", "meta_observation_recorded",
        "paper_opening_attempted", "paper_opened", "paper_opening_skipped",
    }

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def bind_instance_mode(self, mode: str) -> None:
        """Bind an audit file to one installation mode using an atomic sidecar."""
        selected = str(mode).strip().upper()
        if selected not in {"PAPER", "LIVE"}:
            raise ValueError("audit instance mode must be PAPER or LIVE")
        marker = self.path.with_name(self.path.name + ".instance-mode")
        with self._lock:
            if marker.exists():
                existing = marker.read_text(encoding="utf-8").strip().upper()
                if existing != selected:
                    raise ValueError(
                        f"Audit file is already bound to {existing}; "
                        "PAPER and LIVE require separate HYPERFLOW_AUDIT files"
                    )
                return
            if selected == "LIVE" and self.path.is_file() and self.path.stat().st_size:
                raise ValueError(
                    "Refusing to bind a non-empty unmarked audit file to LIVE; "
                    "choose a new LIVE audit path"
                )
            try:
                with marker.open("x", encoding="utf-8") as handle:
                    handle.write(selected + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            except FileExistsError:
                existing = marker.read_text(encoding="utf-8").strip().upper()
                if existing != selected:
                    raise ValueError(
                        f"Audit file is already bound to {existing}; "
                        "PAPER and LIVE require separate HYPERFLOW_AUDIT files"
                    ) from None

    def write(self, event: str, payload: Any, ts: float | None = None) -> dict[str, Any]:
        record = {
            "ts": float(time.time() if ts is None else ts),
            "event": str(event),
            "payload": payload,
        }
        line = json.dumps(
            record,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ) + "\n"
        durable = event in self.DURABLE_EVENTS
        with self._lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line)
                handle.flush()
                if durable:
                    os.fsync(handle.fileno())
        return record

    def tail(self, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 10_000))
        if not self.path.is_file():
            return []
        events: deque[dict[str, Any]] = deque(maxlen=limit)
        with self._lock:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict):
                        events.append(item)
        return list(events)

    def read_all_bytes(self) -> bytes:
        """Read the complete append-only file for a full audit download."""
        with self._lock:
            return self.path.read_bytes() if self.path.is_file() else b""
