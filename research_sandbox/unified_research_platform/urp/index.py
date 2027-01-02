"""Experiment index with file hashes. Written under runtime/ only; regenerate at any time from the registries."""
import datetime as dt
import json

from .config import PROJECTS, RUNTIME_ROOT
from .isolation import assert_platform_write, sha256_file
from .registry import Registry


def build_index() -> dict:
    out = {"generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "projects": {}}
    for proj in PROJECTS:
        reg = Registry(proj)
        try:
            rows = reg.list(limit=100000)
            out["projects"][proj] = {
                "registry": str(reg.path.relative_to(RUNTIME_ROOT)),
                "registry_sha256": sha256_file(reg.path),
                "count": len(rows),
                "experiments": [{"id": r["id"], "kind": r["kind"], "name": r["name"], "status": r["status"],
                                 "verdict": r["result"].get("verdict"), "protocol": r["params"].get("protocol"),
                                 "created_utc": r["created_utc"], "content_sha256": r["content_sha256"]}
                                for r in rows],
            }
        finally:
            reg.close()
    return out


def write_index() -> str:
    path = assert_platform_write(RUNTIME_ROOT / "experiment_index.json")
    path.write_text(json.dumps(build_index(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)
