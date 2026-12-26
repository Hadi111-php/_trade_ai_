#!/usr/bin/env python3
"""Safe, idempotent Termux retraining & rebuild script for HyperFlow Desk.

Phase 6.5 — Owner-executed on Termux ONLY (do NOT execute from sandbox against
live data). Performs:
  1) Verified SQLite backup (+ -wal / -shm) with SHA-256 check to ~/scalp-live/backups/
  2) Idempotent rebuild of pattern_stats (preserves pattern_stats_pre_phase6 once)
  3) One-time rebuild of b4_edge_bank if empty via Brain4Meta.rebuild_edge_bank_if_empty()
  4) Chronological V1 (FlowBrain) retrain over ALL training_samples using exact
     FlowBrain.train_one() semantics, persisting via the same SQLite settings key
     (`flow_brain_weights_<horizon>s`). Never modifies training_samples rows.

Usage examples:
  python3 hyperflow-desk/termux/retrain_all_brains.py --dry-run
  python3 hyperflow-desk/termux/retrain_all_brains.py --all
  python3 hyperflow-desk/termux/retrain_all_brains.py --backup --rebuild-patterns
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent  # .../hyperflow-desk
REPO_ROOT = APP_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.brain4_meta import Brain4Meta  # noqa: E402
from core.db import ROUND_TRIP_FEE_PCT, Database  # noqa: E402
from core.flow_brain import (  # noqa: E402
    FEATURE_ACTIVE_EPSILON,
    FEATURE_WEIGHT_HISTORY_INTERVAL,
    FEATURE_WEIGHT_HISTORY_LIMIT,
    RISK_FEATURES,
    TRAINABLE_FEATURES,
    FlowBrain,
)
from core.settings import DEFAULT_SETTINGS  # noqa: E402


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _safe_path_str(path: Path) -> str:
    """Replace user home directory prefix with '~' to avoid leaking usernames."""
    home = str(Path.home())
    raw = str(path)
    if raw.startswith(home):
        return "~" + raw[len(home):]
    return raw


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_db_path(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_db = os.environ.get("HYPERFLOW_DB")
    if env_db:
        return Path(env_db).expanduser().resolve()
    candidates = [
        APP_DIR / "data" / "hyperflow.sqlite3",
        Path.home() / "scalp-live" / "data" / "hyperflow.sqlite3",
        Path.home() / "scalp-live" / "hyperflow.sqlite3",
    ]
    for c in candidates:
        if c.exists():
            return c.resolve()
    return candidates[0].resolve()


def _check_db_not_busy(db_path: Path, force: bool) -> None:
    if force:
        print("[warn] --force set: skipping open-DB safety check.")
        return
    # 1) Check via lsof when available
    if shutil.which("lsof"):
        proc = subprocess.run(
            ["lsof", str(db_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raise RuntimeError(
                f"Database appears open by a running process ({_safe_path_str(db_path)}). "
                "Stop the service first (or pass --force)."
            )
    # 2) Check file + WAL mtime stability over 2 seconds
    paths = [db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")]
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p.exists()}
    time.sleep(2.0)
    after = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p.exists()}
    if before != after:
        raise RuntimeError(
            f"Database or WAL changed during 2s stability check ({_safe_path_str(db_path)}). "
            "Stop the service first (or pass --force)."
        )


def _check_git_ignored(path: Path) -> bool:
    """Return True if git ignores the backup path (or if backup is outside repo)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", str(path)],
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if proc.returncode == 0:
            return True
        # Check relative equivalent when backup resides under ~/scalp-live/backups/
        rel_equiv = Path("backups") / path.name
        proc2 = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", str(rel_equiv)],
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return proc2.returncode == 0
    except Exception:
        return False


def _step_backup(db_path: Path, backup_dir: Path, stamp: str, dry_run: bool) -> dict[str, Any]:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {_safe_path_str(db_path)}")
    backup_path = backup_dir / f"hyperflow.sqlite3.bak.{stamp}"
    ignored = _check_git_ignored(backup_path)
    if dry_run:
        return {
            "dry_run": True,
            "source_size_bytes": db_path.stat().st_size,
            "backup_path": _safe_path_str(backup_path),
            "git_ignored": ignored,
        }
    backup_dir.mkdir(parents=True, exist_ok=True)
    if not ignored:
        raise RuntimeError(
            f"Backup path {_safe_path_str(backup_path)} is NOT ignored by git. Aborting."
        )
    shutil.copy2(db_path, backup_path)
    src_hash = _sha256(db_path)
    dst_hash = _sha256(backup_path)
    if src_hash != dst_hash:
        raise RuntimeError("SHA-256 mismatch between source DB and backup! Aborting.")
    extras: list[str] = []
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            dst_side = Path(str(backup_path) + suffix)
            shutil.copy2(sidecar, dst_side)
            if _sha256(sidecar) != _sha256(dst_side):
                raise RuntimeError(f"SHA-256 mismatch on {suffix} sidecar! Aborting.")
            extras.append(suffix)
    return {
        "backup_path": _safe_path_str(backup_path),
        "size_bytes": backup_path.stat().st_size,
        "sha256": dst_hash,
        "sidecars_copied": extras,
        "git_ignored": ignored,
    }


def _blocked_flag(samples_seen: int, net_return_mean: float | None, min_n: int) -> bool:
    return (
        samples_seen >= min_n
        and net_return_mean is not None
        and float(net_return_mean) < 0.0
    )


def _step_rebuild_patterns(db: Database, dry_run: bool) -> dict[str, Any]:
    min_n = int(db.get_setting("min_pattern_samples", DEFAULT_SETTINGS.get("min_pattern_samples", 20)) or 20)
    with db._lock:
        old_rows = db._conn.execute(
            "SELECT pattern_key, samples_seen, net_return_mean, flow_exit_samples, flow_exit_mean "
            "FROM pattern_stats"
        ).fetchall()
        has_pre = db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pattern_stats_pre_phase6'"
        ).fetchone() is not None
        recomputed = db._conn.execute(
            """SELECT pattern_key,
                      COUNT(*) AS samples_seen,
                      AVG(outcome - ?) AS net_return_mean
               FROM patterns
               WHERE status='RESOLVED' AND outcome IS NOT NULL
               GROUP BY pattern_key""",
            (ROUND_TRIP_FEE_PCT,),
        ).fetchall()

    old_map = {
        str(r["pattern_key"]): {
            "samples_seen": int(r["samples_seen"] or 0),
            "net_return_mean": (float(r["net_return_mean"]) if r["net_return_mean"] is not None else None),
            "flow_exit_samples": int(r["flow_exit_samples"] or 0),
            "flow_exit_mean": (float(r["flow_exit_mean"]) if r["flow_exit_mean"] is not None else None),
        }
        for r in old_rows
    }
    new_list: list[dict[str, Any]] = []
    flipped: list[dict[str, Any]] = []
    now_ts = time.time()
    for r in recomputed:
        pk = str(r["pattern_key"])
        n = int(r["samples_seen"] or 0)
        mean = float(r["net_return_mean"]) if r["net_return_mean"] is not None else None
        prev = old_map.get(pk)
        was_blk = _blocked_flag(prev["samples_seen"], prev["net_return_mean"], min_n) if prev else False
        now_blk = _blocked_flag(n, mean, min_n)
        if prev is not None and was_blk != now_blk:
            flipped.append({
                "pattern_key": pk,
                "blocked_before": was_blk,
                "blocked_after": now_blk,
                "n_before": prev["samples_seen"],
                "n_after": n,
                "mean_before": prev["net_return_mean"],
                "mean_after": mean,
            })
        new_list.append({
            "pattern_key": pk,
            "samples_seen": n,
            "net_return_mean": mean,
            "flow_exit_samples": prev["flow_exit_samples"] if prev else 0,
            "flow_exit_mean": prev["flow_exit_mean"] if prev else None,
            "blocked": now_blk,
        })

    if not dry_run:
        with db._lock:
            db._conn.execute("BEGIN IMMEDIATE")
            try:
                if not has_pre:
                    db._conn.execute(
                        "CREATE TABLE pattern_stats_pre_phase6 AS SELECT * FROM pattern_stats"
                    )
                for item in new_list:
                    db._conn.execute(
                        """INSERT INTO pattern_stats
                           (pattern_key, samples_seen, net_return_mean,
                            flow_exit_samples, flow_exit_mean, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(pattern_key) DO UPDATE SET
                             samples_seen=excluded.samples_seen,
                             net_return_mean=excluded.net_return_mean,
                             flow_exit_samples=excluded.flow_exit_samples,
                             flow_exit_mean=excluded.flow_exit_mean,
                             updated_at=excluded.updated_at""",
                        (
                            item["pattern_key"],
                            item["samples_seen"],
                            item["net_return_mean"],
                            item["flow_exit_samples"],
                            item["flow_exit_mean"],
                            now_ts,
                        ),
                    )
                db._conn.commit()
            except Exception:
                db._conn.rollback()
                raise
        with db._lock:
            pre_count = int(
                db._conn.execute("SELECT COUNT(*) FROM pattern_stats_pre_phase6").fetchone()[0]
            )
            after_count = int(
                db._conn.execute("SELECT COUNT(*) FROM pattern_stats").fetchone()[0]
            )
    else:
        pre_count = len(old_map)
        after_count = len(new_list)

    top10 = sorted(new_list, key=lambda x: (-x["samples_seen"], x["pattern_key"]))[:10]
    return {
        "dry_run": dry_run,
        "min_pattern_samples": min_n,
        "round_trip_fee_pct": ROUND_TRIP_FEE_PCT,
        "pre_snapshot_existed": has_pre,
        "rows_before_snapshot": pre_count,
        "rows_after": after_count,
        "recomputed_groups": len(new_list),
        "blocked_flag_flips": flipped,
        "top_10": top10,
    }


def _edge_bank_summary(db: Database) -> dict[str, Any]:
    rows = db.b4_load_edge_bank()
    by_mode = Counter(str(r.get("source_mode") or "UNKNOWN") for r in rows)
    by_regime = Counter(str(r.get("market_regime") or "UNKNOWN") for r in rows)
    cells: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in rows:
        key = (str(r.get("pattern_key") or "UNKNOWN"), str(r.get("regime_family") or "UNKNOWN"))
        cells[key].append(float(r.get("net_return_after_fees") or 0.0))
    top_cells = sorted(cells.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:10]
    return {
        "total_rows": len(rows),
        "by_source_mode": dict(by_mode),
        "by_market_regime": dict(by_regime),
        "top_10_cells": [
            {
                "pattern_key": pk,
                "regime_family": fam,
                "n": len(vals),
                "win_rate": round(sum(1 for v in vals if v > 0) / len(vals), 4),
                "net_return_mean": round(sum(vals) / len(vals), 5),
            }
            for (pk, fam), vals in top_cells
        ],
    }


def _step_rebuild_edgebank(db: Database, dry_run: bool) -> dict[str, Any]:
    before_count = db.b4_edge_bank_count()
    if before_count > 0:
        return {
            "dry_run": dry_run,
            "action": "SKIPPED_NON_EMPTY",
            **_edge_bank_summary(db),
        }
    if dry_run:
        with db._lock:
            closed_trades = int(
                db._conn.execute(
                    "SELECT COUNT(*) FROM trades WHERE status='CLOSED' AND realized_pnl_pct IS NOT NULL"
                ).fetchone()[0]
            )
            try:
                closed_bx = int(
                    db._conn.execute("SELECT COUNT(*) FROM bx_trades WHERE status='CLOSED'").fetchone()[0]
                )
            except sqlite3.OperationalError:
                closed_bx = 0
        return {
            "dry_run": True,
            "action": "WOULD_REBUILD",
            "total_rows": 0,
            "candidate_closed_trades": closed_trades,
            "candidate_closed_bx_trades": closed_bx,
        }
    b4 = Brain4Meta(db)  # calls _load_or_rebuild_edge_bank() -> rebuild_edge_bank_if_empty()
    if db.b4_edge_bank_count() == 0:
        b4.rebuild_edge_bank_if_empty()
    return {
        "dry_run": False,
        "action": "REBUILT_FROM_HISTORY",
        **_edge_bank_summary(db),
    }


class _BufferedDB:
    """In-memory shim passed to FlowBrain so train_one() runs verbatim without
    issuing 200k+ flash-storage SQLite commits on Termux. Caller persists once."""

    def __init__(self, real_db: Database) -> None:
        self._real = real_db
        self._settings: dict[str, Any] = {}
        self.active_counts: dict[str, int] = {name: 0 for name in TRAINABLE_FEATURES}
        self.weight_history: dict[str, list[dict[str, Any]]] = {
            name: [] for name in TRAINABLE_FEATURES
        }

    def get_setting(self, key: str, default: Any = None) -> Any:
        if key in self._settings:
            return self._settings[key]
        return default

    def set_setting(self, key: str, value: Any) -> None:
        self._settings[key] = value

    def initialize_feature_observability(self, _features: Any, active_epsilon: float = FEATURE_ACTIVE_EPSILON) -> None:
        return None

    def record_feature_activity(self, active_features: list[str]) -> None:
        for name in active_features:
            if name in self.active_counts:
                self.active_counts[name] += 1

    def append_feature_weight_history(
        self,
        weights: dict[str, float],
        updates: int,
        max_points: int = FEATURE_WEIGHT_HISTORY_LIMIT,
        only_if_empty: bool = False,
    ) -> None:
        ts = time.time()
        for name in TRAINABLE_FEATURES:
            hist = self.weight_history[name]
            if only_if_empty and hist:
                continue
            hist.append({"updates": int(updates), "weight": float(weights.get(name, 0.0)), "ts": ts})
            if len(hist) > max_points:
                del hist[:-max_points]


def _eval_last_pct(weights: dict[str, float], bias: float, rows: list[tuple[dict[str, float], int]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "accuracy": None, "log_loss": None}
    correct = 0
    loss = 0.0
    for feat, y in rows:
        z = bias
        for name in TRAINABLE_FEATURES:
            try:
                v = float(feat.get(name, 0.0))
                if not math.isfinite(v):
                    v = 0.0
            except (TypeError, ValueError):
                v = 0.0
            z += weights.get(name, 0.0) * v
        z = max(-30.0, min(30.0, z))
        p = 1.0 / (1.0 + math.exp(-z))
        pred = 1 if p >= 0.5 else 0
        if pred == y:
            correct += 1
        pc = min(max(p, 1e-12), 1.0 - 1e-12)
        loss -= y * math.log(pc) + (1 - y) * math.log(1.0 - pc)
    n = len(rows)
    return {"n": n, "accuracy": round(correct / n, 6), "log_loss": round(loss / n, 6)}


def _step_retrain_v1(db: Database, horizon_seconds: float, dry_run: bool) -> dict[str, Any]:
    real_brain = FlowBrain(db, horizon_seconds=horizon_seconds)
    before_weights = {name: float(real_brain.weights[name]) for name in TRAINABLE_FEATURES}
    before_bias = float(real_brain.bias)
    before_updates = int(real_brain.update_count)

    with db._lock:
        raw_rows = db._conn.execute(
            """SELECT features_json, label
               FROM training_samples
               WHERE status IN ('TRAINED', 'FLAT') AND label IN (0, 1)
               ORDER BY ts ASC, id ASC"""
        ).fetchall()

    dataset: list[tuple[dict[str, float], int]] = []
    skipped_json = 0
    for r in raw_rows:
        try:
            feat = json.loads(r["features_json"] or "{}")
            if not isinstance(feat, dict):
                skipped_json += 1
                continue
            y = int(r["label"])
            if y not in (0, 1):
                continue
            dataset.append((feat, y))
        except Exception:
            skipped_json += 1

    split_idx = int(len(dataset) * 0.80)
    eval_rows = dataset[split_idx:]
    before_eval = _eval_last_pct(before_weights, before_bias, eval_rows)

    # Exact FlowBrain.train_one() replay via in-memory _BufferedDB (zero training_samples writes).
    buf_db = _BufferedDB(db)
    retrain_brain = FlowBrain(buf_db, horizon_seconds=horizon_seconds)  # type: ignore[arg-type]
    after_eval_80: dict[str, Any] | None = None
    for idx, (feat, y) in enumerate(dataset):
        retrain_brain.train_one(feat, y)
        if idx + 1 == split_idx:
            after_eval_80 = _eval_last_pct(
                {n: float(retrain_brain.weights[n]) for n in TRAINABLE_FEATURES},
                float(retrain_brain.bias),
                eval_rows,
            )

    if after_eval_80 is None:
        after_eval_80 = _eval_last_pct(
            {n: float(retrain_brain.weights[n]) for n in TRAINABLE_FEATURES},
            float(retrain_brain.bias),
            eval_rows,
        )

    after_weights = {name: float(retrain_brain.weights[name]) for name in TRAINABLE_FEATURES}
    after_bias = float(retrain_brain.bias)
    after_updates = int(retrain_brain.update_count)
    deltas = {
        name: round(after_weights[name] - before_weights[name], 8)
        for name in TRAINABLE_FEATURES
    }
    deltas["bias"] = round(after_bias - before_bias, 8)

    if not dry_run and dataset:
        # Persist via the EXACT same mechanism as FlowBrain._save() -> db.set_setting(weights_key, ...)
        real_brain.weights = {
            **{name: after_weights[name] for name in TRAINABLE_FEATURES},
            **{name: 0.0 for name in RISK_FEATURES},
        }
        real_brain.bias = after_bias
        real_brain.update_count = after_updates
        real_brain._save()
        # Update observability counters & weight history trace atomically once
        with db._lock:
            db._conn.execute("BEGIN IMMEDIATE")
            try:
                for name in TRAINABLE_FEATURES:
                    db._conn.execute(
                        """INSERT INTO flow_feature_stats
                           (feature_name, feature_active_count, feature_weight_history, updated_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(feature_name) DO UPDATE SET
                             feature_active_count=excluded.feature_active_count,
                             feature_weight_history=excluded.feature_weight_history,
                             updated_at=excluded.updated_at""",
                        (
                            name,
                            int(buf_db.active_counts[name]),
                            json.dumps(buf_db.weight_history[name]),
                            time.time(),
                        ),
                    )
                db._conn.commit()
            except Exception:
                db._conn.rollback()
                raise

    acc_before = before_eval.get("accuracy")
    acc_after = after_eval_80.get("accuracy")
    acc_delta = (
        round(acc_after - acc_before, 6)
        if acc_before is not None and acc_after is not None
        else None
    )
    return {
        "dry_run": dry_run,
        "weights_key": real_brain.weights_key,
        "horizon_seconds": horizon_seconds,
        "trained_samples_count": len(dataset),
        "skipped_invalid_json": skipped_json,
        "before": {
            "weights": {k: round(v, 8) for k, v in before_weights.items()},
            "bias": round(before_bias, 8),
            "update_count": before_updates,
            "last_20pct_eval": before_eval,
        },
        "after": {
            "weights": {k: round(v, 8) for k, v in after_weights.items()},
            "bias": round(after_bias, 8),
            "update_count": after_updates,
            "last_20pct_oos_eval": after_eval_80,
        },
        "weight_delta": deltas,
        "accuracy_delta_last_20pct": acc_delta,
        "persisted": (not dry_run and len(dataset) > 0),
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Safe, idempotent Termux retrain script (Phase 6.5).")
    p.add_argument("--dry-run", action="store_true", help="Inspect and simulate with zero writes.")
    p.add_argument("--backup", action="store_true", help="Step 1: verified SQLite backup.")
    p.add_argument("--rebuild-patterns", action="store_true", help="Step 2: rebuild pattern_stats.")
    p.add_argument("--rebuild-edgebank", action="store_true", help="Step 3: rebuild b4_edge_bank if empty.")
    p.add_argument("--retrain-v1", action="store_true", help="Step 4: retrain FlowBrain (V1) on all samples.")
    p.add_argument("--all", action="store_true", help="Run all four steps (default).")
    p.add_argument("--force", action="store_true", help="Allow running while DB appears open.")
    p.add_argument("--db", type=str, default=None, help="Explicit path to hyperflow.sqlite3.")
    p.add_argument(
        "--backup-dir",
        type=str,
        default=str(Path.home() / "scalp-live" / "backups"),
        help="Backup/report directory (default: ~/scalp-live/backups).",
    )
    p.add_argument(
        "--horizon-sec",
        type=float,
        default=300.0,
        help="FlowBrain horizon seconds (default: 300.0 -> flow_brain_weights_300s).",
    )
    return p


def main() -> int:
    args = _build_parser().parse_args()
    explicit_steps = any([args.backup, args.rebuild_patterns, args.rebuild_edgebank, args.retrain_v1])
    run_all = args.all or not explicit_steps
    do_backup = run_all or args.backup
    do_patterns = run_all or args.rebuild_patterns
    do_edgebank = run_all or args.rebuild_edgebank
    do_retrain = run_all or args.retrain_v1

    # Always require backup before any write step
    if not args.dry_run and (do_patterns or do_edgebank or do_retrain):
        do_backup = True

    stamp = _utc_stamp()
    db_path = _resolve_db_path(args.db)
    backup_dir = Path(args.backup_dir).expanduser().resolve()
    report: dict[str, Any] = {
        "timestamp_utc": stamp,
        "dry_run": bool(args.dry_run),
        "db_path": _safe_path_str(db_path),
        "errors": [],
    }

    try:
        if not db_path.exists():
            raise FileNotFoundError(f"Database file does not exist: {_safe_path_str(db_path)}")

        if not args.dry_run:
            _check_db_not_busy(db_path, force=bool(args.force))

        if do_backup:
            report["backup"] = _step_backup(db_path, backup_dir, stamp, dry_run=bool(args.dry_run))
            print(f"[1/4] Backup: {json.dumps(report['backup'], ensure_ascii=False)}")

        if do_patterns or do_edgebank or do_retrain:
            if args.dry_run:
                # Open read-only SQLite URI? Database() ensures schema; to guarantee ZERO writes in
                # --dry-run, copy to an ephemeral in-memory sqlite connection? Better: copy tables via
                # read-only mode=ro connection wrapped cleanly, OR pass a readonly backup only when
                # explicitly allowed. We use SQLite's backup API into ":memory:" (100% read-only!).
                ro_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                mem_db = Database(":memory:")
                ro_conn.backup(mem_db._conn)
                ro_conn.close()
                mem_db._create_schema()
                db = mem_db
            else:
                db = Database(db_path)
            try:
                if do_patterns:
                    report["pattern_stats"] = _step_rebuild_patterns(db, dry_run=bool(args.dry_run))
                    print(f"[2/4] pattern_stats: before={report['pattern_stats']['rows_before_snapshot']} "
                          f"after={report['pattern_stats']['rows_after']} "
                          f"flips={len(report['pattern_stats']['blocked_flag_flips'])}")
                if do_edgebank:
                    report["b4_edge_bank"] = _step_rebuild_edgebank(db, dry_run=bool(args.dry_run))
                    print(f"[3/4] b4_edge_bank: action={report['b4_edge_bank']['action']} "
                          f"rows={report['b4_edge_bank']['total_rows']}")
                if do_retrain:
                    report["v1_retrain"] = _step_retrain_v1(
                        db, horizon_seconds=float(args.horizon_sec), dry_run=bool(args.dry_run)
                    )
                    vr = report["v1_retrain"]
                    print(f"[4/4] V1 ({vr['weights_key']}): samples={vr['trained_samples_count']} "
                          f"acc_before={vr['before']['last_20pct_eval']['accuracy']} "
                          f"acc_after_80_20={vr['after']['last_20pct_oos_eval']['accuracy']} "
                          f"delta={vr['accuracy_delta_last_20pct']} persisted={vr['persisted']}")
            finally:
                db.close()

        if not args.dry_run:
            backup_dir.mkdir(parents=True, exist_ok=True)
            report_path = backup_dir / f"retrain_report_{stamp}.json"
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"[done] Report written: {_safe_path_str(report_path)}")
        else:
            print("[dry-run] Complete — zero files written, source DB untouched.")
        return 0
    except Exception as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        report["errors"].append(err_text)
        print(f"[ERROR] {err_text}", file=sys.stderr)
        if not args.dry_run:
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                err_log = backup_dir / f"retrain_error_{stamp}.log"
                err_log.write_text(
                    f"{err_text}\n\n{traceback.format_exc()}",
                    encoding="utf-8",
                )
                print(f"[ERROR] Logged to {_safe_path_str(err_log)}", file=sys.stderr)
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
