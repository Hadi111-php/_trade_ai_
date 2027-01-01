"""PAL Phase-1 tests: append-only versioned formula registry."""
from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(HERE))

from pal import registry as reg_mod  # noqa: E402
from pal.registry import FormulaRegistry, RegistryError, VersionConflict  # noqa: E402
from test_formula import base_spec  # noqa: E402


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = FormulaRegistry(Path(self.tmp.name) / "registry")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_unchanged_and_conflict(self):
        status, path = self.reg.register(base_spec())
        self.assertEqual(status, "CREATED")
        self.assertTrue(path.exists())
        status2, _ = self.reg.register(base_spec())
        self.assertEqual(status2, "UNCHANGED")
        changed = base_spec(description="different text, same version")
        with self.assertRaises(VersionConflict):
            self.reg.register(changed)

    def test_conflict_never_overwrites_original(self):
        _, path = self.reg.register(base_spec())
        before = path.read_bytes()
        with self.assertRaises(VersionConflict):
            self.reg.register(base_spec(description="tampered"))
        self.assertEqual(path.read_bytes(), before)

    def test_new_version_and_numeric_ordering(self):
        for v in ("1.9", "1.10", "2.0"):
            self.reg.register(base_spec(version=v))
        self.assertEqual(self.reg.versions("FML-TEST-ONE"), ["1.9", "1.10", "2.0"])
        self.assertEqual(self.reg.load("FML-TEST-ONE")["version"], "2.0")
        self.assertEqual(self.reg.load("FML-TEST-ONE", "1.9")["version"], "1.9")

    def test_files_are_read_only(self):
        _, path = self.reg.register(base_spec())
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH), 0)

    def test_tampered_file_is_detected_on_load(self):
        _, path = self.reg.register(base_spec())
        os.chmod(path, 0o644)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["rules"][0]["when"] = "z < -1.0"
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(RegistryError):
            self.reg.load("FML-TEST-ONE")

    def test_invalid_spec_is_not_written(self):
        bad = base_spec(signal_type="GUESS")
        with self.assertRaises(RegistryError):
            self.reg.register(bad)
        self.assertEqual(self.reg.list_all(), [])

    def test_selfcheck_failure_blocks_registration(self):
        original = reg_mod.selfcheck_formula
        reg_mod.selfcheck_formula = lambda spec, bars=None: (False, ["forced failure for test"])
        try:
            with self.assertRaises(RegistryError):
                self.reg.register(base_spec())
        finally:
            reg_mod.selfcheck_formula = original
        self.assertEqual(self.reg.list_all(), [])

    def test_path_traversal_ids_rejected(self):
        for bad in ("../evil", "a/b", "FML/../X", ""):
            with self.subTest(bad=bad), self.assertRaises(RegistryError):
                self.reg.load(bad)
        doc = base_spec(formula_id="../../etc")
        with self.assertRaises(RegistryError):
            self.reg.register(doc)

    def test_unknown_formula_and_version(self):
        with self.assertRaises(RegistryError):
            self.reg.load("FML-NOPE-1")
        self.reg.register(base_spec())
        with self.assertRaises(RegistryError):
            self.reg.load("FML-TEST-ONE", "9.9")

    def test_repo_registry_contains_loadable_examples(self):
        repo_reg = FormulaRegistry(APP_ROOT / "formulas" / "registry")
        ids = {(x["formula_id"], x["version"]) for x in repo_reg.list_all()}
        self.assertIn(("FML-ZSCORE-MR", "1.0"), ids)
        self.assertIn(("FML-BREAKOUT-HL", "1.0"), ids)
        for fid in ("FML-ZSCORE-MR", "FML-BREAKOUT-HL"):
            spec = repo_reg.load(fid)
            self.assertEqual(spec["data"]["synthetic"], False)
            self.assertEqual(spec["entry"]["rule"], "NEXT_BAR_OPEN")


if __name__ == "__main__":
    unittest.main()
