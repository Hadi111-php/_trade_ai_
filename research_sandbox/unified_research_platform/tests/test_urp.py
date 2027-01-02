"""Essential URP tests: isolation, append-only registry, statistics, lead-lag recovery, no-lookahead, dashboard."""
import datetime as dt
import json
import random
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLATFORM))

from urp import crossmarket as cm  # noqa: E402
from urp.config import PAL_ROOT, PROTECTED_ROOTS, REPO_ROOT, RUNTIME_ROOT  # noqa: E402
from urp.dashboard import make_server  # noqa: E402
from urp.isolation import IsolationError, assert_platform_write, readonly_connect  # noqa: E402
from urp.registry import Registry  # noqa: E402


def _iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _series(n, seed, lag=0, base=None, noise_b=0.0):
    """Synthetic minute closes. B_t = A_{t-lag} + noise when base is None."""
    rng = random.Random(seed)
    start = cm._epoch("2026-08-01T00:00:00Z")
    ra = [rng.gauss(0, 0.001) for _ in range(n)]
    rb = []
    for t in range(n):
        src = t - lag
        v = ra[src] if 0 <= src < n else rng.gauss(0, 0.001)
        rb.append(v + rng.gauss(0, noise_b) if noise_b else v)
    ca, cb = {}, {}
    pa = pb = 100.0
    for t in range(n):
        pa *= 1 + ra[t]
        pb *= 1 + rb[t]
        ca[start + 60 * t] = pa
        cb[start + 60 * t] = pb
    return ca, cb


class TestIsolation(unittest.TestCase):
    def test_write_refused_outside_runtime(self):
        with self.assertRaises(IsolationError):
            assert_platform_write(REPO_ROOT / "my_project" / "x.txt")

    def test_write_refused_under_protected_root(self):
        for root in PROTECTED_ROOTS:
            with self.assertRaises(IsolationError):
                assert_platform_write(root / "probe.sqlite3")

    def test_write_allowed_in_runtime(self):
        p = assert_platform_write(RUNTIME_ROOT / "pal" / "x.sqlite3")
        self.assertTrue(str(p).startswith(str(RUNTIME_ROOT)))

    def test_readonly_connect_cannot_write(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "src.sqlite3"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE t(x)")
            c.commit()
            c.close()
            ro = readonly_connect(db)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO t VALUES (1)")
            ro.close()

    def test_bybit_pal_manifest_paths_resolve(self):
        m = json.loads((PAL_ROOT / "manifests" / "bybit_1m_manifest.json").read_text())
        self.assertTrue((REPO_ROOT / m["files"][0]["path"]).exists())


class TestRegistry(unittest.TestCase):
    def setUp(self):
        RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=RUNTIME_ROOT)  # isolation allows writes only under runtime
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_only_and_idempotent(self):
        reg = Registry("pal", root=self.root)
        a = reg.add("k", "n", {"p": 1}, {}, "NEGATIVE", {"verdict": "NOT_SUPPORTED"})
        b = reg.add("k", "n", {"p": 1}, {}, "NEGATIVE", {"verdict": "NOT_SUPPORTED"})
        self.assertEqual(a, b)
        self.assertEqual(reg.count(), 1)
        c = reg.add("k", "n", {"p": 2}, {}, "OK", {"verdict": "SUPPORTED_ON_TEST"})
        self.assertNotEqual(a, c)
        self.assertEqual(reg.count(), 2)  # negative result still present
        with self.assertRaises(sqlite3.IntegrityError):
            reg._conn.execute("UPDATE experiments SET status='OK'")
        with self.assertRaises(sqlite3.IntegrityError):
            reg._conn.execute("DELETE FROM experiments")
        reg.close()

    def test_namespaces_are_separate_files(self):
        r1 = Registry("pal", root=self.root)
        r2 = Registry("hyperflow", root=self.root)
        r1.add("k", "n", {}, {}, "OK", {})
        self.assertEqual(r2.count(), 0)
        self.assertNotEqual(r1.path, r2.path)
        r1.close()
        r2.close()

    def test_unknown_project_and_status_rejected(self):
        with self.assertRaises(ValueError):
            Registry("live", root=self.root)
        reg = Registry("cross", root=self.root)
        with self.assertRaises(ValueError):
            reg.add("k", "n", {}, {}, "LIVE", {})
        reg.close()


class TestStatistics(unittest.TestCase):
    def test_holm_monotone_and_capped(self):
        adj = cm.holm({0: 0.01, 1: 0.04, 2: 0.03})
        self.assertAlmostEqual(adj[0], 0.03)
        self.assertAlmostEqual(adj[2], 0.06)
        self.assertAlmostEqual(adj[1], 0.06)
        self.assertTrue(all(v <= 1.0 for v in adj.values()))

    def test_pearson_known(self):
        self.assertAlmostEqual(cm.pearson([float(i) for i in range(40)], [2.0 * i + 1 for i in range(40)]), 1.0)
        self.assertIsNone(cm.pearson([1.0] * 40, [float(i) for i in range(40)]))


class TestLeadLag(unittest.TestCase):
    def test_recovers_known_lead_on_synthetic(self):
        ca, cb = _series(12000, seed=7, lag=2)
        dev = (_iso(cm._epoch("2026-08-01T00:00:00Z")), _iso(cm._epoch("2026-08-01T00:00:00Z") + 60 * 6000))
        test = (_iso(cm._epoch("2026-08-01T00:00:00Z") + 60 * 6000), _iso(cm._epoch("2026-08-01T00:00:00Z") + 60 * 12000))
        res = cm.run_lead_lag(ca, cb, label_a="A", label_b="B", n_null=50, dev=dev, test=test)
        self.assertEqual(res["selected_lag_k_star"], 2)
        self.assertEqual(res["verdict"], "SUPPORTED_ON_TEST")

    def test_independent_noise_not_supported(self):
        ca, _ = _series(12000, seed=11)
        _, cb = _series(12000, seed=99)
        start = cm._epoch("2026-08-01T00:00:00Z")
        dev = (_iso(start), _iso(start + 60 * 6000))
        test = (_iso(start + 60 * 6000), _iso(start + 60 * 12000))
        res = cm.run_lead_lag(ca, cb, label_a="A", label_b="B", n_null=50, dev=dev, test=test)
        self.assertNotEqual(res["verdict"], "SUPPORTED_ON_TEST")

    def test_no_lookahead_selection_ignores_test_window(self):
        """Changing test-window data must not change the lag chosen on dev."""
        ca, cb = _series(12000, seed=3, lag=1)
        start = cm._epoch("2026-08-01T00:00:00Z")
        dev = (_iso(start), _iso(start + 60 * 6000))
        test = (_iso(start + 60 * 6000), _iso(start + 60 * 12000))
        r1 = cm.run_lead_lag(ca, cb, label_a="A", label_b="B", n_null=10, dev=dev, test=test)
        cb2 = dict(cb)
        for t in list(cb2):
            if t >= start + 60 * 6000:
                cb2[t] = cb2[t] * (1 + random.Random(t).gauss(0, 0.05))
        r2 = cm.run_lead_lag(ca, cb2, label_a="A", label_b="B", n_null=10, dev=dev, test=test)
        self.assertEqual(r1["selected_lag_k_star"], r2["selected_lag_k_star"])
        self.assertEqual(r1["dev_r"], r2["dev_r"])

    def test_lag_zero_never_selected(self):
        ca, cb = _series(12000, seed=5, lag=0)  # identical returns: only synchronous signal
        start = cm._epoch("2026-08-01T00:00:00Z")
        dev = (_iso(start), _iso(start + 60 * 6000))
        test = (_iso(start + 60 * 6000), _iso(start + 60 * 12000))
        res = cm.run_lead_lag(ca, cb, label_a="A", label_b="B", n_null=20, dev=dev, test=test)
        self.assertNotEqual(res.get("selected_lag_k_star"), 0)
        self.assertAlmostEqual(res["synchronous_r_lag0"]["test"], 1.0, places=6)

    def test_no_gap_filling(self):
        ca = {0: 100.0, 60: 101.0, 180: 102.0}
        r = cm.minute_log_returns(ca)
        self.assertNotIn(180, r)  # previous minute 120 missing -> no return


class TestDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server("127.0.0.1", 0)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=60) as r:
            return r.status, r.read().decode("utf-8")

    def test_pages_have_identity_and_switcher(self):
        expect = {"/": "Unified Research Platform", "/pal": "PAL Algorithm Research Lab",
                  "/hyperflow": "HyperFlow Brain Research Lab", "/cross": "Cross-Market Research Engine"}
        for path, title in expect.items():
            status, body = self._get(path)
            self.assertEqual(status, 200)
            self.assertIn(title, body)
            self.assertIn('href="/hyperflow"', body)  # switcher present on every page

    def test_post_refused(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/pal", data=b"x", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm_:
            urllib.request.urlopen(req, timeout=30)
        self.assertEqual(cm_.exception.code, 405)

    def test_hyperflow_page_states_observer_only(self):
        _, body = self._get("/hyperflow")
        self.assertIn("never trains, merges, or writes a brain", body)
        for b in ("Brain1_FlowBrain", "Brain2_V2", "Brain3_B3", "Brain4_Meta"):
            self.assertIn(f"<td>{b}</td>", body)


if __name__ == "__main__":
    unittest.main()
