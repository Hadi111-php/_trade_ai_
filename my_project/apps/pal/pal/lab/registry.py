"""Append-only algorithm version registry.

Layout: <root>/<ALGORITHM_ID>/<VERSION>.json. A version file is written once with
exclusive create. Changing an algorithm means registering a new version. Existing
versions, and the experiments that used them, are never overwritten or deleted.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .contract import content_sha256, validate_record


class RegistryError(ValueError):
    pass


class VersionConflict(RegistryError):
    pass


class AlgorithmRegistry:
    def __init__(self, root: str | Path, known_implementations: set[str]) -> None:
        self.root = Path(root)
        self.known = set(known_implementations)

    def _path(self, algorithm_id: str, version: str) -> Path:
        return self.root / algorithm_id / f"{version}.json"

    def register(self, doc: dict[str, Any]) -> Path:
        doc = dict(doc)
        doc.pop("content_sha256", None)
        validate_record(doc, self.known)
        doc_out = dict(doc)
        doc_out["content_sha256"] = content_sha256(doc)
        path = self._path(doc["algorithm_id"], doc["version"])
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(path, "x", encoding="utf-8") as f:
                json.dump(doc_out, f, ensure_ascii=False, indent=2, sort_keys=True)
                f.write("\n")
        except FileExistsError as exc:
            raise VersionConflict(
                f"{doc['algorithm_id']} {doc['version']} already registered; register a new version"
            ) from exc
        return path

    def versions(self, algorithm_id: str) -> list[str]:
        d = self.root / algorithm_id
        if not d.exists():
            return []
        return sorted((p.stem for p in d.glob("*.json")), key=lambda v: tuple(int(x) for x in v.split(".")))

    def load(self, algorithm_id: str, version: str) -> dict[str, Any]:
        p = self._path(algorithm_id, version)
        if not p.exists():
            raise RegistryError(f"{algorithm_id} {version} is not registered")
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        body = {k: v for k, v in doc.items() if k != "content_sha256"}
        if content_sha256(body) != doc.get("content_sha256"):
            raise RegistryError(f"{algorithm_id} {version}: content hash mismatch")
        validate_record(body, self.known)
        return doc

    def list_all(self) -> list[dict[str, Any]]:
        out = []
        if not self.root.exists():
            return out
        for aid_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for v in self.versions(aid_dir.name):
                doc = self.load(aid_dir.name, v)
                out.append({"algorithm_id": doc["algorithm_id"], "version": doc["version"],
                            "name": doc["name"], "family": doc["family"],
                            "content_sha256": doc["content_sha256"]})
        return out
