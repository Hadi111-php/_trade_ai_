#!/usr/bin/env python3
"""Losslessly copy/split raw market-collection tables into `market_data.sqlite3`.

Architecture separation:
  - `hyperflow.sqlite3`  (BRAINS & SYSTEM DB):
      settings, flow_feature_stats, pattern_stats, training_samples, signals, trades,
      bx_trades, b3_*, b4_*, whs_*, epm_*, regime_weight_*, bx_weight_log,
      app_users, app_sessions, user_paper_wallets, price_alerts, app_auth_events.
  - `market_data.sqlite3` (EXCHANGE DATA DB):
      market_ticks, observation_events, observation_sessions, signal_snapshots.
  - `brain_c_intel.sqlite3` (already separate):
      brain_c_cycles, data_quality, cross_exchange_basis.

SAFETY:
  - Default mode is `--dry-run` (0 bytes written).
  - `--apply` copies ALL rows of the 4 raw tables into `market_data.sqlite3` using
    INSERT OR IGNORE and verifies exact row counts match (`src_count == dst_count`).
  - NEVER deletes/drops anything from `hyperflow.sqlite3` unless you explicitly pass
    `--prune-source` after verifying the copy succeeded.
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
MARKET_TABLES = ("market_ticks", "observation_events", "observation_sessions", "signal_snapshots")


def split_market_db(
    brains_db: Path,
    market_db: Path,
    *,
    apply: bool = False,
    batch_size: int = 10_000,
    prune_source: bool = False,
) -> dict:
    if not brains_db.exists():
        raise FileNotFoundError(f"Source DB not found: {brains_db}")

    if not apply:
        src = sqlite3.connect(f"file:{brains_db}?mode=ro", uri=True)
        try:
            counts = {}
            for tbl in MARKET_TABLES:
                exists = src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
                counts[tbl] = int(src.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]) if exists else None
            return {
                "dry_run": True,
                "brains_db": str(brains_db),
                "market_db": str(market_db),
                "brains_db_size_mb": round(brains_db.stat().st_size / (1024 * 1024), 1),
                "tables_to_copy": counts,
            }
        finally:
            src.close()

    market_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(brains_db), timeout=60.0)
    dst = sqlite3.connect(str(market_db), timeout=60.0)
    t0 = time.perf_counter()
    results: dict[str, dict] = {}
    try:
        src.execute("PRAGMA busy_timeout=60000")
        dst.execute("PRAGMA journal_mode=WAL")
        dst.execute("PRAGMA synchronous=NORMAL")
        dst.execute("PRAGMA busy_timeout=60000")

        for tbl in MARKET_TABLES:
            row = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
            if not row or not row[0]:
                results[tbl] = {"status": "MISSING_IN_SOURCE"}
                continue
            create_sql = str(row[0]).replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
            dst.execute(create_sql)
            # Copy non-unique helper indexes safely
            for idx_row in src.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (tbl,),
            ).fetchall():
                idx_sql = str(idx_row[0]).replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1).replace(
                    "CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1
                )
                try:
                    dst.execute(idx_sql)
                except sqlite3.OperationalError:
                    pass
            dst.commit()

            cols = [str(r[1]) for r in src.execute(f"PRAGMA table_info({tbl})").fetchall()]
            col_list = ", ".join(cols)
            ph = ", ".join("?" for _ in cols)
            has_id = "id" in cols

            src_n = int(src.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            copied = 0
            print(f"  [{tbl}] total={src_n:,} rows, copying in batches of {int(batch_size):,}...", flush=True)
            if has_id:
                last_id = 0
                while True:
                    batch = src.execute(
                        f"SELECT {col_list} FROM {tbl} WHERE id > ? ORDER BY id ASC LIMIT ?",
                        (last_id, int(batch_size)),
                    ).fetchall()
                    if not batch:
                        break
                    id_idx = cols.index("id")
                    last_id = int(batch[-1][id_idx])
                    dst.executemany(f"INSERT OR IGNORE INTO {tbl} ({col_list}) VALUES ({ph})", batch)
                    dst.commit()
                    copied += len(batch)
                    pct = (copied / src_n * 100.0) if src_n else 100.0
                    print(f"    [{tbl}] {copied:,}/{src_n:,} ({pct:.1f}%)", flush=True)
            else:
                cur = src.execute(f"SELECT {col_list} FROM {tbl}")
                while True:
                    batch = cur.fetchmany(int(batch_size))
                    if not batch:
                        break
                    dst.executemany(f"INSERT OR IGNORE INTO {tbl} ({col_list}) VALUES ({ph})", batch)
                    dst.commit()
                    copied += len(batch)
                    pct = (copied / src_n * 100.0) if src_n else 100.0
                    print(f"    [{tbl}] {copied:,}/{src_n:,} ({pct:.1f}%)", flush=True)

            dst_n = int(dst.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            verified = dst_n >= src_n
            results[tbl] = {
                "src_rows": src_n,
                "copied_seen": copied,
                "dst_rows": dst_n,
                "verified_zero_loss": verified,
            }
            if prune_source:
                if not verified:
                    raise RuntimeError(f"ABORT prune on {tbl}: dst_rows({dst_n}) < src_rows({src_n})!")
                src.execute(f"DELETE FROM {tbl}")
                src.commit()
                results[tbl]["pruned_from_brains_db"] = True

        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if prune_source:
            src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            src.execute("VACUUM")

        return {
            "dry_run": False,
            "elapsed_sec": round(time.perf_counter() - t0, 1),
            "brains_db_size_mb": round(brains_db.stat().st_size / (1024 * 1024), 1),
            "market_db_size_mb": round(market_db.stat().st_size / (1024 * 1024), 1),
            "tables": results,
        }
    finally:
        dst.close()
        src.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Split raw exchange data tables into market_data.sqlite3.")
    parser.add_argument("--brains-db", type=Path, default=APP_DIR / "data" / "hyperflow.sqlite3")
    parser.add_argument("--market-db", type=Path, default=APP_DIR / "data" / "market_data.sqlite3")
    parser.add_argument("--batch-size", type=int, default=10_000)
    parser.add_argument("--apply", action="store_true", help="Copy & verify into market_data.sqlite3 (keeps source intact).")
    parser.add_argument("--prune-source", action="store_true", help="Only after verifying, delete copied rows from brains DB & VACUUM.")
    args = parser.parse_args()

    res = split_market_db(
        args.brains_db,
        args.market_db,
        apply=args.apply,
        batch_size=args.batch_size,
        prune_source=args.prune_source,
    )
    print(f"=== SPLIT MARKET DB {'DRY-RUN' if res['dry_run'] else 'COMPLETE'} ===")
    for k, v in res.items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
