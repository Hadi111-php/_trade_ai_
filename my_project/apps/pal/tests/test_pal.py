"""PAL Phase-2 tests: config, timestamps, read-only bus, data quality.

All market rows here come from tests/fixtures.py (SYNTHETIC, tests only).
"""
from __future__ import annotations

import copy
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(HERE))

from pal import config as pal_config  # noqa: E402
from pal.bus import RawMarketBus, SourceNotFound, UnavailableError, open_readonly  # noqa: E402
from pal.timeutil import normalize_ts, to_iso_utc  # noqa: E402
import fixtures  # noqa: E402

def _raw_cfg() -> dict:
    import json
    with open(pal_config.DEFAULT_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


class ConfigTests(unittest.TestCase):
    def test_default_config_loads_with_absolute_paths(self):
        cfg = pal_config.load()
        rp = cfg["resolved_paths"]
        self.assertTrue(rp["raw_market_db"].endswith("scalp-live/hyperflow-desk-rebuild/data/raw_market.sqlite3"))
        self.assertTrue(os.path.isabs(rp["database"]))
        self.assertTrue(rp["database"].startswith(str(APP_ROOT)))

    def test_rejects_live_execution(self):
        cfg = _raw_cfg()
        cfg["execution"]["enabled"] = True
        with self.assertRaises(pal_config.ConfigError):
            pal_config.validate(cfg)

    def test_rejects_secret_like_keys(self):
        cfg = _raw_cfg()
        cfg["brain_integration"]["api_key"] = "x"
        with self.assertRaises(pal_config.ConfigError):
            pal_config.validate(cfg)

    def test_rejects_unknown_exchange(self):
        cfg = _raw_cfg()
        cfg["data_sources"]["binance"] = {"enabled": True}
        with self.assertRaises(pal_config.ConfigError):
            pal_config.validate(cfg)

    def test_rejects_synthetic_data(self):
        cfg = _raw_cfg()
        cfg["synthetic_data_allowed"] = True
        with self.assertRaises(pal_config.ConfigError):
            pal_config.validate(cfg)

    def test_rejects_non_read_only_brain_integration(self):
        cfg = _raw_cfg()
        cfg["brain_integration"]["read_only"] = False
        with self.assertRaises(pal_config.ConfigError):
            pal_config.validate(cfg)


class TimestampTests(unittest.TestCase):
    def test_units_are_inferred_and_reported(self):
        dt, unit, err = normalize_ts(1767225600123)
        self.assertEqual((unit, err), ("ms", None))
        self.assertEqual(to_iso_utc(dt), "2026-01-01T00:00:00.123Z")
        dt, unit, _ = normalize_ts(1767225600)
        self.assertEqual(unit, "s")
        self.assertEqual(to_iso_utc(dt), "2026-01-01T00:00:00.000Z")
        dt, unit, _ = normalize_ts(1767225600000000)
        self.assertEqual(unit, "us")

    def test_iso_and_failures(self):
        dt, unit, _ = normalize_ts("2026-01-01T00:00:00Z")
        self.assertEqual(unit, "iso8601")
        self.assertEqual(to_iso_utc(dt), "2026-01-01T00:00:00.000Z")
        self.assertEqual(normalize_ts(None)[2], "NULL")
        self.assertEqual(normalize_ts("garbage")[2], "BAD_STRING")
        self.assertEqual(normalize_ts(float("nan"))[2], "NONFINITE")
        self.assertEqual(normalize_ts(12)[2], "OUT_OF_RANGE")


class BusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _db(self, name="raw.sqlite3", **kw) -> Path:
        return fixtures.build(self.dir / name, **kw)

    def _hl_trades(self):
        return [
            # valid, ms epoch, recv 127 ms after exchange
            dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600123, recv_ts=1767225600250, price=100.5, size=0.2,
                 side="BUY", side_raw="B", trade_id="41"),
            # out of order vs row 1; valid
            dict(id=2, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600000, recv_ts=1767225600260, price=100.4, size=1,
                 side="SELL", side_raw="A", trade_id="42"),
            # exact replay of row 2 (same symbol, id and content) -> kept, flagged invalid
            dict(id=3, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600000, recv_ts=1767225600310, price=100.4, size=1,
                 side="SELL", side_raw="A", trade_id="42"),
            # negative price, bad side, no trade_id -> kept, flagged invalid
            dict(id=4, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600400, recv_ts=1767225600410, price=-1, size=0.1,
                 side="HOLD", side_raw="?", trade_id=None),
        ]

    def test_missing_database_fails_closed_and_is_not_created(self):
        missing = self.dir / "nope.sqlite3"
        bus = RawMarketBus(missing)
        with self.assertRaises(SourceNotFound):
            bus.capabilities("hyperliquid")
        self.assertFalse(missing.exists())

    def test_capability_map_hyperliquid(self):
        db = self._db(raw_trades=self._hl_trades(),
                      raw_context=[dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                                        exchange_ts="2026-01-01T00:00:00Z", recv_ts="2026-01-01T00:00:00.200Z",
                                        mark_price=100.5, funding_rate=0.0001, open_interest=1234.5)])
        cap = RawMarketBus(db).capabilities("hyperliquid")
        self.assertNotIn("quotes", cap["categories"])
        self.assertEqual(cap["categories"]["trades"]["fields"]["price"], "AVAILABLE")
        self.assertEqual(cap["categories"]["books"]["status"], "NO_ROWS")
        self.assertEqual(cap["spec_items"]["funding"], "AVAILABLE")
        self.assertEqual(cap["spec_items"]["all_mids"], "UNAVAILABLE (not in schema)")
        self.assertIn("candles", cap["not_in_schema"])

    def test_capability_map_bitunix_null_is_empty_not_zero(self):
        db = self._db(raw_quotes=[
            dict(id=1, source="bitunix", symbol="BTC", contract_symbol="BTCUSDT", exchange_ts=1767225600000,
                 recv_ts=1767225600050, last_price=100, mark_price=100.1, index_price=100.05,
                 best_bid=99.9, best_ask=100.1, funding_rate=0.0001, open_interest=None),
        ])
        cap = RawMarketBus(db).capabilities("bitunix")
        self.assertEqual(cap["categories"]["quotes"]["fields"]["mark_price"], "AVAILABLE")
        self.assertEqual(cap["categories"]["quotes"]["fields"]["open_interest"], "EMPTY")
        self.assertEqual(cap["categories"]["trades"]["status"], "NO_ROWS")

    def test_missing_table_is_unavailable_not_crash(self):
        db = self._db(drop=("raw_quotes",))
        bus = RawMarketBus(db)
        cap = bus.capabilities("bitunix")
        self.assertEqual(cap["categories"]["quotes"]["status"], "UNAVAILABLE")
        with self.assertRaises(UnavailableError):
            list(bus.iter_events("bitunix", "quotes"))

    def test_trade_normalization_and_timestamps(self):
        db = self._db(raw_trades=self._hl_trades()[:1])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "trades"))[0]
        self.assertEqual(ev["exchange"], "HYPERLIQUID")
        self.assertEqual(ev["data_type"], "trades")
        self.assertIsNone(ev["sequence"])  # Hyperliquid trade_id is a tx hash, not a sequence
        self.assertEqual(ev["payload"]["tx_hash"], "41")
        self.assertEqual(ev["payload"]["side"], "BUY")
        self.assertEqual(ev["payload"]["side_raw"], "B")
        ts = ev["timestamps"]
        self.assertEqual(ts["exchange"], "2026-01-01T00:00:00.123Z")
        self.assertEqual(ts["exchange_unit"], "ms")
        self.assertEqual(ts["receive_delay_ms"], 127.0)
        self.assertIsNotNone(ts["processed"])
        self.assertTrue(ev["data_quality"]["valid"])
        self.assertEqual(ev["data_quality"]["timestamp_uncertainty_ms"], None)

    def test_out_of_order_duplicate_and_invalid_rows_are_kept_and_flagged(self):
        db = self._db(raw_trades=self._hl_trades())
        events = list(RawMarketBus(db).iter_events("hyperliquid", "trades"))
        self.assertEqual(len(events), 4)  # nothing silently dropped
        q1, q2, q3, q4 = (e["data_quality"] for e in events)
        self.assertTrue(q1["valid"])
        self.assertTrue(q2["valid"])
        self.assertIn("OUT_OF_ORDER", q2["warnings"])
        self.assertFalse(q3["valid"])
        self.assertIn("DUPLICATE_TRADE_ID", q3["fatal_issues"])
        self.assertFalse(q4["valid"])
        self.assertIn("INVALID_PRICE", q4["fatal_issues"])
        self.assertIn("INVALID_SIDE", q4["fatal_issues"])
        self.assertIn("trade_id", q4["missing_fields"])
        self.assertIsNone(events[3]["sequence"])

    def test_hyperliquid_hash_is_not_a_key_only_exact_fill_replay_is_duplicate(self):
        base = dict(source="hyperliquid", contract_symbol="X", recv_ts=1767225600250, side_raw="B")
        db = self._db(raw_trades=[
            dict(id=1, symbol="BTC", exchange_ts=1767225600100, price=100, size=1, side="BUY", trade_id="0xabc", **base),
            # same tx hash, other fill (different size): valid, not a duplicate
            dict(id=2, symbol="BTC", exchange_ts=1767225600100, price=100, size=0.5, side="BUY", trade_id="0xabc", **base),
            # same tx hash on another symbol: valid
            dict(id=3, symbol="ETH", exchange_ts=1767225600100, price=10, size=1, side="BUY", trade_id="0xabc", **base),
            # exact replay of row 1: duplicate
            dict(id=4, symbol="BTC", exchange_ts=1767225600100, price=100, size=1, side="BUY", trade_id="0xabc", **base),
        ])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "trades"))
        self.assertTrue(all(e["data_quality"]["valid"] for e in ev[:3]))
        self.assertEqual(ev[1]["data_quality"]["warnings"], [])
        self.assertFalse(ev[3]["data_quality"]["valid"])
        self.assertIn("DUPLICATE_TRADE_ID", ev[3]["data_quality"]["fatal_issues"])
        self.assertEqual(ev[0]["payload"]["tx_hash"], "0xabc")

    def test_bitunix_trade_id_reuse_is_warning_not_duplicate(self):
        db = self._db(raw_trades=[
            dict(id=1, source="bitunix", symbol="BTC", contract_symbol="BTCUSDT", exchange_ts=1767225600000,
                 recv_ts=1767225600050, price=100, size=1, side="BUY", side_raw="BUY", trade_id="7"),
            dict(id=2, source="bitunix", symbol="BTC", contract_symbol="BTCUSDT", exchange_ts=1767225600100,
                 recv_ts=1767225600150, price=101, size=2, side="SELL", side_raw="SELL", trade_id="7"),
        ])
        ev = list(RawMarketBus(db).iter_events("bitunix", "trades"))
        self.assertTrue(ev[1]["data_quality"]["valid"])
        self.assertIn("TRADE_ID_REUSED", ev[1]["data_quality"]["warnings"])

    def test_null_exchange_ts_is_explicit_warning_and_uses_received_time(self):
        db = self._db(raw_context=[dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                                        exchange_ts=None, recv_ts=1798645147.0889447,
                                        mark_price=48808.2, funding_rate=1.25e-05, open_interest=53506.7)])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "context"))[0]
        self.assertTrue(ev["data_quality"]["valid"])
        self.assertIn("EXCHANGE_TS_UNAVAILABLE", ev["data_quality"]["warnings"])
        self.assertIn("exchange_ts", ev["data_quality"]["missing_fields"])
        self.assertIsNone(ev["timestamps"]["exchange"])
        self.assertEqual(ev["timestamps"]["event_time_source"], "received")
        self.assertIsNotNone(ev["timestamps"]["received"])

    def test_crossed_and_malformed_books(self):
        db = self._db(raw_books=[
            dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600000, recv_ts=1767225600100, best_bid=100.4, best_ask=100.6,
                 bids_json='[[100.4,2],[100.3,5]]', asks_json='[[100.6,1]]', levels_truncated=0),
            dict(id=2, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600200, recv_ts=1767225600300, best_bid=101, best_ask=100,
                 bids_json='[[101,1]]', asks_json='[[100,1]]', levels_truncated=1),
            dict(id=3, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                 exchange_ts=1767225600400, recv_ts=1767225600500, best_bid=100, best_ask=101,
                 bids_json='not json', asks_json='[[101,1]]', levels_truncated=0),
        ])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "books"))
        self.assertTrue(ev[0]["data_quality"]["valid"])
        self.assertEqual(ev[0]["payload"]["bids"], [[100.4, 2.0], [100.3, 5.0]])
        self.assertIn("CROSSED_BOOK", ev[1]["data_quality"]["fatal_issues"])
        self.assertIn("LEVELS_TRUNCATED", ev[1]["data_quality"]["warnings"])
        self.assertIn("BAD_BOOK_JSON", ev[2]["data_quality"]["fatal_issues"])

    def test_seconds_unit_recv_before_exchange_and_high_delay(self):
        db = self._db(raw_trades=[
            dict(id=1, source="bitunix", symbol="BTC", contract_symbol="BTCUSDT",
                 exchange_ts=1767225600, recv_ts=1767225599, price=50, size=2, side="SELL",
                 side_raw="2", trade_id="7"),
        ])
        ev = list(RawMarketBus(db).iter_events("bitunix", "trades"))[0]
        self.assertEqual(ev["timestamps"]["exchange_unit"], "s")
        self.assertIn("RECV_BEFORE_EXCHANGE", ev["data_quality"]["warnings"])
        self.assertLess(ev["timestamps"]["receive_delay_ms"], 0)

        db2 = self._db(name="raw2.sqlite3", raw_trades=self._hl_trades()[:1])
        ev2 = list(RawMarketBus(db2, max_receive_delay_ms=100).iter_events("hyperliquid", "trades"))[0]
        self.assertIn("HIGH_RECEIVE_DELAY", ev2["data_quality"]["warnings"])

    def test_iso_timestamps_for_context(self):
        db = self._db(raw_context=[dict(id=1, source="hyperliquid", symbol="BTC", contract_symbol="BTC-PERP",
                                        exchange_ts="2026-01-01T00:00:00Z", recv_ts="2026-01-01T00:00:00.200Z",
                                        mark_price=100.5, funding_rate=None, open_interest=10)])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "context"))[0]
        self.assertEqual(ev["timestamps"]["exchange_unit"], "iso8601")
        self.assertEqual(ev["timestamps"]["receive_delay_ms"], 200.0)
        self.assertIsNone(ev["payload"]["funding_rate"])
        self.assertIn("funding_rate", ev["data_quality"]["missing_fields"])

    def test_gaps_valid_and_invalid_range(self):
        db = self._db(raw_gaps=[
            dict(id=1, source="hyperliquid", symbol="BTC", kind="stream", start_ts=1767225600000,
                 end_ts=1767225660000, reason="ws_disconnect"),
            dict(id=2, source="hyperliquid", symbol="BTC", kind="stream", start_ts=1767225700000,
                 end_ts=1767225600000, reason="clock"),
        ])
        ev = list(RawMarketBus(db).iter_events("hyperliquid", "gaps"))
        self.assertEqual(ev[0]["payload"]["duration_ms"], 60000.0)
        self.assertTrue(ev[0]["data_quality"]["valid"])
        self.assertIn("INVALID_GAP_RANGE", ev[1]["data_quality"]["fatal_issues"])

    def test_source_filter_isolated(self):
        db = self._db(raw_trades=self._hl_trades()[:1] + [
            dict(id=9, source="bitunix", symbol="BTC", contract_symbol="BTCUSDT",
                 exchange_ts=1767225600000, recv_ts=1767225600050, price=99, size=1, side="BUY",
                 side_raw="BUY", trade_id="x")])
        self.assertEqual(len(list(RawMarketBus(db).iter_events("hyperliquid", "trades"))), 1)
        self.assertEqual(len(list(RawMarketBus(db).iter_events("bitunix", "trades"))), 1)

    def test_bus_is_read_only_and_file_unchanged(self):
        db = self._db(raw_trades=self._hl_trades())
        before = (db.stat().st_size, db.stat().st_mtime_ns)
        bus = RawMarketBus(db)
        list(bus.iter_events("hyperliquid", "trades"))
        bus.capabilities("hyperliquid")
        self.assertEqual((db.stat().st_size, db.stat().st_mtime_ns), before)
        with closing(open_readonly(db)) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO raw_trades (source) VALUES ('hyperliquid')")
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM raw_trades")

    def test_no_fabricated_rows_for_empty_source(self):
        db = self._db(raw_trades=self._hl_trades()[:1])
        self.assertEqual(list(RawMarketBus(db).iter_events("bitunix", "trades")), [])


if __name__ == "__main__":
    unittest.main()
