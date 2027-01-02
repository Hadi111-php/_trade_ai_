"""Append-only experiment registry, one SQLite file per project namespace.

Rows are never updated or deleted (SQLite triggers enforce this). Negative and weak results are kept.
Experiment IDs are content hashes, so re-running an identical experiment returns the existing row.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from typing import Any

from .config import PROJECTS, RUNTIME_ROOT
from .isolation import assert_platform_write

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    params_json TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    content_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS experiments_no_update BEFORE UPDATE ON experiments
BEGIN SELECT RAISE(ABORT, 'append-only registry: update refused'); END;
CREATE TRIGGER IF NOT EXISTS experiments_no_delete BEFORE DELETE ON experiments
BEGIN SELECT RAISE(ABORT, 'append-only registry: delete refused'); END;
"""

STATUSES = ("OK", "NEGATIVE", "INCONCLUSIVE", "ERROR")


class Registry:
    def __init__(self, project: str, root=None) -> None:
        if project not in PROJECTS:
            raise ValueError(f"unknown project {project!r}")
        self.project = project
        base = RUNTIME_ROOT if root is None else root
        self.path = assert_platform_write(base / project / "registry.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def add(self, kind: str, name: str, params: dict[str, Any], inputs: dict[str, Any],
            status: str, result: dict[str, Any]) -> str:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        body = {"project": self.project, "kind": kind, "name": name, "params": params,
                "inputs": inputs, "status": status, "result": result}
        canon = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        exp_id = "EXP-" + digest[:16]
        existing = self._conn.execute("SELECT id FROM experiments WHERE id = ?", (exp_id,)).fetchone()
        if existing:
            return exp_id
        created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._conn.execute(
            "INSERT INTO experiments (id, project, kind, name, created_utc, params_json, inputs_json, "
            "status, result_json, content_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (exp_id, self.project, kind, name, created,
             json.dumps(params, sort_keys=True, default=str),
             json.dumps(inputs, sort_keys=True, default=str),
             status, json.dumps(result, sort_keys=True, default=str), digest),
        )
        self._conn.commit()
        return exp_id

    def list(self, limit: int = 200) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            "SELECT id, kind, name, created_utc, params_json, inputs_json, status, result_json, content_sha256 "
            "FROM experiments ORDER BY created_utc DESC, id LIMIT ?", (limit,))
        out = []
        for row in cur.fetchall():
            out.append({"id": row[0], "kind": row[1], "name": row[2], "created_utc": row[3],
                        "params": json.loads(row[4]), "inputs": json.loads(row[5]),
                        "status": row[6], "result": json.loads(row[7]), "content_sha256": row[8]})
        return out

    def count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]
