"""Standalone (Termux / Linux) helpers: install-copy, status, data verification, dataset rebuild, JSON export.

Design rules:
* Offline and read-only. No network. No order or trading code is reachable from here.
* No silent fallback. A missing or hash-mismatched file is an error (exit code 2). Nothing falls back to
  an older dataset or to another manifest.
* Standard library only.

Commands (run from the PAL folder, normally through run_pal.sh):
  install-copy --src DIR --dst DIR   copy code; never copies data/, experiments/, reports/, logs/, archive/ or config/local.json
  status       --config FILE         resolved paths, flags, and which inputs exist
  verify-data  --config FILE         sha256 of every manifest source file and of the offline dataset (exit 2 on any error)
  build-dataset --config FILE        rebuild the offline dataset from the sources; accepted only if its sha256 matches the plan
  export-json  --config FILE --out F  write one JSON file from committed pointers (exit 2 on missing file or schema mismatch)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from . import config as pal_config
from .lab import offline
from .lab.cli import lab_settings
from .lab.dataset import Dataset

PLAN_REL = "config/gen2_research_run.json"
# Content identity of the offline dataset (observations). Pinned from docs/repro/gen2/gen2_summary.json.
# The file bytes are NOT used as the gate: the gzip metadata stores each manifest's absolute path, so the
# file sha256 depends on where the repository lives. The fingerprint does not depend on that.
PINNED_FINGERPRINT = "db198a8ef0cffcc0487e8f7325819ff026910e5b0ebbf41ef6f4a03b73bb2c0f"
DEV_PLAN_REL = "config/gen2_dev_run_1_1_0.json"
DATASET_NAME = "offline_btc_bitunix_bybit_2026_08_11"
BUILD_PERIOD = "2026-08..2026-11"
BUILD_VENUES = ["bitunix", "bybit"]
BUILD_SYMBOL = "BTC"
EXPORT_SCHEMA = "pal_export_v1"
EXPORT_SOURCES = (
    "docs/repro/gen2/gen2_summary.json",
    "docs/repro/gen2_dev/gen2_dev_summary.json",
    "docs/repro/offline_pair_manifest.json",
    "docs/repro/audit_offline_pair.json",
    "docs/repro/holdout_ledger.json",
    "docs/repro/record_presence_audit.json",
)
INSTALL_SKIP_TOP = {"data", "experiments", "reports", "logs", "archive", ".git"}


class ToolError(RuntimeError):
    """A check failed. The message names the file and the reason."""


# ---------------------------------------------------------------- helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _app_root() -> Path:
    return pal_config.APP_ROOT


def _expected_plan_sha(rel: str) -> str:
    return sha256_file(_app_root() / rel)


def _dataset_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg["resolved_paths"]["lab_offline_data"]) / f"{DATASET_NAME}.json.gz"


# ---------------------------------------------------------------- install
def install_copy(src: Path, dst: Path) -> list[str]:
    """Copy code and committed pointers. Never copies local data, experiments, logs or config/local.json."""
    src, dst = src.resolve(), dst.resolve()
    if src == dst:
        return []

    def ignore(directory: str, names: list[str]) -> set[str]:
        d = Path(directory).resolve()
        skip = set()
        for n in names:
            if n == "__pycache__" or n.endswith(".pyc"):
                skip.add(n)
            elif d == src and n in INSTALL_SKIP_TOP:
                skip.add(n)
            elif d == src / "config" and n == "local.json":
                skip.add(n)
        return skip

    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)
    return sorted(p.name for p in dst.iterdir())


# ---------------------------------------------------------------- status
def status(cfg: dict[str, Any]) -> dict[str, Any]:
    lab = lab_settings(cfg)
    rp = cfg["resolved_paths"]
    root = pal_config.resolve_path(lab["offline_data_root"])
    return {
        "config_flags": {"real_data_enabled": lab["real_data_enabled"],
                         "online_feeds_enabled": lab["online_feeds_enabled"],
                         "live_execution_enabled": lab["live_execution_enabled"]},
        "offline_data_root": str(root),
        "offline_data_root_exists": root.exists(),
        "offline_manifests": [str(pal_config.resolve_path(m)) for m in lab["offline_manifests"]],
        "dataset_path": str(_dataset_path(cfg)),
        "dataset_exists": _dataset_path(cfg).exists(),
        "raw_market_db": {"path": rp["raw_market_db"], "exists": Path(rp["raw_market_db"]).exists(),
                          "access": "read-only adapter (only via `ingest`)"},
        "pal_database": {"path": rp["database"], "exists": Path(rp["database"]).exists()},
    }


# ---------------------------------------------------------------- verification
def verify_sources(cfg: dict[str, Any]) -> list[str]:
    """Check every file listed in the offline manifests against its recorded sha256."""
    lab = lab_settings(cfg)
    root = pal_config.resolve_path(lab["offline_data_root"])
    errors: list[str] = []
    for m in lab["offline_manifests"]:
        mp = pal_config.resolve_path(m)
        if not mp.exists():
            errors.append(f"MANIFEST_MISSING {mp}")
            continue
        doc = json.loads(mp.read_text(encoding="utf-8"))
        for e in doc.get("files", []):
            f = root / e["path"]
            if not f.exists():
                errors.append(f"SOURCE_MISSING {f}")
                continue
            got = sha256_file(f)
            if got != e["sha256"]:
                errors.append(f"SOURCE_SHA_MISMATCH {f} expected {e['sha256']} got {got}")
    return errors


def _fingerprint_of(path: Path) -> str:
    """Load a .gz dataset file (Dataset.from_file opens .gz as gzip) and return its content fingerprint."""
    return Dataset.from_file(path).fingerprint()


def verify_dataset(cfg: dict[str, Any]) -> list[str]:
    """Check the offline dataset's content fingerprint against the pinned value. Never looks for other files."""
    p = _dataset_path(cfg)
    if not p.exists():
        return [f"DATASET_MISSING {p} (run: run_pal.sh build-dataset)"]
    try:
        got = _fingerprint_of(p)
    except Exception as exc:  # corrupt file: reported, never repaired
        return [f"DATASET_UNREADABLE {p}: {type(exc).__name__}: {exc}"]
    if got != PINNED_FINGERPRINT:
        return [f"DATASET_FINGERPRINT_MISMATCH {p} expected {PINNED_FINGERPRINT} got {got}"]
    return []


def _finalize(tmp: Path, out: Path, expected_fingerprint: str) -> str:
    """Accept a freshly written file only if reloading it gives the pinned fingerprint. Otherwise discard it."""
    try:
        got = _fingerprint_of(tmp)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise ToolError(f"BUILT_UNREADABLE {type(exc).__name__}: {exc}; build discarded, nothing written") from exc
    if got != expected_fingerprint:
        tmp.unlink(missing_ok=True)
        raise ToolError(f"BUILT_FINGERPRINT_MISMATCH expected {expected_fingerprint} got {got}; build discarded, nothing written")
    os.replace(tmp, out)
    return got


def build_dataset(cfg: dict[str, Any]) -> Path:
    errors = verify_sources(cfg)
    if errors:
        raise ToolError("; ".join(errors))
    lab = lab_settings(cfg)
    root = pal_config.resolve_path(lab["offline_data_root"])
    manifests = offline.load_manifests([pal_config.resolve_path(m) for m in lab["offline_manifests"]])
    ds = offline.build_dataset(root=root, manifests=manifests, venues=BUILD_VENUES, symbol=BUILD_SYMBOL,
                               period=BUILD_PERIOD, resolution_ms=int(lab["offline_resolution_ms"]),
                               name=DATASET_NAME)
    out = _dataset_path(cfg)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building.json.gz")  # keeps .gz suffix so readers open it as gzip
    offline.write_dataset(ds, tmp)
    _finalize(tmp, out, PINNED_FINGERPRINT)
    return out


# ---------------------------------------------------------------- export
def _load_pointer(root: Path, rel: str) -> dict[str, Any]:
    p = root / rel
    if not p.exists():
        raise ToolError(f"EXPORT_SOURCE_MISSING {rel}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ToolError(f"EXPORT_SOURCE_INVALID_JSON {rel}: {exc}") from exc
    if not isinstance(doc, dict) or not doc:
        raise ToolError(f"EXPORT_SOURCE_EMPTY {rel}")
    return doc


def _check_schema(rel: str, doc: dict[str, Any], root: Path) -> None:
    if rel.endswith("gen2/gen2_summary.json"):
        for k in ("plan_id", "plan_file_sha256", "dataset_file_sha256", "rows", "record_files"):
            if k not in doc:
                raise ToolError(f"SCHEMA_MISMATCH {rel}: missing key {k}")
        if doc["plan_file_sha256"] != sha256_file(root / PLAN_REL):
            raise ToolError(f"SCHEMA_MISMATCH {rel}: plan_file_sha256 does not match {PLAN_REL}")
    elif rel.endswith("gen2_dev/gen2_dev_summary.json"):
        for k in ("label", "plan_id", "plan_file_sha256", "record_files", "rows"):
            if k not in doc:
                raise ToolError(f"SCHEMA_MISMATCH {rel}: missing key {k}")
        if doc["label"] != "DEVELOPMENT_ONLY_NOT_HOLDOUT":
            raise ToolError(f"SCHEMA_MISMATCH {rel}: label must be DEVELOPMENT_ONLY_NOT_HOLDOUT")
        if doc["plan_file_sha256"] != sha256_file(root / DEV_PLAN_REL):
            raise ToolError(f"SCHEMA_MISMATCH {rel}: plan_file_sha256 does not match {DEV_PLAN_REL}")
    elif rel.endswith("holdout_ledger.json"):
        if "entries" not in doc or not isinstance(doc["entries"], list):
            raise ToolError(f"SCHEMA_MISMATCH {rel}: entries must be a list")


def export_json(cfg: dict[str, Any], out: Path, root: Path | None = None) -> dict[str, Any]:
    root = root or _app_root()
    sources, payload = [], {}
    for rel in EXPORT_SOURCES:
        doc = _load_pointer(root, rel)
        _check_schema(rel, doc, root)
        sources.append({"path": rel, "sha256": sha256_file(root / rel)})
        payload[rel] = doc
    flags = {"online_feeds_enabled": False, "live_execution_enabled": False}
    lab = lab_settings(cfg)
    if lab["online_feeds_enabled"] or lab["live_execution_enabled"]:
        raise ToolError("EXPORT_REFUSED: online or live flag is enabled")
    doc = {"schema": EXPORT_SCHEMA, "scope": "offline, historical, read-only research output; not a trading result",
           "flags": flags, "sources": sources, "payload": payload}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"written": str(out), "schema": EXPORT_SCHEMA, "sources": len(sources)}


# ---------------------------------------------------------------- CLI
def _fail(msg: str) -> int:
    print(json.dumps({"error": msg}, ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pal.termux_tools")
    sub = p.add_subparsers(dest="cmd", required=True)
    ic = sub.add_parser("install-copy")
    ic.add_argument("--src", required=True)
    ic.add_argument("--dst", required=True)
    for name in ("status", "verify-data", "build-dataset"):
        s = sub.add_parser(name)
        s.add_argument("--config", required=True)
    ex = sub.add_parser("export-json")
    ex.add_argument("--config", required=True)
    ex.add_argument("--out", required=True)
    ex.add_argument("--root", default=None, help="directory holding docs/repro (default: this PAL folder)")
    args = p.parse_args(argv)
    try:
        if args.cmd == "install-copy":
            names = install_copy(Path(args.src), Path(args.dst))
            print(json.dumps({"copied_top_level": names}, ensure_ascii=False))
            return 0
        cfg = pal_config.load(args.config)
        if args.cmd == "status":
            print(json.dumps(status(cfg), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "verify-data":
            errors = verify_sources(cfg) + verify_dataset(cfg)
            if errors:
                return _fail("; ".join(errors))
            print(json.dumps({"verify_data": "OK", "dataset": str(_dataset_path(cfg))}, ensure_ascii=False))
            return 0
        if args.cmd == "build-dataset":
            out = build_dataset(cfg)
            print(json.dumps({"built": str(out), "fingerprint": PINNED_FINGERPRINT,
                              "file_sha256_this_location": sha256_file(out),
                              "note": "file sha256 varies with the install location (manifest paths in metadata); fingerprint is the gate"},
                             ensure_ascii=False))
            return 0
        if args.cmd == "export-json":
            res = export_json(cfg, Path(args.out), Path(args.root) if args.root else None)
            print(json.dumps(res, ensure_ascii=False))
            return 0
    except (ToolError, pal_config.ConfigError, OSError, json.JSONDecodeError) as exc:
        return _fail(f"{type(exc).__name__}: {exc}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
