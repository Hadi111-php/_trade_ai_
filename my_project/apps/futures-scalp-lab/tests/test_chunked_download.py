"""تست‌های دانلود قابل‌ادامه. داده‌ی پاسخ صرافی از یک fixture واقعی ضبط‌شده ساخته می‌شود
(tests/fixtures/btcusdt_1h_bybit_real_first2000.csv، کندل‌های واقعی Bybit، بدون تغییر).
"""
import csv
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
FIX = os.path.join(APP, "tests", "fixtures", "btcusdt_1h_bybit_real_first2000.csv")
spec = importlib.util.spec_from_file_location("tcd", os.path.join(APP, "scripts", "termux_chunked_download.py"))
tcd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tcd)
H = 3600_000


def real_rows(drop=()):
    out = []
    with open(FIX, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ts = int(r["ts"])
            if ts in drop:
                continue
            out.append({"ts": ts, "o": r["open"], "h": r["high"], "l": r["low"], "c": r["close"], "v": r["volume"]})
    return out


class FakeBybit:
    """پاسخ Bybit v5: نزولی، با start/end/limit؛ فقط کندل‌های داخل fixture."""
    def __init__(self, rows, fail_on=None):
        self.rows = rows
        self.calls = 0
        self.fail_on = fail_on or set()  # مجموعه‌ی start_ms که شکست می‌خورند
        self.fail_active = True

    def __call__(self, url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        s, e, lim = int(q["start"]), int(q["end"]), int(q["limit"])
        self.calls += 1
        if self.fail_active and s in self.fail_on:
            raise tcd.ff.FetchError("شبیه‌سازی قطع شبکه")
        sel = [r for r in self.rows if s <= r["ts"] <= e][-lim:]
        sel.reverse()
        return {"retCode": 0, "retMsg": "OK", "result": {"category": "linear", "symbol": q["symbol"],
                "list": [[str(r["ts"]), r["o"], r["h"], r["l"], r["c"], r["v"], "0"] for r in sel]}}


class ChunkedDownloadTests(unittest.TestCase):
    def setUp(self):
        self._sleep = tcd.time.sleep
        tcd.time.sleep = lambda _x: None
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        tcd.time.sleep = self._sleep
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _range(self, rows):
        return rows[0]["ts"], rows[-1]["ts"]

    def test_chunks_are_contiguous_and_non_overlapping(self):
        s, e = 1750204800000, 1797548400000  # بازهٔ اصلی پروژه
        ch = tcd.make_chunks(s, e, H, 3)
        self.assertEqual(ch[0][0], s)
        self.assertEqual(ch[-1][1], e)
        for (a0, a1), (b0, b1) in zip(ch, ch[1:]):
            self.assertEqual(b0, a1 + H)  # بدون فاصله و بدون همپوشانی
        self.assertGreaterEqual(len(ch), 6)

    def test_full_run_no_gaps(self):
        rows = real_rows()
        s, e = self._range(rows)
        get = FakeBybit(rows)
        rep = tcd.run("bybit", "BTCUSDT", "1h", s, e, os.path.join(self.tmp, "run"), months=1,
                      get=get, clock=lambda: 10**13, pause=0)
        self.assertEqual(rep["candles"], len(rows))
        self.assertEqual(rep["gap_count"], 0)

    def test_interrupt_then_resume_fetches_only_missing(self):
        rows = real_rows()
        s, e = self._range(rows)
        run_dir = os.path.join(self.tmp, "run")
        chunks = tcd.make_chunks(s, e, H, 1)
        bad_start = chunks[2][0]
        get = FakeBybit(rows, fail_on={bad_start})
        with self.assertRaises(RuntimeError):
            tcd.run("bybit", "BTCUSDT", "1h", s, e, run_dir, months=1, get=get, clock=lambda: 10**13, pause=0)
        st = json.load(open(os.path.join(run_dir, "state_bybit.json"), encoding="utf-8"))
        done = [k for k, v in st["chunks"].items() if v["status"] == "DONE"]
        self.assertEqual(len(done), 2)  # دو تکهٔ اول ذخیره شده‌اند
        get.fail_active = False
        calls_before = get.calls
        rep = tcd.run("bybit", "BTCUSDT", "1h", s, e, run_dir, months=1, get=get, clock=lambda: 10**13, pause=0)
        self.assertEqual(rep["candles"], len(rows))
        self.assertEqual(rep["gap_count"], 0)
        self.assertLess(get.calls - calls_before, len(chunks) * 2)  # تکه‌های DONE دوباره گرفته نشدند

    def test_source_gap_is_reported_not_filled(self):
        rows_all = real_rows()
        s, e = self._range(rows_all)
        drop = {rows_all[500]["ts"], rows_all[501]["ts"], rows_all[502]["ts"]}
        rows = real_rows(drop=drop)
        rep = tcd.run("bybit", "BTCUSDT", "1h", s, e, os.path.join(self.tmp, "run"), months=1,
                      get=FakeBybit(rows), clock=lambda: 10**13, pause=0)
        self.assertEqual(rep["candles"], len(rows))  # هیچ کندلی ساخته/پر نشده
        self.assertEqual(rep["gap_count"], 1)
        self.assertEqual(rep["gaps"][0]["missing_bars"], 3)

    def test_bitunix_same_logic(self):
        rows = real_rows()
        s, e = self._range(rows)
        def get(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            end_excl, lim = int(q["endTime"]), int(q["limit"])
            sel = [r for r in rows if r["ts"] < end_excl][-lim:]
            sel.reverse()
            return {"code": 0, "msg": "success", "data": [
                {"time": r["ts"], "open": r["o"], "high": r["h"], "low": r["l"], "close": r["c"],
                 "baseVol": r["v"], "quoteVol": "0"} for r in sel]}
        rep = tcd.run("bitunix", "BTCUSDT", "1h", s, e, os.path.join(self.tmp, "run"), months=1,
                      get=get, clock=lambda: 10**13, pause=0)
        self.assertEqual(rep["candles"], len(rows))
        self.assertEqual(rep["gap_count"], 0)

    def test_one_minute_request_contract(self):
        """قرارداد درخواست 1m: Bybit interval=1، Bitunix interval=1m. هیچ کندلی ساختگی نیست:
        پاسخ خالی برمی‌گرداند و اجرا باید با خطای صریح متوقف شود (نه فایل خالی بی‌صدا)."""
        seen = []
        def empty_bybit(url):
            seen.append(url)
            return {"retCode": 0, "retMsg": "OK", "result": {"category": "linear", "symbol": "ETHUSDT", "list": []}}
        def empty_bitunix(url):
            seen.append(url)
            return {"code": 0, "msg": "success", "data": []}
        s, e = 1750204800000, 1750204800000 + 59 * 60_000
        with self.assertRaises(RuntimeError):
            tcd.run("bybit", "ETHUSDT", "1m", s, e, os.path.join(self.tmp, "b"), months=3,
                    get=empty_bybit, clock=lambda: 10**13, pause=0)
        self.assertIn("interval=1&", seen[0])
        self.assertIn("limit=1000", seen[0])
        with self.assertRaises(RuntimeError):
            tcd.run("bitunix", "ETHUSDT", "1m", s, e, os.path.join(self.tmp, "x"), months=3,
                    get=empty_bitunix, clock=lambda: 10**13, pause=0)
        self.assertIn("interval=1m", seen[1])
        self.assertIn("limit=200", seen[1])


if __name__ == "__main__":
    unittest.main()
