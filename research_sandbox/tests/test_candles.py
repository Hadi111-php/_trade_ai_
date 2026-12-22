import unittest

from tests._setup import *  # noqa: F401,F403
from shared import candles as C

H = 3_600_000
T0 = 1_750_204_800_000  # 2025-06-18T00:00:00Z (aligned to 1h)


def c(i, o=100.0, h=101.0, l=99.0, cl=100.5, v=10.0, t=1000.0):
    return C.Candle(ts=T0 + i * H, open=o, high=h, low=l, close=cl, volume=v, turnover=t)


class CandleTests(unittest.TestCase):
    def test_clean_series_accepted(self):
        acc, rej = C.check_candles([c(0), c(1), c(2)], H, fetched_at_ms=T0 + 10 * H)
        self.assertEqual(len(acc), 3)
        self.assertEqual(rej, [])

    def test_forming_candle_rejected(self):
        # کندل i=2 هنوز بسته نشده: ts+H > fetched
        acc, rej = C.check_candles([c(0), c(1), c(2)], H, fetched_at_ms=T0 + 2 * H + 1000)
        self.assertEqual([r["reason"] for r in rej], [C.REASON_FORMING])
        self.assertEqual(len(acc), 2)

    def test_no_fetch_time_quarantines_all(self):
        acc, rej = C.check_candles([c(0), c(1)], H, fetched_at_ms=None)
        self.assertEqual(acc, [])
        self.assertTrue(all(r["reason"] == C.REASON_CLOSURE_UNKNOWN for r in rej))

    def test_duplicate_and_misaligned(self):
        bad_align = C.Candle(ts=T0 + 1000, open=1, high=1, low=1, close=1, volume=1, turnover=1)
        acc, rej = C.check_candles([c(0), c(0), bad_align], H, fetched_at_ms=T0 + 10 * H)
        reasons = sorted(r["reason"] for r in rej)
        self.assertEqual(reasons, [C.REASON_DUPLICATE, C.REASON_MISALIGNED])
        self.assertEqual(len(acc), 1)

    def test_ohlc_inconsistent_quarantined_not_repaired(self):
        bad = c(1, o=105.0, h=101.0)  # high < open
        acc, rej = C.check_candles([c(0), bad], H, fetched_at_ms=T0 + 10 * H)
        self.assertEqual([r["reason"] for r in rej], [C.REASON_OHLC])
        self.assertEqual(len(acc), 1)  # نه اصلاح، نه پذیرش

    def test_non_positive_and_negative_volume(self):
        self.assertEqual(C.ohlc_problem(c(0, o=0)), C.REASON_NONPOSITIVE)
        self.assertEqual(C.ohlc_problem(c(0, v=-1)), C.REASON_NEG_VOLUME)

    def test_gaps_reported_not_filled(self):
        gaps = C.find_gaps([c(0), c(1), c(4)], H)
        self.assertEqual(gaps, [(T0 + H, T0 + 4 * H)])

    def test_real_bybit_mirror_csv_is_clean(self):
        rows = C.read_csv(RAW_BYBIT_MIRROR_1H)
        self.assertEqual(len(rows), 43834)
        acc, rej = C.check_candles(rows, H, fetched_at_ms=1796198400000 + 2 * H)  # 2026-12-02T10:00Z
        self.assertEqual(rej, [], "mirror CSV must have no structural problems")
        self.assertEqual(C.find_gaps(acc, H), [])


if __name__ == "__main__":
    unittest.main()


class CsvHeaderTests(unittest.TestCase):
    def test_accepts_scalp_lab_timestamp_header(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            with open(p, "w", encoding="utf-8") as f:
                f.write("timestamp,open,high,low,close,volume,turnover\n")
                f.write(f"{T0},1,2,0.5,1.5,3,4\n")
            rows = C.read_csv(p)
            self.assertEqual(rows[0].ts, T0)
            self.assertEqual(rows[0].turnover, 4.0)
