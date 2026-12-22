"""تست‌های فاز ۱: پیکربندی سه‌مغزی و اصالت داده.

فیکسچرها (fixtures) داده‌های ساختگی برای تست منطق‌اند؛ هیچ‌کدام داده بازار واقعی یا نتیجهٔ معامله نیستند.
اجرا: python3 -m unittest discover -s tests -v
"""
import copy
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from scalplab.three_brain_config import (  # noqa: E402
    ConfigError, load_config, parse_config, DEFAULT_CONFIG_PATH)
from scalplab.dataset_provenance import (  # noqa: E402
    DatasetError, load_dataset, sha256_file, STATUS_VERIFIED, STATUS_UNVERIFIED, STATUS_QUARANTINED,
    manifest_path)

M15 = 15 * 60 * 1000
with open(DEFAULT_CONFIG_PATH, encoding="utf-8") as _fh:
    BASE_RAW = json.load(_fh)


def raw():
    return copy.deepcopy(BASE_RAW)


class ConfigTests(unittest.TestCase):
    def test_default_config_loads_three_brains_and_wallets(self):
        cfg = load_config(DEFAULT_CONFIG_PATH)
        self.assertEqual(sorted(b.brain_id for b in cfg.brains), ["brain1", "brain2", "brain3"])
        self.assertFalse(cfg.live_enabled)
        w1, w2 = cfg.wallet("bybit_paper"), cfg.wallet("bitunix_paper")
        for w in (w1, w2):
            self.assertEqual(w.initial_balance, 1000)
            self.assertEqual(w.quote_currency, "USDT")
            self.assertEqual(w.leverage, 5)
            self.assertEqual(w.max_risk_per_trade_pct, 1)
            self.assertEqual(w.max_daily_loss_pct, 3)
            self.assertEqual(w.margin_mode, "isolated")
        self.assertIsNone(cfg.brain("brain3").wallet_id)

    def test_fourth_brain_rejected(self):
        r = raw()
        r["brains"].append(copy.deepcopy(r["brains"][2]) | {"brain_id": "brain4"})
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_live_enabled_rejected(self):
        r = raw()
        r["live"]["enabled"] = True
        with self.assertRaisesRegex(ConfigError, "تیکت"):
            parse_config(r)

    def test_mode_live_rejected(self):
        r = raw()
        r["mode"] = "LIVE"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_spot_market_rejected(self):
        r = raw()
        r["brains"][0]["market_type"] = "spot"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_unknown_exchange_rejected(self):
        r = raw()
        r["wallets"][0]["exchange"] = "binance"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_shared_wallet_rejected(self):
        r = raw()
        r["brains"][1]["wallet_id"] = "bybit_paper"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_brain3_with_wallet_rejected(self):
        r = raw()
        r["brains"][2]["wallet_id"] = "bybit_paper"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_wallet_exchange_must_match_brain(self):
        r = raw()
        r["wallets"][0]["exchange"] = "bitunix"
        with self.assertRaises(ConfigError):
            parse_config(r)

    def test_unknown_key_rejected(self):
        r = raw()
        r["wallets"][0]["leverge"] = 5  # غلط تایپی
        with self.assertRaisesRegex(ConfigError, "ناشناخته"):
            parse_config(r)

    def test_invalid_leverage_and_risk_rejected(self):
        for field, val in (("leverage", 0), ("max_risk_per_trade_pct", 0), ("margin_mode", "x")):
            r = raw()
            r["wallets"][0][field] = val
            with self.assertRaises(ConfigError, msg=field):
                parse_config(r)

    def test_env_override_path(self):
        r = raw()
        r["wallets"][0]["initial_balance"] = 2500
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "cfg.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(r, fh)
            old = os.environ.get("SCALPLAB_CONFIG")
            os.environ["SCALPLAB_CONFIG"] = p
            try:
                cfg = load_config()
            finally:
                if old is None:
                    del os.environ["SCALPLAB_CONFIG"]
                else:
                    os.environ["SCALPLAB_CONFIG"] = old
            self.assertEqual(cfg.wallet("bybit_paper").initial_balance, 2500)


def _write_csv(path, rows, header=None):
    with open(path, "w", encoding="utf-8", newline="") as f:
        if header:
            f.write(header + "\n")
        for r in rows:
            f.write(",".join(str(x) for x in r) + "\n")


def _fixture_rows(n=10, start=1_700_000_000_000 // M15 * M15):
    # فیکسچر: کندل‌های ساختگی برای تست منطق، نه داده بازار
    out = []
    price = 100.0
    for i in range(n):
        ts = start + i * M15
        o = price
        c = price + 1
        out.append([ts, o, max(o, c) + 0.5, min(o, c) - 0.5, c, 10])
        price = c
    return out


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _manifest(self, csv_path, **over):
        m = {"exchange": "bybit", "market_type": "futures", "symbol": "BTCUSDT",
             "timeframe": "15m", "endpoint": "https://api.bybit.com/v5/market/kline",
             "fetched_at": "2026-12-14T00:00:00Z",
             "sha256": sha256_file(csv_path)}
        m.update(over)
        with open(manifest_path(csv_path), "w", encoding="utf-8") as fh:
            json.dump(m, fh)

    def test_no_manifest_is_unverified_and_blocked_by_default(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        with self.assertRaises(DatasetError):
            load_dataset(p, "15m", M15)
        res = load_dataset(p, "15m", M15, allow_unverified=True)
        self.assertEqual(res.status, STATUS_UNVERIFIED)
        self.assertTrue(res.label.startswith(STATUS_UNVERIFIED))
        self.assertEqual(len(res.candles), 10)

    def test_valid_manifest_is_verified(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        self._manifest(p)
        res = load_dataset(p, "15m", M15)
        self.assertEqual(res.status, STATUS_VERIFIED)

    def test_hash_mismatch_is_quarantined(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        self._manifest(p, sha256="0" * 64)
        with self.assertRaisesRegex(DatasetError, "قرنطینه"):
            load_dataset(p, "15m", M15, allow_unverified=True)

    def test_wrong_exchange_is_quarantined(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        self._manifest(p, exchange="binance")
        with self.assertRaises(DatasetError):
            load_dataset(p, "15m", M15, allow_unverified=True)

    def test_spot_manifest_is_quarantined(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        self._manifest(p, market_type="spot")
        with self.assertRaises(DatasetError):
            load_dataset(p, "15m", M15, allow_unverified=True)

    def test_timeframe_mismatch_is_quarantined(self):
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, _fixture_rows())
        self._manifest(p, timeframe="1h")
        with self.assertRaises(DatasetError):
            load_dataset(p, "15m", M15, allow_unverified=True)

    def test_bad_rows_are_reported_not_silently_dropped(self):
        rows = _fixture_rows(6)
        rows.append(rows[0])                                   # تکراری
        rows.append([rows[1][0] + 1, 1, 1, 1, 1, 1])           # هم‌راستا نیست
        rows.append([rows[2][0] + 0, 10, 5, 1, 9, 1])          # OHLC ناسازگار (high < max(o,c))
        rows.append([rows[3][0] + 0, 1, 2, 1, 1.5, -1])        # حجم منفی
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, rows, header="timestamp,open,high,low,close,volume")
        res = load_dataset(p, "15m", M15, allow_unverified=True)
        reasons = " | ".join(r for _, r in res.rejected)
        self.assertEqual(len(res.rejected), 4)
        self.assertIn("تکراری", reasons)
        self.assertIn("هم‌راستا", reasons)
        self.assertIn("OHLC", reasons)
        self.assertIn("حجم منفی", reasons)
        self.assertEqual(res.rows_total, 10)
        self.assertEqual(len(res.candles), 6)

    def test_gaps_are_reported_not_filled(self):
        rows = _fixture_rows(6)
        del rows[2]  # یک کندل گمشده
        p = os.path.join(self.dir, "f.csv")
        _write_csv(p, rows)
        res = load_dataset(p, "15m", M15, allow_unverified=True)
        self.assertEqual(len(res.candles), 5)
        self.assertEqual(len(res.gaps), 1)
        self.assertEqual(res.gaps[0][2], 1)

    def test_iso_timestamps_parse(self):
        from datetime import datetime, timezone
        start = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        rows = []
        for i in range(4):
            ts = start + i * M15
            iso = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            rows.append([iso, 100, 102, 99, 101, 5])
        p = os.path.join(self.dir, "iso.csv")
        _write_csv(p, rows)
        res = load_dataset(p, "15m", M15, allow_unverified=True)
        self.assertEqual(res.candles[0].ts, start)
        self.assertEqual(len(res.candles), 4)

    def test_seconds_timestamp_rejected(self):
        rows = _fixture_rows(3)
        rows[1][0] = rows[1][0] // 1000  # ثانیه، نه میلی‌ثانیه
        p = os.path.join(self.dir, "s.csv")
        _write_csv(p, rows)
        res = load_dataset(p, "15m", M15, allow_unverified=True)
        self.assertTrue(any("میلی‌ثانیه" in r for _, r in res.rejected))


class RepoDataTests(unittest.TestCase):
    """دادهٔ واقعی ریشهٔ ریپو: فقط بررسی ساختار و وضعیت (بدون ادعای منشأ)."""

    PATH = os.path.abspath(os.path.join(ROOT, "..", "..", "..", "BTC_OHLCV_15m.csv"))

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "..", "..", "..", "BTC_OHLCV_15m.csv")),
                         "فایل داده در ریپو نیست")
    def test_root_btc_15m_is_unverified_and_gaps_found(self):
        with self.assertRaises(DatasetError):
            load_dataset(self.PATH, "15m", M15)  # بدون manifest و بدون اجازه: مسدود
        res = load_dataset(self.PATH, "15m", M15, allow_unverified=True)
        self.assertEqual(res.status, STATUS_UNVERIFIED)
        self.assertGreater(len(res.candles), 100000)
        self.assertGreater(len(res.gaps), 0)


if __name__ == "__main__":
    unittest.main()
