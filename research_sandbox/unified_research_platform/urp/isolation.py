"""Isolation guards: platform writes only under RUNTIME_ROOT and never under protected roots.

Read-only access to external SQLite uses the SQLite URI mode=ro, so it cannot write or create -wal files.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from .config import PROTECTED_ROOTS, RUNTIME_ROOT


class IsolationError(RuntimeError):
    """A write or access was refused by the isolation policy."""


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def assert_platform_write(path) -> Path:
    p = Path(path).expanduser().resolve()
    for root in PROTECTED_ROOTS:
        if _under(p, root):
            raise IsolationError(f"write refused: {p} is under protected root {root}")
    if not _under(p, RUNTIME_ROOT):
        raise IsolationError(f"write refused: {p} is outside the platform runtime {RUNTIME_ROOT}")
    return p


def readonly_connect(path) -> sqlite3.Connection:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"database not found: {p}")
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
