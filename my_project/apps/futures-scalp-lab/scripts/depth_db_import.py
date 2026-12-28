"""ورود CSVهای ضبط دفتر سفارش به SQLite (idempotent، فقط افزودن).

- جدول depth_snapshots با کلید یکتا (symbol, recv_ts_ms): ورود دوباره‌ی همان فایل ردیف تکراری نمی‌سازد.
- جدول imports: نام فایل، sha256، تعداد ردیف وارد شده و زمان ورود (ممیزی).
- هیچ ردیفی حذف یا بازنویسی نمی‌شود (INSERT OR IGNORE).
"""
from __future__ import annotations

import argparse, csv, glob, hashlib, os, sqlite3, sys, time

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS depth_snapshots(
  symbol TEXT NOT NULL, recv_ts_ms INTEGER NOT NULL, recv_utc TEXT,
  best_bid REAL, best_ask REAL, mid REAL, spread_bps REAL,
  bid_depth_5 REAL, ask_depth_5 REAL, imb_5 REAL,
  bid_depth_15 REAL, ask_depth_15 REAL, imb_15 REAL, raw_json TEXT,
  source_file TEXT NOT NULL,
  PRIMARY KEY(symbol, recv_ts_ms));
CREATE INDEX IF NOT EXISTS ix_depth_ts ON depth_snapshots(recv_ts_ms);
CREATE TABLE IF NOT EXISTS imports(
  id INTEGER PRIMARY KEY, file TEXT NOT NULL, sha256 TEXT NOT NULL,
  rows_in_file INTEGER, rows_inserted INTEGER, imported_at_ms INTEGER NOT NULL);
"""


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def import_file(con: sqlite3.Connection, path: str) -> dict:
    digest = sha256(path)
    done = con.execute("SELECT rows_inserted FROM imports WHERE file=? AND sha256=? ORDER BY id DESC LIMIT 1",
                       (os.path.basename(path), digest)).fetchone()
    if done is not None:
        return {"file": os.path.basename(path), "skipped": "same sha256 already imported"}
    name = os.path.basename(path)
    n_in = n_ins = 0
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        for r in rd:
            n_in += 1
            cur = con.execute(
                "INSERT OR IGNORE INTO depth_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["symbol"], int(r["recv_ts_ms"]), r["recv_utc"], float(r["best_bid"]), float(r["best_ask"]),
                 float(r["mid"]), float(r["spread_bps"]) if r["spread_bps"] else None,
                 float(r["bid_depth_5"]), float(r["ask_depth_5"]), float(r["imb_5"]) if r["imb_5"] else None,
                 float(r["bid_depth_15"]), float(r["ask_depth_15"]), float(r["imb_15"]) if r["imb_15"] else None,
                 r["raw_json"], name))
            n_ins += cur.rowcount
    con.execute("INSERT INTO imports(file, sha256, rows_in_file, rows_inserted, imported_at_ms) VALUES (?,?,?,?,?)",
                (name, digest, n_in, n_ins, int(time.time() * 1000)))
    con.commit()
    return {"file": name, "rows_in_file": n_in, "rows_inserted": n_ins}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    con = sqlite3.connect(os.path.expanduser(a.db))
    con.executescript(SCHEMA)
    for p in sorted(glob.glob(os.path.join(os.path.expanduser(a.dir), "bitunix_depth_*.csv"))):
        print(import_file(con, p))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
