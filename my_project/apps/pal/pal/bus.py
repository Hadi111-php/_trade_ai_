"""Read-only adapter for the rebuilt raw market SQLite database.

Guarantees:
* The database is opened with ``mode=ro`` and ``PRAGMA query_only``. Nothing is written.
* A missing file raises SourceNotFound; a missing table/column raises UnavailableError.
  Nothing is fabricated or defaulted (a NULL stays None and is listed as missing).
* Invalid rows are yielded with ``data_quality.valid=False``; they are never dropped.
* Each category maps to one table; the ``source`` column separates hyperliquid/bitunix.
"""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .timeutil import normalize_ts, to_iso_utc, utc_now_iso

TABLES = {
    "books": "raw_books",
    "trades": "raw_trades",
    "quotes": "raw_quotes",
    "context": "raw_context",
    "gaps": "raw_gaps",
}
CATEGORY_FIELDS = {
    "books": ["best_bid", "best_ask", "bids_json", "asks_json", "levels_truncated"],
    "trades": ["price", "size", "side", "side_raw", "trade_id"],
    "quotes": ["last_price", "mark_price", "index_price", "best_bid", "best_ask",
               "funding_rate", "open_interest"],
    "context": ["mark_price", "funding_rate", "open_interest"],
    "gaps": ["kind", "reason"],
}
SOURCE_CATEGORIES = {
    "hyperliquid": ("books", "trades", "context"),
    "bitunix": ("books", "trades", "quotes"),
}
# Spec data items that the rebuild schema cannot provide (reported, never filled).
NOT_IN_SCHEMA = {
    "hyperliquid": ["all_mids", "candles", "book_update_sequence"],
    "bitunix": ["candles", "book_update_sequence"],
}
# Spec data item -> "category.field" (None = not in schema).
SPEC_MAP = {
    "hyperliquid": {
        "trades": "trades.price", "best_bid_ask": "books.best_bid",
        "order_book": "books.bids_json", "all_mids": None,
        "open_interest": "context.open_interest", "funding": "context.funding_rate",
        "candles": None,
    },
    "bitunix": {
        "public_trades": "trades.price", "best_bid_ask": "books.best_bid",
        "order_book": "books.bids_json", "mark_price": "quotes.mark_price",
        "index_price": "quotes.index_price", "funding": "quotes.funding_rate",
        "open_interest": "quotes.open_interest",
    },
}
# Issues that make a row unusable for research (kept in output, flagged invalid).
FATAL_ISSUES = {
    "EXCHANGE_TS_INVALID", "RECV_TS_INVALID", "INVALID_PRICE", "INVALID_SIZE",
    "INVALID_SIDE", "BAD_BOOK_JSON", "EMPTY_BOOK_SIDE", "CROSSED_BOOK",
    "START_TS_INVALID", "END_TS_INVALID", "INVALID_GAP_RANGE", "DUPLICATE_TRADE_ID",
}
# Note: trade_id memory grows with the number of trades read in one run (bounded by --limit).


class SourceNotFound(FileNotFoundError):
    """The configured raw market database does not exist."""


class UnavailableError(LookupError):
    """A requested category/table/column is not in the database."""


def _common_columns(category: str) -> tuple[str, ...]:
    if category == "gaps":
        return ("id", "source", "symbol")
    return ("id", "source", "symbol", "contract_symbol")


def _timestamp_columns(category: str) -> tuple[str, ...]:
    return ("start_ts", "end_ts") if category == "gaps" else ("exchange_ts", "recv_ts")


def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    p = Path(db_path).resolve()
    if not p.is_file():
        raise SourceNotFound(f"raw market database not found: {p}")
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _has_rows(conn: sqlite3.Connection, table: str, source: str) -> bool:
    return conn.execute(f"SELECT 1 FROM {table} WHERE source = ? LIMIT 1", (source,)).fetchone() is not None


def _has_non_null(conn: sqlite3.Connection, table: str, column: str, source: str) -> bool:
    return conn.execute(
        f"SELECT 1 FROM {table} WHERE source = ? AND {column} IS NOT NULL LIMIT 1", (source,)
    ).fetchone() is not None


def capability_report(conn: sqlite3.Connection, source: str) -> dict[str, Any]:
    """Describe which spec data items this database can actually provide for a source."""
    if source not in SOURCE_CATEGORIES:
        raise ValueError(f"unsupported source: {source}")
    categories: dict[str, Any] = {}
    for cat in SOURCE_CATEGORIES[source] + ("gaps",):
        table = TABLES[cat]
        if not _table_exists(conn, table):
            categories[cat] = {"table": table, "status": "UNAVAILABLE", "reason": "table missing"}
            continue
        cols = _columns(conn, table)
        required = list(_common_columns(cat)) + list(_timestamp_columns(cat)) + CATEGORY_FIELDS[cat]
        missing_cols = [c for c in required if c not in cols]
        if missing_cols:
            categories[cat] = {"table": table, "status": "SCHEMA_MISMATCH", "missing_columns": missing_cols}
            continue
        has_rows = _has_rows(conn, table, source)
        fields: dict[str, str] = {}
        for f in CATEGORY_FIELDS[cat]:
            if not has_rows:
                fields[f] = "NO_ROWS"
            elif _has_non_null(conn, table, f, source):
                fields[f] = "AVAILABLE"
            else:
                fields[f] = "EMPTY"
        categories[cat] = {"table": table, "status": "OK" if has_rows else "NO_ROWS", "fields": fields}

    spec_map: dict[str, str] = {}
    for item, ref in SPEC_MAP[source].items():
        if ref is None:
            spec_map[item] = "UNAVAILABLE (not in schema)"
            continue
        cat, field_name = ref.split(".")
        info = categories.get(cat, {})
        spec_map[item] = info.get("fields", {}).get(field_name, "UNAVAILABLE (" + info.get("status", "?") + ")")
    return {
        "source": source,
        "categories": categories,
        "spec_items": spec_map,
        "not_in_schema": NOT_IN_SCHEMA[source],
    }


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _levels(raw: Any) -> list[list[float]] | None:
    """Parse a JSON list of [price, size] pairs; None when malformed."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    out: list[list[float]] = []
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            return None
        p, s = _num(item[0]), _num(item[1])
        if p is None or s is None:
            return None
        out.append([p, s])
    return out


@dataclass
class _StreamState:
    # per symbol: trade ids are only unique within one market, not across markets
    last_exchange: dict[str, datetime] = field(default_factory=dict)
    seen_trades: dict[tuple, Any] = field(default_factory=dict)


class RawMarketBus:
    """Read-only event stream over the rebuilt raw market database."""

    def __init__(self, db_path: str | Path, *, max_receive_delay_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.max_receive_delay_ms = max_receive_delay_ms

    def capabilities(self, source: str) -> dict[str, Any]:
        with closing(open_readonly(self.db_path)) as conn:
            return capability_report(conn, source)

    def iter_events(self, source: str, category: str, limit: int | None = None) -> Iterator[dict[str, Any]]:
        if source not in SOURCE_CATEGORIES:
            raise ValueError(f"unsupported source: {source}")
        if category not in SOURCE_CATEGORIES[source] + ("gaps",):
            raise UnavailableError(f"{category} is not a category of {source}")
        table = TABLES[category]
        conn = open_readonly(self.db_path)
        try:
            if not _table_exists(conn, table):
                raise UnavailableError(f"table {table} is missing")
            cols = _columns(conn, table)
            required = list(_common_columns(category)) + list(_timestamp_columns(category)) + CATEGORY_FIELDS[category]
            missing = [c for c in required if c not in cols]
            if missing:
                raise UnavailableError(f"{table} is missing columns: {missing}")
            sql = f"SELECT * FROM {table} WHERE source = ? ORDER BY id"
            params: tuple[Any, ...] = (source,)
            if limit is not None:
                sql += " LIMIT ?"
                params = (source, int(limit))
            state = _StreamState()
            for row in conn.execute(sql, params):
                if category == "gaps":
                    yield self._normalize_gap(table, row)
                else:
                    yield self._normalize(category, table, row, state)
        finally:
            conn.close()

    # ----- normalization -------------------------------------------------

    def _envelope(self, category: str, table: str, row: sqlite3.Row, fatal: list[str],
                  warnings: list[str], missing: list[str], **extra: Any) -> dict[str, Any]:
        event: dict[str, Any] = {
            "row_key": f"{table}:{row['id']}",
            "source": row["source"],
            "exchange": str(row["source"]).upper(),
            "symbol": row["symbol"],
            "data_type": category,
            "source_identifier": f"{row['source']}/{table}/{row['id']}",
        }
        if "contract_symbol" in row.keys():
            event["contract_symbol"] = row["contract_symbol"]
        event.update(extra)
        event["data_quality"] = {
            "valid": not fatal,
            "fatal_issues": fatal,
            "warnings": warnings,
            "missing_fields": missing,
            "timestamp_uncertainty_ms": None,
            "uncertainty_note": "not provided by the source; receive delay is reported separately",
        }
        return event

    def _normalize(self, category: str, table: str, row: sqlite3.Row, state: _StreamState) -> dict[str, Any]:
        fatal: list[str] = []
        warnings: list[str] = []
        missing: list[str] = []

        ex_dt, ex_unit, ex_err = normalize_ts(row["exchange_ts"])
        rv_dt, rv_unit, rv_err = normalize_ts(row["recv_ts"])
        if ex_err == "NULL":
            # Source gave no exchange time (e.g. Hyperliquid metaAndAssetCtxs). Explicit, not fatal.
            missing.append("exchange_ts")
            warnings.append("EXCHANGE_TS_UNAVAILABLE")
        elif ex_err:
            fatal.append("EXCHANGE_TS_INVALID")
        if rv_err:
            fatal.append("RECV_TS_INVALID")
            if rv_err == "NULL":
                missing.append("recv_ts")

        delay: float | None = None
        if ex_dt and rv_dt:
            delay = round((rv_dt - ex_dt).total_seconds() * 1000.0, 3)
            if delay < 0:
                warnings.append("RECV_BEFORE_EXCHANGE")
            elif delay > self.max_receive_delay_ms:
                warnings.append("HIGH_RECEIVE_DELAY")
        if ex_dt:
            sym = row["symbol"]
            prev = state.last_exchange.get(sym)
            if prev is not None and ex_dt < prev:
                warnings.append("OUT_OF_ORDER")
            state.last_exchange[sym] = ex_dt if prev is None else max(ex_dt, prev)

        sequence: str | None = None
        payload: dict[str, Any]
        if category == "trades":
            payload, sequence = self._trade(row, fatal, warnings, missing, state)
        elif category == "books":
            payload = self._book(row, fatal, warnings, missing)
        elif category == "quotes":
            payload = self._numeric(row, ["last_price", "mark_price", "index_price", "best_bid",
                                          "best_ask", "funding_rate", "open_interest"], missing)
            self._check_cross(payload, fatal)
        else:  # context
            payload = self._numeric(row, ["mark_price", "funding_rate", "open_interest"], missing)

        event_time_source = "exchange" if ex_dt else ("received" if rv_dt else None)
        return self._envelope(
            category, table, row, fatal, warnings, missing,
            timestamps={
                "event_time_source": event_time_source,
                "exchange": to_iso_utc(ex_dt) if ex_dt else None,
                "exchange_raw": row["exchange_ts"],
                "exchange_unit": ex_unit,
                "received": to_iso_utc(rv_dt) if rv_dt else None,
                "received_raw": row["recv_ts"],
                "received_unit": rv_unit,
                "receive_delay_ms": delay,
                "processed": utc_now_iso(),
            },
            sequence=sequence,
            payload=payload,
        )

    def _trade(self, row: sqlite3.Row, fatal: list[str], warnings: list[str], missing: list[str],
               state: _StreamState) -> tuple[dict[str, Any], str | None]:
        price = _num(row["price"])
        size = _num(row["size"])
        if row["price"] is None:
            missing.append("price")
        elif price is None or price <= 0:
            fatal.append("INVALID_PRICE")
        if row["size"] is None:
            missing.append("size")
        elif size is None or size <= 0:
            fatal.append("INVALID_SIZE")
        side = row["side"]
        if side is None:
            missing.append("side")
        elif side not in ("BUY", "SELL"):
            fatal.append("INVALID_SIDE")

        raw_id = None if row["trade_id"] is None else str(row["trade_id"])
        if raw_id is None:
            missing.append("trade_id")
        fingerprint = (row["exchange_ts"], row["price"], row["size"], row["side"])
        symbol = str(row["symbol"])
        payload: dict[str, Any] = {"price": price, "size": size, "side": side, "side_raw": row["side_raw"],
                                   "trade_id": raw_id}

        if row["source"] == "hyperliquid":
            # Hyperliquid trade_id is the transaction hash; several fills share it.
            # It is NOT a sequence number. A duplicate is an exact replay of the full fill.
            payload["tx_hash"] = raw_id
            sequence = None
            if raw_id is not None:
                key = ("fill", symbol, raw_id, fingerprint)
                if key in state.seen_trades:
                    fatal.append("DUPLICATE_TRADE_ID")
                else:
                    state.seen_trades[key] = True
            return payload, sequence

        # Other sources: trade_id assumed unique per symbol; same id + different content is flagged.
        sequence = raw_id
        if raw_id is not None:
            key = ("id", symbol, raw_id)
            if key in state.seen_trades:
                if state.seen_trades[key] == fingerprint:
                    fatal.append("DUPLICATE_TRADE_ID")
                else:
                    warnings.append("TRADE_ID_REUSED")
            else:
                state.seen_trades[key] = fingerprint
        return payload, sequence

    def _book(self, row: sqlite3.Row, fatal: list[str], warnings: list[str],
              missing: list[str]) -> dict[str, Any]:
        bids = asks = None
        for name, raw in (("bids_json", row["bids_json"]), ("asks_json", row["asks_json"])):
            if raw is None:
                missing.append(name)
                continue
            levels = _levels(raw)
            if levels is None:
                fatal.append("BAD_BOOK_JSON")
            elif not levels:
                fatal.append("EMPTY_BOOK_SIDE")
            if name == "bids_json":
                bids = levels
            else:
                asks = levels
        bb = _num(row["best_bid"])
        ba = _num(row["best_ask"])
        if row["best_bid"] is None:
            missing.append("best_bid")
        if row["best_ask"] is None:
            missing.append("best_ask")
        if bb is not None and ba is not None and bb >= ba:
            fatal.append("CROSSED_BOOK")
        truncated = None if row["levels_truncated"] is None else bool(row["levels_truncated"])
        if truncated:
            warnings.append("LEVELS_TRUNCATED")
        return {"best_bid": bb, "best_ask": ba, "bids": bids, "asks": asks,
                "levels_truncated": truncated}

    def _numeric(self, row: sqlite3.Row, names: list[str], missing: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in names:
            if name not in row.keys():
                continue
            if row[name] is None:
                missing.append(name)
                out[name] = None  # explicit NULL, never replaced by 0
            else:
                out[name] = _num(row[name])
        return out

    def _check_cross(self, payload: dict[str, Any], fatal: list[str]) -> None:
        bb, ba = payload.get("best_bid"), payload.get("best_ask")
        if bb is not None and ba is not None and bb >= ba:
            fatal.append("CROSSED_BOOK")

    def _normalize_gap(self, table: str, row: sqlite3.Row) -> dict[str, Any]:
        fatal: list[str] = []
        warnings: list[str] = []
        missing: list[str] = []
        s_dt, s_unit, s_err = normalize_ts(row["start_ts"])
        e_dt, e_unit, e_err = normalize_ts(row["end_ts"])
        if s_err:
            fatal.append("START_TS_INVALID")
            if s_err == "NULL":
                missing.append("start_ts")
        if e_err:
            fatal.append("END_TS_INVALID")
            if e_err == "NULL":
                missing.append("end_ts")
        duration = None
        if s_dt and e_dt:
            if e_dt < s_dt:
                fatal.append("INVALID_GAP_RANGE")
            else:
                duration = round((e_dt - s_dt).total_seconds() * 1000.0, 3)
        return self._envelope(
            "gaps", table, row, fatal, warnings, missing,
            timestamps={
                "start": to_iso_utc(s_dt) if s_dt else None,
                "start_raw": row["start_ts"],
                "start_unit": s_unit,
                "end": to_iso_utc(e_dt) if e_dt else None,
                "end_raw": row["end_ts"],
                "end_unit": e_unit,
                "processed": utc_now_iso(),
            },
            sequence=None,
            payload={"kind": row["kind"], "reason": row["reason"], "duration_ms": duration},
        )
