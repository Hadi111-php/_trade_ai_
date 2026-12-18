"""تست‌های fetch_futures با پاسخ‌های ساختگی (fixture).

فیکسچرها فقط برای آزمون منطق صفحه‌بندی و اعتبارسنجی‌اند؛ هیچ‌کدام داده بازار واقعی نیستند.
"""
import json
import os
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from scalplab import fetch_futures as ff  # noqa: E402
from scalplab.dataset_provenance import load_dataset, STATUS_VERIFIED  # noqa: E402

H = 3_600_000
T0 = 1_750_204_800_000  # 2025-06-18T00:00:00Z
NOW = T0 + 10_000 * H   # زمان دریافت فیکسچر؛ همه کندل‌های قبل از آن بسته‌اند


def fake_bybit_rows(start, end):
    """فیکسچر: کندل‌های نزولی Bybit بین start و end (شامل)."""
    rows = []
    t = end
    while t >= start:
        rows.append([str(t), "100", "101", "99", "100.5", "10", "1000"])
        t -= H
    return rows


def bybit_get_factory(start, end, forming_ts=None):
    """یک getter که پاسخ Bybit را با توجه به start/end درخواست شده می‌سازد."""
    calls = []

    def get(url):
        calls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        s, e = int(q["start"]), int(q["end"])
        rows = fake_bybit_rows(max(s, start), min(e, end))
        if forming_ts is not None and s <= forming_ts <= e:
            rows.insert(0, [str(forming_ts), "100", "101", "99", "100.5", "1", "100"])
        return {"retCode": 0, "retMsg": "OK",
                "result": {"category": q["category"], "symbol": q["symbol"], "list": rows}}

    get.calls = calls
    return get


class BybitTests(unittest.TestCase):
    def test_pagination_collects_all_and_sorted(self):
        start, end = T0, T0 + 2500 * H
        get = bybit_get_factory(start, end)
        pages, candles, _ = ff.fetch_bybit("BTCUSDT", "1h", start, end, get=get, clock=lambda: NOW, pause=0)
        self.assertEqual(len(candles), 2501)
        self.assertEqual(len(pages), 3)
        ts = [c["ts"] for c in candles]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(len(set(ts)), len(ts))

    def test_request_is_linear_futures_only(self):
        start, end = T0, T0 + 10 * H
        get = bybit_get_factory(start, end)
        ff.fetch_bybit("BTCUSDT", "1h", start, end, get=get, clock=lambda: NOW, pause=0)
        for url in get.calls:
            q = parse_qs(urlparse(url).query)
            self.assertEqual(q["category"], ["linear"])
            self.assertEqual(q["interval"], ["60"])

    def test_forming_candle_is_dropped(self):
        start, end = T0, T0 + 5 * H
        fetched = end + 30_000  # کندل end هنوز بسته نشده (open=end، close=end+H > fetched)
        get = bybit_get_factory(start, end)
        _, candles, warn = ff.fetch_bybit("BTCUSDT", "1h", start, end, get=get,
                                          clock=lambda: fetched, pause=0)
        self.assertNotIn(end, [c["ts"] for c in candles])
        self.assertTrue(any("در حال تشکیل" in w for w in warn))

    def test_retcode_error_raises(self):
        def bad(url):
            return {"retCode": 10001, "retMsg": "params error", "result": {}}
        with self.assertRaisesRegex(ff.FetchError, "retCode=10001"):
            ff.fetch_bybit("BTCUSDT", "1h", T0, T0 + H, get=bad, clock=lambda: NOW, pause=0)

    def test_wrong_symbol_in_response_raises(self):
        def wrong(url):
            return {"retCode": 0, "result": {"category": "linear", "symbol": "ETHUSDT", "list": []}}
        with self.assertRaises(ff.FetchError):
            ff.fetch_bybit("BTCUSDT", "1h", T0, T0 + H, get=wrong, clock=lambda: NOW, pause=0)


class BitunixTests(unittest.TestCase):
    def _getter(self, start, end):
        calls = []

        def get(url):
            calls.append(url)
            q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
            cur = int(q["endTime"])  # برون‌مرزی
            lim = int(q["limit"])
            data = []
            t = cur - H
            while t >= start and len(data) < lim:
                if t <= end:
                    data.append({"open": "100", "high": "101", "low": "99", "close": "100.5",
                                 "quoteVol": "1000", "baseVol": "10", "time": str(t)})
                t -= H
            return {"code": 0, "msg": "Success", "data": data}

        get.calls = calls
        return get

    def test_pagination_with_exclusive_endtime(self):
        start, end = T0, T0 + 700 * H
        get = self._getter(start, end)
        pages, candles, _ = ff.fetch_bitunix("BTCUSDT", "1h", start, end, get=get,
                                             clock=lambda: NOW, pause=0)
        self.assertEqual(len(candles), 701)
        ts = [c["ts"] for c in candles]
        self.assertEqual(ts[0], start)
        self.assertEqual(ts[-1], end)
        self.assertEqual(len(set(ts)), len(ts))
        self.assertEqual(len(pages), 4)

    def test_endtime_sent_is_end_plus_one_bar(self):
        start, end = T0, T0 + 3 * H
        get = self._getter(start, end)
        ff.fetch_bitunix("BTCUSDT", "1h", start, end, get=get, clock=lambda: NOW, pause=0)
        q = parse_qs(urlparse(get.calls[0]).query)
        self.assertEqual(int(q["endTime"][0]), end + H)

    def test_code_error_raises(self):
        def bad(url):
            return {"code": 2, "data": None, "msg": "Failed to convert property"}
        with self.assertRaisesRegex(ff.FetchError, "code=2"):
            ff.fetch_bitunix("BTCUSDT", "1h", T0, T0 + H, get=bad, clock=lambda: NOW, pause=0)

    def test_empty_page_is_warned_not_silent(self):
        def empty(url):
            return {"code": 0, "data": [], "msg": "Success"}
        _, candles, warn = ff.fetch_bitunix("BTCUSDT", "1h", T0, T0 + H, get=empty,
                                            clock=lambda: NOW, pause=0)
        self.assertEqual(candles, [])
        self.assertTrue(any("پاسخ خالی" in w for w in warn))


class ValidationTests(unittest.TestCase):
    def test_symbol_must_be_usdt_perp_format(self):
        for bad in ("BTC", "btcusdt", "BTCUSD", "BTC/USDT"):
            with self.assertRaises(ValueError, msg=bad):
                ff.validate_symbol(bad)
        self.assertEqual(ff.validate_symbol("BTCUSDT"), "BTCUSDT")

    def test_iso_requires_timezone(self):
        with self.assertRaises(ValueError):
            ff.parse_iso_utc_ms("2025-06-18T00:00:00")
        self.assertEqual(ff.parse_iso_utc_ms("2025-06-18T00:00:00Z"), T0)

    def test_run_rejects_unknown_exchange(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                ff.run(["binance"], "BTCUSDT", "1h", T0, T0 + H, d, get=lambda u: {}, clock=lambda: NOW)


class OutputTests(unittest.TestCase):
    def test_outputs_load_as_verified_with_matching_hash(self):
        start, end = T0, T0 + 50 * H
        with tempfile.TemporaryDirectory() as d:
            get = bybit_get_factory(start, end)
            res = ff.run(["bybit"], "BTCUSDT", "1h", start, end, d,
                         get=get, clock=lambda: NOW, pause=0)
            csv_path = res["bybit"]["csv"]
            loaded = load_dataset(csv_path, "1h", H)
            self.assertEqual(loaded.status, STATUS_VERIFIED)
            self.assertEqual(len(loaded.candles), 51)
            with open(res["bybit"]["manifest"], encoding="utf-8") as f:
                man = json.load(f)
            self.assertEqual(man["exchange"], "bybit")
            self.assertEqual(man["market_type"], "futures")
            self.assertEqual(man["endpoint"], ff.BYBIT_BASE)
            self.assertEqual(man["candles"], 51)

    def test_tampered_csv_becomes_quarantined(self):
        start, end = T0, T0 + 5 * H
        with tempfile.TemporaryDirectory() as d:
            res = ff.run(["bybit"], "BTCUSDT", "1h", start, end, d,
                         get=bybit_get_factory(start, end), clock=lambda: NOW, pause=0)
            with open(res["bybit"]["csv"], "a", encoding="utf-8") as f:
                f.write("1,1,1,1,1,1,1\n")
            from scalplab.dataset_provenance import DatasetError
            with self.assertRaises(DatasetError):
                load_dataset(res["bybit"]["csv"], "1h", H)

    def test_empty_result_raises_instead_of_empty_file(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ff.FetchError):
                ff.write_outputs("bybit", "BTCUSDT", "1h", T0, T0 + H, [], [], [], d, "x")


if __name__ == "__main__":
    unittest.main()
