"""تست‌های بدون look-ahead برای ویژگی‌ها و برچسب‌ها، و بارگذاری امن checkpoint (روی داده‌ی واقعی validated)."""
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _setup  # noqa: F401,E402
from evaluation import learn_brains as lb  # noqa: E402
from evaluation import run_brains as rb  # noqa: E402

DATA = os.path.join(lb.ROOT, "validated", "bybit", "BTCUSDT", "1htermux_20261219_tol.csv")


class LearningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = lb.load_rows(DATA)[:400]

    def test_features_are_causal(self):
        base = lb.features(self.rows)
        changed = copy.deepcopy(self.rows)
        for r in changed[300:]:  # آینده را عوض می‌کنیم
            r["c"] *= 1.5
            r["h"] = max(r["h"], r["c"])
            r["o"] *= 0.7
        alt = lb.features(changed)
        for i in range(0, 300):
            self.assertEqual(base[i], alt[i], f"feature leak at {i}")

    def test_labels_do_not_use_beyond_horizon(self):
        fee = 0.0009
        base = lb.net_returns(self.rows, fee)
        changed = copy.deepcopy(self.rows)
        for r in changed[300:]:
            r["c"] *= 1.2
        alt = lb.net_returns(changed, fee)
        # برچسب i فقط به کندل‌های ≤ i+H وابسته است
        for i in range(0, 300 - lb.HORIZON - 1):
            self.assertEqual(base["LONG"][i], alt["LONG"][i])

    def test_checkpoint_hash_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ck.json")
            ck = {"data": {"sha256": "0" * 64}, "fee_rate_all_in_per_side": 0.0009}
            with open(p, "w", encoding="utf-8") as f:
                json.dump(ck, f)
            with self.assertRaises(SystemExit):
                lb.verify_checkpoint(p, DATA, 0.0009)

    def test_fee_from_config_includes_slippage(self):
        c = rb.load_config()
        self.assertAlmostEqual(rb.fee_rate_from_config(c, "bybit"), (5.5 + 5.0) / 1e4)
        self.assertAlmostEqual(rb.fee_rate_from_config(c, "bitunix"), (6.0 + 5.0) / 1e4)
        with self.assertRaises(SystemExit):
            rb.fee_rate_from_config(c, "binance")


if __name__ == "__main__":
    unittest.main()
