"""Generation 2 repair tests: corrected 1.1.0 versions, no-decision detection, holdout guard.

Development only. These tests never read the November holdout.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pal.lab import gen2, holdout_guard as hg  # noqa: E402
from pal.lab.contract import validate_record  # noqa: E402
from pal.lab.registry import AlgorithmRegistry  # noqa: E402


def _n(p: dict) -> int:
    return max(4, int(round(p["window_s"] / p["sample_s"])) + 1)


class CorrectedVersions(unittest.TestCase):
    def test_1_0_0_is_unreachable_for_the_gates(self):
        # Recorded as known no-decision versions (kept, never deleted).
        p5 = gen2.build_record("ALG-G2-05", "1.0.0")["parameters"]
        p7 = gen2.build_record("ALG-G2-07", "1.0.0")["parameters"]
        self.assertLess(_n(p5), p5["min_samples"])
        self.assertLess(_n(p7), p7["min_segment"])
        self.assertIn("ALG-G2-05", gen2.KNOWN_NO_DECISION["1.0.0"])
        self.assertIn("ALG-G2-07", gen2.KNOWN_NO_DECISION["1.0.0"])

    def test_1_1_0_gates_reachable(self):
        p5 = gen2.build_record("ALG-G2-05", "1.1.0")["parameters"]
        p7 = gen2.build_record("ALG-G2-07", "1.1.0")["parameters"]
        self.assertGreaterEqual(_n(p5), p5["min_samples"])
        self.assertGreaterEqual(_n(p7), p7["min_segment"])

    def test_only_window_changes_and_thresholds_are_preserved(self):
        for aid in ("ALG-G2-05", "ALG-G2-07"):
            a = gen2.build_record(aid, "1.0.0")["parameters"]
            b = gen2.build_record(aid, "1.1.0")["parameters"]
            self.assertEqual({k for k in a if a[k] != b[k]}, {"window_s"}, aid)

    def test_versions_have_distinct_content_and_unchanged_base(self):
        r0 = gen2.build_record("ALG-G2-05", "1.0.0")
        r1 = gen2.build_record("ALG-G2-05", "1.1.0")
        self.assertNotEqual(r0["parameters"], r1["parameters"])
        self.assertEqual(r0["version"], "1.0.0")
        self.assertEqual(r1["version"], "1.1.0")
        # Base build is still 1.0.0 for every algorithm (no silent change to the default).
        self.assertEqual(gen2.build_record("ALG-G2-05")["parameters"]["window_s"], 1800)

    def test_new_records_validate_against_contract(self):
        for aid in ("ALG-G2-05", "ALG-G2-07"):
            rec = gen2.build_record(aid, "1.1.0")
            validate_record(rec, gen2.catalog())

    def test_only_overridden_algorithms_have_a_new_version(self):
        from pal.lab.cli import _catalog  # the same merged catalog the CLI uses
        reg = AlgorithmRegistry(ROOT / "algorithms" / "registry", set(_catalog()))
        for aid in gen2.gen2_ids():
            versions = sorted(r["version"] for r in reg.list_all() if r["algorithm_id"] == aid)
            if aid in ("ALG-G2-05", "ALG-G2-07"):
                self.assertEqual(versions, ["1.0.0", "1.1.0"], aid)
            else:
                self.assertEqual(versions, ["1.0.0"], aid)

    def test_registry_has_both_versions_on_disk(self):
        reg = AlgorithmRegistry(ROOT / "algorithms" / "registry", set(gen2.catalog()))
        for aid in ("ALG-G2-05", "ALG-G2-07"):
            for v in ("1.0.0", "1.1.0"):
                self.assertEqual(reg.load(aid, v)["version"], v)
            # The on-disk 1.1.0 equals the generated record (no drift).
            on_disk = reg.load(aid, "1.1.0")
            gen = gen2.build_record(aid, "1.1.0")
            self.assertEqual(on_disk["parameters"], gen["parameters"])


class HoldoutGuard(unittest.TestCase):
    def _plan(self):
        return {"plan_id": "T", "periods": {"test": ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"]},
                "dataset": {"file_sha256": "ab"}}

    def test_second_consumption_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            led = Path(d) / "ledger.json"
            hg.consume(self._plan(), led, run_id="r1", authorized_by="t")
            with self.assertRaises(hg.HoldoutError):
                hg.consume(self._plan(), led, run_id="r2", authorized_by="t")
            self.assertEqual(len(json.loads(led.read_text())["entries"]), 1)

    def test_same_period_with_different_dataset_is_still_refused(self):
        with tempfile.TemporaryDirectory() as d:
            led = Path(d) / "ledger.json"
            hg.consume(self._plan(), led, run_id="r1", authorized_by="t")
            other = self._plan()
            other["dataset"]["file_sha256"] = "cd"
            # Same period but a different dataset is still refused: the period is the holdout.
            with self.assertRaises(hg.HoldoutError):
                hg.consume(other, led, run_id="r2", authorized_by="t")

    def test_development_refuses_holdout_period(self):
        with self.assertRaises(hg.HoldoutError):
            hg.assert_dev_only("tune", "test")
        hg.assert_dev_only("tune", "validation")  # allowed

    def test_committed_ledger_blocks_the_november_holdout(self):
        led = ROOT / "docs" / "repro" / "holdout_ledger.json"
        plan = json.loads((ROOT / "config" / "gen2_research_run.json").read_text())
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "ledger.json"
            copy.write_text(led.read_text())
            with self.assertRaises(hg.HoldoutError):
                hg.consume(plan, copy, run_id="repeat", authorized_by="t")


if __name__ == "__main__":
    unittest.main()
