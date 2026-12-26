"""Bitunix Futures Public Data Collector (Phase 2A — Task 4).

Collects genuine public Bitunix Futures data for:
    BTC, ETH, SOL, HYPE, XRP, DOGE (mapped to ``*USDT`` perpetual contracts)

Streams attempted per symbol (NEVER fabricated when missing or unsupported):
* ``1m`` OHLCV candles              -> source ``BITUNIX_OHLCV``
* ``5m`` OHLCV candles              -> source ``BITUNIX_OHLCV``
* Funding rate snapshots            -> source ``BITUNIX_FUNDING``
* Mark/last/bid/ask price snapshots -> source ``BITUNIX_MARK_PRICE`` (execution ref)
* Public recent trades              -> source ``BITUNIX_PUBLIC_TRADES`` (``available=False`` if absent)
* Order-book depth snapshots        -> source ``BITUNIX_ORDERBOOK_SNAPSHOT``

Strict separation rule:
* Every table stores an explicit ``source`` tag starting with ``BITUNIX_``.
* Hyperliquid CVD / aggressor_delta is **NEVER** stored here or labeled Bitunix.
* Unsupported contracts (e.g. if ``HYPEUSDT`` is not listed on Bitunix) are
  recorded honestly in ``symbol_status`` as ``UNAVAILABLE_NOT_LISTED``.

Usage (Termux / local / GitHub Actions):
    cd hyperflow-desk
    python3 -m core.bitunix_collector \\
        --symbols BTC,ETH,SOL,HYPE,XRP,DOGE \\
        --days 30 --db data/bitunix_phase2a.sqlite3 \\
        --out-json ../analysis/phase2a-bitunix-coverage.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .bitunix_feed import BitunixPublicFeed

DEFAULT_SYMBOLS = ("BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE")
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "bitunix_phase2a.sqlite3"
DAY = 86_400.0


def _utc_iso(ts: float | None) -> str:
    if not ts:
        return "—"
    return dt.datetime.fromtimestamp(float(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class BitunixDataStore:
    """Isolated SQLite store with explicit Bitunix provenance & gap tracking."""

    def __init__(self, path: Path = DEFAULT_DB) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bx_ohlcv (
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    ts REAL NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'BITUNIX_OHLCV',
                    PRIMARY KEY (symbol, interval, ts, source)
                );
                CREATE TABLE IF NOT EXISTS bx_funding (
                    symbol TEXT NOT NULL,
                    ts REAL NOT NULL,
                    funding_rate_pct REAL,
                    funding_rate_decimal REAL,
                    raw_json TEXT,
                    source TEXT NOT NULL DEFAULT 'BITUNIX_FUNDING',
                    PRIMARY KEY (symbol, ts, source)
                );
                CREATE TABLE IF NOT EXISTS bx_mark_prices (
                    symbol TEXT NOT NULL,
                    ts REAL NOT NULL,
                    mark_price REAL,
                    last_price REAL,
                    best_bid REAL,
                    best_ask REAL,
                    source TEXT NOT NULL DEFAULT 'BITUNIX_MARK_PRICE',
                    PRIMARY KEY (symbol, ts, source)
                );
                CREATE TABLE IF NOT EXISTS bx_public_trades (
                    symbol TEXT NOT NULL,
                    trade_id TEXT NOT NULL,
                    ts REAL,
                    price REAL NOT NULL,
                    size REAL NOT NULL,
                    side TEXT,
                    source TEXT NOT NULL DEFAULT 'BITUNIX_PUBLIC_TRADES',
                    PRIMARY KEY (symbol, trade_id, source)
                );
                CREATE TABLE IF NOT EXISTS bx_orderbook_snapshots (
                    symbol TEXT NOT NULL,
                    ts REAL NOT NULL,
                    bids_json TEXT NOT NULL,
                    asks_json TEXT NOT NULL,
                    best_bid REAL,
                    best_ask REAL,
                    source TEXT NOT NULL DEFAULT 'BITUNIX_ORDERBOOK_SNAPSHOT',
                    PRIMARY KEY (symbol, ts, source)
                );
                CREATE TABLE IF NOT EXISTS bx_symbol_status (
                    symbol TEXT PRIMARY KEY,
                    pair TEXT NOT NULL,
                    listed INTEGER NOT NULL,
                    trades_available INTEGER NOT NULL DEFAULT 0,
                    depth_available INTEGER NOT NULL DEFAULT 0,
                    funding_available INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    updated_ts REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def insert_ohlcv(self, symbol: str, interval: str, rows: list[dict[str, Any]]) -> int:
        sym = symbol.upper()
        with self._lock:
            before = self._conn.total_changes
            self._conn.executemany(
                """INSERT OR IGNORE INTO bx_ohlcv
                   (symbol, interval, ts, open, high, low, close, volume, source)
                   VALUES (?,?,?,?,?,?,?,?,'BITUNIX_OHLCV')""",
                [
                    (sym, interval, float(r["open_time"]), float(r["open"]), float(r["high"]),
                     float(r["low"]), float(r["close"]), float(r.get("volume") or 0.0))
                    for r in rows if r.get("open_time") is not None
                ],
            )
            self._conn.commit()
            return self._conn.total_changes - before

    def insert_funding(self, symbol: str, ts: float, rate_pct: float | None, raw: Any = None) -> None:
        sym = symbol.upper()
        rate_dec = (float(rate_pct) / 100.0) if rate_pct is not None else None
        with self._lock:
            self._conn.execute(
                """INSERT OR IGNORE INTO bx_funding
                   (symbol, ts, funding_rate_pct, funding_rate_decimal, raw_json, source)
                   VALUES (?,?,?,?,?,'BITUNIX_FUNDING')""",
                (sym, float(ts), rate_pct, rate_dec, json.dumps(raw or {}, ensure_ascii=False, default=str)),
            )
            self._conn.commit()

    def insert_mark_price(self, symbol: str, ts: float, ticker: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT OR IGNORE INTO bx_mark_prices
                   (symbol, ts, mark_price, last_price, best_bid, best_ask, source)
                   VALUES (?,?,?,?,?,?,'BITUNIX_MARK_PRICE')""",
                (symbol.upper(), float(ts), ticker.get("mark_price"), ticker.get("last_price"),
                 ticker.get("best_bid"), ticker.get("best_ask")),
            )
            self._conn.commit()

    def insert_trades(self, symbol: str, trades: list[dict[str, Any]]) -> int:
        sym = symbol.upper()
        with self._lock:
            before = self._conn.total_changes
            self._conn.executemany(
                """INSERT OR IGNORE INTO bx_public_trades
                   (symbol, trade_id, ts, price, size, side, source)
                   VALUES (?,?,?,?,?,?,'BITUNIX_PUBLIC_TRADES')""",
                [
                    (sym, str(t["trade_id"]), t.get("ts"), float(t["price"]),
                     float(t["size"]), t.get("side"))
                    for t in trades
                ],
            )
            self._conn.commit()
            return self._conn.total_changes - before

    def insert_depth(self, symbol: str, ts: float, depth: dict[str, Any]) -> None:
        bids = depth.get("bids") or []
        asks = depth.get("asks") or []
        bb = float(bids[0][0]) if bids else None
        ba = float(asks[0][0]) if asks else None
        with self._lock:
            self._conn.execute(
                """INSERT OR IGNORE INTO bx_orderbook_snapshots
                   (symbol, ts, bids_json, asks_json, best_bid, best_ask, source)
                   VALUES (?,?,?,?,?,?,'BITUNIX_ORDERBOOK_SNAPSHOT')""",
                (symbol.upper(), float(ts), json.dumps(bids), json.dumps(asks), bb, ba),
            )
            self._conn.commit()

    def set_symbol_status(
        self, symbol: str, pair: str, *, listed: bool,
        trades_available: bool, depth_available: bool, funding_available: bool,
        last_error: str = "", ts: float | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO bx_symbol_status
                   (symbol, pair, listed, trades_available, depth_available, funding_available, last_error, updated_ts)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(symbol) DO UPDATE SET
                     pair=excluded.pair, listed=excluded.listed,
                     trades_available=excluded.trades_available,
                     depth_available=excluded.depth_available,
                     funding_available=excluded.funding_available,
                     last_error=excluded.last_error, updated_ts=excluded.updated_ts""",
                (symbol.upper(), pair.upper(), int(listed), int(trades_available),
                 int(depth_available), int(funding_available), str(last_error)[:240],
                 float(ts if ts is not None else time.time())),
            )
            self._conn.commit()

    def coverage_report(self, symbols: list[str] | tuple[str, ...] = DEFAULT_SYMBOLS) -> dict[str, Any]:
        out: dict[str, Any] = {}
        with self._lock:
            for sym in symbols:
                s = sym.upper()
                st = self._conn.execute("SELECT * FROM bx_symbol_status WHERE symbol=?", (s,)).fetchone()
                c1 = self._conn.execute(
                    "SELECT COUNT(*) n, MIN(ts) mn, MAX(ts) mx FROM bx_ohlcv WHERE symbol=? AND interval='1m'",
                    (s,),
                ).fetchone()
                c5 = self._conn.execute(
                    "SELECT COUNT(*) n, MIN(ts) mn, MAX(ts) mx FROM bx_ohlcv WHERE symbol=? AND interval='5m'",
                    (s,),
                ).fetchone()
                fn = self._conn.execute("SELECT COUNT(*) n FROM bx_funding WHERE symbol=?", (s,)).fetchone()
                mp = self._conn.execute("SELECT COUNT(*) n FROM bx_mark_prices WHERE symbol=?", (s,)).fetchone()
                tr = self._conn.execute("SELECT COUNT(*) n FROM bx_public_trades WHERE symbol=?", (s,)).fetchone()
                ob = self._conn.execute("SELECT COUNT(*) n FROM bx_orderbook_snapshots WHERE symbol=?", (s,)).fetchone()

                def _gap(row: sqlite3.Row, step_sec: int) -> dict[str, Any]:
                    n = int(row["n"] or 0)
                    mn, mx = row["mn"], row["mx"]
                    if not n or mn is None or mx is None:
                        return {"rows": 0, "first_utc": "—", "last_utc": "—", "expected_bars": 0, "missing_bars": 0}
                    expected = int(round((float(mx) - float(mn)) / step_sec)) + 1
                    return {
                        "rows": n,
                        "first_utc": _utc_iso(float(mn)),
                        "last_utc": _utc_iso(float(mx)),
                        "expected_bars": expected,
                        "missing_bars": max(0, expected - n),
                    }

                out[s] = {
                    "pair": f"{s}USDT",
                    "listed": bool(st["listed"]) if st else False,
                    "ohlcv_1m": _gap(c1, 60),
                    "ohlcv_5m": _gap(c5, 300),
                    "funding_rows": int(fn["n"] or 0),
                    "mark_price_rows": int(mp["n"] or 0),
                    "public_trades_rows": int(tr["n"] or 0),
                    "orderbook_snapshot_rows": int(ob["n"] or 0),
                    "trades_available": bool(st["trades_available"]) if st else False,
                    "depth_available": bool(st["depth_available"]) if st else False,
                    "funding_available": bool(st["funding_available"]) if st else False,
                    "historical_trades_available": False,
                    "historical_l2book_available": False,
                    "last_error": str(st["last_error"] or "") if st else "NOT_COLLECTED",
                }
        return {
            "source_family": "BITUNIX_PUBLIC_FUTURES",
            "generated_utc": _utc_iso(time.time()),
            "symbols": out,
        }


def collect_bitunix_snapshot_and_history(
    store: BitunixDataStore,
    feed: BitunixPublicFeed,
    *,
    symbols: list[str] | tuple[str, ...] = DEFAULT_SYMBOLS,
    days: int = 7,
    intervals: tuple[str, ...] = ("1m", "5m"),
    sleep_sec: float = 0.15,
    max_pages_per_interval: int = 500,
    now_fn=time.time,
) -> dict[str, Any]:
    """Collect real Bitunix Futures specs, OHLCV, funding, mark prices, trades & depth."""
    now_ts = float(now_fn())
    errors: list[str] = []
    listed_pairs: set[str] | None = None
    try:
        pair_rows = feed.trading_pairs()
        listed_pairs = {str(r.get("symbol") or "").upper() for r in pair_rows if r.get("symbol")}
    except Exception as exc:
        errors.append(f"trading_pairs failed: {type(exc).__name__}: {exc}")

    for raw_sym in symbols:
        sym = raw_sym.upper()
        pair = sym if sym.endswith("USDT") else f"{sym}USDT"
        base = sym[:-4] if sym.endswith("USDT") else sym
        if listed_pairs is not None and pair not in listed_pairs:
            store.set_symbol_status(
                base, pair, listed=False,
                trades_available=False, depth_available=False, funding_available=False,
                last_error="UNAVAILABLE_NOT_LISTED_ON_BITUNIX", ts=now_ts,
            )
            continue

        err_notes: list[str] = []
        funding_ok = False
        depth_ok = False
        trades_ok = False
        listed_ok = listed_pairs is not None

        # 1) Tickers / mark price
        try:
            tk = feed.tickers(pair)
            if pair in tk:
                store.insert_mark_price(base, now_ts, tk[pair])
                listed_ok = True
        except Exception as exc:
            err_notes.append(f"tickers:{type(exc).__name__}")

        # 2) Funding rate snapshot
        fr = feed.funding_rate(pair)
        if fr is not None:
            store.insert_funding(base, now_ts, fr.get("funding_rate_pct"), fr.get("raw"))
            funding_ok = True
            listed_ok = True
        else:
            err_notes.append("funding:unavailable")

        # 3) Order-book snapshot
        try:
            dp = feed.depth(pair, limit="50")
            if dp.get("bids") or dp.get("asks"):
                store.insert_depth(base, now_ts, dp)
                depth_ok = True
                listed_ok = True
        except Exception as exc:
            err_notes.append(f"depth:{type(exc).__name__}")

        # 4) Public recent trades (honest available=False when absent)
        t_rows, t_avail = feed.recent_trades(pair, limit=100)
        if t_avail and t_rows:
            store.insert_trades(base, t_rows)
            trades_ok = True
            listed_ok = True
        elif not t_avail:
            err_notes.append("trades:endpoint_unavailable")

        # 5) Paginated closed OHLCV (1m & 5m)
        if days > 0:
            for iv in intervals:
                step_sec = 60 if iv == "1m" else 300
                cursor_ms = int(now_ts // step_sec) * step_sec * 1000
                min_ms = cursor_ms - int(days) * int(DAY) * 1000
                pages = 0
                while cursor_ms > min_ms and pages < max_pages_per_interval:
                    try:
                        candles = feed.kline(pair, iv, limit=200, end_time_ms=cursor_ms)
                    except Exception as exc:
                        err_notes.append(f"kline_{iv}:{type(exc).__name__}")
                        break
                    if not candles:
                        break
                    store.insert_ohlcv(base, iv, candles)
                    listed_ok = True
                    earliest_ms = min(int(c["open_time"] * 1000) for c in candles)
                    if earliest_ms >= cursor_ms:
                        break
                    cursor_ms = earliest_ms - step_sec * 1000
                    pages += 1
                    if sleep_sec > 0:
                        time.sleep(sleep_sec)

        store.set_symbol_status(
            base, pair, listed=listed_ok,
            trades_available=trades_ok, depth_available=depth_ok, funding_available=funding_ok,
            last_error="; ".join(err_notes) if err_notes else "", ts=now_ts,
        )

    rep = store.coverage_report(symbols)
    rep["collection_errors"] = errors
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect genuine Bitunix Futures public data (Phase 2A)")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--out-json", default="")
    args = parser.parse_args(argv)

    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    store = BitunixDataStore(Path(args.db))
    feed = BitunixPublicFeed(timeout=10.0)
    try:
        rep = collect_bitunix_snapshot_and_history(store, feed, symbols=syms, days=args.days)
    finally:
        store.close()
    text = json.dumps(rep, indent=2, ensure_ascii=False)
    print(text)
    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
