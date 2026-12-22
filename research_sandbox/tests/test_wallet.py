"""تست کیف پول کاغذی. داده‌ها دستی و کوچک‌اند (فیکسچر تست، نه داده‌ی بازار)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _setup  # noqa: F401,E402
from shared.wallet import PaperWallet, WalletConfig, WalletError  # noqa: E402
from evaluation import run_brains as rb  # noqa: E402

H = 3600_000
T0 = 1750204800000  # 2025-06-18 00:00 UTC


def cfg(name="w", fee=0.0, risk=1.0, lev=5.0, dl=3.0, mode="isolated"):
    return WalletConfig(name, 1000.0, lev, mode, risk, dl, fee).validate()


class WalletTests(unittest.TestCase):
    def test_config_validation(self):
        with self.assertRaises(WalletError):
            cfg(lev=50)
        with self.assertRaises(WalletError):
            cfg(mode="spot")
        with self.assertRaises(WalletError):
            cfg(risk=0)

    def test_defaults_from_research_config(self):
        c = rb.load_config()
        fee = rb.fee_rate_from_config(c, "bitunix")
        w = WalletConfig.from_research_config("b", c["wallet"], fee)
        self.assertEqual((w.initial_equity, w.leverage, w.margin_mode), (1000.0, 5.0, "isolated"))
        self.assertEqual((w.max_risk_pct, w.max_daily_loss_pct), (1.0, 3.0))
        self.assertGreater(fee, 0)

    def test_risk_sizing_is_1pct_of_equity(self):
        w = PaperWallet(cfg())
        p = w.open(T0, 0, "LONG", 100.0, 2.0)  # stop 2 → ریسک = 1% of 1000 = 10
        self.assertAlmostEqual(p.qty * 2.0, 10.0)
        self.assertAlmostEqual(p.stop, 98.0)
        self.assertAlmostEqual(p.take_profit, 104.0)

    def test_leverage_cap_limits_notional(self):
        w = PaperWallet(cfg(risk=5.0))
        p = w.open(T0, 0, "LONG", 100.0, 0.001)  # ریسک خیلی ریز → سقف اهرم اعمال شود
        self.assertLessEqual(p.qty * 100.0, 1000 * 5.0 + 1e-6)

    def test_fees_charged_both_sides(self):
        w = PaperWallet(cfg(fee=0.001, risk=1.0))
        p = w.open(T0, 0, "LONG", 100.0, 1.0)
        self.assertAlmostEqual(w.equity, 1000 - p.open_fee)
        t = w.on_bar(T0 + H, 1, 100, 100, 99.9, 100.0, 1)  # TIME_EXIT در close=100
        self.assertIsNotNone(t)
        self.assertAlmostEqual(t.net_pnl, t.gross_pnl - t.fees)
        self.assertAlmostEqual(w.equity, 1000 + t.net_pnl)

    def test_stop_before_take_profit_when_both_hit(self):
        w = PaperWallet(cfg())
        w.open(T0, 0, "LONG", 100.0, 1.0)  # stop 99, tp 102
        t = w.on_bar(T0 + H, 1, 100, 103, 98, 100, 4)
        self.assertEqual(t.reason, "STOP")

    def test_daily_loss_limit_blocks_until_next_day(self):
        w = PaperWallet(cfg(risk=1.0, dl=3.0))
        w.open(T0, 0, "LONG", 100.0, 1.0)
        w.on_bar(T0 + H, 1, 100, 100, 98.9, 99, 4)  # STOP at 99 → loss ~1% + fees
        w.open(T0 + 2 * H, 2, "LONG", 100.0, 1.0)  # هنوز روز یکی
        w.trades.clear()
        # ضرر را بزرگ می‌کنیم: پوزیشن جدید با ریسک ۱٪ و قیمت ورود دور از SL
        w.equity = 1000 * 0.96  # ۴٪ ضرر روز
        w.position = None
        self.assertIsNotNone(w.can_open(T0 + 3 * H))
        self.assertIsNone(w.can_open(T0 + 25 * H))  # روز بعد

    def test_one_position_at_a_time(self):
        w = PaperWallet(cfg())
        w.open(T0, 0, "LONG", 100.0, 1.0)
        self.assertIsNone(w.open(T0 + H, 1, "SHORT", 100.0, 1.0))
        self.assertIn("position_open", w.rejected)

    def test_wallets_are_independent(self):
        a, b = PaperWallet(cfg("a")), PaperWallet(cfg("b"))
        a.open(T0, 0, "LONG", 100.0, 1.0)
        a.on_bar(T0 + H, 1, 100, 100, 97, 97, 4)  # ضرر در کیف A
        self.assertEqual(b.equity, 1000.0)
        self.assertEqual(b.trades, [])
        self.assertIsNone(b.position)

    def test_entry_uses_next_bar_open_no_lookahead(self):
        # کندل ۰ سیگنال می‌دهد؛ ورود باید در open کندل ۱ باشد، نه close کندل ۰
        rows = [{"ts": T0 + i * H, "o": 100.0 + i, "h": 101.0 + i, "l": 99.0 + i, "c": 100.5 + i}
                for i in range(40)]
        sigs = [None] * 40
        sigs[5] = "LONG"
        a = [1.0] * 40
        w = PaperWallet(cfg())
        rb.run_wallet(rows, sigs, w, a)
        self.assertTrue(w.trades)
        first = w.trades[0]
        self.assertEqual(first.entry_idx, 6)
        self.assertAlmostEqual(first.entry_price, rows[6]["o"])

    def test_segments_split_on_gaps(self):
        rows = [{"ts": T0 + i * H} for i in range(5)] + [{"ts": T0 + 10 * H + i * H} for i in range(3)]
        self.assertEqual([list(s) for s in rb.segments(rows)], [[0, 1, 2, 3, 4], [5, 6, 7]])


if __name__ == "__main__":
    unittest.main()
