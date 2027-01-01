"""Generation 2 tests: contract, causality, determinism, sandboxing, null baseline, split rules."""
from __future__ import annotations

import ast
import math
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pal.lab import builtin, gen2, gen2_run  # noqa: E402
from pal.lab.contract import validate_record  # noqa: E402
from pal.lab.dataset import Dataset, decision_grid  # noqa: E402
from pal.lab.execution import causal_check, run  # noqa: E402

ROLES = {"A": {"venue": "A", "symbol": "S"}, "B": {"venue": "B", "symbol": "S"}}


def _synthetic(n: int = 1200, seed: int = 3, lead: int = 0, noise: float = 0.002) -> Dataset:
    """Two correlated 1-second-step price series. lead>0 makes A lead B by `lead` steps."""
    rng = random.Random(seed)
    pb, ea = 100.0, 0.0
    a_path, b_path = [], []
    for _ in range(n):
        pb *= math.exp(rng.gauss(0, noise))
        ea = 0.9 * ea + rng.gauss(0, 0.001)
        b_path.append(pb)
        a_path.append(pb * math.exp(ea))
    if lead:
        a_path = a_path[lead:] + [a_path[-1]] * lead
        b_path = [b_path[0]] * lead + b_path[: n - lead]
    obs = []
    for i in range(n):
        t = i * 1000
        obs.append({"venue": "A", "symbol": "S", "exchange_ts_ms": t, "receive_ts_ms": t, "price": a_path[i]})
        obs.append({"venue": "B", "symbol": "S", "exchange_ts_ms": t, "receive_ts_ms": t, "price": b_path[i]})
    return Dataset("SYNTHETIC", "gen2_test", obs, {})


def _params(aid: str) -> dict:
    rec = gen2.build_record(aid)
    p = dict(rec["parameters"])
    if "window_s" in p:
        p["window_s"] = min(max(p["window_s"], rec["parameter_ranges"]["window_s"][0]), 300)
    if "sample_s" in p:
        p["sample_s"] = 5
    if aid == "ALG-G2-05":
        p.update(window_s=600, min_samples=30)
    if aid == "ALG-G2-06":
        p.update(timing_uncertainty_s=0, min_corr=0.0)
    if aid == "ALG-G2-07":
        p.update(min_segment=10, halflife_s=60)
    if aid == "ALG-G2-08":
        p.update(min_agree=1)
    return p


def _grid(ds: Dataset) -> list[int]:
    return decision_grid(ds, 5000)[60:200]


def _run(aid: str, ds: Dataset, params: dict | None = None):
    rec = gen2.build_record(aid)
    alg = gen2.catalog()[rec["implementation"]]()
    return rec, alg, run(alg, rec, ds, params or _params(aid), _grid(ds), ROLES)


class RecordContractTests(unittest.TestCase):
    def test_every_record_validates(self):
        known = set(gen2.catalog()) | set(builtin.catalog())
        for rec in gen2.all_records():
            with self.subTest(rec["algorithm_id"]):
                validate_record(rec, known_implementations=known)

    def test_ids_are_the_nine_expected_records(self):
        ids = [r["algorithm_id"] for r in gen2.all_records()]
        expected = [f"ALG-G2-0{i}" for i in range(1, 9)] + ["BASELINE-NULL-01"]
        self.assertEqual(ids, expected)

    def test_horizons_are_the_full_grid(self):
        for rec in gen2.all_records():
            self.assertEqual(rec["evaluation_horizons_s"], builtin.HORIZONS)

    def test_build_record_does_not_share_mutable_defaults(self):
        a = gen2.build_record("ALG-G2-01")
        a["parameters"]["z_threshold"] = 99.0
        b = gen2.build_record("ALG-G2-01")
        self.assertNotEqual(b["parameters"]["z_threshold"], 99.0)


class SandboxTests(unittest.TestCase):
    FORBIDDEN = {"socket", "urllib", "requests", "http", "ssl", "subprocess", "websocket", "asyncio", "os"}

    def test_gen2_modules_import_no_network_or_process_modules(self):
        for name in ("gen2.py", "gen2_run.py"):
            tree = ast.parse((ROOT / "pal" / "lab" / name).read_text(encoding="utf-8"))
            mods = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods.add(node.module.split(".")[0])
            self.assertFalse(mods & self.FORBIDDEN, f"{name} imports {mods & self.FORBIDDEN}")

    def test_sdk_view_cannot_see_future_observations(self):
        ds = _synthetic(200)
        view = ds.__class__  # noqa: F841 (structure check only)
        from pal.lab.dataset import CausalView
        v = CausalView(ds, 50_000)
        self.assertIsNotNone(v.price_asof("A", "S"))
        self.assertLessEqual(v.t, 50_000)


class CausalityTests(unittest.TestCase):
    def test_every_algorithm_passes_the_causal_check(self):
        ds = _synthetic(500, lead=3, noise=0.003)
        for aid in gen2.gen2_ids() + ["BASELINE-NULL-01"]:
            with self.subTest(aid):
                rec = gen2.build_record(aid)
                alg = gen2.catalog()[rec["implementation"]]()
                res = causal_check(alg, rec, ds, _params(aid), _grid(ds), ROLES)
                self.assertEqual(res["status"], "OK", res)


class DeterminismTests(unittest.TestCase):
    def test_same_inputs_same_signals(self):
        ds = _synthetic(600)
        for aid in gen2.gen2_ids() + ["BASELINE-NULL-01"]:
            with self.subTest(aid):
                _, _, a = _run(aid, ds)
                _, _, b = _run(aid, ds)
                self.assertEqual(a["signals"], b["signals"])
                self.assertEqual(a["error_count"], 0, a["errors"][:1])


class NullBaselineTests(unittest.TestCase):
    def test_null_ignores_prices(self):
        """The null's decisions must not change when the prices change."""
        ds1 = _synthetic(400, seed=1)
        ds2 = _synthetic(400, seed=99)
        _, _, a = _run("BASELINE-NULL-01", ds1)
        _, _, b = _run("BASELINE-NULL-01", ds2)
        self.assertEqual([(s["decision_ts_ms"], s["side"]) for s in a["signals"]],
                         [(s["decision_ts_ms"], s["side"]) for s in b["signals"]])

    def test_null_is_seeded_and_not_constant(self):
        ds = _synthetic(600)
        _, _, a = _run("BASELINE-NULL-01", ds)
        sides = {s["side"] for s in a["signals"]}
        self.assertEqual(sides, {"LONG", "SHORT"})


class SplitRuleTests(unittest.TestCase):
    def test_purge_and_embargo_bounds(self):
        grid = list(range(0, 10_000_000, 60_000))
        h = 900_000
        purge = 900_000
        emb = 900_000
        first = gen2_run.decision_times(grid, 0, 5_000_000, horizon_ms=h, purge_ms=purge,
                                        embargo_ms=emb, first_period=True)
        self.assertEqual(first[0], 0)
        self.assertLessEqual(first[-1], 5_000_000 - h - purge)
        second = gen2_run.decision_times(grid, 5_000_000, 10_000_000, horizon_ms=h, purge_ms=purge,
                                         embargo_ms=emb, first_period=False)
        self.assertGreaterEqual(second[0], 5_000_000 + emb)

    def test_holm_matches_hand_calculation(self):
        adj = gen2_run.holm([0.01, 0.04, 0.03])
        # sorted: 0.01*3=0.03, 0.03*2=0.06, 0.04*1=0.04 -> monotone: 0.03, 0.06, 0.06
        self.assertAlmostEqual(adj[0], 0.03)
        self.assertAlmostEqual(adj[2], 0.06)
        self.assertAlmostEqual(adj[1], 0.06)

    def test_p_from_t_is_two_sided(self):
        self.assertAlmostEqual(gen2_run.p_from_t(0.0), 1.0)
        self.assertLess(gen2_run.p_from_t(3.0), 0.01)
        self.assertIsNone(gen2_run.p_from_t(None))


class ParameterSetTests(unittest.TestCase):
    def test_default_parameters_are_inside_their_ranges(self):
        from pal.lab.sdk import check_params
        for rec in gen2.all_records():
            with self.subTest(rec["algorithm_id"]):
                check_params(rec, rec["parameters"])


class SensitivityTests(unittest.TestCase):
    def test_lead_lag_fires_more_with_a_planted_lead(self):
        def count(lead):
            ds = _synthetic(1200, lead=lead, noise=0.003)
            rec = gen2.build_record("ALG-G2-06")
            p = _params("ALG-G2-06")
            p.update(min_corr=0.3, sample_s=5, window_s=300, timing_uncertainty_s=0, direction=1, max_lag=3)
            r = run(gen2.catalog()[rec["implementation"]](), rec, ds, p, _grid(ds), ROLES)
            self.assertEqual(r["error_count"], 0)
            return len(r["signals"])
        self.assertGreater(count(3), count(0))


if __name__ == "__main__":
    unittest.main()
