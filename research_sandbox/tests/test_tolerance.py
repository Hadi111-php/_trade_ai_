"""تست تلورانس OHLC: نقض کوچک پذیرفته، نقض بزرگ قرنطینه، و مقدار کندل دست‌نخورده."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _setup  # noqa: F401,E402
from shared import candles as C  # noqa: E402

H = 3600_000


def k(ts, o, h, l, c):
    return C.Candle(ts, o, h, l, c, 1.0, 1.0)


class ToleranceTests(unittest.TestCase):
    def test_small_violation_accepted_and_value_untouched(self):
        bad = k(0, 100.0, 99.99, 99.0, 99.5)  # high < open به اندازه ۰٫۰۱ (≈۰٫۰۱٪)
        tol = []
        acc, rej = C.check_candles([bad], H, fetched_at_ms=10 * H, ohlc_tol_pct=0.06, tolerated=tol)
        self.assertEqual(len(acc), 1)
        self.assertEqual((acc[0].high, acc[0].open), (99.99, 100.0))  # دست‌نخورده
        self.assertEqual(len(tol), 1)

    def test_large_violation_still_rejected(self):
        bad = k(0, 100.0, 99.0, 98.0, 99.5)  # high خیلی کمتر از open
        acc, rej = C.check_candles([bad], H, fetched_at_ms=10 * H, ohlc_tol_pct=0.06)
        self.assertEqual(acc, [])
        self.assertEqual(rej[0]["reason"], C.REASON_OHLC)

    def test_zero_tolerance_is_strict(self):
        bad = k(0, 100.0, 99.99, 99.0, 99.5)
        acc, rej = C.check_candles([bad], H, fetched_at_ms=10 * H, ohlc_tol_pct=0.0)
        self.assertEqual(acc, [])

    def test_consistent_candle_has_zero_violation(self):
        self.assertEqual(C.ohlc_violation_pct(k(0, 100, 101, 99, 100.5)), 0.0)


if __name__ == "__main__":
    unittest.main()
