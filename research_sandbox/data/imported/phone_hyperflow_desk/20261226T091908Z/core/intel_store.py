"""SQLite storage for Brain_C (Bitunix market intelligence).

Implements the mission's suggested tables plus small helper tables. Every
record carries timestamp, symbol, source and data-quality. Duplicates are
prevented with UNIQUE indexes and INSERT OR IGNORE. This store is fully
separate from the trading database: Brain_C is observation-only and never
touches orders, positions or Brain_V1/Brain_V2 state.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


def _dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


class IntelStore:
    """Append-only intelligence store (Bitunix observation + cross-exchange)."""

    def __init__(self, path: str | Path = "data/brain_c_intel.sqlite3") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, timeout=10.0, check_same_thread=False, isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._create_schema()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS symbol_map (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                base TEXT NOT NULL,
                bitunix_symbol TEXT NOT NULL,
                hyperliquid_symbol TEXT NOT NULL,
                quote TEXT NOT NULL DEFAULT 'USDT',
                status TEXT NOT NULL DEFAULT 'UNVERIFIED',
                specs_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(base, bitunix_symbol, hyperliquid_symbol)
            );

            CREATE TABLE IF NOT EXISTS bitunix_ticks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                exchange_event_ts REAL,
                local_receive_ts REAL NOT NULL,
                last_price REAL, mark_price REAL, index_price REAL,
                best_bid REAL, best_ask REAL, spread REAL, spread_pct REAL,
                open_24h REAL, high_24h REAL, low_24h REAL,
                quote_vol_24h REAL, base_vol_24h REAL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(symbol, source, local_receive_ts)
            );
            CREATE INDEX IF NOT EXISTS idx_bitunix_ticks_sym_ts ON bitunix_ticks(symbol, ts);

            CREATE TABLE IF NOT EXISTS bitunix_orderbook (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                bid_depth REAL, ask_depth REAL, imbalance REAL,
                mid REAL, spread REAL,
                bid_wall_price REAL, ask_wall_price REAL,
                bid_wall_size REAL, ask_wall_size REAL,
                wall_delta_json TEXT NOT NULL DEFAULT '{}',
                spoof_like_score REAL NOT NULL DEFAULT 0,
                spoof_components_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(symbol, source, ts)
            );

            CREATE TABLE IF NOT EXISTS bitunix_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                exchange_event_ts REAL,
                local_receive_ts REAL NOT NULL,
                price REAL NOT NULL,
                size REAL NOT NULL,
                side TEXT,
                trade_id TEXT,
                UNIQUE(symbol, source, trade_id, local_receive_ts)
            );
            CREATE INDEX IF NOT EXISTS idx_bitunix_trades_sym_ts ON bitunix_trades(symbol, ts);

            CREATE TABLE IF NOT EXISTS bitunix_features (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                timeframe TEXT NOT NULL DEFAULT '1m',
                features_json TEXT NOT NULL,
                UNIQUE(symbol, source, timeframe, ts)
            );

            CREATE TABLE IF NOT EXISTS market_regimes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                timeframe TEXT NOT NULL DEFAULT 'mixed',
                regime TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0,
                reasons_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(symbol, source, timeframe, ts)
            );

            CREATE TABLE IF NOT EXISTS cross_exchange_basis (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'BITUNIX+HYPERLIQUID',
                quality TEXT NOT NULL DEFAULT 'VALID',
                bitunix_mid REAL, hyperliquid_mid REAL,
                bitunix_mark REAL, hyperliquid_mark REAL,
                basis_pct REAL, mark_basis_pct REAL,
                bitunix_ts REAL, hyperliquid_ts REAL,
                synchronized INTEGER NOT NULL DEFAULT 0,
                imbalance_bitunix REAL, imbalance_hyperliquid REAL,
                funding_bitunix_pct REAL, funding_hyperliquid_pct REAL,
                UNIQUE(symbol, ts)
            );

            CREATE TABLE IF NOT EXISTS confirmation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                signal_id TEXT NOT NULL,
                signal_brain TEXT,
                signal_side TEXT,
                signal_created_ts REAL,
                exchange_event_ts REAL,
                local_receive_ts REAL,
                confirmation_ts REAL,
                delay_ms REAL,
                status TEXT NOT NULL,
                score REAL NOT NULL DEFAULT 0,
                criteria_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(signal_id, symbol)
            );

            CREATE TABLE IF NOT EXISTS data_quality (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                issues_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(symbol, source, ts)
            );

            CREATE TABLE IF NOT EXISTS latency_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                kind TEXT NOT NULL,
                exchange_event_ts REAL,
                local_receive_ts REAL,
                signal_created_ts REAL,
                confirmation_ts REAL,
                receive_latency_ms REAL,
                confirmation_latency_ms REAL,
                UNIQUE(symbol, source, kind, ts)
            );

            CREATE TABLE IF NOT EXISTS pattern_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL DEFAULT 'VALID',
                pattern_id TEXT NOT NULL,
                regime TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                structure TEXT NOT NULL,
                feature_center_json TEXT NOT NULL DEFAULT '[]',
                feature_vector_json TEXT NOT NULL DEFAULT '[]',
                samples_ok INTEGER NOT NULL DEFAULT 0,
                samples_fail INTEGER NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0,
                last_seen_ts REAL NOT NULL DEFAULT 0,
                UNIQUE(pattern_id, regime, timeframe)
            );

            CREATE TABLE IF NOT EXISTS intel_candles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                open_time REAL NOT NULL,
                open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
                volume REAL NOT NULL DEFAULT 0,
                closed INTEGER NOT NULL DEFAULT 1,
                UNIQUE(symbol, source, timeframe, open_time)
            );
            CREATE INDEX IF NOT EXISTS idx_intel_candles_sym_tf ON intel_candles(symbol, source, timeframe, open_time);

            CREATE TABLE IF NOT EXISTS brain_c_cycles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'BITUNIX',
                quality TEXT NOT NULL DEFAULT 'VALID',
                output_json TEXT NOT NULL,
                UNIQUE(symbol, ts)
            );
            """
        )

    # ------------------------------------------------------------------ writes

    def insert_ignore(self, table: str, row: dict[str, Any]) -> bool:
        """INSERT OR IGNORE one row; False when the UNIQUE key deduped it."""
        columns = list(row)
        sql = (
            f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})"
        )
        with self._lock:
            cur = self._conn.execute(sql, [row[column] for column in columns])
        return cur.rowcount > 0

    def upsert_pattern(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO pattern_observations
                   (ts, symbol, source, quality, pattern_id, regime, timeframe, structure,
                    feature_center_json, feature_vector_json, samples_ok, samples_fail,
                    confidence, last_seen_ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(pattern_id, regime, timeframe) DO UPDATE SET
                     ts=excluded.ts, symbol=excluded.symbol, quality=excluded.quality,
                     structure=excluded.structure,
                     feature_center_json=excluded.feature_center_json,
                     feature_vector_json=excluded.feature_vector_json,
                     samples_ok=excluded.samples_ok, samples_fail=excluded.samples_fail,
                     confidence=excluded.confidence, last_seen_ts=excluded.last_seen_ts""",
                (
                    row["ts"], row["symbol"], row["source"], row.get("quality", "VALID"),
                    row["pattern_id"], row["regime"], row["timeframe"], row["structure"],
                    _dump(row.get("feature_center", [])), _dump(row.get("feature_vector", [])),
                    int(row.get("samples_ok", 0)), int(row.get("samples_fail", 0)),
                    float(row.get("confidence", 0.0)), float(row.get("last_seen_ts", row["ts"])),
                ),
            )

    def finalize_confirmation(self, signal_id: str, symbol: str, fields: dict[str, Any]) -> None:
        """Update the single per-signal record when its status finalizes."""
        assignments = ", ".join(f"{key}=?" for key in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE confirmation_events SET {assignments} WHERE signal_id=? AND symbol=?",
                [*fields.values(), signal_id, symbol],
            )

    def close(self) -> None:
        with self._lock:
            # سرعت: آمار کوئری را قبل از بستن به‌روز نگه دار.
            try:
                self._conn.execute("PRAGMA optimize")
            except Exception:
                pass
            self._conn.close()

    # ------------------------------------------------------------------- reads

    def recent_cycles(self, symbol: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = "SELECT * FROM brain_c_cycles"
        params: list[Any] = []
        if symbol:
            sql += " WHERE symbol=?"
            params.append(symbol.upper())
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["output"] = json.loads(item.pop("output_json") or "{}")
            result.append(item)
        return result

    def count(self, table: str) -> int:
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0] or 0)

    def table_counts(self) -> dict[str, int]:
        tables = (
            "symbol_map", "bitunix_ticks", "bitunix_orderbook", "bitunix_trades",
            "bitunix_features", "market_regimes", "cross_exchange_basis",
            "confirmation_events", "data_quality", "latency_metrics",
            "pattern_observations", "intel_candles", "brain_c_cycles",
        )
        return {table: self.count(table) for table in tables}


def bitunix_price_series(
    db_path: str | Path, symbol: str = "BTC", limit: int = 240
) -> list[list[float]]:
    """سری قیمت واقعی بیت‌یونیکس برای نمودار داشبورد (فقط‌خواندنی).

    مستقل از وضعیت Brain_C کار می‌کند: فایل بایگانی tickها را read-only باز می‌کند،
    پس حتی وقتی مغز بیت‌یونیکس خاموش است هم نمودار داده‌های جمع‌آوری‌شده را نشان می‌دهد.
    خروجی: [[ts, price], ...] صعودی بر اساس زمان؛ هیچ مقدار ساختگی تولید نمی‌شود.
    """
    path = Path(db_path)
    if not path.is_file():
        return []
    sym = str(symbol or "BTC").upper()
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            rows = conn.execute(
                """SELECT ts, COALESCE(last_price, mark_price) AS price
                   FROM bitunix_ticks
                   WHERE symbol IN (?, ?)
                     AND COALESCE(last_price, mark_price) > 0
                   ORDER BY ts DESC LIMIT ?""",
                (sym, sym + "USDT", max(1, int(limit))),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        # بایگانی موجود نیست یا قابل خواندن نیست — صادقانه خالی برمی‌گردانیم
        return []
    return [[float(ts), float(price)] for ts, price in reversed(rows)]
