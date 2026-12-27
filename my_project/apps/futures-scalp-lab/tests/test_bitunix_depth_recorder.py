import json, os, tempfile, unittest
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import bitunix_depth_recorder as R

DOC_SAMPLE = {"code": 0, "data": {"asks": [[0.1001, 0.1], [0.1002, 10]], "bids": [[0.1, 1], [0.0999, 10.23]]}, "msg": "Success"}

class T(unittest.TestCase):
    def test_parse_doc_sample(self):
        r = R.parse_depth(DOC_SAMPLE)
        self.assertEqual(r["best_bid"], 0.1); self.assertEqual(r["best_ask"], 0.1001)
        self.assertAlmostEqual(r["imb_5"], (11.23 - 10.1) / (11.23 + 10.1))
        self.assertAlmostEqual(r["bid_depth_5"], 11.23); self.assertAlmostEqual(r["ask_depth_5"], 10.1)

    def test_rejects_error_code(self):
        with self.assertRaises(ValueError):
            R.parse_depth({"code": 2, "msg": "x"})

    def test_rejects_crossed_book(self):
        with self.assertRaises(ValueError):
            R.parse_depth({"code": 0, "data": {"asks": [[1, 1]], "bids": [[2, 1]]}})

    def test_recorder_logs_errors_and_writes_rows(self):
        d = tempfile.mkdtemp()
        seq = iter([DOC_SAMPLE, {"code": 1, "msg": "rate"}])
        rec = R.Recorder(d, ["BTCUSDT", "ETHUSDT"], 1.0, fetch=lambda s: next(seq), clock=lambda: 1797000000000)
        rec.poll_once()
        day = rec._day(1797000000000)
        rows = open(os.path.join(d, f"bitunix_depth_BTCUSDT_{day}.csv"), encoding="utf-8").read().splitlines()
        self.assertEqual(len(rows), 2)  # header + 1
        self.assertIn("code=1", open(os.path.join(d, "errors.log"), encoding="utf-8").read())
        rec.write_manifests()
        man = json.load(open(os.path.join(d, f"bitunix_depth_BTCUSDT_{day}.csv.manifest.json"), encoding="utf-8"))
        self.assertEqual(man["rows"], 1); self.assertFalse(man["applied_to_live"])

if __name__ == "__main__":
    unittest.main()
