"""Focused tests for the Phase 2 labs: causality, gaps, selection rules, separate tasks, formula safety,
read-only HyperFlow replay, cross-market recovery, and dashboard pages."""
import math
import random
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLATFORM))

from urp.dashboard import make_server  # noqa: E402
from urp.lab import cross_lab as C  # noqa: E402
from urp.lab import hf_lab as H  # noqa: E402
from urp.lab import pal_lab as P  # noqa: E402
from urp.lab import stats as ST  # noqa: E402
from urp.lab.sources import inventory, load_bars  # noqa: E402


def bars_from(closes, opens=None, start=1_785_542_400, tf=60, vols=None, gap_at=None):
    out = []
    t = start
    for i, c in enumerate(closes):
        if gap_at is not None and i == gap_at:
            t += tf  # skip one minute: a gap
        o = opens[i] if opens else c
        out.append({"bar_open_ts": t, "open": o, "high": max(o, c), "low": min(o, c), "close": c,
                    "volume": (vols[i] if vols else 10.0)})
        t += tf
    return out


class TestCausalityAndEntry(unittest.TestCase):
    def test_momentum_direction_uses_only_past(self):
        rnd = random.Random(1)
        closes = [100.0]
        for _ in range(300):
            closes.append(closes[-1] * (1 + rnd.gauss(0, 0.001)))
        s1 = P.Series(bars_from(closes))
        alt = closes[:200] + [c * 3 for c in closes[200:]]  # change only the future
        s2 = P.Series(bars_from(alt))
        d1 = P.dirs_momentum(s1, 5)
        d2 = P.dirs_momentum(s2, 5)
        self.assertEqual(d1[:200], d2[:200])

    def test_entry_is_next_bar_open(self):
        closes = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0]
        opens = [100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0]
        s = P.Series(bars_from(closes, opens=opens))
        dirs = [0] * s.n
        dirs[1] = 1  # signal at bar 1 close
        tr = P.trade_returns(s, dirs, 2)
        self.assertEqual(len(tr), 1)
        idx, r = tr[0]
        self.assertEqual(idx, 2)  # entry bar = bar after the signal
        self.assertAlmostEqual(r, math.log(opens[4] / opens[2]))  # enter open[2], exit open[4]

    def test_trades_are_non_overlapping(self):
        s = P.Series(bars_from([100.0 + i for i in range(30)]))
        dirs = [1] * s.n
        tr = P.trade_returns(s, dirs, 5)
        idx = [a for a, _ in tr]
        self.assertTrue(all(b - a >= 6 for a, b in zip(idx, idx[1:])))

    def test_gap_inside_horizon_skips_trade(self):
        s = P.Series(bars_from([100.0 + i for i in range(30)], gap_at=10))
        dirs = [0] * s.n
        dirs[8] = 1  # horizon 5 would cross the gap at 10
        self.assertEqual(P.trade_returns(s, dirs, 5), [])

    def test_rolling_none_across_gap(self):
        x = [0.01, 0.02, None, 0.03, 0.01, 0.02, 0.01]
        mu, sd = P.rolling(x, 3)
        self.assertIsNone(mu[2])
        self.assertIsNone(mu[4])  # window still contains None
        self.assertIsNotNone(mu[6])


class TestSelectionRules(unittest.TestCase):
    def _res(self, dev_t, dev_m, test_t, test_m, n=200):
        return {"dev": {"n": n, "t_net": dev_t, "mean_net_bps": dev_m},
                "test": {"n": n, "t_net": test_t, "mean_net_bps": test_m}}

    def test_selection_uses_dev_only(self):
        res = {"A": self._res(3.0, 5.0, -4.0, -20.0), "B": self._res(2.0, 4.0, 6.0, 12.0)}
        out = P.select_and_test(res)
        self.assertEqual(out["selected"], "A")  # chosen on dev despite bad test
        self.assertEqual(out["verdict"], "NOT_SUPPORTED")

    def test_small_dev_samples_are_not_selectable(self):
        res = {"A": self._res(9.0, 9.0, 9.0, 9.0, n=5)}
        self.assertEqual(P.select_and_test(res)["verdict"], "INCONCLUSIVE")

    def test_holm_monotone(self):
        adj = ST.holm({"a": 0.01, "b": 0.02, "c": 0.9})
        self.assertLessEqual(adj["a"], adj["b"] + 1e-12)
        self.assertTrue(all(0 <= v <= 1 for v in adj.values()))


class TestPumpDumpSeparate(unittest.TestCase):
    def _spike_series(self, sign):
        rnd = random.Random(3)
        closes, vols = [], []
        c = 100.0
        for i in range(3000):
            ret = rnd.gauss(0, 0.0005)
            v = 10 + rnd.gauss(0, 1)
            if i in (2000, 2500):
                ret = sign * 0.01
                v = 200.0
            c *= 1 + ret
            closes.append(c)
            vols.append(max(v, 0.1))
        return P.Series(bars_from(closes, vols=vols, start=P.WINDOWS["dev"][0]))

    def test_pump_detects_up_spikes_only(self):
        s = self._spike_series(+1)
        pump = P.event_study(s, "pump", z_th=3.0, vz_th=2.0)
        dump = P.event_study(s, "dump", z_th=3.0, vz_th=2.0)
        self.assertGreaterEqual(pump["horizons"]["h5"]["dev"]["n_events"], 1)
        self.assertEqual(dump["horizons"]["h5"]["dev"]["n_events"], 0)

    def test_invalid_kind_rejected(self):
        with self.assertRaises(ValueError):
            P.event_study(self._spike_series(1), "both")


class TestFormulaSafety(unittest.TestCase):
    def test_example_formulas_validate(self):
        from urp.lab.pal_suite import EXAMPLE_FORMULAS
        from urp.lab.formula_bridge import validate
        for doc in EXAMPLE_FORMULAS:
            spec = validate(doc)
            self.assertEqual(len(spec["sha256"]), 64)

    def test_forbidden_syntax_rejected(self):
        from urp.lab.pal_suite import EXAMPLE_FORMULAS
        from urp.lab.formula_bridge import validate
        from pal.formula.dsl import FormulaError
        import copy
        for bad in ("__import__('os')", "open('x')", "close.__class__"):
            doc = copy.deepcopy(EXAMPLE_FORMULAS[0])
            doc["definitions"][0]["expr"] = bad
            with self.assertRaises((FormulaError, ValueError)):
                validate(doc)

    def test_future_reference_rejected(self):
        from urp.lab.pal_suite import EXAMPLE_FORMULAS
        from urp.lab.formula_bridge import validate
        import copy
        doc = copy.deepcopy(EXAMPLE_FORMULAS[0])
        doc["rules"][0]["when"] = "z_future < 0"
        with self.assertRaises(Exception):
            validate(doc)


class TestSources(unittest.TestCase):
    def test_inventory_marks_provenance_unverified_and_hyperliquid_present(self):
        inv = inventory()
        self.assertIn("hyperliquid_btc_15m", inv["sources"])
        for k, s in inv["sources"].items():
            self.assertEqual(s["provenance"], "UNVERIFIED", k)
        self.assertTrue(any(m["venue"] == "hyperliquid" for m in inv["missing"]))

    def test_resample_requires_full_15_minutes(self):
        full = bars_from([100.0 + i for i in range(30)], start=900 * 10)
        out = C.resample_15m(full)
        self.assertEqual(len(out), 2)
        partial = full[:20]
        self.assertEqual(len(C.resample_15m(partial)), 1)

    def test_bybit_ms_file_is_loaded_in_seconds(self):
        b = load_bars("bybit_btc_1m_full")
        self.assertTrue(all(x["bar_open_ts"] < 2_000_000_000 for x in b[:50]))


class TestHyperFlowReadOnly(unittest.TestCase):
    def test_replay_hides_unknown_outcomes(self):
        rows = [{"id": 1, "ts": 1.0, "symbol": "BTC", "combo_label": "X", "features": {"b1_sig": 1.0},
                 "pred_p_up": 0.5, "realized_net_pct": None, "realized_win": None, "applied_to_live": 0}]
        steps = list(H.replay(rows))
        self.assertIsNone(steps[0]["outcome"])

    def test_dependencies_not_computable_without_variation(self):
        rows = [{"features": {"b1_sig": 0.0, "b2_sig": 0.0, "b3_sig": 0.0}} for _ in range(100)]
        dep = H.dependencies(rows)
        self.assertTrue(all(v["status"] == "NOT_COMPUTABLE" for v in dep.values()))

    def test_dependencies_computed_when_signals_vary(self):
        rows = [{"features": {"b1_sig": float(i % 2), "b2_sig": float(i % 2), "b3_sig": float((i + 1) % 2)}}
                for i in range(100)]
        dep = H.dependencies(rows)
        self.assertEqual(dep["Brain1_FlowBrain vs Brain2_V2"]["status"], "COMPUTED")
        self.assertAlmostEqual(dep["Brain1_FlowBrain vs Brain2_V2"]["pearson"], 1.0)

    def test_shadow_connections_are_read_only(self):
        import sqlite3
        conn = H._open("brain4_relationship.sqlite3")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM b4_observations")
        finally:
            conn.close()


class TestCrossLeadLag(unittest.TestCase):
    def test_recovers_known_one_bar_lead_on_15m(self):
        rnd = random.Random(9)
        n = 600
        ra = [rnd.gauss(0, 0.002) for _ in range(n)]
        rb = [0.0] + [ra[i - 1] + rnd.gauss(0, 0.0005) for i in range(1, n)]  # b follows a by one bar
        def mk(rs):
            out, c, t = [], 100.0, 900 * 1000
            for r in rs:
                c *= math.exp(r)
                out.append({"bar_open_ts": t, "open": c, "high": c, "low": c, "close": c, "volume": 5.0})
                t += 900
            return out
        pan = {"a": mk(ra), "b": mk(rb)}
        res = C.analyse(pan)
        ll = res["lead_lag"]["a-b"]
        self.assertGreater(ll["lag1"]["r"], ll["lag-1"]["r"])
        self.assertGreater(ll["lag1"]["r"], 0.5)

    def test_panel_is_intersection(self):
        a = [{"bar_open_ts": 900 * i, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1} for i in range(10)]
        b = a[2:]
        pan = C.panel({"a": a, "b": b})
        self.assertEqual(len(pan["a"]), 8)
        self.assertEqual(pan["a"][0]["bar_open_ts"], pan["b"][0]["bar_open_ts"])


class TestDashboardPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server("127.0.0.1", 0)
        cls.port = cls.srv.server_address[1]
        cls.t = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=120) as r:
            return r.status, r.read().decode()

    def test_pages_and_replay(self):
        for p in ("/", "/pal", "/hyperflow", "/cross", "/hyperflow/replay?offset=0&limit=5", "/api/status"):
            status, body = self._get(p)
            self.assertEqual(status, 200, p)
        _, body = self._get("/cross")
        self.assertIn("EXPLORATORY", body)
        _, body = self._get("/hyperflow")
        self.assertIn("Read-only observer", body)


if __name__ == "__main__":
    unittest.main()
