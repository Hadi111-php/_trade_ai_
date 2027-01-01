"""Offline loader and two-arm policy tests. Uses temp files only; no network, no repo data writes."""
import csv
import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path

from pal.lab import builtin
from pal.lab.offline import OfflineDataError, build_dataset, parse_bars, read_verified_rows
from pal.lab.dataset import Dataset
from pal.lab.evaluate import evaluate
from pal.lab.experiments import ExperimentStore, run_experiment
from pal.lab.registry import AlgorithmRegistry
from pal.lab.sdk import Algorithm

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lab import COST, FEE_MAP, IMPL, LAB, obs, tiny_ds  # reuse fixtures


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        w.writerows(rows)


class OfflineLoaderTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.csv = self.root / "bitunix_BTC_2026-08.csv"
        _write_csv(self.csv, [
            [1000, 100, 101, 99, 100.5, 1],     # good
            [1060, 100, 101, 99, 100.7, 1],     # good
            [1120, 100, 90, 99, 100, 1],        # bad_ohlc: high 90 < open 100 -> dropped, not repaired
            [1180, 100, 101, 99, 100.9, 1],     # good
            [1240, 0, 101, 99, 100, 1],         # non_positive
        ])
        self.sha = _sha(self.csv)
        self.entry = {"exchange": "bitunix", "path": self.csv.name, "sha256": self.sha,
                      "quality": {"timestamp_unit_detected": "s"}, "provenance": {"status": "UNVERIFIED"},
                      "_manifest": "test"}

    def tearDown(self):
        self._td.cleanup()

    def test_sha256_mismatch_raises_before_reading(self):
        bad = dict(self.entry, sha256="0" * 64)
        with self.assertRaises(OfflineDataError):
            read_verified_rows(self.root, bad)

    def test_missing_file_raises(self):
        with self.assertRaises(OfflineDataError):
            read_verified_rows(self.root, dict(self.entry, path="nope.csv"))

    def test_bar_available_at_open_plus_resolution(self):
        from pal.lab import offline as off
        manifest = dict(self.entry, exchange="bitunix", symbol="BTC", period="2026-08")
        orig = off.select_entries
        off.select_entries = lambda *a, **k: [manifest]
        try:
            ds = build_dataset(root=self.root, manifests=[manifest], venues=["bitunix"], symbol="BTC",
                               period="2026-08", resolution_ms=60000)
        finally:
            off.select_entries = orig
        ser = ds.series("bitunix", "BTC")
        # first bar opens at 1000 s -> close/available at 1060 s (open + 60 s)
        self.assertEqual(ser.avail[0], 1000 * 1000 + 60000)
        self.assertEqual(ser.exch[0], ser.recv[0])

    def test_bad_ohlc_counted_and_dropped_not_repaired(self):
        rows = read_verified_rows(self.root, self.entry)
        bars, counts = parse_bars(rows, "s")
        self.assertEqual(counts["bad_ohlc"], 1)
        self.assertEqual(counts["non_positive"], 1)
        self.assertEqual(counts["kept"], 3)
        self.assertNotIn(1120 * 1000, [b["open_ms"] for b in bars])  # dropped, not patched
        for b in bars:
            self.assertGreaterEqual(b["high"], max(b["open"], b["close"]))

    def test_period_range_expands(self):
        from pal.lab.offline import expand_periods
        self.assertEqual(expand_periods("2026-08..2026-11"), ["2026-08", "2026-09", "2026-10", "2026-11"])
        self.assertEqual(expand_periods("2026-12..2027-01"), ["2026-12", "2027-01"])

    def test_duplicates_counted(self):
        rows = read_verified_rows(self.root, self.entry)
        rows = rows + [rows[1]]  # identical duplicate
        _, counts = parse_bars(rows, "s")
        self.assertEqual(counts["duplicate_identical"], 1)


class DeterministicWriteTests(unittest.TestCase):
    def test_dataset_file_bytes_are_reproducible(self):
        from pal.lab.offline import write_dataset
        ds = tiny_ds([obs("V", t * 1000, 100.0 + t) for t in range(5)], label="REAL", name="det")
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / "a.json.gz", Path(td) / "b.json.gz"
            write_dataset(ds, a)
            write_dataset(ds, b)
            self.assertEqual(_sha(a), _sha(b))           # gzip mtime fixed at 0
            self.assertEqual(gzip.open(a, "rt", encoding="utf-8").read()[:1], "{")


class TwoArmPolicyTests(unittest.TestCase):
    def test_both_arms_share_entries_and_costs(self):
        ds = tiny_ds([obs("V", t * 1000, 100.0 + t * 0.1) for t in range(0, 400)])
        sig = [{"decision_ts_ms": t * 1000, "venue": "V", "symbol": "SYN", "side": "LONG",
                "horizon_s": 10, "reason": "t", "score": 0.0} for t in (10, 50, 90)]
        ev = evaluate(ds, sig, cost_model=COST, venue_fee_map=FEE_MAP)
        base, hedged = ev["base"]["10"], ev["hedged"]["10"]
        self.assertEqual(base["metrics"]["n"], hedged["metrics"]["n"])      # same signals survive both arms
        for tb, th in zip(base["trades"], hedged["trades"]):
            self.assertEqual(tb["entry_ts_ms"], th["entry_ts_ms"])          # same entry price timing
            self.assertFalse(tb["hedged"])                                  # base arm: primary leg only
            self.assertGreaterEqual(th["cost_bps"], tb["cost_bps"])         # hedge leg adds cost, never removes it

    def test_sub_60s_horizon_is_not_testable_on_real_resolution(self):
        ds = tiny_ds([obs("V", t * 1000, 100.0) for t in range(0, 200)], label="REAL", name="r1")
        ds.meta["resolution_ms"] = 60000
        sig = [{"decision_ts_ms": 10000, "venue": "V", "symbol": "SYN", "side": "LONG",
                "horizon_s": 10, "reason": "t", "score": 0.0}]
        ev = evaluate(ds, sig, cost_model=COST, venue_fee_map=FEE_MAP, min_horizon_s=60)
        self.assertEqual(ev["base"]["10"]["status"], "NOT_TESTABLE_YET")
        self.assertEqual(ev["hedged"]["10"]["status"], "NOT_TESTABLE_YET")


class ThreeSourceTests(unittest.TestCase):
    def test_triple_source_alg_not_testable_with_two_roles(self):
        with tempfile.TemporaryDirectory() as td:
            reg = AlgorithmRegistry(Path(td) / "reg", set(IMPL))
            reg.register(builtin.build_record("SYN-ALG-04"))
            store = ExperimentStore(Path(td) / "exp")
            ds = tiny_ds([obs("A", 1000, 100.0), obs("B", 1000, 100.0)], label="SYNTHETIC", name="two_src")
            rec = run_experiment(registry=reg, algorithm_id="SYN-ALG-04", version="1.0.0",
                                 implementations=IMPL, dataset=ds,
                                 params=dict(builtin.SPECS["SYN-ALG-04"]["params"]),
                                 lab_cfg=dict(LAB, roles_synthetic={"A": {"venue": "A", "symbol": "SYN"},
                                                                    "B": {"venue": "B", "symbol": "SYN"}}),
                                 cost_model=COST, store=store)
            self.assertEqual(rec["status"], "NOT_TESTABLE_YET")


if __name__ == "__main__":
    unittest.main()
