#!/usr/bin/env python3
"""Idempotent post-update catch-up trainer for B3, B4, Brain_C and WHS (PAPER ONLY).

Runs safely on the phone's existing SQLite database without fabricating missing features,
without duplicating prior updates, and without weakening any promotion threshold:
  1. Brain3Independent (B3): replays only CLOSED wallet_id='B3' trades NOT yet recorded
     in `b3_weight_log` (strict idempotency via `b3_has_weight_log_for_trade(tid)`).
  2. Brain4Meta (B4): ensures closed outcomes are in `b4_observations` and rebuilds
     recommendations (`build_recommendations()`) passed to B3.
  3. Brain_C: invokes `bx.learn_brain_c_weights()` ONLY on real recorded criteria; reports
     honestly if older trades lack `criteria_json.details`.
  4. WHS: runs `train_shadow_candidate(pid)` on every registered pattern meeting the
     strict minimum (`>= min_oos_samples + 2`). Preserves all rejected/older versions.
  5. Reports honest breakdown of `EXIT_SL` vs whale-protected break-even stops (`sl_protected_be`).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.brain3_independent import Brain3Independent  # noqa: E402
from core.brain4_meta import Brain4Meta  # noqa: E402
from core.bx_portfolio import BitunixPortfolio  # noqa: E402
from core.db import Database  # noqa: E402
from core.wall_hunter_shadow import WallHunterShadow  # noqa: E402


def sync_learn(
    db_path: Path,
    *,
    dry_run: bool = False,
    min_oos_samples: int = 15,
    min_wilson_low: float = 0.25,
) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    db = Database(db_path)
    try:
        closed = db.bx_get_all_trades(status="CLOSED")
        closed.sort(key=lambda t: (float(t.get("exit_ts") or t.get("entry_ts") or 0.0), int(t.get("id") or 0)))

        # Honest EXIT_SL vs whale-protected BE breakdown
        sl_total = 0
        sl_whale_be = 0
        for t in closed:
            if str(t.get("exit_reason") or "").upper() == "EXIT_SL":
                sl_total += 1
                try:
                    ev = json.loads(t.get("evidence_json") or "{}")
                except Exception:
                    ev = {}
                if ev.get("sl_protected_be") or ev.get("whale_protected") or "BE" in str(ev.get("sl_note") or "").upper():
                    sl_whale_be += 1

        # Count real Brain_C criteria coverage
        bc_usable = 0
        for t in closed:
            try:
                c = json.loads(t.get("criteria_json") or "{}")
                det = c.get("details") if isinstance(c.get("details"), dict) else {}
                if any(det.get(k) is not None for k in ("price_move", "volume_confirm", "imbalance_align", "mark_mid_consistency", "basis_behavior", "funding_compatible")):
                    bc_usable += 1
            except Exception:
                pass

        synced_b3_ids = set(int(x) for x in (db.get_setting("b3_synced_trade_ids", []) or []))
        b3_trades = [t for t in closed if str(t.get("wallet_id") or "").upper() == "B3"]
        b3_pending = [
            t for t in b3_trades
            if int(t.get("id") or 0) > 0
            and int(t["id"]) not in synced_b3_ids
            and not db.b3_has_weight_log_for_trade(int(t["id"]))
        ]

        summary: dict = {
            "dry_run": dry_run,
            "closed_total": len(closed),
            "exit_sl_total": sl_total,
            "exit_sl_whale_protected_be": sl_whale_be,
            "brain_c_trades_with_real_criteria": bc_usable,
            "b3_closed_total": len(b3_trades),
            "b3_pending_unlearned": len(b3_pending),
            "b3_updated": 0,
            "b3_changes": [],
            "b4_recommendations_added": 0,
            "brain_c_weight_update": None,
            "whs_trained": {},
        }

        if dry_run:
            summary["b3_weights_current"] = {
                r["pattern_id"]: {"weight": r["weight"], "n_trades": r["n_trades"], "n_wins": r["n_wins"]}
                for r in db.b3_get_all_pattern_weights()
            }
            return summary

        bx = BitunixPortfolio(db, now_fn=time.time)
        b3i = Brain3Independent(db, bx, now_fn=time.time)
        b4 = Brain4Meta(db, now_fn=time.time)
        whs = WallHunterShadow(db, min_oos_samples=min_oos_samples, min_wilson_low=min_wilson_low)

        # 1) B3 catch-up (strictly idempotent — tracks seen IDs including n<MIN_SAMPLES trades!)
        for t in b3_pending:
            tid = int(t.get("id") or 0)
            chg = b3i.learn_from_trade(t)
            if tid > 0:
                synced_b3_ids.add(tid)
            if chg is not None:
                summary["b3_updated"] += 1
                summary["b3_changes"].append({"trade_id": tid, **chg})
        db.set_setting("b3_synced_trade_ids", sorted(synced_b3_ids))

        summary["b3_weights_after"] = {
            r["pattern_id"]: {"weight": r["weight"], "n_trades": r["n_trades"], "n_wins": r["n_wins"]}
            for r in db.b3_get_all_pattern_weights()
        }

        # 2) B4 catch-up recommendations from all closed trades
        for t in closed:
            try:
                margin_f = float(t.get("position_usdt") or 0.0)
                lev_f = float(t.get("leverage") or 1.0)
                notional = margin_f * lev_f
                net_pct = (float(t.get("net_pnl") or 0.0) / notional * 100.0) if notional > 0 else 0.0
                b4.record_outcome({
                    "outcome_uid": f"bx_trades:{t.get('id')}",
                    "ts": float(t.get("exit_ts") or time.time()),
                    "symbol": str(t.get("symbol") or "").upper(),
                    "side": str(t.get("side") or "").upper(),
                    "wallet_id": str(t.get("wallet_id") or "").upper(),
                    "pattern_key": str(t.get("pattern_key") or ""),
                    "net_pnl_pct": net_pct,
                    "outcome": str(t.get("outcome") or ""),
                    "exit_reason": str(t.get("exit_reason") or ""),
                    "source_mode": "PAPER",
                })
            except Exception:
                pass
        try:
            for rec in b4.build_recommendations():
                b3i.add_recommendation(rec)
                summary["b4_recommendations_added"] += 1
        except Exception as exc:
            summary["b4_error"] = str(exc)

        # 3) Brain_C catch-up (only updates if real criteria + thresholds are met)
        try:
            summary["brain_c_weight_update"] = bx.learn_brain_c_weights()
        except Exception as exc:
            summary["brain_c_error"] = str(exc)

        # 4) WHS Shadow candidate refresh on eligible patterns (never weakens gates!)
        for p in db.whs_list_patterns():
            pid = p["pattern_id"]
            if len(db.whs_get_outcomes(pid, limit=2000)) >= (min_oos_samples + 2):
                res = whs.train_shadow_candidate(pid, force_validate_promote=True)
                summary["whs_trained"][pid] = {
                    "ok": bool(res.get("ok")),
                    "promoted": bool(res.get("promoted")),
                    "version_id": res.get("version_id"),
                    "reason": res.get("reason", res.get("error", "")),
                }

        return summary
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Idempotent catch-up trainer for B3, B4, Brain_C, WHS.")
    parser.add_argument("--db", type=Path, default=APP_DIR / "data" / "hyperflow.sqlite3")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--min-oos", type=int, default=15)
    parser.add_argument("--min-wilson-low", type=float, default=0.25)
    args = parser.parse_args()

    t0 = time.perf_counter()
    s = sync_learn(
        args.db,
        dry_run=args.dry_run,
        min_oos_samples=args.min_oos,
        min_wilson_low=args.min_wilson_low,
    )
    print(f"=== SYNC LEARN {'DRY-RUN' if s['dry_run'] else 'COMPLETE'} ({time.perf_counter()-t0:.2f}s) ===")
    print(json.dumps(s, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
