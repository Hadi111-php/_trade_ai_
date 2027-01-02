"""Termux / standalone checks: scripts, safe example config, data gating, no-fallback, JSON export.

Light by design (no full dataset rebuild, no experiments). Real-data checks run only if the data exists.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pal import config as pal_config  # noqa: E402
from pal import termux_tools as tt  # noqa: E402


def _write_cfg(tmp: Path, **lab_overrides) -> Path:
    cfg = json.loads((ROOT / "config" / "local.example.json").read_text(encoding="utf-8"))
    cfg["lab"].update(lab_overrides)
    cfg["paths"]["lab_offline_data"] = str(tmp / "offline_out")
    p = tmp / "cfg.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


class Scripts(unittest.TestCase):
    def test_scripts_exist_and_are_executable(self):
        for name in ("install_termux.sh", "run_pal.sh"):
            p = ROOT / name
            self.assertTrue(p.exists(), name)
            self.assertTrue(os.access(p, os.X_OK), name)

    def test_shell_syntax(self):
        if not shutil.which("bash"):
            self.skipTest("bash not available")
        for name in ("install_termux.sh", "run_pal.sh"):
            r = subprocess.run(["bash", "-n", str(ROOT / name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_run_refuses_without_install(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "PAL_HOME": str(Path(d) / "missing")}
            r = subprocess.run(["bash", str(ROOT / "run_pal.sh"), "status"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn("PAL_HOME not found", r.stderr)

    def test_run_refuses_without_config(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "PAL_HOME": d}
            r = subprocess.run(["bash", str(ROOT / "run_pal.sh"), "status"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn("config not found", r.stderr)

    def test_unknown_command_fails(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config").mkdir()
            (Path(d) / "config" / "local.json").write_text("{}")
            env = {**os.environ, "PAL_HOME": d}
            r = subprocess.run(["bash", str(ROOT / "run_pal.sh"), "nope"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)

    def test_gen2_dev_requires_explicit_execute(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config").mkdir()
            shutil.copy(ROOT / "config" / "local.example.json", Path(d) / "config" / "local.json")
            env = {**os.environ, "PAL_HOME": d}
            r = subprocess.run(["bash", str(ROOT / "run_pal.sh"), "gen2-dev"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn("--execute", r.stderr)

    def test_requirements_have_no_third_party_packages(self):
        active = [ln.strip() for ln in (ROOT / "requirements.txt").read_text().splitlines()
                  if ln.strip() and not ln.strip().startswith("#")]
        self.assertEqual(active, [])


class ExampleConfig(unittest.TestCase):
    def test_validates_and_keeps_safety_flags_off(self):
        cfg = pal_config.load(ROOT / "config" / "local.example.json")
        self.assertFalse(cfg["lab"]["online_feeds_enabled"])
        self.assertFalse(cfg["lab"]["live_execution_enabled"])

    def test_no_secrets_and_no_machine_specific_paths(self):
        text = (ROOT / "config" / "local.example.json").read_text(encoding="utf-8").lower()
        for token in pal_config.SECRET_TOKENS:
            self.assertNotIn(token, text)
        self.assertNotIn("/home/user", text)
        self.assertNotIn("_trade_ai_", text)


class Verification(unittest.TestCase):
    def _source_fixture(self, tmp: Path, good_sha: bool):
        root = tmp / "src"
        (root / "data" / "bitunix_bybit_1m").mkdir(parents=True)
        f = root / "data" / "bitunix_bybit_1m" / "x.csv"
        f.write_bytes(b"timestamp,open,high,low,close,volume\n")
        sha = tt.sha256_file(f) if good_sha else "0" * 64
        man = tmp / "manifest.json"
        man.write_text(json.dumps({"files": [{"path": "data/bitunix_bybit_1m/x.csv", "sha256": sha}]}))
        return root, man

    def test_sources_ok(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            root, man = self._source_fixture(tmp, good_sha=True)
            cfg = pal_config.load(_write_cfg(tmp, offline_data_root=str(root), offline_manifests=[str(man)]))
            self.assertEqual(tt.verify_sources(cfg), [])

    def test_source_sha_mismatch_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            root, man = self._source_fixture(tmp, good_sha=False)
            cfg = pal_config.load(_write_cfg(tmp, offline_data_root=str(root), offline_manifests=[str(man)]))
            errs = tt.verify_sources(cfg)
            self.assertTrue(any(e.startswith("SOURCE_SHA_MISMATCH") for e in errs), errs)

    def test_missing_source_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            root, man = self._source_fixture(tmp, good_sha=True)
            (root / "data" / "bitunix_bybit_1m" / "x.csv").unlink()
            cfg = pal_config.load(_write_cfg(tmp, offline_data_root=str(root), offline_manifests=[str(man)]))
            self.assertTrue(any(e.startswith("SOURCE_MISSING") for e in tt.verify_sources(cfg)))

    def test_dataset_missing_does_not_fall_back_to_another_file(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "offline_out"
            out.mkdir()
            (out / "old_dataset.json.gz").write_bytes(b"stale")  # must never be used
            cfg = pal_config.load(_write_cfg(tmp))
            errs = tt.verify_dataset(cfg)
            self.assertEqual(len(errs), 1)
            self.assertTrue(errs[0].startswith("DATASET_MISSING"), errs)

    def test_dataset_hash_mismatch_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "offline_out"
            out.mkdir()
            (out / f"{tt.DATASET_NAME}.json.gz").write_bytes(b"not the pinned dataset")
            cfg = pal_config.load(_write_cfg(tmp))
            errs = tt.verify_dataset(cfg)
            self.assertTrue(errs and errs[0].startswith("DATASET_UNREADABLE"), errs)

    def test_failed_build_is_discarded(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            wrong = tmp / "built.tmp"
            wrong.write_bytes(b"built from something else")
            final = tmp / "final.json.gz"
            with self.assertRaises(tt.ToolError):
                tt._finalize(wrong, final, expected_fingerprint=tt.PINNED_FINGERPRINT)
            self.assertFalse(wrong.exists())
            self.assertFalse(final.exists())

    def test_install_copy_never_copies_local_data_or_config(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src"
            dst = Path(d) / "dst"
            (src / "config").mkdir(parents=True)
            (src / "config" / "pal.json").write_text("{}")
            (src / "config" / "local.json").write_text('{"secret": "x"}')
            (src / "data").mkdir()
            (src / "data" / "big.csv").write_text("x")
            (src / "pal").mkdir()
            (src / "pal" / "__init__.py").write_text("")
            tt.install_copy(src, dst)
            self.assertTrue((dst / "config" / "pal.json").exists())
            self.assertTrue((dst / "pal" / "__init__.py").exists())
            self.assertFalse((dst / "config" / "local.json").exists())
            self.assertFalse((dst / "data").exists())


class Export(unittest.TestCase):
    def test_export_from_committed_pointers(self):
        cfg = pal_config.load(ROOT / "config" / "local.example.json")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "export.json"
            tt.export_json(cfg, out)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], tt.EXPORT_SCHEMA)
            self.assertEqual(doc["flags"], {"online_feeds_enabled": False, "live_execution_enabled": False})
            self.assertEqual({s["path"] for s in doc["sources"]}, set(tt.EXPORT_SOURCES))
            dev = doc["payload"]["docs/repro/gen2_dev/gen2_dev_summary.json"]
            self.assertEqual(dev["label"], "DEVELOPMENT_ONLY_NOT_HOLDOUT")

    def test_export_fails_on_missing_pointer(self):
        cfg = pal_config.load(ROOT / "config" / "local.example.json")
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(tt.ToolError) as ctx:
                tt.export_json(cfg, Path(d) / "x.json", root=Path(d))
            self.assertIn("EXPORT_SOURCE_MISSING", str(ctx.exception))

    def test_export_fails_on_schema_mismatch(self):
        cfg = pal_config.load(ROOT / "config" / "local.example.json")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            for rel in tt.EXPORT_SOURCES:
                p = tmp / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"k": 1, "entries": []}))
            with self.assertRaises(tt.ToolError) as ctx:
                tt.export_json(cfg, tmp / "x.json", root=tmp)
            self.assertIn("SCHEMA_MISMATCH", str(ctx.exception))


class Pins(unittest.TestCase):
    def test_pinned_fingerprint_matches_committed_summaries(self):
        gen2 = json.loads((ROOT / "docs" / "repro" / "gen2" / "gen2_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(gen2["dataset_fingerprint"], tt.PINNED_FINGERPRINT)
        man = json.loads((ROOT / "docs" / "repro" / "offline_pair_manifest.json").read_text(encoding="utf-8"))
        # The committed manifest records the file sha256 (repo location), not the content fingerprint.
        self.assertEqual(man["dataset"]["sha256"], "30ec179c1ca6417c80239425f35e6936c292bd25781503da6483f13134dd0dfc")


class RealData(unittest.TestCase):
    """Runs only where the offline data and the rebuilt dataset exist in this workspace."""

    def test_real_sources_match_manifests(self):
        lab_cfg = ROOT.parents[2] / "data" / "bitunix_bybit_1m"
        if not lab_cfg.exists():
            self.skipTest("offline CSV folder not present in this workspace")
        cfg = pal_config.load(ROOT / "config" / "pal.json")
        self.assertEqual(tt.verify_sources(cfg), [])


if __name__ == "__main__":
    unittest.main()
