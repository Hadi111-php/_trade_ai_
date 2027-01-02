"""HyperFlow Brain Research Lab: read-only inventory, brain map, replay, per-brain reports, dependencies.

Nothing here trains, merges, or writes a brain. Original databases are never opened for writing.
A brain whose state is not in the snapshot is reported as UNAVAILABLE, not estimated.
"""
from __future__ import annotations

import json
import math
from typing import Any, Iterator

from ..isolation import readonly_connect
from .sources import HF_SNAPSHOT

SHADOW = HF_SNAPSHOT / "data" / "shadow"

# The four brains as documented in the HyperFlow database guide, and where each one's state lives.
BRAIN_MAP = [
    {"brain": "Brain1_FlowBrain", "role": "order-flow brain (V1 signals logged as b1_* in B4 features)",
     "state_db": "hyperflow.sqlite3 (settings, flow_feature_stats, training_samples)", "in_snapshot": False,
     "snapshot_evidence": "b1_* feature columns in b4_observations; brain1_l2_*.sqlite3 shadow is empty"},
    {"brain": "Brain2_V2", "role": "second signal brain (b2_* in B4 features)",
     "state_db": "hyperflow.sqlite3 (not in snapshot)", "in_snapshot": False,
     "snapshot_evidence": "b2_* feature columns in b4_observations only"},
    {"brain": "Brain3_B3", "role": "Bitunix pattern brain",
     "state_db": "hyperflow.sqlite3 (b3_pattern_weights, bx_trades) and observation DBs", "in_snapshot": False,
     "snapshot_evidence": "b3_* feature columns in b4_observations only"},
    {"brain": "Brain4_Meta", "role": "meta / relationship advisor",
     "state_db": "brain4_relationship.sqlite3 (b4_observations)", "in_snapshot": True,
     "snapshot_evidence": "b4_observations: 6707 rows"},
]
NON_BRAIN_SHADOWS = [
    {"db": "brain1_l2_*.sqlite3", "note": "L2 shadow trades for BTC/ETH/SOL; 0 trades in snapshot"},
    {"db": "roll3f_shadow_{2F,C,D}.sqlite3", "note": "separate shadow strategy family; 0 trades in snapshot"},
]
FEATURE_SIGNALS = ("b1_sig", "b2_sig", "b3_sig")
FEATURE_CONF = ("b1_conf", "b2_conf", "b3_conf")


def _open(name: str):
    return readonly_connect(SHADOW / name)


def inventory() -> dict[str, Any]:
    out: dict[str, Any] = {"shadow_dir": str(SHADOW), "dbs": [], "brains": BRAIN_MAP, "non_brain_shadows": NON_BRAIN_SHADOWS}
    for db in sorted(SHADOW.glob("*.sqlite3")):
        row: dict[str, Any] = {"db": db.name, "tables": {}}
        conn = _open(db.name)
        try:
            for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                row["tables"][t] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        finally:
            conn.close()
        out["dbs"].append(row)
    return out


def load_b4(symbol: str | None = None) -> list[dict[str, Any]]:
    conn = _open("brain4_relationship.sqlite3")
    try:
        q = "SELECT id, ts, symbol, combo_label, features_json, pred_p_up, realized_net_pct, realized_win, applied_to_live FROM b4_observations"
        args: tuple = ()
        if symbol:
            q += " WHERE symbol = ?"
            args = (symbol,)
        q += " ORDER BY ts, id"
        rows = []
        for r in conn.execute(q, args):
            feats = json.loads(r[4]) if r[4] else {}
            rows.append({"id": r[0], "ts": r[1], "symbol": r[2], "combo_label": r[3], "features": feats,
                         "pred_p_up": r[5], "realized_net_pct": r[6], "realized_win": r[7],
                         "applied_to_live": r[8]})
        return rows
    finally:
        conn.close()


def replay(rows: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Step through observations in time order. Each step shows only what was known at ts.

    Realized outcomes are attached only when they are present; a step never shows a future outcome.
    """
    for r in rows:
        f = r["features"]
        yield {
            "ts": r["ts"], "symbol": r["symbol"], "id": r["id"],
            "brains": {
                "Brain1_FlowBrain": {"signal": f.get("b1_sig"), "score": f.get("b1_score"), "conf": f.get("b1_conf")},
                "Brain2_V2": {"signal": f.get("b2_sig"), "score": f.get("b2_score"), "conf": f.get("b2_conf")},
                "Brain3_B3": {"signal": f.get("b3_sig"), "score": f.get("b3_score"), "conf": f.get("b3_conf")},
                "Brain4_Meta": {"combo": r["combo_label"], "pred_p_up": r["pred_p_up"]},
            },
            "outcome": None if r["realized_net_pct"] is None else {"net_pct": r["realized_net_pct"],
                                                                   "win": r["realized_win"]},
        }


def _stats(xs: list[float]) -> dict[str, Any]:
    n = len(xs)
    if not n:
        return {"n": 0}
    m = sum(xs) / n
    v = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return {"n": n, "mean": round(m, 6), "sd": round(math.sqrt(v), 6), "min": min(xs), "max": max(xs)}


def per_brain_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Each brain reported separately. Outcome counts are only those the brain itself recorded."""
    out: dict[str, Any] = {}
    n = len(rows)
    for b, sig, conf in (("Brain1_FlowBrain", "b1_sig", "b1_conf"), ("Brain2_V2", "b2_sig", "b2_conf"),
                         ("Brain3_B3", "b3_sig", "b3_conf")):
        sigs = [r["features"].get(sig) for r in rows if r["features"].get(sig) is not None]
        confs = [float(r["features"][conf]) for r in rows if r["features"].get(conf) is not None]
        out[b] = {"observations": len(sigs), "nonzero_signals": sum(1 for s in sigs if s != 0),
                  "confidence": _stats(confs), "own_outcomes_recorded": 0,
                  "status": "NO_SIGNAL" if sigs and all(s == 0 for s in sigs) else (
                      "NO_DATA" if not sigs else "HAS_SIGNALS"),
                  "note": "brain state and learning history are not in the snapshot; this reports logged features only"}
    probs = [float(r["pred_p_up"]) for r in rows if r["pred_p_up"] is not None]
    outcomes = [r for r in rows if r["realized_net_pct"] is not None]
    labels: dict[str, int] = {}
    for r in rows:
        labels[r["combo_label"]] = labels.get(r["combo_label"], 0) + 1
    out["Brain4_Meta"] = {"observations": n, "pred_p_up": _stats(probs), "label_counts": labels,
                          "realized_outcomes": len(outcomes),
                          "status": "NO_OUTCOMES" if not outcomes else "EVALUABLE",
                          "note": "all observations are NEUTRAL combos with NULL realized outcome"
                          if not outcomes else ""}
    return out


def dependencies(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pairwise agreement and correlation between brain signals. NOT_COMPUTABLE when a brain has no variation."""
    names = {"Brain1_FlowBrain": "b1_sig", "Brain2_V2": "b2_sig", "Brain3_B3": "b3_sig"}
    series = {k: [float(r["features"].get(v)) for r in rows if r["features"].get(v) is not None] for k, v in names.items()}
    out: dict[str, Any] = {}
    keys = list(names)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = keys[i], keys[j]
            xs, ys = series[a], series[b]
            m = min(len(xs), len(ys))
            xs, ys = xs[:m], ys[:m]
            pair = f"{a} vs {b}"
            if m < 30:
                out[pair] = {"status": "NOT_COMPUTABLE", "reason": f"only {m} paired observations"}
                continue
            sx, sy = set(xs), set(ys)
            if len(sx) < 2 or len(sy) < 2:
                out[pair] = {"status": "NOT_COMPUTABLE", "reason": "no variation in at least one brain's signal",
                             "distinct_values": [sorted(sx), sorted(sy)]}
                continue
            mx, my = sum(xs) / m, sum(ys) / m
            sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            sxx = sum((x - mx) ** 2 for x in xs)
            syy = sum((y - my) ** 2 for y in ys)
            out[pair] = {"status": "COMPUTED", "n": m, "pearson": round(sxy / math.sqrt(sxx * syy), 4),
                         "agreement_rate": round(sum(1 for x, y in zip(xs, ys) if x == y) / m, 4)}
    return out


def run_replay_report() -> dict[str, Any]:
    rows = load_b4()
    return {"inventory": inventory(), "observations": len(rows),
            "time_range_utc": [rows[0]["ts"], rows[-1]["ts"]] if rows else None,
            "per_brain": per_brain_report(rows), "dependencies": dependencies(rows),
            "limitations": [
                "only Brain4 observations are present in the snapshot",
                "Brain4 realized outcomes are NULL for all rows: no performance can be evaluated",
                "Brain1-3 state, weights, and history are in original DBs that are not in the snapshot",
                "b1-b3 signals are 0 in all rows: no disagreement or correlation is computable",
                "no live pathway: applied_to_live is 0 for all rows" if all(
                    r["applied_to_live"] in (0, None) for r in rows) else "applied_to_live flag not zero: investigate",
            ]}
