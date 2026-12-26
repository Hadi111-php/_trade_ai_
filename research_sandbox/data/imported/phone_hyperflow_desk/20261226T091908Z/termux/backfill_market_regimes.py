#!/usr/bin/env python3
"""Idempotent market-regime backfill using the existing BrainC classifier.

Phase 9 Part D — Reads historical `market_ticks`, builds closed 1m/5m candles,
runs the EXISTING `analyze_timeframe()` + `BrainC._classify_regime()` logic
(zero changes to classifier logic or thresholds), and inserts missing rows
into `market_regimes` (or `--table brainc_market_regimes`).

Usage:
  python3 hyperflow-desk/termux/backfill_market_regimes.py --db ~/scalp-live/data/hyperflow.sqlite3
  python3 hyperflow-desk/termux/backfill_market_regimes.py --db ~/scalp-live/data/hyperflow.sqlite3 --dry-run
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.brain_c import BrainC  # noqa: E402
from core.visual_intel import analyze_timeframe  # noqa: E402


def _build_candles(ticks: list[tuple[float, float]], tf_sec: int) -> list[dict[str, Any]]:
    """Aggregate (ts, price) ticks into closed OHLCV candles of tf_sec seconds."""
    buckets: dict[int, dict[str, Any]] = {}
    for ts, px in ticks:
        if px <= 0:
            continue
        open_time = int(ts // tf_sec) * tf_sec
        c = buckets.get(open_time)
        if c is None:
            buckets[open_time] = {
                "open_time": open_time,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "volume": 1.0,
            }
        else:
            if px > c["high"]:
                c["high"] = px
            if px < c["low"]:
                c["low"] = px
            c["close"] = px
            c["volume"] += 1.0
    return [buckets[k] for k in sorted(buckets)]


class _DummyClassifier:
    """Thin shim hosting the exact BrainC._classify_regime method with default config."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = dict(config or {})

    _classify_regime = BrainC._classify_regime


def _coverage_hours(conn: sqlite3.Connection, table: str) -> float:
    try:
        row = conn.execute(f"SELECT MIN(ts), MAX(ts) FROM {table}").fetchone()
        if not row or row[0] is None or row[1] is None:
            return 0.0
        return max(0.0, (float(row[1]) - float(row[0])) / 3600.0)
    except sqlite3.OperationalError:
        return 0.0


def backfill_conn(
    conn: sqlite3.Connection,
    *,
    out_conn: sqlite3.Connection | None = None,
    table: str = "market_regimes",
    step_sec: int = 300,
    dry_run: bool = False,
    classifier_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run idempotent regime backfill reading ticks from `conn` and writing regimes to `out_conn` (defaults to `conn`)."""
    dst = out_conn if out_conn is not None else conn
    if not dry_run:
        dst.execute(
            f"""CREATE TABLE IF NOT EXISTS {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                regime TEXT NOT NULL,
                confidence REAL,
                reasons_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(ts, symbol, source, timeframe)
            )"""
        )
    hours_before = _coverage_hours(dst, table)
    try:
        existing_keys = {
            (str(r[0]).upper(), int(round(float(r[1]))))
            for r in dst.execute(f"SELECT symbol, ts FROM {table}").fetchall()
        }
    except sqlite3.OperationalError:
        existing_keys = set()
    ticks_by_sym: dict[str, list[tuple[float, float, float, float, float]]] = defaultdict(list)
    for row in conn.execute(
        "SELECT symbol, ts, COALESCE(mid, mark_price), best_bid, best_ask FROM market_ticks ORDER BY ts ASC"
    ):
        sym = str(row[0] or "").upper()
        ts = float(row[1] or 0.0)
        px = float(row[2] or 0.0)
        bid = float(row[3] or 0.0)
        ask = float(row[4] or 0.0)
        if sym and ts > 0 and px > 0:
            ticks_by_sym[sym].append((ts, px, bid, ask, (ask - bid) if (ask > 0 and bid > 0 and ask >= bid) else 0.0))

    clf = _DummyClassifier(classifier_config)
    inserted = 0
    skipped = 0
    dist: Counter[str] = Counter()
    to_insert: list[tuple[Any, ...]] = []

    for sym, rows in sorted(ticks_by_sym.items()):
        c1_all = _build_candles([(r[0], r[1]) for r in rows], 60)
        c5_all = _build_candles([(r[0], r[1]) for r in rows], step_sec)
        c1_by_t = [c["open_time"] for c in c1_all]
        c5_by_t = [c["open_time"] for c in c5_all]
        import bisect

        # Map latest spread/mid at each 5m bucket end
        row_ts = [r[0] for r in rows]
        for c5 in c5_all:
            bucket_ts = float(c5["open_time"] + step_sec)
            if (sym, int(round(bucket_ts))) in existing_keys:
                skipped += 1
                continue
            i5 = bisect.bisect_right(c5_by_t, c5["open_time"])
            i1 = bisect.bisect_right(c1_by_t, int(bucket_ts))
            win5 = c5_all[max(0, i5 - 60):i5]
            win1 = c1_all[max(0, i1 - 60):i1]
            if len(win5) < 20:
                continue
            ir = bisect.bisect_right(row_ts, bucket_ts) - 1
            spread = rows[ir][4] if ir >= 0 else 0.0
            mid = rows[ir][1] if ir >= 0 else c5["close"]
            reports = {
                "5m": analyze_timeframe(win5, "5m"),
                "1m": analyze_timeframe(win1, "1m") if len(win1) >= 20 else {},
            }
            # Preserve proxy depth > 0 so historical OHLCV ticks are not forced to LOW_LIQUIDITY solely for missing L2 book
            orderbook_proxy = {"mid": mid, "spread": spread, "bid_depth": 100.0, "ask_depth": 100.0}
            regime, conf, reasons = clf._classify_regime(reports, orderbook_proxy, mid)
            dist[regime] += 1
            to_insert.append((
                bucket_ts,
                sym,
                "BACKFILL_MARKET_TICKS",
                "PROXY_OHLCV",
                "5m",
                regime,
                float(conf),
                json.dumps(reasons, ensure_ascii=False),
            ))
            existing_keys.add((sym, int(round(bucket_ts))))

    if not dry_run and to_insert:
        dst.executemany(
            f"""INSERT OR IGNORE INTO {table}
                (ts, symbol, source, quality, timeframe, regime, confidence, reasons_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            to_insert,
        )
        dst.commit()
        inserted = len(to_insert)

    hours_after = _coverage_hours(dst, table) if not dry_run else hours_before
    total_cls = sum(dist.values())
    unk_pct = round(dist.get("UNCERTAIN", 0) / total_cls * 100.0, 2) if total_cls else 0.0
    return {
        "dry_run": dry_run,
        "table": table,
        "hours_before": round(hours_before, 2),
        "hours_after": round(hours_after, 2),
        "candidates": len(to_insert),
        "inserted": inserted,
        "skipped_existing": skipped,
        "distribution": dict(dist),
        "uncertain_pct": unk_pct,
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Backfill market_regimes from market_ticks (idempotent).")
    p.add_argument("--db", type=str, required=True, help="Path to SQLite DB containing market_ticks.")
    p.add_argument("--out-db", type=str, default=None, help="Optional destination SQLite DB (e.g. brain_c_intel.sqlite3).")
    p.add_argument("--table", type=str, default="market_regimes", help="Destination regime table.")
    p.add_argument("--step-sec", type=int, default=300, help="Bar window seconds (default 300 = 5m).")
    p.add_argument("--dry-run", action="store_true", help="Compute summary without writing rows.")
    args = p.parse_args()
    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        print(f"[ERROR] DB not found: {db_path}", file=sys.stderr)
        return 1
    out_path = Path(args.out_db).expanduser().resolve() if args.out_db else db_path
    if args.out_db and not out_path.exists() and args.dry_run:
        print(f"[ERROR] Destination DB not found: {out_path}", file=sys.stderr)
        return 1
    src_uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(src_uri, uri=True)
    out_conn = None
    try:
        if out_path != db_path:
            dst_uri = f"file:{out_path}?mode=ro" if args.dry_run else str(out_path)
            out_conn = sqlite3.connect(dst_uri, uri=args.dry_run)
            res = backfill_conn(conn, out_conn=out_conn, table=args.table, step_sec=args.step_sec, dry_run=bool(args.dry_run))
        else:
            if not args.dry_run:
                conn.close()
                conn = sqlite3.connect(str(db_path))
            res = backfill_conn(conn, table=args.table, step_sec=args.step_sec, dry_run=bool(args.dry_run))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    finally:
        if out_conn is not None:
            out_conn.close()
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
