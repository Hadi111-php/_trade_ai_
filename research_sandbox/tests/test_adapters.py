import json
import unittest

from tests._setup import *  # noqa: F401,F403
from shared import candles as C
from shared.adapters import AdapterError, BitunixAdapter, BybitAdapter, NotSupported, build

H = 3_600_000


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


class BybitAdapterTests(unittest.TestCase):
    def setUp(self):
        self.ad = BybitAdapter("https://api.bybit.com", category="linear", kline_limit=1000)

    def test_kline_url_is_linear_1h(self):
        u = self.ad.kline_url("BTCUSDT", "1h", 1000, 2000)
        self.assertIn("/v5/market/kline?", u)
        self.assertIn("category=linear", u)
        self.assertIn("interval=60", u)
        self.assertIn("limit=1000", u)

    def test_real_paste_parses_and_forming_candle_dropped(self):
        rows = BybitAdapter.parse_klines(load_json(RAW_BYBIT_PASTE))
        self.assertEqual(len(rows), 200)
        self.assertEqual(rows, sorted(rows, key=lambda c: c.ts))
        newest = rows[-1].ts
        # پاسخ در 21:00:42 دریافت شده؛ کندل 21:00 هنوز باز بوده
        fetched = newest + 42_000
        acc, rej = C.check_candles(rows, H, fetched_at_ms=fetched)
        self.assertEqual(len(acc), 199)
        self.assertEqual([r["reason"] for r in rej], [C.REASON_FORMING])

    def test_retcode_error_raises(self):
        with self.assertRaises(AdapterError):
            BybitAdapter.parse_klines({"retCode": 10001, "retMsg": "params error", "result": {}})

    def test_open_interest_parse(self):
        payload = {"retCode": 0, "retMsg": "OK", "result": {"list": [
            {"openInterest": "5", "singleOpenInterest": "5", "timestamp": "1750204800000"}]}}
        out = BybitAdapter.parse_open_interest(payload)
        self.assertEqual(out[0]["ts"], 1750204800000)

    def test_network_error_is_explicit(self):
        def boom(url):
            raise AdapterError("offline")
        ad = BybitAdapter("https://api.bybit.com", get_json=boom)
        with self.assertRaises(AdapterError):
            ad.klines("BTCUSDT", "1h", 0, H)


class BitunixAdapterTests(unittest.TestCase):
    def test_real_paste_parses_and_ohlc_row_quarantined(self):
        rows = BitunixAdapter.parse_klines(load_json(RAW_BITUNIX_PASTE))
        self.assertEqual(len(rows), 200)
        bad_ts = 1797156000000
        acc, rej = C.check_candles(rows, H, fetched_at_ms=rows[-1].ts + 2 * H)
        self.assertIn((bad_ts, C.REASON_OHLC), [(r["ts"], r["reason"]) for r in rej])
        self.assertEqual(len(acc), 199)

    def test_error_code_raises(self):
        with self.assertRaises(AdapterError):
            BitunixAdapter.parse_klines({"code": 10000, "msg": "bad", "data": []})

    def test_klines_pagination_stops_and_filters_window(self):
        payload = load_json(RAW_BITUNIX_PASTE)
        rows = BitunixAdapter.parse_klines(payload)
        calls = []

        def fake(url):
            calls.append(url)
            end = int(url.split("endTime=")[1].split("&")[0])
            page = [r for r in rows if r.ts < end]
            # صفحه‌ی واقعی: 200 تا آخر (نزولی) — برای تست همین پاسخ خام را بده اگر کافی بود
            return payload if page and end > rows[0].ts else {"code": 0, "data": []}

        ad = BitunixAdapter("https://fapi.bitunix.com", get_json=fake)
        start = rows[50].ts
        end = rows[150].ts + H
        got = ad.klines("BTCUSDT", "1h", start, end)
        self.assertTrue(all(start <= c.ts < end for c in got))
        self.assertTrue(len(calls) >= 1)

    def test_open_interest_not_supported_for_bitunix(self):
        ad = BitunixAdapter("https://fapi.bitunix.com", get_json=lambda u: {})
        with self.assertRaises(NotSupported):
            ad.open_interest_history("BTCUSDT", "1h", 0, H)

    def test_build_rejects_unknown_exchange(self):
        with self.assertRaises(AdapterError):
            build("binance", {"base_url": "https://x"})


if __name__ == "__main__":
    unittest.main()
