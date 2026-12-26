#!/usr/bin/env python3
"""Safely compact bloated `observation_events` rows to restore Termux speed.

Guarantees:
  - Strictly NEVER touches: `trades`, `bx_trades`, `signals`, `training_samples`,
    `market_ticks`, `b3_*`, `b4_*`, `whs_*`, `regime_weight_*`, `app_users`,
    `user_paper_wallets`, `price_alerts`, or `settings`.
  - Default mode is `--dry-run` (read-only count + estimate).
  - Run with `--apply` ONLY after stopping the server (Ctrl+C) and taking a backup!
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely prune old `observation_events` rows.")
    parser.add_argument("--db", type=Path, default=APP_DIR / "data" / "hyperflow.sqlite3")
    parser.add_argument("--keep-hours", type=float, default=24.0, help="Keep latest N hours of observation_events.")
    parser.add_argument("--apply", action="store_true", help="Actually delete old observation_events and VACUUM.")
    parser.add_argument("--no-vacuum", action="store_true", help="Skip VACUUM after pruning (faster, still frees pages).")
    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(f"Database not found: {args.db}")

    size_before_mb = args.db.stat().st_size / (1024 * 1024)
    cutoff_ts = time.time() - max(0.0, float(args.keep_hours)) * 3600.0

    if not args.apply:
        conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
        try:
            total = conn.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
            old_n = conn.execute("SELECT COUNT(*) FROM observation_events WHERE ts < ?", (cutoff_ts,)).fetchone()[0]
            print(f"=== COMPACT DRY-RUN ({args.db}) ===")
            print(f"file_size_mb      : {size_before_mb:.1f} MB")
            print(f"keep_hours        : {args.keep_hours}")
            print(f"total_obs_events  : {total:,}")
            print(f"to_delete_older   : {old_n:,} ({(old_n/total*100 if total else 0):.1f}%)")
            print(f"to_keep_recent    : {total - old_n:,}")
            print("No bytes modified. Stop server first, then re-run with --apply to compact.")
        finally:
            conn.close()
        return 0

    conn = sqlite3.connect(str(args.db), timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout=60000")
        t0 = time.perf_counter()
        total = conn.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
        old_n = conn.execute("SELECT COUNT(*) FROM observation_events WHERE ts < ?", (cutoff_ts,)).fetchone()[0]
        print(f"Pruning {old_n:,} / {total:,} observation_events older than {args.keep_hours}h...")
        # Delete in chunks to keep RAM low on Android/Termux
        deleted = 0
        while True:
            cur = conn.execute(
                "DELETE FROM observation_events WHERE id IN "
                "(SELECT id FROM observation_events WHERE ts < ? LIMIT 50000)",
                (cutoff_ts,),
            )
            conn.commit()
            if not cur.rowcount:
                break
            deleted += cur.rowcount
            print(f"  deleted {deleted:,} / {old_n:,}...", flush=True)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if not args.no_vacuum:
            print("Running VACUUM to reclaim disk space (may take 30-120s on Termux)...", flush=True)
            conn.execute("VACUUM")
        size_after_mb = args.db.stat().st_size / (1024 * 1024)
        print(f"=== COMPACT COMPLETE ({time.perf_counter()-t0:.1f}s) ===")
        print(f"deleted_rows   : {deleted:,}")
        print(f"file_size_mb   : {size_before_mb:.1f} MB -> {size_after_mb:.1f} MB (saved {size_before_mb-size_after_mb:.1f} MB)")
        print("All trades, bx_trades, signals, training_samples, market_ticks, B3, B4, WHS, Vault, Auth & Alerts untouched.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
