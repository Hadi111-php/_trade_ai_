"""PAL research storage (pal.db). Separate from every source database.

* Raw market data is only read (see bus.py). This module writes ONLY to pal.db.
* Ingest is idempotent: each source row is stored once (UNIQUE source_identifier).
* Each batch is one IMMEDIATE transaction; a failure rolls back and is logged.
* pal_market_events is append-only (triggers block UPDATE and DELETE).
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterable

from .bus import RawMarketBus
from .timeutil import utc_now_iso

BATCH_SIZE = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS pal_algorithms (
    algorithm_id TEXT PRIMARY KEY, name TEXT NOT NULL, purpose TEXT, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_algorithm_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, algorithm_id TEXT NOT NULL, version TEXT NOT NULL,
    code_sha256 TEXT, created_at_utc TEXT NOT NULL, UNIQUE (algorithm_id, version));
CREATE TABLE IF NOT EXISTS pal_parameters (
    param_set_id TEXT PRIMARY KEY, algorithm_id TEXT NOT NULL, version TEXT NOT NULL,
    params_json TEXT NOT NULL, params_sha256 TEXT NOT NULL UNIQUE, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_experiments (
    experiment_id TEXT PRIMARY KEY, algorithm_id TEXT NOT NULL, version TEXT NOT NULL,
    param_set_id TEXT, dataset_manifest_json TEXT, status TEXT NOT NULL, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_market_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    source_identifier TEXT NOT NULL UNIQUE,
    row_key TEXT NOT NULL,
    source TEXT NOT NULL,
    exchange TEXT NOT NULL,
    symbol TEXT,
    contract_symbol TEXT,
    data_type TEXT NOT NULL,
    exchange_ts_utc TEXT,
    received_ts_utc TEXT,
    processed_ts_utc TEXT,
    receive_delay_ms REAL,
    sequence TEXT,
    valid INTEGER NOT NULL,
    fatal_issues_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    missing_fields_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    event_json TEXT NOT NULL,
    ingested_at_utc TEXT NOT NULL,
    ingest_run_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_pal_events_src_type_ts ON pal_market_events (source, data_type, exchange_ts_utc);
CREATE INDEX IF NOT EXISTS ix_pal_events_symbol_ts ON pal_market_events (symbol, exchange_ts_utc);
CREATE TRIGGER IF NOT EXISTS pal_market_events_no_update BEFORE UPDATE ON pal_market_events
BEGIN SELECT RAISE(ABORT, 'pal_market_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS pal_market_events_no_delete BEFORE DELETE ON pal_market_events
BEGIN SELECT RAISE(ABORT, 'pal_market_events is append-only'); END;
CREATE TABLE IF NOT EXISTS pal_brain_snapshots (
    snapshot_id TEXT PRIMARY KEY, event_id TEXT, brain_id TEXT, status TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL, payload_json TEXT);
CREATE TABLE IF NOT EXISTS pal_event_features (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, algorithm_id TEXT NOT NULL,
    version TEXT NOT NULL, features_json TEXT NOT NULL, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_event_classifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, algorithm_id TEXT NOT NULL,
    version TEXT NOT NULL, label TEXT NOT NULL, confidence REAL, evidence_json TEXT,
    limitations_json TEXT, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_validation_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id TEXT, check_name TEXT NOT NULL,
    result TEXT NOT NULL, details_json TEXT, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_data_quality (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ingest_run_id TEXT NOT NULL, source TEXT NOT NULL,
    data_type TEXT NOT NULL, rows_read INTEGER NOT NULL, rows_inserted INTEGER NOT NULL,
    rows_duplicate INTEGER NOT NULL, rows_invalid INTEGER NOT NULL, created_at_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pal_execution_logs (
    run_id TEXT PRIMARY KEY, command TEXT NOT NULL, started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT, status TEXT NOT NULL, details_json TEXT);
CREATE TABLE IF NOT EXISTS pal_error_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, where_at TEXT NOT NULL,
    error TEXT NOT NULL, created_at_utc TEXT NOT NULL);
"""

TABLES = [
    "pal_algorithms", "pal_algorithm_versions", "pal_parameters", "pal_experiments",
    "pal_market_events", "pal_brain_snapshots", "pal_event_features",
    "pal_event_classifications", "pal_validation_results", "pal_data_quality",
    "pal_execution_logs", "pal_error_logs",
]


class StoreError(RuntimeError):
    """Refused operation (e.g. pointing PAL storage at a source database)."""


def connect(db_path: str | Path, forbidden_paths: Iterable[str | Path] = ()) -> sqlite3.Connection:
    target = Path(db_path).resolve()
    for other in forbidden_paths:
        if Path(other).resolve() == target:
            raise StoreError(f"refusing to use a source database as PAL storage: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, isolation_level=None)  # explicit transactions below
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def build_record(ev: dict[str, Any], event_id: str) -> dict[str, Any]:
    """Full JSON record (DATA_SCHEMA template). Algorithm fields stay null until a
    classifier produces them; nothing is filled with guessed values."""
    return {
        "event_id": event_id,
        "event_type": "RAW_MARKET_RECORD",
        "source_identifier": ev["source_identifier"],
        "row_key": ev["row_key"],
        "algorithm_id": None,
        "algorithm_version": None,
        "symbol": ev["symbol"],
        "contract_symbol": ev.get("contract_symbol"),
        "exchange": ev["exchange"],
        "data_type": ev["data_type"],
        "timestamps": ev.get("timestamps"),
        "sequence": ev.get("sequence"),
        "parameters": {},
        "features": {},
        "classification": None,
        "brain_snapshot_id": None,
        "data_quality": ev["data_quality"],
        "experiment_id": None,
        "payload": ev.get("payload"),
    }


def _insert_event(conn: sqlite3.Connection, ev: dict[str, Any], event_id: str, run_id: str) -> None:
    ts = ev.get("timestamps") or {}
    dq = ev["data_quality"]
    record = build_record(ev, event_id)
    conn.execute(
        """INSERT INTO pal_market_events (
            event_id, source_identifier, row_key, source, exchange, symbol, contract_symbol,
            data_type, exchange_ts_utc, received_ts_utc, processed_ts_utc, receive_delay_ms,
            sequence, valid, fatal_issues_json, warnings_json, missing_fields_json,
            payload_json, event_json, ingested_at_utc, ingest_run_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            event_id, ev["source_identifier"], ev["row_key"], ev["source"], ev["exchange"],
            ev["symbol"], ev.get("contract_symbol"), ev["data_type"],
            ts.get("exchange") or ts.get("start"), ts.get("received") or ts.get("end"),
            ts.get("processed"), ts.get("receive_delay_ms"), ev.get("sequence"),
            1 if dq["valid"] else 0,
            json.dumps(dq["fatal_issues"], ensure_ascii=False),
            json.dumps(dq["warnings"], ensure_ascii=False),
            json.dumps(dq["missing_fields"], ensure_ascii=False),
            json.dumps(ev.get("payload"), ensure_ascii=False),
            json.dumps(record, ensure_ascii=False),
            utc_now_iso(), run_id,
        ),
    )


def _flush(conn: sqlite3.Connection, batch: list[dict[str, Any]], run_id: str, stats: dict[str, int]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        next_no = conn.execute("SELECT COALESCE(MAX(id), 0) FROM pal_market_events").fetchone()[0]
        inserted = duplicate = 0
        for ev in batch:
            exists = conn.execute(
                "SELECT 1 FROM pal_market_events WHERE source_identifier = ?", (ev["source_identifier"],)
            ).fetchone()
            if exists:
                duplicate += 1
                continue
            next_no += 1
            _insert_event(conn, ev, f"PAL-{next_no:06d}", run_id)
            inserted += 1
        conn.execute("COMMIT")
        stats["rows_inserted"] += inserted
        stats["rows_duplicate"] += duplicate
    except Exception:
        conn.execute("ROLLBACK")
        raise


def ingest(conn: sqlite3.Connection, bus: RawMarketBus, source: str, category: str,
           *, run_id: str, limit: int | None = None) -> dict[str, Any]:
    stats = {"rows_read": 0, "rows_inserted": 0, "rows_duplicate": 0, "rows_invalid": 0}
    batch: list[dict[str, Any]] = []
    try:
        for ev in bus.iter_events(source, category, limit=limit):
            stats["rows_read"] += 1
            if not ev["data_quality"]["valid"]:
                stats["rows_invalid"] += 1
            batch.append(ev)
            if len(batch) >= BATCH_SIZE:
                _flush(conn, batch, run_id, stats)
                batch = []
        if batch:
            _flush(conn, batch, run_id, stats)
    except Exception as exc:
        conn.execute(
            "INSERT INTO pal_error_logs (run_id, where_at, error, created_at_utc) VALUES (?,?,?,?)",
            (run_id, f"ingest:{source}/{category}", f"{type(exc).__name__}: {exc}", utc_now_iso()),
        )
        raise
    conn.execute(
        """INSERT INTO pal_data_quality (ingest_run_id, source, data_type, rows_read, rows_inserted,
           rows_duplicate, rows_invalid, created_at_utc) VALUES (?,?,?,?,?,?,?,?)""",
        (run_id, source, category, stats["rows_read"], stats["rows_inserted"],
         stats["rows_duplicate"], stats["rows_invalid"], utc_now_iso()),
    )
    return stats


def new_run_id() -> str:
    return "RUN-" + uuid.uuid4().hex[:12]


def start_run(conn: sqlite3.Connection, run_id: str, command: str) -> None:
    conn.execute(
        "INSERT INTO pal_execution_logs (run_id, command, started_at_utc, status) VALUES (?,?,?, 'RUNNING')",
        (run_id, command, utc_now_iso()),
    )


def finish_run(conn: sqlite3.Connection, run_id: str, status: str, details: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE pal_execution_logs SET finished_at_utc = ?, status = ?, details_json = ? WHERE run_id = ?",
        (utc_now_iso(), status, json.dumps(details, ensure_ascii=False), run_id),
    )


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT source, data_type, COUNT(*) AS n, SUM(valid = 0) AS invalid "
        "FROM pal_market_events GROUP BY source, data_type ORDER BY source, data_type"
    ).fetchall()
    return {
        "tables": {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES},
        "market_events": [dict(r) for r in rows],
    }
