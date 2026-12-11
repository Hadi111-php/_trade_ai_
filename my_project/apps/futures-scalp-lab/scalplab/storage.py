"""SQLite/WAL persistence for live market ticks, signal forensics and positions.

Only the Python standard library is required. Connections are process-local and
serialized by a lock; WAL allows dashboard readers to coexist with the writer.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Optional

DEFAULT_DB_PATH = "data/command_center.db"


def _json(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False, default=str)


class Storage:
    def __init__(self, path: str = DEFAULT_DB_PATH):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self._create_schema()

    def _create_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS market_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ts INTEGER NOT NULL,
                candle_ts INTEGER,
                open REAL, high REAL, low REAL, close REAL, volume REAL,
                pattern TEXT,
                regime TEXT,
                imbalance REAL, funding REAL, oi_change REAL,
                mark_px REAL, spread_pct REAL,
                indicators_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT 'HYPERLIQUID',
                status TEXT NOT NULL DEFAULT 'OK',
                UNIQUE(symbol, ts)
            );
            CREATE TABLE IF NOT EXISTS signal_forensics (
                signal_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                ts INTEGER NOT NULL,
                source TEXT NOT NULL CHECK(source IN ('AUTO','MANUAL')),
                status TEXT NOT NULL DEFAULT 'ISSUED',
                side TEXT NOT NULL,
                price REAL NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                indicators_json TEXT NOT NULL DEFAULT '{}',
                orderbook_json TEXT NOT NULL DEFAULT '{}',
                model_weights_json TEXT NOT NULL DEFAULT '{}',
                details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS orders_positions (
                signal_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                ts INTEGER NOT NULL,
                updated_ts INTEGER NOT NULL,
                source TEXT NOT NULL CHECK(source IN ('AUTO','MANUAL')),
                mode TEXT NOT NULL CHECK(mode IN ('PAPER','LIVE')),
                side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                status TEXT NOT NULL DEFAULT 'OPEN',
                entry_price REAL NOT NULL,
                mark_price REAL NOT NULL,
                size_usdt REAL NOT NULL,
                leverage REAL NOT NULL,
                notional_usdt REAL NOT NULL,
                tp_price REAL NOT NULL,
                sl_price REAL NOT NULL,
                stop_price REAL NOT NULL,
                trailing_stop INTEGER NOT NULL DEFAULT 0,
                pnl_unrealized REAL NOT NULL DEFAULT 0,
                pnl_realized REAL,
                exit_price REAL,
                exit_reason TEXT,
                details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_market_symbol_ts ON market_history(symbol, ts DESC);
            CREATE INDEX IF NOT EXISTS idx_market_symbol_candle ON market_history(symbol, candle_ts DESC);
            CREATE INDEX IF NOT EXISTS idx_market_status ON market_history(status);
            CREATE INDEX IF NOT EXISTS idx_market_source ON market_history(source);
            CREATE INDEX IF NOT EXISTS idx_forensics_symbol_ts ON signal_forensics(symbol, ts DESC);
            CREATE INDEX IF NOT EXISTS idx_forensics_status ON signal_forensics(status);
            CREATE INDEX IF NOT EXISTS idx_forensics_source ON signal_forensics(source);
            CREATE INDEX IF NOT EXISTS idx_forensics_signal_id ON signal_forensics(signal_id);
            CREATE INDEX IF NOT EXISTS idx_orders_symbol_ts ON orders_positions(symbol, ts DESC);
            CREATE INDEX IF NOT EXISTS idx_orders_status ON orders_positions(status);
            CREATE INDEX IF NOT EXISTS idx_orders_source ON orders_positions(source);
            CREATE INDEX IF NOT EXISTS idx_orders_signal_id ON orders_positions(signal_id);
        """)
        self.conn.commit()

    def close(self):
        with self._lock:
            self.conn.close()

    def record_market(self, row: dict) -> None:
        values = (str(row["symbol"]).upper(), int(row.get("ts", time.time() * 1000)),
                  row.get("candle_ts"), row.get("open"), row.get("high"), row.get("low"),
                  row.get("close"), row.get("volume"), row.get("pattern"), row.get("regime"),
                  row.get("imbalance"), row.get("funding"), row.get("oi_change"),
                  row.get("mark_px"), row.get("spread_pct"), _json(row.get("indicators")),
                  row.get("source", "HYPERLIQUID"), row.get("status", "OK"))
        with self._lock, self.conn:
            self.conn.execute("""INSERT INTO market_history
                (symbol,ts,candle_ts,open,high,low,close,volume,pattern,regime,
                 imbalance,funding,oi_change,mark_px,spread_pct,indicators_json,source,status)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(symbol,ts) DO UPDATE SET
                  candle_ts=excluded.candle_ts,open=excluded.open,high=excluded.high,
                  low=excluded.low,close=excluded.close,volume=excluded.volume,
                  pattern=excluded.pattern,regime=excluded.regime,imbalance=excluded.imbalance,
                  funding=excluded.funding,oi_change=excluded.oi_change,mark_px=excluded.mark_px,
                  spread_pct=excluded.spread_pct,indicators_json=excluded.indicators_json,
                  source=excluded.source,status=excluded.status""", values)

    def record_signal(self, *, symbol: str, ts: int, source: str, side: str,
                      price: float, reason: str, indicators: Optional[dict] = None,
                      orderbook: Optional[dict] = None, model_weights: Optional[dict] = None,
                      details: Optional[dict] = None, status: str = "ISSUED",
                      signal_id: Optional[str] = None) -> str:
        signal_id = signal_id or uuid.uuid4().hex
        with self._lock, self.conn:
            self.conn.execute("""INSERT INTO signal_forensics
                (signal_id,symbol,ts,source,status,side,price,reason,indicators_json,
                 orderbook_json,model_weights_json,details_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (signal_id, symbol.upper(), int(ts), source.upper(), status, side.upper(),
                 float(price), reason, _json(indicators), _json(orderbook),
                 _json(model_weights), _json(details)))
        return signal_id

    def create_position(self, *, signal_id: str, symbol: str, ts: int, source: str,
                        mode: str, side: str, entry_price: float, size_usdt: float,
                        leverage: float, tp_price: float, sl_price: float,
                        details: Optional[dict] = None) -> None:
        with self._lock, self.conn:
            self.conn.execute("""INSERT INTO orders_positions
                (signal_id,symbol,ts,updated_ts,source,mode,side,status,entry_price,
                 mark_price,size_usdt,leverage,notional_usdt,tp_price,sl_price,stop_price,
                 details_json) VALUES(?,?,?,?,?,?,?,'OPEN',?,?,?,?,?,?,?,?,?)""",
                (signal_id, symbol.upper(), int(ts), int(ts), source.upper(), mode.upper(),
                 side.upper(), float(entry_price), float(entry_price), float(size_usdt),
                 float(leverage), float(size_usdt) * float(leverage), float(tp_price),
                 float(sl_price), float(sl_price), _json(details)))

    def update_position(self, signal_id: str, *, ts: int, mark_price: float,
                        pnl_unrealized: float, stop_price: Optional[float] = None,
                        trailing_stop: Optional[bool] = None, status: Optional[str] = None,
                        pnl_realized: Optional[float] = None, exit_price: Optional[float] = None,
                        exit_reason: Optional[str] = None,
                        details: Optional[dict] = None) -> None:
        fields = ["updated_ts=?", "mark_price=?", "pnl_unrealized=?"]
        params = [int(ts), float(mark_price), float(pnl_unrealized)]
        for key, val in (("stop_price", stop_price), ("trailing_stop", trailing_stop),
                         ("status", status), ("pnl_realized", pnl_realized),
                         ("exit_price", exit_price), ("exit_reason", exit_reason),
                         ("details_json", _json(details) if details is not None else None)):
            if val is not None:
                fields.append(f"{key}=?")
                params.append(int(val) if key == "trailing_stop" else val)
        params.append(signal_id)
        with self._lock, self.conn:
            self.conn.execute(f"UPDATE orders_positions SET {','.join(fields)} WHERE signal_id=?",
                              params)

    def open_positions(self):
        with self._lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT * FROM orders_positions WHERE status='OPEN' ORDER BY ts DESC")]

    def realized_pnl(self, since_ts: int):
        with self._lock:
            row = self.conn.execute("""SELECT COALESCE(SUM(pnl_realized),0),
                COALESCE(SUM(CASE WHEN updated_ts>=? THEN pnl_realized ELSE 0 END),0)
                FROM orders_positions WHERE status='CLOSED'""", (int(since_ts),)).fetchone()
            return float(row[0]), float(row[1])

    def recent_positions(self, limit: int = 100):
        with self._lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT * FROM orders_positions ORDER BY ts DESC LIMIT ?", (int(limit),))]

    def recent_signals(self, limit: int = 100):
        with self._lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT * FROM signal_forensics ORDER BY ts DESC LIMIT ?", (int(limit),))]

    def signal_by_id(self, signal_id: str):
        with self._lock:
            row = self.conn.execute("SELECT * FROM signal_forensics WHERE signal_id=?",
                                    (signal_id,)).fetchone()
            return dict(row) if row else None

    def market_context_at(self, symbol: str, ts: int):
        with self._lock:
            row = self.conn.execute("""SELECT * FROM market_history
                WHERE symbol=? AND ts<=? ORDER BY ts DESC LIMIT 1""",
                (symbol.upper(), int(ts))).fetchone()
            return dict(row) if row else None

    def recent_market(self, symbol: str, limit: int = 500):
        with self._lock:
            rows = self.conn.execute("""SELECT * FROM market_history
                WHERE symbol=? ORDER BY ts DESC LIMIT ?""", (symbol.upper(), int(limit)))
            return [dict(row) for row in reversed(list(rows))]

    def recent_chart_market(self, symbol: str, limit: int = 500):
        with self._lock:
            rows = self.conn.execute("""SELECT m.* FROM market_history AS m
                JOIN (SELECT candle_ts,MAX(ts) AS newest_ts FROM market_history
                      WHERE symbol=? AND candle_ts IS NOT NULL GROUP BY candle_ts) AS latest
                  ON m.candle_ts=latest.candle_ts AND m.ts=latest.newest_ts
                WHERE m.symbol=? ORDER BY m.candle_ts DESC LIMIT ?""",
                (symbol.upper(), symbol.upper(), int(limit)))
            return [dict(row) for row in reversed(list(rows))]

    def count_market(self) -> int:
        with self._lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM market_history").fetchone()[0])

    def count_market_ticks(self) -> int:
        with self._lock:
            return int(self.conn.execute(
                "SELECT COUNT(*) FROM market_history WHERE source LIKE '%_TICK'").fetchone()[0])

    def known_candle_timestamps(self, symbol: str) -> set:
        with self._lock:
            return {int(row[0]) for row in self.conn.execute(
                "SELECT DISTINCT candle_ts FROM market_history WHERE symbol=? AND candle_ts IS NOT NULL",
                (symbol.upper(),))}

    def explain_symbol_time_query(self) -> list:
        with self._lock:
            return [tuple(row) for row in self.conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM market_history WHERE symbol=? AND ts>=? ORDER BY ts",
                ("BTCUSDT", 0))]
