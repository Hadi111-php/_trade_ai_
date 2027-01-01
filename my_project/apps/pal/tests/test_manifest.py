"""PAL Phase-1 tests: historical data manifest (read-only, provenance UNVERIFIED)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))

from pal import manifest as man  # noqa: E402

REPO_ROOT = APP_ROOT.parents[2]
MANIFEST = APP_ROOT / "manifests" / "bybit_1m_manifest.json"


class ManifestTests(unittest.TestCase):
    def test_repo_manifest_hashes_match_files(self):
        if not MANIFEST.exists():
            self.skipTest("manifest not built")
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "pal_data_manifest_v1")
        self.assertEqual(data["count"], len(data["files"]))
        for entry in data["files"]:
            path = REPO_ROOT / entry["path"]
            if not path.exists():
                self.skipTest(f"data file not present in this checkout: {entry['path']}")
            self.assertEqual(man.sha256_file(path), entry["sha256"], entry["file"])
            self.assertEqual(entry["provenance"]["status"], "UNVERIFIED")
            self.assertFalse(entry["provenance"]["verified"])

    def test_repo_manifest_quality_facts(self):
        if not MANIFEST.exists():
            self.skipTest("manifest not built")
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        for entry in data["files"]:
            q = entry["quality"]
            self.assertEqual(q["duplicate_rows"], 0, entry["file"])
            self.assertEqual(q["gap_events"], 0, entry["file"])
            self.assertEqual(q["bad_ohlc"], 0, entry["file"])
            self.assertEqual(q["non_positive_price"], 0, entry["file"])
            self.assertEqual(q["out_of_order_rows"], 0, entry["file"])
            self.assertEqual(q["aligned_to_minute"], q["unique_timestamps"], entry["file"])

    def test_quality_detects_known_problems_in_labeled_fixture(self):
        # SYNTHETIC fixture: tests the checker only, not market data.
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bybit_SYNTH_2026-01.csv"
            rows = [
                "ts,open,high,low,close,volume",
                "1700000000,10,11,9,10,5",
                "1700000000,10,11,9,10,5",      # duplicate timestamp
                "1700000060,10,9,11,10,5",      # high below close: bad OHLC
                "1700000300,10,11,9,10,0",      # 3-minute jump: gap of 3 missing minutes
                "1700000240,10,11,9,10,5",      # out of order
            ]
            p.write_text("\n".join(rows) + "\n", encoding="utf-8")
            q = man.quality(p)
            self.assertEqual(q["timestamp_unit_detected"], "s")
            self.assertEqual(q["duplicate_rows"], 1)
            self.assertEqual(q["bad_ohlc"], 1)
            self.assertEqual(q["zero_volume_bars"], 1)
            self.assertGreaterEqual(q["gap_events"], 1)
            self.assertEqual(q["out_of_order_rows"], 1)

    def test_millisecond_unit_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bybit_SYNTH_1m.csv"
            p.write_text("timestamp,open,high,low,close,volume\n1700000000000,10,11,9,10,5\n"
                         "1700000060000,10,11,9,10,5\n", encoding="utf-8")
            q = man.quality(p)
            self.assertEqual(q["timestamp_unit_detected"], "ms")
            self.assertEqual(q["unique_timestamps"], 2)

    def test_manifest_is_read_only_on_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "bybit_SYNTH_2026-01.csv"
            src.write_text("ts,open,high,low,close,volume\n1700000000,10,11,9,10,5\n", encoding="utf-8")
            before = src.read_bytes()
            man.build([src], base, base / "out" / "m.json")
            self.assertEqual(src.read_bytes(), before)
            data = json.loads((base / "out" / "m.json").read_text(encoding="utf-8"))
            self.assertEqual(data["files"][0]["provenance"]["status"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
