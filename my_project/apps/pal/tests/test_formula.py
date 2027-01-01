"""PAL Phase-1 tests: Formula DSL security, spec validation, causal engine.

All market-like bars here are SYNTHETIC structural fixtures
(pal.formula.selfcheck). They test structure, causality and errors only and are
never real market results.
"""
from __future__ import annotations

import copy
import json
import math
import random
import statistics
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))

from pal.formula import dsl  # noqa: E402
from pal.formula.dsl import FormulaError, check, parse  # noqa: E402
from pal.formula.engine import _rolling, evaluate, prefix_consistency  # noqa: E402
from pal.formula.selfcheck import SYNTHETIC_LABEL, selfcheck_formula, synthetic_bars  # noqa: E402
from pal.formula.spec import LABELS_ALL, expand_grid, param_set_id, validate_spec  # noqa: E402

REPO_ZSCORE = APP_ROOT / "formulas" / "registry" / "FML-ZSCORE-MR" / "1.0.json"


def base_spec(**over) -> dict:
    doc = {
        "schema": "pal_formula_v1", "formula_id": "FML-TEST-ONE", "version": "1.0",
        "name": "test formula", "author": "tests", "signal_type": "MEAN_REVERSION",
        "inputs": ["close", "volume"],
        "parameters": {
            "window": {"type": "int", "min": 10, "max": 900, "default": 60, "grid": [10, 30]},
            "threshold": {"type": "float", "min": 1.0, "max": 5.0, "default": 2.0, "grid": [1.5, 2.5]},
        },
        "definitions": [
            {"name": "ret", "expr": "log(close / lag(close, 1))"},
            {"name": "ret_prev", "expr": "lag(ret, 1)"},
            {"name": "z", "expr": "(ret - rmean(ret_prev, window)) / rstd(ret_prev, window)"},
        ],
        "rules": [{"label": "BUY", "when": "z < -threshold"}, {"label": "SELL", "when": "z > threshold"}],
        "default_label": "NEUTRAL",
        "invalidation": "volume == 0",
        "horizons_bars": [1, 5],
        "data": {"exchanges": ["bitunix"], "timeframe": "1m", "synthetic": False},
        "entry": {"rule": "NEXT_BAR_OPEN"},
        "output_schema": "pal_event_v1",
    }
    doc.update(over)
    return doc


def contiguous_bars(closes, volumes=None, start=1_785_542_400, tf=60):
    out = []
    for i, c in enumerate(closes):
        v = 10.0 if volumes is None else volumes[i]
        out.append({"bar_open_ts": start + i * tf, "open": c, "high": c * 1.001, "low": c * 0.999,
                    "close": c, "volume": v, "label": SYNTHETIC_LABEL})
    return out


class DSLSecurityTests(unittest.TestCase):
    SCOPE = {"close": "num", "volume": "num", "high": "num"}
    PARAMS = {"window": {"type": "int", "min": 10, "max": 900},
              "k": {"type": "int", "min": 0, "max": 5},
              "f": {"type": "float", "min": 0.5, "max": 2.0}}

    def _type(self, src):
        return check(parse(src), dict(self.SCOPE, **{n: "num" for n in self.PARAMS}), self.PARAMS)

    def test_accepts_valid_expressions(self):
        self.assertEqual(self._type("log(close / lag(close, 1))"), "num")
        self.assertEqual(self._type("(close - rmean(close, window)) / rstd(close, window)"), "num")
        self.assertEqual(self._type("close > 1 and volume >= 0"), "bool")
        self.assertEqual(self._type("cross_above(close, rmean(close, 20))"), "bool")

    def test_rejects_attribute_access_and_dunder(self):
        for src in ("close.real", "__import__('os')", "(1).__class__"):
            with self.assertRaises(FormulaError, msg=src):
                self._type(src)

    def test_rejects_strings_and_brackets(self):
        for src in ('"x"', "close[0]", "close;1", "close\n+1 # c"):
            with self.assertRaises(FormulaError, msg=src):
                self._type(src)

    def test_rejects_unknown_function_and_name(self):
        with self.assertRaises(FormulaError):
            self._type("eval(close)")
        with self.assertRaises(FormulaError):
            self._type("open_interest > 1")  # not declared as input

    def test_rejects_negative_or_fractional_lag(self):
        with self.assertRaises(FormulaError):
            self._type("lag(close, -1)")
        with self.assertRaises(FormulaError):
            self._type("lag(close, 1.5)")
        with self.assertRaises(FormulaError):
            self._type("lag(close, f)")  # float parameter is not a valid lag

    def test_std_window_minimum(self):
        with self.assertRaises(FormulaError):
            self._type("rstd(close, 1)")
        with self.assertRaises(FormulaError):
            self._type("rstd(close, window_bad)")

    def test_parameter_window_bound_is_checked(self):
        params = {"w": {"type": "int", "min": 0, "max": 50}}
        with self.assertRaises(FormulaError):
            check(parse("rstd(close, w)"), {"close": "num", "w": "num"}, params)

    def test_division_by_literal_zero_rejected(self):
        with self.assertRaises(FormulaError):
            self._type("close / 0")
        self.assertEqual(self._type("close / (volume + 1)"), "num")

    def test_type_errors(self):
        with self.assertRaises(FormulaError):
            self._type("(close > 1) + 1")
        with self.assertRaises(FormulaError):
            self._type("close and volume")

    def test_chained_comparison_rejected(self):
        with self.assertRaises(FormulaError):
            parse("1 < close < 3")

    def test_length_and_depth_limits(self):
        with self.assertRaises(FormulaError):
            parse("close+" * 300 + "close")
        with self.assertRaises(FormulaError):
            parse("(" * 60 + "close" + ")" * 60)

    def test_empty_and_non_string(self):
        for bad in ("", "   ", None, 5):
            with self.assertRaises(FormulaError):
                parse(bad)

    def test_dsl_has_no_eval_or_exec(self):
        text = (APP_ROOT / "pal" / "formula" / "dsl.py").read_text(encoding="utf-8")
        for token in ("eval(", "exec(", "__import__("):
            self.assertNotIn(token, text)


class SpecValidationTests(unittest.TestCase):
    def test_valid_spec_normalizes_and_hashes(self):
        s = validate_spec(base_spec())
        self.assertEqual(len(s["sha256"]), 64)
        self.assertEqual(s["definitions"][2]["type"], "num")
        self.assertEqual(s["rules"][0]["label"], "BUY")

    def test_repo_example_formulas_validate(self):
        reg = APP_ROOT / "formulas" / "registry"
        files = sorted(reg.glob("*/*.json"))
        self.assertGreaterEqual(len(files), 2)
        for f in files:
            with open(f, encoding="utf-8") as fh:
                doc = json.load(fh)
            spec = validate_spec(doc)
            self.assertEqual(spec["sha256"], doc["sha256"], f.name)

    def test_required_fields_and_enums(self):
        cases = {
            "missing formula_id": base_spec(formula_id=None),
            "bad id": base_spec(formula_id="../evil"),
            "bad version": base_spec(version="v1"),
            "bad signal_type": base_spec(signal_type="GUESS"),
            "synthetic data": base_spec(data={"exchanges": ["bitunix"], "timeframe": "1m", "synthetic": True}),
            "unknown exchange": base_spec(data={"exchanges": ["binance"], "timeframe": "1m", "synthetic": False}),
            "bad timeframe": base_spec(data={"exchanges": ["bitunix"], "timeframe": "7m", "synthetic": False}),
            "entry at close": base_spec(entry={"rule": "CLOSE_OF_SIGNAL_BAR"}),
            "unconfirmed rule label": base_spec(rules=[{"label": "UNCONFIRMED", "when": "z > 1"}]),
            "bad default label": base_spec(default_label="BUY"),
            "horizon zero": base_spec(horizons_bars=[0, 5]),
            "duplicate horizon": base_spec(horizons_bars=[5, 5]),
        }
        for name, doc in cases.items():
            doc = {k: v for k, v in doc.items() if v is not None}
            with self.subTest(name), self.assertRaises(FormulaError):
                validate_spec(doc)

    def test_missing_formula_id_field(self):
        doc = base_spec()
        del doc["formula_id"]
        with self.assertRaises(FormulaError):
            validate_spec(doc)

    def test_rule_condition_must_be_boolean(self):
        with self.assertRaises(FormulaError):
            validate_spec(base_spec(rules=[{"label": "BUY", "when": "z + 1"}]))

    def test_forward_reference_in_definitions_rejected(self):
        doc = base_spec(definitions=[
            {"name": "a", "expr": "b + 1"},
            {"name": "b", "expr": "close"},
        ])
        with self.assertRaises(FormulaError):
            validate_spec(doc)

    def test_parameter_bounds_and_grids(self):
        bad_default = base_spec()
        bad_default["parameters"]["window"]["default"] = 5
        bad_grid = base_spec()
        bad_grid["parameters"]["window"]["grid"] = [10, 2000]
        frac_int = base_spec()
        frac_int["parameters"]["window"]["grid"] = [10.5]
        for doc in (bad_default, bad_grid, frac_int):
            with self.assertRaises(FormulaError):
                validate_spec(doc)

    def test_grid_combination_limit(self):
        doc = base_spec()
        doc["parameters"]["window"]["grid"] = list(range(10, 60))            # 50
        doc["parameters"]["threshold"]["grid"] = [1.0 + i / 10 for i in range(40)]  # 40
        doc["parameters"]["threshold"]["max"] = 9.0
        doc["parameters"]["k"] = {"type": "int", "min": 1, "max": 10, "default": 1,
                                  "grid": list(range(1, 7))}                 # 6 -> 12000
        with self.assertRaises(FormulaError):
            validate_spec(doc)

    def test_hash_must_match_when_given(self):
        s = validate_spec(base_spec())
        doc = dict(s)
        doc["sha256"] = "0" * 64
        with self.assertRaises(FormulaError):
            validate_spec(doc)

    def test_grid_expansion_and_ids(self):
        s = validate_spec(base_spec())
        combos = expand_grid(s)
        self.assertEqual(len(combos), 2 * 2)
        ids = {param_set_id(s, c) for c in combos}
        self.assertEqual(len(ids), 4)
        self.assertEqual(param_set_id(s, combos[0]), param_set_id(s, dict(combos[0])))


class EngineTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(123)
        closes = [100.0]
        for _ in range(299):
            closes.append(closes[-1] * math.exp(rng.gauss(0, 0.003)))
        self.closes = closes
        self.bars = contiguous_bars(closes)
        self.spec = validate_spec(base_spec())

    def test_zscore_matches_independent_calculation(self):
        w = 20
        res = evaluate(self.spec, self.bars, {"window": w, "threshold": 2.0})
        c = self.closes
        ret = [None] + [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
        z = res["definitions"]["z"]
        checked = 0
        for i in range(w + 1, len(c)):
            window = ret[i - w:i]  # prior w returns only (lag 1 then rolling ending at i)
            expected = (ret[i] - statistics.fmean(window)) / statistics.stdev(window)
            self.assertAlmostEqual(z[i], expected, places=9, msg=f"index {i}")
            checked += 1
        self.assertGreater(checked, 200)
        self.assertTrue(math.isnan(z[w]))  # warm-up stays NaN

    def test_labels_follow_z_thresholds(self):
        thr = 2.0
        res = evaluate(self.spec, self.bars, {"window": 20, "threshold": thr})
        z = res["definitions"]["z"]
        for i, lab in enumerate(res["labels"]):
            if lab == "BUY":
                self.assertLess(z[i], -thr)
            elif lab == "SELL":
                self.assertGreater(z[i], thr)
            elif lab == "NEUTRAL":
                self.assertTrue(-thr <= z[i] <= thr)
        self.assertTrue(set(res["labels"]) <= set(LABELS_ALL))

    def test_warmup_is_unconfirmed_not_neutral(self):
        res = evaluate(self.spec, self.bars, {"window": 30})
        self.assertEqual(res["labels"][0], "UNCONFIRMED")
        self.assertEqual(res["reasons"][0], "NAN_INPUT")

    def test_lag_reads_only_the_past(self):
        res = evaluate(self.spec, self.bars, {"window": 20})
        ret = res["definitions"]["ret"]
        for i in range(1, len(self.closes)):
            self.assertAlmostEqual(ret[i], math.log(self.closes[i] / self.closes[i - 1]), places=12)
        self.assertTrue(math.isnan(ret[0]))

    def test_lookahead_prefix_consistency(self):
        cuts = [self.bars[k]["bar_open_ts"] for k in (80, 150, 220)]
        ok, details = prefix_consistency(self.spec, self.bars, cuts, {"window": 20})
        self.assertTrue(ok, details)

    def test_future_tampering_does_not_change_past(self):
        cut_index = 150
        base = evaluate(self.spec, self.bars, {"window": 20})
        tampered = copy.deepcopy(self.bars)
        rng = random.Random(9)
        for b in tampered[cut_index:]:
            f = rng.uniform(0.5, 2.0)
            b["close"] *= f
            b["high"] *= f
            b["low"] *= f
            b["volume"] = 0.0
        alt = evaluate(self.spec, tampered, {"window": 20})
        self.assertEqual(base["labels"][:cut_index], alt["labels"][:cut_index])
        self.assertEqual(base["definitions"]["z"][:cut_index][20:], alt["definitions"]["z"][:cut_index][20:])

    def test_rolling_matches_brute_force(self):
        rng = random.Random(4)
        x = [rng.gauss(0, 1) if rng.random() > 0.1 else float("nan") for _ in range(300)]
        for w in (2, 5, 17):
            mean = _rolling(x, w, "mean")
            std = _rolling(x, w, "std")
            mn = _rolling(x, w, "min")
            mx = _rolling(x, w, "max")
            for i in range(len(x)):
                win = x[i - w + 1:i + 1] if i >= w - 1 else []
                if len(win) < w or any(v != v for v in win):
                    self.assertTrue(math.isnan(mean[i]) and math.isnan(mn[i]))
                    continue
                self.assertAlmostEqual(mean[i], statistics.fmean(win), places=9)
                self.assertAlmostEqual(std[i], statistics.stdev(win), places=7)
                self.assertEqual(mn[i], min(win))
                self.assertEqual(mx[i], max(win))

    def test_missing_bar_breaks_windows(self):
        bars = [b for b in self.bars if b["bar_open_ts"] != self.bars[100]["bar_open_ts"]]
        res = evaluate(self.spec, bars, {"window": 20})
        self.assertEqual(res["reasons"][100], "MISSING_BAR")
        self.assertEqual(res["stats"]["missing_bars"], 1)
        z = res["definitions"]["z"]
        # windows of ret_prev touching grid index 100 must be NaN for the next 20+1 bars
        for i in range(101, 121):
            self.assertTrue(math.isnan(z[i]), f"index {i} should be NaN across the gap")

    def test_division_by_zero_is_nan_and_counted(self):
        doc = base_spec(
            definitions=[{"name": "r", "expr": "close / volume"}],
            rules=[{"label": "BUY", "when": "r > 1"}],
            invalidation=None,
            parameters={"window": {"type": "int", "min": 10, "max": 900, "default": 10}},
        )
        spec = validate_spec(doc)
        bars = contiguous_bars(self.closes[:40], volumes=[0.0 if i % 2 else 5.0 for i in range(40)])
        res = evaluate(spec, bars)
        self.assertGreater(res["stats"]["division_by_zero"], 0)
        for i in range(1, 40, 2):
            self.assertEqual(res["labels"][i], "UNCONFIRMED")
            self.assertEqual(res["reasons"][i], "NAN_INPUT")
            self.assertTrue(math.isnan(res["definitions"]["r"][i]))

    def test_invalidation_overrides_rules(self):
        bars = contiguous_bars(self.closes[:60], volumes=[0.0 if i == 50 else 10.0 for i in range(60)])
        res = evaluate(self.spec, bars, {"window": 10, "threshold": 1.0})
        self.assertEqual(res["labels"][50], "UNCONFIRMED")
        self.assertEqual(res["reasons"][50], "INVALIDATED")

    def test_anomaly_and_reversal_labels_are_reachable(self):
        doc = base_spec(
            rules=[
                {"label": "ANOMALY", "when": "abs(z) > threshold"},
                {"label": "REVERSAL", "when": "cross_above(close, rmean(close, 20))"},
            ],
            definitions=base_spec()["definitions"],
            parameters={"window": {"type": "int", "min": 10, "max": 900, "default": 20},
                        "threshold": {"type": "float", "min": 0.5, "max": 5.0, "default": 1.0}},
        )
        spec = validate_spec(doc)
        res = evaluate(spec, synthetic_bars(seed=3, n=1200, gap_every=0))
        self.assertIn("ANOMALY", res["labels"])
        self.assertIn("REVERSAL", res["labels"])

    def test_parameter_override_bounds(self):
        with self.assertRaises(FormulaError):
            evaluate(self.spec, self.bars, {"window": 5})
        with self.assertRaises(FormulaError):
            evaluate(self.spec, self.bars, {"unknown": 1})

    def test_timestamp_validation(self):
        bad = copy.deepcopy(self.bars)
        bad[5]["bar_open_ts"] += 7
        with self.assertRaises(FormulaError):
            evaluate(self.spec, bad)
        dup = copy.deepcopy(self.bars)
        dup[6]["bar_open_ts"] = dup[5]["bar_open_ts"]
        with self.assertRaises(FormulaError):
            evaluate(self.spec, dup)

    def test_entry_timing_is_next_bar_open(self):
        res = evaluate(self.spec, self.bars, {"window": 20})
        tf = res["timeframe_seconds"]
        self.assertEqual(res["timing"]["entry_rule"], "NEXT_BAR_OPEN")
        grid = res["grid_ts"]
        for i in range(len(grid) - 1):
            decision_ts = grid[i] + tf          # bar i is known only at its close
            earliest_entry_ts = grid[i + 1]     # open of bar i+1 == close of bar i
            self.assertEqual(decision_ts, earliest_entry_ts)

    def test_selfcheck_passes_and_is_labeled_synthetic(self):
        ok, problems = selfcheck_formula(self.spec)
        self.assertTrue(ok, problems)
        res = evaluate(self.spec, synthetic_bars())
        self.assertEqual(res["data_provenance"], "synthetic")


if __name__ == "__main__":
    unittest.main()
