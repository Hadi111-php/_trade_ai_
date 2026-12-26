#!/usr/bin/env python3
"""Losslessly archive old `observation_events` to a separate SQLite DB (`observation_archive.sqlite3`).

ZERO DATA LOSS design:
  1. Dynamically clones the exact `observation_events` CREATE TABLE schema from the source DB.
  2. Copies rows older than `--keep-hours` in low-RAM chunks (50,000 rows) via INSERT OR IGNORE.
  3. Verifies EVERY copied chunk by exact row-count check inside the archive DB BEFORE
     deleting those exact IDs from the live DB (aborts cleanly if even 1 row is missing).
  4. STRICTLY NEVER touches any brain/weight/trade/user table:
     `trades`, `bx_trades`, `signals`, `training_samples`, `market_ticks`, `b3_*`, `b4_*`,
     `whs_*`, `epm_*`, `regime_weight_*`, `bx_weight_log`, `app_users`, `user_paper_wallets`,
     `price_alerts`, `settings`.
  5. Default mode is `--dry-run` (strictly read-only). Run with `--apply` only after Ctrl+C.
  6. Fully resumable & idempotent if interrupted.
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent


def _ensure_archive_schema(src: sqlite3.Connection, dst: sqlite3.Connection) -> list[str]:
    row = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='observation_events'"
    ).fetchone()
    if not row or not row[0]:
        raise RuntimeError("Table `observation_events` not found in source database.")
    create_sql = str(row[0]).replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
    dst.execute("PRAGMA journal_mode=WAL")
    dst.execute("PRAGMA synchronous=NORMAL")
    dst.execute(create_sql)
    # Create lightweight index on ts for future queries without bloating archive size
    dst.execute("CREATE INDEX IF NOT EXISTS idx_obs_arch_ts ON observation_events(ts)")
    dst.commit()
    cols = [str(r[1]) for r in src.execute("PRAGMA table_info(observation_events)").fetchall()]
    if "id" not in cols or "ts" not in cols:
        raise RuntimeError(f"Unexpected observation_events columns: {cols}")
    return cols


def archive_obs_events(
    db_path: Path,
    archive_path: Path,
    *,
    keep_hours: float = 12.0,
    batch_size: int = 50_000,
    apply: bool = False,
    vacuum: bool = True,
) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    cutoff_ts = time.time() - max(0.0, float(keep_hours)) * 3600.0
    size_before_mb = db_path.stat().st_size / (1024 * 1024)

    if not apply:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            total = conn.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
            to_move = conn.execute("SELECT COUNT(*) FROM observation_events WHERE ts < ?", (cutoff_ts,)).fetchone()[0]
            return {
                "dry_run": True,
                "db": str(db_path),
                "archive_db": str(archive_path),
                "db_size_before_mb": round(size_before_mb, 1),
                "keep_hours": keep_hours,
                "total_rows": total,
                "rows_to_archive": to_move,
                "rows_to_keep_live": total - to_move,
                "pct_to_archive": round((to_move / total * 100.0), 1) if total else 0.0,
            }
        finally:
            conn.close()

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(db_path), timeout=60.0)
    dst = sqlite3.connect(str(archive_path), timeout=60.0)
    t0 = time.perf_counter()
    try:
        src.execute("PRAGMA busy_timeout=60000")
        dst.execute("PRAGMA busy_timeout=60000")
        cols = _ensure_archive_schema(src, dst)
        col_list = ", ".join(cols)
        placeholders = ", ".join("?" for _ in cols)
        id_idx = cols.index("id")

        total_before = src.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
        arch_before = dst.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
        moved_total = 0

        while True:
            rows = src.execute(
                f"SELECT {col_list} FROM observation_events WHERE ts < ? ORDER BY id ASC LIMIT ?",
                (cutoff_ts, int(batch_size)),
            ).fetchall()
            if not rows:
                break

            ids = [int(r[id_idx]) for r in rows]
            lo_id, hi_id = ids[0], ids[-1]

            # Step 1: copy batch to archive DB (idempotent)
            dst.executemany(
                f"INSERT OR IGNORE INTO observation_events ({col_list}) VALUES ({placeholders})",
                rows,
            )
            dst.commit()

            # Step 2: STRICT VERIFICATION — confirm ALL exact IDs exist in archive BEFORE deleting from live DB!
            verified_ids = {
                int(r[0])
                for r in dst.execute(
                    "SELECT id FROM observation_events WHERE id >= ? AND id <= ?",
                    (lo_id, hi_id),
                ).fetchall()
            }
            missing = [i for i in ids if i not in verified_ids]
            if missing:
                raise RuntimeError(
                    f"ABORTING DELETE: {len(missing)} rows failed archive verification (first id={missing[0]}). "
                    "Live database was NOT modified for this batch."
                )

            # Step 3: delete ONLY verified IDs from live DB
            src.execute(
                "DELETE FROM observation_events WHERE id IN ("
                + ",".join("?" for _ in ids)
                + ")",
                ids,
            )
            src.commit()
            moved_total += len(ids)
            print(f"  archived & verified {moved_total:,} rows (id {lo_id}..{hi_id})", flush=True)

        total_after = src.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]
        arch_after = dst.execute("SELECT COUNT(*) FROM observation_events").fetchone()[0]

        src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if vacuum and moved_total > 0:
            print("Running VACUUM on live DB to reclaim disk space (may take 30-120s on Termux)...", flush=True)
            src.execute("VACUUM")

        size_after_mb = db_path.stat().st_size / (1024 * 1024)
        arch_size_mb = archive_path.stat().st_size / (1024 * 1024)
        return {
            "dry_run": False,
            "elapsed_sec": round(time.perf_counter() - t0, 1),
            "moved_and_verified": moved_total,
            "live_rows_before": total_before,
            "live_rows_after": total_after,
            "archive_rows_before": arch_before,
            "archive_rows_after": arch_after,
            "zero_data_loss_check": (total_before - total_after) == moved_total and arch_after >= moved_total,
            "db_size_before_mb": round(size_before_mb, 1),
            "db_size_after_mb": round(size_after_mb, 1),
            "archive_size_mb": round(arch_size_mb, 1),
        }
    finally:
        dst.close()
        src.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Losslessly archive old observation_events to a separate DB.")
    parser.add_argument("--db", type=Path, default=APP_DIR / "data" / "hyperflow.sqlite3")
    parser.add_argument("--archive-db", type=Path, default=APP_DIR / "data" / "observation_archive.sqlite3")
    parser.add_argument("--keep-hours", type=float, default=12.0, help="Keep latest N hours in live DB.")
    parser.add_argument("--batch-size", type=int, default=10_000, help="Rows per chunk (10k keeps RAM very low).")
    parser.add_argument("--apply", action="store_true", help="Copy+verify+move old rows into archive DB.")
    parser.add_argument("--no-vacuum", action="store_true")
    args = parser.parse_args()

    res = archive_obs_events(
        args.db,
        args.archive_db,
        keep_hours=args.keep_hours,
        batch_size=args.batch_size,
        apply=args.apply,
        vacuum=not args.no_vacuum,
    )
    print(f"=== ARCHIVE OBS EVENTS {'DRY-RUN' if res['dry_run'] else 'COMPLETE'} ===")
    for k, v in res.items():
        print(f"  {k:22s}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
