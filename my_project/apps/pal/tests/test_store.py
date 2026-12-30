"""PAL Phase-3 tests: pal.db storage, idempotent ingest, append-only, rollback.

Market rows come from tests/fixtures.py (SYNTHETIC, tests only).
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(HERE))

import fixtures  # noqa: E402
from pal import store  # noqa: E402
from pal.bus import RawMarketBus  # noqa: E402


def _trades():
    return [
        dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
             exchange_ts=1767225600123, recv_ts=1767225600250, price=100.5, size=0.2,
             side="BUY", side_raw="B", trade_id="41"),
        dict(id=2, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
             exchange_ts=1767225600000, recv_ts=1767225600260, price=100.4, size=1,
             side="SELL", side_raw="A", trade_id="42"),
        dict(id=3, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
             exchange_ts=1767225600300, recv_ts=1767225600310, price=-1, size=0.5,
             side="HOLD", side_raw="?", trade_id="43"),
    ]


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.raw = fixtures.build(self.dir / "raw.sqlite3", raw_trades=_trades())
        self.bus = RawMarketBus(self.raw)
        self.db = self.dir / "pal" / "pal.db"
        self.conn = store.connect(self.db, forbidden_paths=[self.raw])

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _count(self, table="pal_market_events"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_ingest_stores_all_rows_including_invalid_with_sequential_ids(self):
        run = store.new_run_id()
        stats = store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=run)
        self.assertEqual(stats, {"rows_read": 3, "rows_inserted": 3, "rows_duplicate": 0, "rows_invalid": 1})
        ids = [r[0] for r in self.conn.execute("SELECT event_id FROM pal_market_events ORDER BY id")]
        self.assertEqual(ids, ["PAL-000001", "PAL-000002", "PAL-000003"])
        bad = self.conn.execute("SELECT valid, fatal_issues_json FROM pal_market_events WHERE id = 3").fetchone()
        self.assertEqual(bad["valid"], 0)
        self.assertIn("INVALID_PRICE", bad["fatal_issues_json"])

    def test_rerun_is_idempotent(self):
        store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=store.new_run_id())
        stats = store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=store.new_run_id())
        self.assertEqual(stats["rows_inserted"], 0)
        self.assertEqual(stats["rows_duplicate"], 3)
        self.assertEqual(self._count(), 3)

    def test_event_json_is_full_record_without_guessed_algorithm_fields(self):
        store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=store.new_run_id())
        rec = json.loads(self.conn.execute("SELECT event_json FROM pal_market_events WHERE id = 1").fetchone()[0])
        self.assertEqual(rec["event_id"], "PAL-000001")
        self.assertIsNone(rec["algorithm_id"])
        self.assertIsNone(rec["classification"])
        self.assertEqual(rec["timestamps"]["exchange"], "2026-01-01T00:00:00.123Z")
        self.assertTrue(rec["data_quality"]["valid"])

    def test_market_events_are_append_only(self):
        store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=store.new_run_id())
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE pal_market_events SET valid = 1")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM pal_market_events")
        self.assertEqual(self._count(), 3)

    def test_refuses_source_database_as_storage(self):
        with self.assertRaises(store.StoreError):
            store.connect(self.raw, forbidden_paths=[self.raw])

    def test_source_database_is_not_modified(self):
        before = (self.raw.stat().st_size, self.raw.stat().st_mtime_ns)
        store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=store.new_run_id())
        self.assertEqual((self.raw.stat().st_size, self.raw.stat().st_mtime_ns), before)

    def test_failure_rolls_back_and_is_logged(self):
        class Broken:
            def iter_events(self, source, category, limit=None):
                yield from RawMarketBus(self_raw).iter_events(source, category, limit)
                raise RuntimeError("boom after rows")

        self_raw = self.raw
        run = store.new_run_id()
        with self.assertRaises(RuntimeError):
            store.ingest(self.conn, Broken(), "hyperliquid", "trades", run_id=run)
        self.assertEqual(self._count(), 0)  # nothing partially written
        err = self.conn.execute("SELECT where_at, error FROM pal_error_logs WHERE run_id = ?", (run,)).fetchone()
        self.assertEqual(err["where_at"], "ingest:hyperliquid/trades")
        self.assertIn("boom after rows", err["error"])

    def test_run_log_and_data_quality_rows(self):
        run = store.new_run_id()
        store.start_run(self.conn, run, "test")
        store.ingest(self.conn, self.bus, "hyperliquid", "trades", run_id=run)
        store.finish_run(self.conn, run, "OK", {"ok": True})
        row = self.conn.execute("SELECT status, finished_at_utc FROM pal_execution_logs WHERE run_id = ?", (run,)).fetchone()
        self.assertEqual(row["status"], "OK")
        self.assertIsNotNone(row["finished_at_utc"])
        dq = self.conn.execute("SELECT rows_read, rows_invalid FROM pal_data_quality WHERE ingest_run_id = ?", (run,)).fetchone()
        self.assertEqual((dq["rows_read"], dq["rows_invalid"]), (3, 1))

    def test_all_phase3_tables_exist(self):
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in store.TABLES:
            self.assertIn(t, names)


if __name__ == "__main__":
    unittest.main()
