"""Custom Algorithm Registry: file-based, append-only, versioned.

Layout: ``<root>/<FORMULA_ID>/<version>.json``. Existing version files are
never overwritten or deleted. Re-registering identical content is a no-op;
different content under an existing version is refused (bump the version).
Registration runs the formula self-check (synthetic, structural only).
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from .formula.dsl import FormulaError
from .formula.selfcheck import selfcheck_formula
from .formula.spec import ID_RE, validate_spec


class RegistryError(ValueError):
    """Registry operation refused."""


class VersionConflict(RegistryError):
    """Version exists with different content."""


def _vkey(version: str) -> tuple[int, int]:
    a, b = version.split(".")
    return int(a), int(b)


class FormulaRegistry:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _dir(self, formula_id: str) -> Path:
        if not ID_RE.match(formula_id or ""):
            raise RegistryError("invalid formula_id")
        return self.root / formula_id

    def _path(self, formula_id: str, version: str) -> Path:
        if not (version.count(".") == 1 and all(p.isdigit() for p in version.split("."))):
            raise RegistryError("invalid version")
        return self._dir(formula_id) / f"{version}.json"

    def register(self, doc: dict[str, Any], run_selfcheck: bool = True) -> tuple[str, Path]:
        try:
            spec = validate_spec(doc)
        except FormulaError as exc:
            raise RegistryError(f"invalid formula: {exc}") from exc
        if run_selfcheck:
            ok, problems = selfcheck_formula(spec)
            if not ok:
                raise RegistryError(f"self-check failed: {problems}")
        path = self._path(spec["formula_id"], spec["version"])
        if path.exists():
            with open(path, encoding="utf-8") as fh:
                existing = json.load(fh)
            if existing.get("sha256") == spec["sha256"]:
                return "UNCHANGED", path
            raise VersionConflict(
                f"{spec['formula_id']} v{spec['version']} exists with different content; bump the version"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime, timezone
        record = dict(spec)
        record["registered_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # exclusive create: fails if another writer created the file meanwhile
        with open(path, "x", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)  # read-only
        return "CREATED", path

    def versions(self, formula_id: str) -> list[str]:
        d = self._dir(formula_id)
        if not d.is_dir():
            return []
        return sorted((p.stem for p in d.glob("*.json")), key=_vkey)

    def load(self, formula_id: str, version: str | None = None) -> dict[str, Any]:
        versions = self.versions(formula_id)
        if not versions:
            raise RegistryError(f"unknown formula {formula_id!r}")
        v = version or versions[-1]
        if v not in versions:
            raise RegistryError(f"unknown version {v!r} of {formula_id}")
        with open(self._path(formula_id, v), encoding="utf-8") as fh:
            doc = json.load(fh)
        try:
            spec = validate_spec(doc)
        except FormulaError as exc:
            raise RegistryError(f"stored formula invalid or modified: {exc}") from exc
        if spec["sha256"] != doc.get("sha256"):
            raise RegistryError("stored file hash mismatch (file was modified)")
        return spec

    def list_all(self) -> list[dict[str, Any]]:
        out = []
        if not self.root.is_dir():
            return out
        for d in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for v in self.versions(d.name):
                out.append({"formula_id": d.name, "version": v})
        return out
