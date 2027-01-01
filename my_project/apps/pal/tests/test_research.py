"""PAL Phase-2 tests: wallet math, costs, metrics, walk-forward selection, write-once records.

Market bars here are SYNTHETIC structural fixtures (hand-built prices), used only to check
arithmetic and timing. They never represent market results.
"""
from __future__ import annotations

import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(HERE))

from pal.formula.engine import build_grid  # noqa: E402
from pal.formula.selfcheck import SYNTHETIC_LABEL, synthetic_bars  # noqa: E402
from pal.formula.spec import validate_spec  # noqa: E402
from pal.research.bars import resample  # noqa: E402
from pal.research.costs import CostError, round_trip_cost_fraction, validate_cost_model  # noqa: E402
from pal.research.experiment import ExperimentError, run_experiment  # noqa: E402
from pal.research.metrics import summarize  # noqa: E402
from pal.research.wallet import WalletConfig, max_drawdown, simulate  # noqa: E402
from test_formula import base_spec  # noqa: E402

COST = {
    "version": "cm_test", "slippage_bps_per_side": 5, "default_fill": "TAKER", "funding": "UNAVAILABLE",
    "exchanges": {"bitunix": {"maker_fee": 0.0002, "taker_fee": 0.0006, "tier": "VIP0", "source": "test"}},
}
TF = 60
T0 = 1_785_542_400


def _series(opens, highs=None, lows=None):
    n = len(opens)
    highs = highs or [o * 1.001 for o in opens]
    lows = lows or [o * 0.999 for o in opens]
    return {"open": list(opens), "high": list(highs), "low": list(lows), "close": list(opens)}


class CostTests(unittest.TestCase):
    def test_round_trip_fraction(self):
        rt = round_trip_cost_fraction(COST, "bitunix")
        self.assertAlmostEqual(rt, 2 * 0.0006 + 2 * 0.0005, places=12)

    def test_validation_rejects_bad_models(self):
        bad = copy.deepcopy(COST)
        bad["default_fill"] = "MAKER"
        with self.assertRaises(CostError):
            validate_cost_model(bad)
        bad = copy.deepcopy(COST)
        bad["exchanges"]["bitunix"]["taker_fee"] = 0.5
        with self.assertRaises(CostError):
            validate_cost_model(bad)
        bad = copy.deepcopy(COST)
        del bad["exchanges"]["bitunix"]["source"]
        with self.assertRaises(CostError):
            validate_cost_model(bad)

    def test_repo_config_cost_model_valid(self):
        from pal import config
        validate_cost_model(config.load()["cost_model"])


class WalletTests(unittest.TestCase):
    def setUp(self):
        self.wallet = WalletConfig(initial_balance=10_000.0, position_fraction=0.10)

    def test_entry_and_exit_use_next_bar_open_with_slippage(self):
        opens = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0]
        grid = [T0 + i * TF for i in range(6)]
        s = _series(opens)
        labels = ["NEUTRAL", "BUY", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        res = simulate(labels, grid, s, [False] * 6, horizon=2, tf=TF, exchange="bitunix",
                       cost=COST, wallet=self.wallet)
        (t,) = res["closed"]
        self.assertEqual(t["entry_index"], 2)          # open of bar after the signal
        self.assertEqual(t["exit_index"], 4)           # open of bar i+1+h
        self.assertEqual(t["decision_ts"], grid[1] + TF)
        self.assertEqual(t["entry_ts"], grid[2])
        self.assertAlmostEqual(t["entry_px"], 102.0 * (1 + 0.0005), places=9)
        self.assertAlmostEqual(t["exit_px"], 104.0 * (1 - 0.0005), places=9)

    def test_pnl_components_add_up(self):
        opens = [100.0, 100.0, 110.0, 110.0, 120.0, 120.0, 120.0]
        grid = [T0 + i * TF for i in range(7)]
        labels = ["BUY", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        res = simulate(labels, grid, _series(opens), [False] * 7, 3, TF, "bitunix", COST, self.wallet)
        t = res["closed"][0]
        qty = t["qty"]
        self.assertAlmostEqual(t["gross_pnl"], qty * (t["exit_px"] - t["entry_px"]) + t["slippage_cost"], places=6)
        self.assertAlmostEqual(t["net_pnl"], t["gross_pnl"] - t["slippage_cost"] - t["fees"] - t["funding"], places=9)
        expected_fees = 0.0006 * (qty * t["entry_px"] + qty * t["exit_px"])
        self.assertAlmostEqual(t["fees"], expected_fees, places=9)
        self.assertEqual(t["funding_status"], "UNAVAILABLE")

    def test_sell_side_sign(self):
        opens = [100.0, 100.0, 90.0, 90.0, 80.0]
        grid = [T0 + i * TF for i in range(5)]
        labels = ["SELL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        res = simulate(labels, grid, _series(opens), [False] * 5, 2, TF, "bitunix", COST, self.wallet)
        t = res["closed"][0]
        self.assertEqual(t["side"], -1)
        self.assertGreater(t["net_pnl"], 0)  # price fell after SELL
        self.assertGreater(t["mfe"], 0)  # favorable excursion measured on held bars

    def test_one_position_at_a_time(self):
        opens = [100.0] * 10
        grid = [T0 + i * TF for i in range(10)]
        labels = ["BUY", "BUY", "BUY", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        res = simulate(labels, grid, _series(opens), [False] * 10, 3, TF, "bitunix", COST, self.wallet)
        self.assertEqual(len(res["closed"]), 1)
        self.assertEqual(res["skipped_in_position"], 2)

    def test_missing_bar_voids_trade_and_is_recorded(self):
        opens = [100.0] * 8
        grid = [T0 + i * TF for i in range(8)]
        missing = [False] * 8
        missing[3] = True
        labels = ["BUY"] + ["NEUTRAL"] * 7
        res = simulate(labels, grid, _series(opens), missing, 3, TF, "bitunix", COST, self.wallet)
        self.assertEqual(res["closed"], [])
        self.assertEqual(res["trades"][0]["status"], "VOID")
        self.assertEqual(res["trades"][0]["reason"], "MISSING_BAR_IN_HOLD")

    def test_no_exit_bar_at_end_of_data(self):
        opens = [100.0] * 4
        grid = [T0 + i * TF for i in range(4)]
        res = simulate(["NEUTRAL", "NEUTRAL", "NEUTRAL", "BUY"], grid, _series(opens), [False] * 4,
                       5, TF, "bitunix", COST, self.wallet)
        self.assertEqual(res["no_exit_bar"], 1)
        self.assertEqual(res["trades"], [])

    def test_equity_compounds_and_drawdown(self):
        opens = [100.0, 100.0, 50.0, 50.0, 50.0, 50.0]
        grid = [T0 + i * TF for i in range(6)]
        labels = ["BUY", "NEUTRAL", "BUY", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        res = simulate(labels, grid, _series(opens), [False] * 6, 1, TF, "bitunix", COST, WalletConfig(10_000.0, 1.0))
        self.assertLess(res["final_equity"], 10_000.0)  # losses and fees
        eq = [p["equity"] for p in res["equity_points"]]
        self.assertEqual(eq[0], 10_000.0)
        self.assertTrue(all(b <= a for a, b in zip(eq, eq[1:])) or eq[-1] <= eq[0])
        self.assertAlmostEqual(max_drawdown([10.0, 5.0, 8.0]), 5.0 / 10.0 - 1)

    def test_wallet_validation(self):
        with self.assertRaises(ValueError):
            WalletConfig(initial_balance=0)
        with self.assertRaises(ValueError):
            WalletConfig(position_fraction=1.5)


class MetricsTests(unittest.TestCase):
    def test_summary_known_values(self):
        trades = [
            {"status": "CLOSED", "net_return": 0.02, "net_pnl": 20.0, "gross_pnl": 30.0, "slippage_cost": 2.0,
             "fees": 8.0, "funding": 0.0, "no_followthrough": False, "mfe": 0.03, "mae": -0.01,
             "equity_after": 10_020.0},
            {"status": "CLOSED", "net_return": -0.01, "net_pnl": -10.0, "gross_pnl": -5.0, "slippage_cost": 2.0,
             "fees": 3.0, "funding": 0.0, "no_followthrough": True, "mfe": 0.001, "mae": -0.02,
             "equity_after": 10_010.0},
            {"status": "VOID", "reason": "MISSING_BAR_IN_HOLD"},
        ]
        s = summarize(trades, 10_000.0)
        self.assertEqual(s["n_trades"], 2)
        self.assertEqual(s["n_void"], 1)
        self.assertAlmostEqual(s["win_rate"], 0.5)
        self.assertAlmostEqual(s["mean_net_return"], 0.005)
        self.assertAlmostEqual(s["profit_factor"], 2.0)
        self.assertAlmostEqual(s["no_followthrough_rate"], 0.5)
        self.assertAlmostEqual(s["max_drawdown"], 10_010.0 / 10_020.0 - 1)

    def test_empty_block(self):
        s = summarize([], 10_000.0)
        self.assertEqual(s["n_trades"], 0)
        self.assertIsNone(s["mean_net_return"])


class ResampleTests(unittest.TestCase):
    def test_resample_drops_incomplete_buckets(self):
        bars = [{"bar_open_ts": T0 + i * 60, "open": 10 + i, "high": 11 + i, "low": 9 + i, "close": 10 + i,
                 "volume": 1.0} for i in range(10) if i != 2]  # minute 2 missing
        out, dropped = resample(bars, "5m")
        self.assertEqual(dropped, 1)              # bucket 0..4 has a hole at minute 2
        self.assertEqual(len(out), 1)             # bucket 5..9 is complete
        self.assertEqual(out[0]["bar_open_ts"], T0 + 300)
        self.assertEqual(out[0]["volume"], 5.0)
        self.assertEqual(out[0]["high"], 11 + 9)

    def test_resample_5m_from_full_minutes(self):
        bars = [{"bar_open_ts": T0 + i * 60, "open": 10.0, "high": 12.0 + i, "low": 9.0 - i, "close": 11.0,
                 "volume": 1.0} for i in range(10)]
        out, dropped = resample(bars, "5m")
        self.assertEqual(dropped, 0)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["high"], 16.0)
        self.assertEqual(out[0]["low"], 5.0)


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.spec = validate_spec(base_spec())
        self.bars = synthetic_bars(seed=11, n=900, gap_every=0)
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "exp"
        self.dataset = {"identity": {"label": SYNTHETIC_LABEL}, "provenance": {"status": "SYNTHETIC_FIXTURE"}}
        self.wallet = WalletConfig(10_000.0, 0.10)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, **over):
        kw = dict(exchange="bitunix", timeframe="1m", horizons=[1, 5], cost=COST, wallet=self.wallet,
                  split_fraction=0.7, min_trades=5, dataset=self.dataset, out_dir=self.out)
        kw.update(over)
        return run_experiment(self.spec, self.bars, **kw)

    def test_write_once_and_unchanged_rerun(self):
        a = self._run()
        self.assertEqual(a["status"], "CREATED")
        before = Path(a["path"]).read_bytes()
        b = self._run()
        self.assertEqual(b["status"], "UNCHANGED")
        self.assertEqual(Path(a["path"]).read_bytes(), before)
        index = (self.out / "index.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(index), 1)

    def test_changed_cost_makes_new_experiment_and_keeps_old(self):
        a = self._run()
        cost2 = copy.deepcopy(COST)
        cost2["slippage_bps_per_side"] = 10
        b = self._run(cost=cost2)
        self.assertNotEqual(a["experiment_id"], b["experiment_id"])
        self.assertTrue(Path(a["path"]).exists())
        self.assertTrue(Path(b["path"]).exists())

    def test_selection_uses_in_sample_only(self):
        res = self._run()
        record = res["record"]
        for h, sel in record["selection"].items():
            if "params" not in sel:
                continue
            cands = [r for r in record["runs"] if str(r["horizon_bars"]) == h and r["in_sample"]["n_trades"] >= 5]
            best_is = max(r["in_sample"]["mean_net_return"] for r in cands)
            self.assertAlmostEqual(sel["in_sample_mean_net_return"], best_is, places=12)
            chosen = [r for r in cands if r["param_set_id"] == sel["param_set_id"]][0]
            self.assertEqual(chosen["in_sample"]["mean_net_return"], best_is)

    def test_trade_blocks_respect_split_time(self):
        res = self._run()
        trades = [json.loads(line) for line in Path(res["path"].replace(".json", ".trades.jsonl")).read_text(
            encoding="utf-8").splitlines()]
        split_ts = None
        is_entries = [t["entry_ts"] for t in trades if t["block"] == "IN_SAMPLE"]
        oos_entries = [t["entry_ts"] for t in trades if t["block"] == "OUT_OF_SAMPLE"]
        if is_entries and oos_entries:
            self.assertLess(max(is_entries), min(oos_entries))

    def test_guards(self):
        with self.assertRaises(ExperimentError):
            self._run(exchange="bybit")          # formula does not list bybit
        with self.assertRaises(ExperimentError):
            self._run(horizons=[7])               # horizon not declared
        with self.assertRaises(ExperimentError):
            self._run(split_fraction=0.99)

    def test_gross_pnl_never_selects(self):
        res = self._run()
        rule = res["record"]["identity"]["selection_rule"]
        self.assertIn("IN-SAMPLE", rule)
        self.assertIn("OOS never used", rule)
        self.assertNotIn("gross", rule.lower())


class CausalityOfSimulationTests(unittest.TestCase):
    def test_future_bars_do_not_change_past_trades(self):
        spec = validate_spec(base_spec())
        bars = synthetic_bars(seed=5, n=600, gap_every=0)
        from pal.formula.engine import evaluate
        wallet = WalletConfig(10_000.0, 0.1)

        def trades_before(bs, cut_ts):
            res = evaluate(spec, bs, {"window": 20, "threshold": 1.5})
            _, series, missing = build_grid(bs, TF)
            sim = simulate(res["labels"], res["grid_ts"], series, res["missing"], 5, TF, "bitunix", COST, wallet)
            return [(t["signal_ts"], t["net_pnl"]) for t in sim["closed"] if t["exit_ts"] < cut_ts]

        cut = bars[300]["bar_open_ts"]
        base = trades_before(bars, cut)
        tampered = copy.deepcopy(bars)
        for b in tampered[300:]:
            b["open"] *= 1.7
            b["close"] *= 0.6
            b["high"] *= 2
            b["low"] *= 0.5
        alt = trades_before(tampered, cut)
        self.assertEqual(base, alt)


if __name__ == "__main__":
    unittest.main()
