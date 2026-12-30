"""SYNTHETIC TEST FIXTURE — TESTS ONLY.

Builds a SQLite database with the documented raw_market schema so that the adapter
can be verified without the real rebuild database. The rows here are invented for
testing and are NEVER market data. Runtime code never imports this module.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

DDL = {
    "raw_books": """CREATE TABLE raw_books (id INTEGER PRIMARY KEY, source TEXT, symbol TEXT,
        contract_symbol TEXT, exchange_ts, recv_ts, best_bid REAL, best_ask REAL,
        bids_json TEXT, asks_json TEXT, levels_truncated INTEGER)""",
    "raw_trades": """CREATE TABLE raw_trades (id INTEGER PRIMARY KEY, source TEXT, symbol TEXT,
        contract_symbol TEXT, exchange_ts, recv_ts, price REAL, size REAL, side TEXT,
        side_raw TEXT, trade_id TEXT)""",
    "raw_quotes": """CREATE TABLE raw_quotes (id INTEGER PRIMARY KEY, source TEXT, symbol TEXT,
        contract_symbol TEXT, exchange_ts, recv_ts, last_price REAL, mark_price REAL,
        index_price REAL, best_bid REAL, best_ask REAL, funding_rate REAL, open_interest REAL)""",
    "raw_context": """CREATE TABLE raw_context (id INTEGER PRIMARY KEY, source TEXT, symbol TEXT,
        contract_symbol TEXT, exchange_ts, recv_ts, mark_price REAL, funding_rate REAL,
        open_interest REAL)""",
    "raw_gaps": """CREATE TABLE raw_gaps (id INTEGER PRIMARY KEY, source TEXT, symbol TEXT,
        kind TEXT, start_ts, end_ts, reason TEXT)""",
}


def build(path: Path, *, drop: tuple[str, ...] = (), **rows: list[dict[str, Any]]) -> Path:
    """Create the fixture DB. ``rows`` maps table name -> list of column dicts."""
    conn = sqlite3.connect(path)
    try:
        for name, ddl in DDL.items():
            if name not in drop:
                conn.execute(ddl)
        for table, items in rows.items():
            for item in items:
                cols = ", ".join(item.keys())
                marks = ", ".join("?" for _ in item)
                conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(item.values()))
        conn.commit()
    finally:
        conn.close()
    return path
