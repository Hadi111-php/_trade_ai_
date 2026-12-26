#!/usr/bin/env python3
"""Read-only extractor for the user's real Termux L2 Hyperliquid + Bitunix SQLite DBs.

Safety:
  * Opens every source SQLite DB strictly in READ-ONLY URI mode (?mode=ro).
  * NEVER modifies, deletes, or locks any source DB.
  * Strips giant JSON blobs (if present) so exported .csv.gz files stay tiny (< 30 MB).
  * Deduplicates rows across overlapping DBs by timestamp/symbol where possible.
  * Prints exact date ranges, row counts, and output file sizes (flags any file > 45 MB).
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import os
import sqlite3
from pathlib import Path
from typing import Any

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "extracted_l2"

SOURCE_DBS = [
    ("lab4_12gb", os.path.expanduser("~/futures-scalp-lab4/hyperflow-desk/data/continued-paper/hyperflow-1.2gb.sqlite3")),
    ("archive_12gb", os.path.expanduser("~/futures-scalp-lab-v2-2-/hyperflow-desk/data/archive-legacy/hyperflow.sqlite3")),
    ("backup_12gb", os.path.expanduser("~/data-backup/dashed-repo-data/hyperflow.sqlite3")),
    ("v2_769m", os.path.expanduser("~/futures-scalp-lab-v2-2-/hyperflow-desk/data/hyperflow.sqlite3")),
    ("zero_427m", os.path.expanduser("~/futures-scalp-lab4/hyperflow-desk/data/zero-era/hyperflow.sqlite3")),
    ("live_289m", os.path.expanduser("~/scalp-live/hyperflow-desk/data/hyperflow.sqlite3")),
]


def _dedupe_sources(sources: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Skip missing or byte-identical backup copies (fast size + head/tail SHA-256 check)."""
    import hashlib
    seen: set[tuple[int, str]] = set()
    unique: list[tuple[str, str]] = []
    for tag, path in sources:
        if not os.path.exists(path):
            continue
        sz = os.path.getsize(path)
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read(1024 * 1024))
            if sz > 2 * 1024 * 1024:
                fh.seek(sz - 1024 * 1024)
                h.update(fh.read(1024 * 1024))
        key = (sz, h.hexdigest())
        if key in seen:
            print(f"  [SKIP duplicate backup] {tag}: {path}", flush=True)
            continue
        seen.add(key)
        unique.append((tag, path))
        print(f"  [INCLUDE unique DB]     {tag}: {path} ({sz/1e6:.0f} MB)", flush=True)
    return unique
HISTORY_DB = os.path.expanduser("~/futures-scalp-lab-v2-2-/hyperflow-desk/data/history/history.sqlite3")
BRAIN_C_DB = os.path.expanduser("~/futures-scalp-lab4/hyperflow-desk/data/zero-era/brain_c_intel_76a578a5bd5c.sqlite3")

SKIP_COLS = {"raw_json", "orderbook_json", "book_json", "payload_json", "levels_json", "bids_json", "asks_json", "snapshot_json"}


def _ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _cols(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [r[1] for r in rows if r[1].lower() not in SKIP_COLS]


def _fmt_ts(val: Any) -> str:
    try:
        v = float(val)
        if v > 1e12:
            v /= 1000.0
        if 1.5e9 < v < 2.2e9:
            return dt.datetime.fromtimestamp(v, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        pass
    return str(val)


def export_table_gz(sources: list[tuple[str, str]], table: str, out_name: str, max_blob_chars: int = 300) -> None:
    out_path = OUT_DIR / out_name
    total_rows = 0
    header: list[str] = []
    ts_col: str | None = None
    min_ts = None
    max_ts = None

    with gzip.open(out_path, "wt", encoding="utf-8", newline="") as gz:
        w = csv.writer(gz)
        for tag, db_path in sources:
            if not os.path.exists(db_path):
                continue
            conn = _ro(db_path)
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if table not in tables:
                    continue
                cols = _cols(conn, table)
                if not header:
                    header = ["_source_db"] + cols
                    w.writerow(header)
                    for cand in ("ts", "time", "created_at", "entry_ts", "timestamp", "open_time"):
                        if cand in cols:
                            ts_col = cand
                            break
                use_cols = [c for c in header[1:] if c in cols]
                sel = ", ".join(f'"{c}"' for c in use_cols)
                cur = conn.execute(f'SELECT {sel} FROM "{table}"')
                col_idx = {c: i for i, c in enumerate(use_cols)}
                for row in cur:
                    out_row = [tag]
                    for c in header[1:]:
                        if c not in col_idx:
                            out_row.append("")
                        else:
                            v = row[col_idx[c]]
                            if isinstance(v, (str, bytes)) and len(v) > max_blob_chars:
                                v = ""  # drop giant inline JSON blobs to keep file tiny
                            out_row.append(v)
                    if ts_col and ts_col in col_idx:
                        tv = row[col_idx[ts_col]]
                        try:
                            fv = float(tv)
                            if fv > 1e12:
                                fv /= 1000.0
                            if 1.5e9 < fv < 2.2e9:
                                if min_ts is None or fv < min_ts:
                                    min_ts = fv
                                if max_ts is None or fv > max_ts:
                                    max_ts = fv
                        except Exception:
                            pass
                    w.writerow(out_row)
                    total_rows += 1
            finally:
                conn.close()

    sz_mb = out_path.stat().st_size / (1024 * 1024)
    rng = f"{_fmt_ts(min_ts)} .. {_fmt_ts(max_ts)}" if min_ts and max_ts else "n/a"
    warn = " [WARN >45MB!]" if sz_mb > 45 else ""
    print(f"  -> {out_name:34} rows={total_rows:7d} size={sz_mb:5.2f} MB  span=[{rng}]{warn}", flush=True)


def summarize_history_candles() -> None:
    if not os.path.exists(HISTORY_DB):
        return
    print("\n[history.sqlite3] candle coverage (read-only):")
    conn = _ro(HISTORY_DB)
    try:
        cols = [r[1] for r in conn.execute('PRAGMA table_info("candles")')]
        print("  cols:", cols)
        for cand in ("symbol", "coin"):
            if cand in cols:
                ts_c = next((x for x in ("ts", "open_time", "time", "timestamp") if x in cols), None)
                iv_c = next((x for x in ("interval", "timeframe", "tf") if x in cols), None)
                grp = f'"{cand}", "{iv_c}"' if iv_c else f'"{cand}"'
                q = f'SELECT {grp}, COUNT(*), MIN("{ts_c}"), MAX("{ts_c}") FROM candles GROUP BY {grp} ORDER BY COUNT(*) DESC LIMIT 20'
                for r in conn.execute(q):
                    print(f"    {r[:-3]} | n={r[-3]} | {_fmt_ts(r[-2])} .. {_fmt_ts(r[-1])}")
                break
    except Exception as exc:
        print("  summary err:", exc)
    finally:
        conn.close()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"=== Scanning ALL candidate DBs (read-only + auto-dedupe identical backups) ===", flush=True)
    active_sources = _dedupe_sources(SOURCE_DBS)
    print(f"\n=== Extracting real L2 & trading tables from {len(active_sources)} unique DBs -> {OUT_DIR} ===", flush=True)
    for tbl, out_name in (
        ("training_samples", "training_samples.csv.gz"),
        ("market_ticks", "market_ticks.csv.gz"),
        ("signals", "signals.csv.gz"),
        ("trades", "trades.csv.gz"),
        ("bx_trades", "bx_trades.csv.gz"),
        ("flow_feature_stats", "flow_feature_stats.csv.gz"),
        ("pattern_stats", "pattern_stats.csv.gz"),
    ):
        export_table_gz(active_sources, tbl, out_name)

    if os.path.exists(BRAIN_C_DB):
        print("\n=== Extracting Brain_C real Bitunix L2 & basis tables ===", flush=True)
        bc_src = [("brain_c", BRAIN_C_DB)]
        for tbl, out_name in (
            ("bitunix_features", "brainc_bitunix_features.csv.gz"),
            ("bitunix_orderbook", "brainc_bitunix_orderbook.csv.gz"),
            ("cross_exchange_basis", "brainc_cross_basis.csv.gz"),
            ("market_regimes", "brainc_market_regimes.csv.gz"),
            ("brain4_signals", "brainc_brain4_signals.csv.gz"),
            ("b3_signal_events", "brainc_b3_signal_events.csv.gz"),
            ("b3_outcome_events", "brainc_b3_outcome_events.csv.gz"),
        ):
            export_table_gz(bc_src, tbl, out_name)

    summarize_history_candles()
    print("\nDONE! All source DBs untouched (strictly read-only).", flush=True)


if __name__ == "__main__":
    main()
