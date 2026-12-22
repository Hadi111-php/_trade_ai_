import copy
import unittest

from tests._setup import *  # noqa: F401,F403  (sets sys.path)
from shared import config as CFG


def base():
    return CFG.load()


class ConfigTests(unittest.TestCase):
    def test_default_config_loads(self):
        cfg = base()
        self.assertEqual(set(cfg["exchanges"]), {"bybit", "bitunix"})
        self.assertFalse(cfg["live_trading"]["enabled"])

    def test_wallet_defaults_match_spec(self):
        w = base()["wallet"]
        self.assertEqual(w["initial_equity"], 1000)
        self.assertEqual(w["leverage"], 5)
        self.assertEqual(w["margin_mode"], "isolated")
        self.assertEqual(w["max_risk_per_trade_pct"], 1.0)
        self.assertEqual(w["max_daily_loss_pct"], 3.0)

    def test_sol_disabled_by_default(self):
        self.assertFalse(base()["assets"]["SOLUSDT"]["enabled"])

    def test_rejects_forbidden_exchange(self):
        cfg = base()
        cfg["exchanges"]["binance"] = {"role": "auxiliary", "market": "futures",
                                       "base_url": "https://x.example", "kline_limit": 1}
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_hyperliquid_anywhere(self):
        cfg = base()
        cfg["projects"]["A"] = {"auxiliary": "hyperliquid", "target": "bitunix"}
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_live_enabled(self):
        cfg = base()
        cfg["live_trading"]["enabled"] = True
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_enabled_sol_without_verified_history(self):
        cfg = base()
        cfg["assets"]["SOLUSDT"]["enabled"] = True
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_leverage_above_max(self):
        cfg = base()
        cfg["wallet"]["leverage"] = 50
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_synthetic_mode_string(self):
        cfg = base()
        cfg["costs"]["data_mode"] = "synthetic"
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_wrong_roles(self):
        cfg = base()
        cfg["exchanges"]["bybit"]["role"] = "target"
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_non_futures(self):
        cfg = base()
        cfg["exchanges"]["bitunix"]["market"] = "spot"
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_split_not_summing_to_one(self):
        cfg = base()
        cfg["learning"]["split"]["test"] = 0.5
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)

    def test_rejects_reversed_window(self):
        cfg = base()
        cfg["window"] = {"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"}
        with self.assertRaises(CFG.ConfigError):
            CFG.validate(cfg)


if __name__ == "__main__":
    unittest.main()
