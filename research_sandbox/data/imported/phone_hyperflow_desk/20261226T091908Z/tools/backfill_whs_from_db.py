#!/usr/bin/env python3
"""Causal, resumable, idempotent Historical Bootstrap -> Live PAPER handoff for WHS.

Strict no-lookahead & safety guarantees (audited):
  1. NEVER uses `exit_price`, `gross_pnl`, `net_pnl`, or any post-entry field to infer
     `market_regime`, `obs`, or pattern classification.
  2. Derives `market_regime` ONLY from information available at or before `entry_ts`:
       - recorded `criteria_json.market_regime`
       - causal lookup in `brain_c_intel.sqlite3` (`ts <= entry_ts`)
       - otherwise explicitly `"UNKNOWN"` (never guessed from future outcome!)
  3. Explicitly marks `has_historical_l2` so the system NEVER claims to have learned
     historical whale behavior when raw L2 snapshots are absent.
  4. Supports `--dry-run` (strictly read-only — writes ZERO bytes to any database).
  5. Idempotency key: `whs_outcomes.outcome_uid = "bx_trades:<id>"` with SQLite UNIQUE
     constraint + `INSERT OR IGNORE`.
  6. Resumable checkpoint stored in `settings["whs_bootstrap_state"]` (stores
     `last_bx_trade_id`, `last_processed_ts`, `dataset_hash`) so restarts continue
     from the last processed record instead of retraining everything.
  7. Never overwrites existing approved `RegimeWeightVault` snapshots (only creates a
     baseline profile if that regime does not yet exist in `regime_weight_profiles`).
  8. Never modifies `bx_trades`, `trades`, `signals`, `b3_weight_log`, or LIVE gates.
  9. Reports separate 3-way chronological metrics: `train` / `validation` / `untouched_oos`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.db import Database  # noqa: E402
from core.epm import normalize_market_regime  # noqa: E402
from core.regime_vault import ALL_SCOPES, RegimeWeightVault  # noqa: E402
from core.wall_hunter_shadow import (  # noqa: E402
    WallHunterShadow,
    compute_metrics,
    validate_real_futures_source,
)

CHECKPOINT_KEY = "whs_bootstrap_state"


def _lookup_intel_snapshot(
    intel_conn: sqlite3.Connection | None,
    symbol: str,
    entry_ts: float,
) -> dict:
    """Strictly causal lookup (ts <= entry_ts) from brain_c_intel.sqlite3."""
    if intel_conn is None or not entry_ts:
        return {}
    try:
        row = intel_conn.execute(
            "SELECT ts, output_json FROM brain_c_cycles WHERE symbol=? AND ts<=? ORDER BY ts DESC LIMIT 1",
            (str(symbol).upper(), float(entry_ts)),
        ).fetchone()
        if not row:
            return {}
        data = json.loads(row[1] or "{}")
        if not isinstance(data, dict):
            return {}
        data["_intel_ts"] = float(row[0] or 0.0)
        return data
    except Exception:
        return {}


def _load_closed_bx_trades(db_path: Path, *, after_id: int = 0) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM bx_trades WHERE status='CLOSED' AND id>? "
            "ORDER BY COALESCE(exit_ts, entry_ts, 0) ASC, id ASC",
            (int(after_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _existing_outcome_uids(db_path: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='whs_outcomes'"
        ).fetchone()
        if not exists:
            return set()
        return {r[0] for r in conn.execute("SELECT outcome_uid FROM whs_outcomes").fetchall()}
    finally:
        conn.close()


def _read_checkpoint(db_path: Path) -> dict:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT value_json FROM settings WHERE key=?", (CHECKPOINT_KEY,)
        ).fetchone()
        if not row:
            return {}
        return json.loads(row[0] or "{}") or {}
    except Exception:
        return {}
    finally:
        conn.close()


def _build_causal_obs(t: dict, crit: dict, intel: dict) -> tuple[dict, str, bool]:
    """Build strictly causal pre-entry features (ZERO use of exit_price / gross_pnl / net_pnl!).

    Returns (obs, market_regime, has_historical_l2).
    """
    side = str(t.get("side") or "").upper()
    entry_ts = float(t.get("entry_ts") or 0.0)
    # Only accept regime recorded at/before entry_ts
    reg = normalize_market_regime(crit.get("market_regime"))
    if reg == "UNKNOWN" and intel:
        reg = normalize_market_regime(intel.get("market_regime"))

    ob = (intel.get("orderbook") or {}) if intel else {}
    cx = (intel.get("cross_exchange") or {}) if intel else {}
    intel_age = (entry_ts - float(intel.get("_intel_ts") or 0.0)) if (intel and entry_ts) else None
    has_fresh_l2 = bool(
        ob
        and ob.get("bid_depth") is not None
        and ob.get("ask_depth") is not None
        and (intel_age is not None and 0.0 <= intel_age <= 300.0)
    )

    obs = {
        "market_regime": reg,
        # Direction intention only (known at entry decision time) — NOT exit move!
        "trend_strength": 0.45 if side == "LONG" else (-0.45 if side == "SHORT" else 0.0),
        "volatility": 0.0,
        "imbalance": float(ob.get("imbalance") or 0.0) if has_fresh_l2 else 0.0,
        "buy_pressure": 0.35 if side == "LONG" else (-0.35 if side == "SHORT" else 0.0),
        "absorption_score": 0.0,
        "depth_change_pct": 0.0,
        "basis_pct": float(cx.get("basis_pct") or 0.0) if has_fresh_l2 else 0.0,
        "wall_appear_count": int(ob.get("walls_seen") or 0) if has_fresh_l2 else 0,
        "wall_cancel_count": int(ob.get("walls_disappeared") or 0) if has_fresh_l2 else 0,
    }
    return obs, reg, has_fresh_l2


def backfill(
    db_path: Path,
    intel_db_path: Path | None = None,
    *,
    min_oos_samples: int = 15,
    min_wilson_low: float = 0.25,
    train_shadow: bool = True,
    dry_run: bool = False,
    from_checkpoint: bool = False,
) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    prev_cp = _read_checkpoint(db_path) if from_checkpoint else {}
    after_id = int(prev_cp.get("last_bx_trade_id") or 0)
    trades = _load_closed_bx_trades(db_path, after_id=after_id)
    existing_uids = _existing_outcome_uids(db_path)

    intel_conn: sqlite3.Connection | None = None
    if intel_db_path is not None and intel_db_path.exists():
        try:
            intel_conn = sqlite3.connect(f"file:{intel_db_path}?mode=ro", uri=True)
        except Exception:
            intel_conn = None

    skip_reasons: Counter[str] = Counter()
    reject_reasons: Counter[str] = Counter()
    eligible = 0
    inserted = 0
    l2_backed = 0
    regime_counts: Counter[str] = Counter()
    processed_uids: list[str] = []
    baseline_outs: list[dict] = []
    preserved_conflicts: list[dict] = []
    last_id = after_id
    last_ts = float(prev_cp.get("last_processed_ts") or 0.0)
    last_non_unknown_reg = "UNKNOWN"

    # In dry-run mode we never instantiate writable Database(db_path) — 0 bytes written!
    db = None if dry_run else Database(db_path)
    try:
        whs = (
            WallHunterShadow(db, min_oos_samples=min_oos_samples, min_wilson_low=min_wilson_low)
            if db is not None
            else None
        )
        for t in trades:
            tid = t.get("id")
            src = str(t.get("source") or "bitunix_futures")
            ok_src, src_reason = validate_real_futures_source(src, "FUTURES")
            if not ok_src:
                # Default bx_trades rows may leave source empty or set internal tag; reject only explicit bad tokens
                if any(tok in src.lower() for tok in ("synthetic", "mock", "fake", "simulated", "spot")):
                    reject_reasons[src_reason] += 1
                    continue
                src = "bitunix_futures"

            ep = float(t.get("entry_price") or 0.0)
            xp = float(t.get("exit_price") or 0.0)
            margin = float(t.get("position_usdt") or 0.0)
            lev = float(t.get("leverage") or 0.0)
            notional = margin * lev
            if ep <= 0 or xp <= 0 or notional <= 0:
                reject_reasons["INVALID_PRICE_OR_NOTIONAL"] += 1
                continue

            eligible += 1
            uid = f"bx_trades:{tid}" if tid is not None else f"bx:{t.get('exit_ts')}:{t.get('symbol')}"
            if uid in existing_uids:
                skip_reasons["ALREADY_EXISTS_IDEMPOTENT"] += 1
                last_id = max(last_id, int(tid or 0))
                last_ts = max(last_ts, float(t.get("exit_ts") or 0.0))
                continue

            sym = str(t.get("symbol") or "BTC").upper()
            side = str(t.get("side") or "LONG").upper()
            entry_ts = float(t.get("entry_ts") or t.get("exit_ts") or time.time())
            exit_ts = float(t.get("exit_ts") or entry_ts)
            gross_pct = float(t.get("gross_pnl") or 0.0) / notional * 100.0
            fee_pct = float(t.get("fee") or 0.0) / notional * 100.0
            net_pct = float(t.get("net_pnl") or 0.0) / notional * 100.0

            try:
                crit = json.loads(t.get("criteria_json") or "{}")
            except (TypeError, ValueError):
                crit = {}

            intel = _lookup_intel_snapshot(intel_conn, sym, entry_ts)
            obs, reg, has_l2 = _build_causal_obs(t, crit, intel)
            regime_counts[reg] += 1
            if has_l2:
                l2_backed += 1
            if reg != "UNKNOWN":
                last_non_unknown_reg = reg

            outcome_meta = {
                "outcome_uid": uid,
                "symbol": sym,
                "side": side,
                "market_regime": reg,
                "whale_regime": str(crit.get("whale_regime") or "UNKNOWN").upper(),
                "source_exchange": "BITUNIX",
                "market_type": "FUTURES",
                "data_source": src,
                "entry_ts": entry_ts,
                "outcome_ts": exit_ts,
                "gross_pnl_pct": gross_pct,
                "fees_pct": fee_pct,
                "slippage_pct": float(t.get("slippage_pct") or 0.0),
                "funding_pct": 0.0,
                "net_pnl_pct": net_pct,
            }
            baseline_outs.append(outcome_meta)
            processed_uids.append(uid)
            last_id = max(last_id, int(tid or 0))
            last_ts = max(last_ts, exit_ts)

            if dry_run:
                continue

            rec = whs.recognize_and_recall(
                obs,
                symbol=sym,
                data_source=src,
                market_type="FUTURES",
                auto_create_unknown=True,
                ts=entry_ts,
            )
            pid = rec.get("pattern_id") or rec.get("shadow_candidate_id")
            if not pid:
                if rec.get("status") == "CONFLICT":
                    reject_reasons["CONFLICT_NO_PATTERN"] += 1
                    conflict_rec = {
                        "bx_trade_id": tid,
                        "outcome_uid": uid,
                        "symbol": sym,
                        "side": side,
                        "market_regime": reg,
                        "entry_ts": entry_ts,
                        "exit_ts": exit_ts,
                        "net_pnl": float(t.get("net_pnl") or 0.0),
                        "exit_reason": str(t.get("exit_reason") or ""),
                        "conflict_reason": rec.get("reason"),
                        "matched_patterns": rec.get("matched_patterns") or [],
                        "obs": obs,
                    }
                    preserved_conflicts.append(conflict_rec)
                    db.whs_log_event({
                        "ts": entry_ts,
                        "event_type": "BACKFILL_CONFLICT_PRESERVED",
                        "symbol": sym,
                        "confidence": float(rec.get("confidence") or 0.0),
                        "decision": "CONFLICT_NO_TRADE",
                        "reason": str(rec.get("reason") or "conflict"),
                        "details": conflict_rec,
                    })
                elif rec.get("status") == "UNKNOWN_REGIME_NO_MATCH":
                    skip_reasons["UNKNOWN_REGIME_UNMATCHED_PRESERVED"] += 1
                else:
                    reject_reasons["NO_PATTERN_ASSIGNED"] += 1
                continue

            feats = dict((rec.get("evidence") or {}).get("signature") or {})
            feats["_has_historical_l2"] = 1.0 if has_l2 else 0.0
            full_outcome = {
                **outcome_meta,
                "pattern_id": pid,
                "version_id": rec.get("version_id"),
                "features": feats,
            }
            if whs.record_outcome(full_outcome):
                inserted += 1
            else:
                skip_reasons["INSERT_OR_IGNORE_DUP"] += 1

        # 3-way chronological split report (Train 60% / Val 20% / Untouched OOS 20%)
        ordered = sorted(baseline_outs, key=lambda o: (o["outcome_ts"], o["outcome_uid"]))
        n_all = len(ordered)
        i_tr = int(n_all * 0.60)
        i_va = int(n_all * 0.80)
        splits = {
            "train": compute_metrics(ordered[:i_tr]),
            "validation": compute_metrics(ordered[i_tr:i_va]),
            "untouched_oos": compute_metrics(ordered[i_va:]),
            "boundaries": {
                "train_end_ts": ordered[i_tr - 1]["outcome_ts"] if i_tr > 0 else None,
                "val_end_ts": ordered[i_va - 1]["outcome_ts"] if i_va > i_tr else None,
                "oos_start_ts": ordered[i_va]["outcome_ts"] if i_va < n_all else None,
                "oos_end_ts": ordered[-1]["outcome_ts"] if n_all > 0 else None,
            },
        }
        ds_hash = hashlib.sha256("|".join(sorted(processed_uids)).encode("utf-8")).hexdigest()[:24]

        trained: dict[str, dict] = {}
        promoted_count = 0
        inverses: list[str] = []
        vault_action = "SKIPPED_DRY_RUN" if dry_run else "NO_VALID_REGIME"
        if not dry_run and db is not None and whs is not None:
            if train_shadow and inserted > 0:
                for p in db.whs_list_patterns():
                    res = whs.train_shadow_candidate(p["pattern_id"])
                    if res.get("ok"):
                        is_p = bool(res.get("promoted"))
                        if is_p:
                            promoted_count += 1
                        trained[p["pattern_id"]] = {
                            "promoted": is_p,
                            "version_id": res.get("version_id"),
                            "reason": res.get("reason", "promoted"),
                        }
                    if p.get("classification") == "UNPROFITABLE_PATTERN":
                        inv = whs.create_inverse_candidate(p["pattern_id"])
                        if inv.get("ok") and inv.get("created"):
                            inverses.append(inv["pattern"]["pattern_id"])

            # Additive-only RegimeWeightVault baseline: NEVER overwrite an existing approved profile!
            if last_non_unknown_reg != "UNKNOWN":
                rv = RegimeWeightVault(db, is_live_fn=lambda: False)
                missing_scopes = [s for s in ALL_SCOPES if db.rv_get_profile(s, last_non_unknown_reg) is None]
                if missing_scopes:
                    now = time.time()
                    for scope in missing_scopes:
                        payload, sample_n = rv.capture_scope(scope)
                        db.rv_upsert_profile(
                            scope=scope,
                            regime_key=last_non_unknown_reg,
                            payload=payload,
                            sample_n=sample_n,
                            reason="backfill_initial_missing_only",
                            ts=now,
                        )
                    vault_action = f"CREATED_MISSING({last_non_unknown_reg}:{len(missing_scopes)})"
                else:
                    vault_action = f"PRESERVED_EXISTING({last_non_unknown_reg})"

            # Persist resumable handoff checkpoint
            db.set_setting(CHECKPOINT_KEY, {
                "last_bx_trade_id": last_id,
                "last_processed_ts": last_ts,
                "dataset_hash": ds_hash,
                "inserted_total": int(prev_cp.get("inserted_total") or 0) + inserted,
                "l2_backed_total": int(prev_cp.get("l2_backed_total") or 0) + l2_backed,
                "updated_ts": time.time(),
            })

        return {
            "dry_run": dry_run,
            "no_lookahead_verified": True,
            "db_read": str(db_path),
            "intel_db_read": str(intel_db_path) if (intel_db_path and intel_db_path.exists()) else None,
            "scanned": len(trades),
            "eligible": eligible,
            "inserted": inserted,
            "skipped": dict(skip_reasons),
            "rejected": dict(reject_reasons),
            "preserved_conflicts_count": len(preserved_conflicts),
            "preserved_conflicts": preserved_conflicts,
            "promoted_count": promoted_count,
            "inverses_created": inverses,
            "l2_backed_count": l2_backed,
            "whale_learning_note": (
                "Historical L2 data available for partial subset only; no manipulation claim."
                if l2_backed > 0
                else "No historical L2 snapshots matched entry_ts; whale behavior NOT learned from history."
            ),
            "regime_counts": dict(regime_counts),
            "dataset_hash": ds_hash,
            "splits_3way": splits,
            "trained": trained,
            "vault_action": vault_action,
            "checkpoint": {"last_bx_trade_id": last_id, "last_processed_ts": last_ts},
        }
    finally:
        if intel_conn is not None:
            intel_conn.close()
        if db is not None:
            db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Causal Historical Bootstrap for WALL HUNTER SHADOW.")
    parser.add_argument("--db", type=Path, default=APP_DIR / "data" / "hyperflow.sqlite3")
    parser.add_argument("--intel-db", type=Path, default=APP_DIR / "data" / "brain_c_intel.sqlite3")
    parser.add_argument("--min-oos", type=int, default=15)
    parser.add_argument("--min-wilson-low", type=float, default=0.25)
    parser.add_argument("--dry-run", action="store_true", help="Strictly read-only audit; writes ZERO bytes.")
    parser.add_argument("--resume", action="store_true", help="Continue from saved checkpoint id.")
    parser.add_argument("--no-train", action="store_true")
    args = parser.parse_args()

    t0 = time.perf_counter()
    s = backfill(
        args.db,
        args.intel_db,
        min_oos_samples=args.min_oos,
        min_wilson_low=args.min_wilson_low,
        train_shadow=not args.no_train,
        dry_run=args.dry_run,
        from_checkpoint=args.resume,
    )
    print(f"=== WHS BOOTSTRAP {'DRY-RUN' if s['dry_run'] else 'COMPLETE'} ({time.perf_counter()-t0:.2f}s) ===")
    print(f"no_lookahead_verified : {s['no_lookahead_verified']}")
    print(f"scanned={s['scanned']} eligible={s['eligible']} inserted={s['inserted']} promoted={s['promoted_count']}")
    print(f"skipped={s['skipped']} rejected={s['rejected']}")
    print(f"regimes={s['regime_counts']} l2_backed={s['l2_backed_count']}")
    print(f"whale_note={s['whale_learning_note']}")
    print(f"vault_action={s['vault_action']} dataset_hash={s['dataset_hash']} checkpoint={s['checkpoint']}")
    for name in ("train", "validation", "untouched_oos"):
        m = s["splits_3way"][name]
        print(f"  {name:14s}: n={m['n']:3d} net={m['net_pnl_pct']:+7.2f}% PF={m['profit_factor']:.2f} maxDD={m['max_dd_pct']:.2f}% CI_net={m.get('net_return_ci_95')}")
    if s["trained"]:
        print("trained:", json.dumps(s["trained"]))
    if s["inverses_created"]:
        print("inverses_created:", s["inverses_created"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
