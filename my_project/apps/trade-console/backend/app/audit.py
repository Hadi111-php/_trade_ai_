"""ممیزی append-only با زنجیره‌ی hash. هیچ رویدادی بازنویسی یا حذف نمی‌شود.

هر خط JSONL شامل prev_hash و hash خودش است؛ تغییر هر خط قبلی، verify را خراب می‌کند.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone

from . import config_store

LOG_DIR = os.path.join(config_store.ROOT, "logs")
AUDIT_PATH = os.path.join(LOG_DIR, "audit.jsonl")
GENESIS = "0" * 64
_lock = threading.Lock()


def _digest(prev: str, body: dict) -> str:
    raw = json.dumps({"prev": prev, "body": body}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _last_hash() -> str:
    if not os.path.exists(AUDIT_PATH):
        return GENESIS
    last = GENESIS
    with open(AUDIT_PATH, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                last = json.loads(line)["hash"]
    return last


def append(event: str, data: dict) -> dict:
    os.makedirs(LOG_DIR, exist_ok=True)
    with _lock:
        prev = _last_hash()
        body = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event,
                "mode": "LIVE" if event.startswith("LIVE") else "PAPER", "data": data}
        rec = {"prev_hash": prev, "body": body, "hash": _digest(prev, body)}
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return rec


def read(limit: int = 200) -> list[dict]:
    if not os.path.exists(AUDIT_PATH):
        return []
    with open(AUDIT_PATH, encoding="utf-8") as f:
        recs = [json.loads(x) for x in f if x.strip()]
    return recs[-limit:]


def verify() -> dict:
    if not os.path.exists(AUDIT_PATH):
        return {"ok": True, "count": 0}
    prev = GENESIS
    n = 0
    with open(AUDIT_PATH, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec["prev_hash"] != prev or _digest(prev, rec["body"]) != rec["hash"]:
                return {"ok": False, "count": n, "broken_at_line": i}
            prev = rec["hash"]
            n += 1
    return {"ok": True, "count": n}
