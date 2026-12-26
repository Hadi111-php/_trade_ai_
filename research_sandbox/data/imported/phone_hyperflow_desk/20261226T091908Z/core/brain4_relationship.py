"""Brain 4 (Meta) — Relationship Discovery ML Engine (pure stdlib, applied_to_live=False).

PM Architecture Revision (2026-12):
  Brain 4 is NOT a selector that picks a single winner among Brain 1 / 2 / 3.
  Its real role is **Relationship Discovery**:
    * Extract composite cross-brain features:
        - vote_sum          = b1_sig + b2_sig + b3_sig  (in [-3, +3])
        - agreement_count   = max(#LONG, #SHORT)        (in [0, 3])
        - conflict_flag     = 1 if (any LONG and any SHORT) else 0
        - confidence_spread = max(conf) - min(conf)
        - pairwise agreement flags (b1==b2, b1==b3, b2==b3)
        - causal market regime features (vol_12h_pct, abs_funding_bps, abs_basis_bps)
        - brain-specific continuous scores & confidences
    * Predict P(profit) / P(up) using L2-regularized Logistic Regression (and/or
      shallow Gradient-Boosted Stumps trained in research pipeline).
    * Continuously log real Brain 1/2/3 outputs in its own isolated SQLite DB;
      only permit online retraining once n >= 200 REAL closed Paper/Live trades.
    * HARD LOCK: applied_to_live = False (never modifies Brain 1/2/3 weights or
      places live orders).
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence


FEATURE_NAMES: tuple[str, ...] = (
    "b1_sig", "b2_sig", "b3_sig",
    "b1_score", "b2_score", "b3_score",
    "b1_conf", "b2_conf", "b3_conf",
    "vote_sum", "agreement_count", "conflict_flag", "confidence_spread",
    "pair_b1_b2_agree", "pair_b1_b3_agree", "pair_b2_b3_agree",
    "vol_12h_pct", "funding_bps", "abs_funding_bps", "basis_bps", "abs_basis_bps",
)


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def _sigmoid(z: float) -> float:
    z = _clamp(z, -35.0, 35.0)
    return 1.0 / (1.0 + math.exp(-z))


def _sign_vote(x: float, thr: float = 0.0) -> int:
    if x > thr:
        return 1
    if x < -thr:
        return -1
    return 0


def build_relationship_features(
    *,
    b1_score: float,
    b2_score: float,
    b3_score: float,
    b1_conf: float | None = None,
    b2_conf: float | None = None,
    b3_conf: float | None = None,
    b1_sig: int | None = None,
    b2_sig: int | None = None,
    b3_sig: int | None = None,
    vote_thr: float = 0.5,
    vol_12h_pct: float = 0.0,
    funding_bps: float = 0.0,
    basis_bps: float = 0.0,
) -> dict[str, float]:
    """Compute Brain 4 composite relationship + regime features (strictly causal)."""
    s1 = int(_sign_vote(b1_score, vote_thr)) if b1_sig is None else int(_clamp(b1_sig, -1, 1))
    s2 = int(_sign_vote(b2_score, vote_thr)) if b2_sig is None else int(_clamp(b2_sig, -1, 1))
    s3 = int(_sign_vote(b3_score, vote_thr)) if b3_sig is None else int(_clamp(b3_sig, -1, 1))

    c1 = _clamp(abs(b1_score) / 2.0, 0.0, 1.0) if b1_conf is None else _clamp(b1_conf, 0.0, 1.0)
    c2 = _clamp(abs(b2_score) / 2.0, 0.0, 1.0) if b2_conf is None else _clamp(b2_conf, 0.0, 1.0)
    c3 = _clamp(abs(b3_score) / 2.0, 0.0, 1.0) if b3_conf is None else _clamp(b3_conf, 0.0, 1.0)

    votes = (s1, s2, s3)
    n_long = sum(1 for v in votes if v > 0)
    n_short = sum(1 for v in votes if v < 0)
    agreement_count = float(max(n_long, n_short))
    conflict_flag = 1.0 if (n_long > 0 and n_short > 0) else 0.0
    vote_sum = float(s1 + s2 + s3)
    conf_spread = float(max(c1, c2, c3) - min(c1, c2, c3))

    def _pair_agree(a: int, b: int) -> float:
        if a == 0 or b == 0:
            return 0.0
        return 1.0 if a == b else -1.0

    return {
        "b1_sig": float(s1),
        "b2_sig": float(s2),
        "b3_sig": float(s3),
        "b1_score": float(_clamp(b1_score, -5.0, 5.0)),
        "b2_score": float(_clamp(b2_score, -5.0, 5.0)),
        "b3_score": float(_clamp(b3_score, -5.0, 5.0)),
        "b1_conf": float(c1),
        "b2_conf": float(c2),
        "b3_conf": float(c3),
        "vote_sum": vote_sum,
        "agreement_count": agreement_count,
        "conflict_flag": conflict_flag,
        "confidence_spread": conf_spread,
        "pair_b1_b2_agree": _pair_agree(s1, s2),
        "pair_b1_b3_agree": _pair_agree(s1, s3),
        "pair_b2_b3_agree": _pair_agree(s2, s3),
        "vol_12h_pct": float(max(0.0, vol_12h_pct)),
        "funding_bps": float(funding_bps),
        "abs_funding_bps": float(abs(funding_bps)),
        "basis_bps": float(basis_bps),
        "abs_basis_bps": float(abs(basis_bps)),
    }


def combo_label(feats: dict[str, float]) -> str:
    """Human-readable agreement/conflict combination pattern across brains 1/2/3."""
    votes = (int(feats["b1_sig"]), int(feats["b2_sig"]), int(feats["b3_sig"]))
    n_l = sum(1 for v in votes if v > 0)
    n_s = sum(1 for v in votes if v < 0)
    if n_l == 3:
        return "3L_0S_UNANIMOUS_LONG"
    if n_s == 3:
        return "0L_3S_UNANIMOUS_SHORT"
    if n_l == 2 and n_s == 1:
        return "2L_1S_MAJORITY_CONFLICT"
    if n_l == 1 and n_s == 2:
        return "1L_2S_MAJORITY_CONFLICT"
    if n_l == 1 and n_s == 1:
        return "1L_1S_1N_SPLIT_CONFLICT"
    if n_l == 2 and n_s == 0:
        return "2L_0S_1N_AGREE_LONG"
    if n_l == 0 and n_s == 2:
        return "0L_2S_1N_AGREE_SHORT"
    if n_l == 1 and n_s == 0:
        return "1L_0S_2N_SINGLE_LONG"
    if n_l == 0 and n_s == 1:
        return "0L_1S_2N_SINGLE_SHORT"
    return "0L_0S_3N_NEUTRAL"


@dataclass
class StandardScaler:
    means: list[float]
    stds: list[float]

    @classmethod
    def fit(cls, X: Sequence[Sequence[float]]) -> "StandardScaler":
        n = len(X)
        d = len(X[0]) if n else 0
        means = [sum(row[j] for row in X) / max(1, n) for j in range(d)]
        stds = []
        for j in range(d):
            var = sum((row[j] - means[j]) ** 2 for row in X) / max(1, n)
            stds.append(math.sqrt(var) if var > 1e-12 else 1.0)
        return cls(means=means, stds=stds)

    def transform_row(self, row: Sequence[float]) -> list[float]:
        return [_clamp((row[j] - self.means[j]) / self.stds[j], -6.0, 6.0) for j in range(len(self.means))]

    def transform(self, X: Sequence[Sequence[float]]) -> list[list[float]]:
        return [self.transform_row(r) for r in X]


class LogisticRelationshipModel:
    """L2-regularized Logistic Regression (batch gradient descent, pure stdlib)."""

    def __init__(self, feature_names: Sequence[str] = FEATURE_NAMES, l2: float = 10.0, lr: float = 0.05, epochs: int = 400) -> None:
        self.feature_names = tuple(feature_names)
        self.l2 = float(l2)
        self.lr = float(lr)
        self.epochs = int(epochs)
        self.scaler: StandardScaler | None = None
        self.weights: list[float] = [0.0] * len(self.feature_names)
        self.bias: float = 0.0

    def _vec(self, row_dict: dict[str, float]) -> list[float]:
        return [float(row_dict.get(k, 0.0)) for k in self.feature_names]

    def fit(self, rows: Sequence[dict[str, float]], y: Sequence[int]) -> "LogisticRelationshipModel":
        X_raw = [self._vec(r) for r in rows]
        self.scaler = StandardScaler.fit(X_raw)
        X = self.scaler.transform(X_raw)
        n = len(X)
        d = len(self.feature_names)
        w = [0.0] * d
        pos = sum(1 for v in y if v > 0)
        p0 = _clamp(pos / max(1, n), 1e-4, 1.0 - 1e-4)
        b = math.log(p0 / (1.0 - p0))
        inv_n = 1.0 / max(1, n)
        for _ in range(self.epochs):
            grad_w = [0.0] * d
            grad_b = 0.0
            for xi, yi in zip(X, y):
                z = b + sum(w[j] * xi[j] for j in range(d))
                err = _sigmoid(z) - float(yi)
                grad_b += err
                for j in range(d):
                    grad_w[j] += err * xi[j]
            b -= self.lr * (grad_b * inv_n)
            for j in range(d):
                w[j] -= self.lr * ((grad_w[j] + self.l2 * w[j]) * inv_n)
        self.weights = w
        self.bias = b
        return self

    def predict_proba(self, row: dict[str, float]) -> float:
        assert self.scaler is not None, "Model must be fit before predicting"
        xi = self.scaler.transform_row(self._vec(row))
        return _sigmoid(self.bias + sum(self.weights[j] * xi[j] for j in range(len(self.weights))))

    def top_features(self, k: int = 8) -> list[tuple[str, float]]:
        pairs = list(zip(self.feature_names, self.weights))
        pairs.sort(key=lambda t: abs(t[1]), reverse=True)
        return [(name, round(val, 4)) for name, val in pairs[:k]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature_names": list(self.feature_names),
            "l2": self.l2,
            "bias": self.bias,
            "weights": self.weights,
            "scaler": asdict(self.scaler) if self.scaler else None,
        }


@dataclass
class _Stump:
    feat: str
    thr: float
    left_val: float
    right_val: float


class GradientBoostedStumpsModel:
    """Shallow Gradient-Boosted Decision Stumps (log-loss, pure stdlib, anti-overfit)."""

    def __init__(
        self,
        feature_names: Sequence[str] = FEATURE_NAMES,
        n_estimators: int = 25,
        learning_rate: float = 0.08,
        min_leaf_ratio: float = 0.05,
        n_thresholds: int = 8,
    ) -> None:
        self.feature_names = tuple(feature_names)
        self.n_estimators = int(n_estimators)
        self.learning_rate = float(learning_rate)
        self.min_leaf_ratio = float(min_leaf_ratio)
        self.n_thresholds = int(n_thresholds)
        self.base_logodds: float = 0.0
        self.stumps: list[_Stump] = []

    def fit(self, rows: Sequence[dict[str, float]], y: Sequence[int]) -> "GradientBoostedStumpsModel":
        n = len(rows)
        pos = sum(1 for v in y if v > 0)
        p0 = _clamp(pos / max(1, n), 1e-4, 1.0 - 1e-4)
        self.base_logodds = math.log(p0 / (1.0 - p0))
        raw = [self.base_logodds] * n
        min_leaf = max(10, int(n * self.min_leaf_ratio))

        # Precompute candidate thresholds per feature ONLY on train
        cols: dict[str, list[float]] = {f: [float(r.get(f, 0.0)) for r in rows] for f in self.feature_names}
        cands: dict[str, list[float]] = {}
        for f, vals in cols.items():
            svals = sorted(vals)
            uniq = []
            for q in range(1, self.n_thresholds + 1):
                idx = min(n - 1, int(q * n / (self.n_thresholds + 1)))
                v = svals[idx]
                if not uniq or v != uniq[-1]:
                    uniq.append(v)
            cands[f] = uniq

        self.stumps = []
        for _ in range(self.n_estimators):
            probs = [_sigmoid(z) for z in raw]
            resid = [float(y[i]) - probs[i] for i in range(n)]
            hess = [max(p * (1.0 - p), 1e-6) for p in probs]
            best_score = -1.0
            best_stump: _Stump | None = None
            for f in self.feature_names:
                vals = cols[f]
                for thr in cands[f]:
                    gl = gr = hl = hr = 0.0
                    nl = nr = 0
                    for i in range(n):
                        if vals[i] <= thr:
                            gl += resid[i]; hl += hess[i]; nl += 1
                        else:
                            gr += resid[i]; hr += hess[i]; nr += 1
                    if nl < min_leaf or nr < min_leaf:
                        continue
                    lam = 25.0  # strong leaf regularization to prevent overfit
                    gain = (gl * gl) / (hl + lam) + (gr * gr) / (hr + lam)
                    if gain > best_score:
                        best_score = gain
                        best_stump = _Stump(
                            feat=f, thr=thr,
                            left_val=gl / (hl + lam),
                            right_val=gr / (hr + lam),
                        )
            if best_stump is None:
                break
            self.stumps.append(best_stump)
            vals = cols[best_stump.feat]
            for i in range(n):
                raw[i] += self.learning_rate * (best_stump.left_val if vals[i] <= best_stump.thr else best_stump.right_val)
        return self

    def predict_proba(self, row: dict[str, float]) -> float:
        z = self.base_logodds
        for st in self.stumps:
            z += self.learning_rate * (st.left_val if float(row.get(st.feat, 0.0)) <= st.thr else st.right_val)
        return _sigmoid(z)

    def feature_counts(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for st in self.stumps:
            counts[st.feat] = counts.get(st.feat, 0) + 1
        return sorted(counts.items(), key=lambda t: t[1], reverse=True)


class Brain4RelationshipLogger:
    """Isolated SQLite observation buffer for live Brain 1/2/3 outputs.

    Unlocks continuous live ML retraining ONLY once n >= 200 real closed trades
    are collected. Hard-locked applied_to_live = False.
    """

    MIN_TRADES_FOR_PAPER_LEARN = 100
    MIN_TRADES_FOR_LIVE_RETRAIN = 200

    def __init__(
        self,
        db_path: str | Path = "data/shadow/brain4_relationship.sqlite3",
        min_paper_learn: int | None = None,
        min_live_retrain: int | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.applied_to_live = False
        self.min_paper_learn = int(self.MIN_TRADES_FOR_PAPER_LEARN if min_paper_learn is None else max(10, min_paper_learn))
        self.min_live_retrain = int(self.MIN_TRADES_FOR_LIVE_RETRAIN if min_live_retrain is None else max(self.min_paper_learn, min_live_retrain))
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS b4_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                symbol TEXT NOT NULL,
                combo_label TEXT NOT NULL,
                features_json TEXT NOT NULL,
                pred_p_up REAL,
                realized_net_pct REAL,
                realized_win INTEGER,
                applied_to_live INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.commit()

    def record(self, ts: float, symbol: str, feats: dict[str, float], pred_p_up: float | None = None) -> int:
        cur = self._conn.execute(
            """INSERT INTO b4_observations(ts, symbol, combo_label, features_json, pred_p_up, applied_to_live)
               VALUES (?, ?, ?, ?, ?, 0)""",
            (float(ts), symbol.upper(), combo_label(feats), json.dumps(feats), pred_p_up),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def resolve(self, obs_id: int, realized_net_pct: float) -> None:
        win = 1 if realized_net_pct > 0 else 0
        self._conn.execute(
            "UPDATE b4_observations SET realized_net_pct = ?, realized_win = ? WHERE id = ?",
            (float(realized_net_pct), win, int(obs_id)),
        )
        self._conn.commit()

    def status(self) -> dict[str, Any]:
        n_total = self._conn.execute("SELECT COUNT(*) FROM b4_observations").fetchone()[0]
        n_closed = self._conn.execute("SELECT COUNT(*) FROM b4_observations WHERE realized_win IS NOT NULL").fetchone()[0]
        return {
            "applied_to_live": False,
            "n_total": int(n_total),
            "n_real_closed": int(n_closed),
            "min_trades_for_paper_learn": self.min_paper_learn,
            "paper_learn_unlocked": bool(n_closed >= self.min_paper_learn),
            "min_trades_for_retrain": self.min_live_retrain,
            "retrain_unlocked": bool(n_closed >= self.min_live_retrain),
        }

    def close(self) -> None:
        self._conn.close()


if __name__ == "__main__":
    import random, tempfile
    rng = random.Random(7)
    rows, ys = [], []
    for _ in range(300):
        b1, b2, b3 = rng.uniform(-2, 2), rng.uniform(-2, 2), rng.uniform(-2, 2)
        f = build_relationship_features(b1_score=b1, b2_score=b2, b3_score=b3, vol_12h_pct=rng.uniform(0.8, 3.0))
        y = 1 if (f["vote_sum"] + rng.gauss(0, 0.8)) > 0 else 0
        rows.append(f); ys.append(y)
    lr = LogisticRelationshipModel(l2=5.0, lr=0.1, epochs=300).fit(rows[:200], ys[:200])
    gb = GradientBoostedStumpsModel(n_estimators=15, learning_rate=0.1).fit(rows[:200], ys[:200])
    acc_lr = sum(1 for r, y in zip(rows[200:], ys[200:]) if (lr.predict_proba(r) >= 0.5) == bool(y)) / 100.0
    acc_gb = sum(1 for r, y in zip(rows[200:], ys[200:]) if (gb.predict_proba(r) >= 0.5) == bool(y)) / 100.0
    with tempfile.TemporaryDirectory() as tmp:
        lg = Brain4RelationshipLogger(Path(tmp) / "b4.sqlite3")
        oid = lg.record(1700000000.0, "ETH", rows[0], lr.predict_proba(rows[0]))
        lg.resolve(oid, 0.42)
        st = lg.status(); lg.close()
        assert st["applied_to_live"] is False and st["n_real_closed"] == 1 and st["paper_learn_unlocked"] is False and st["retrain_unlocked"] is False
    print("BRAIN4 RELATIONSHIP SELFTEST OK ->", json.dumps({"acc_lr": acc_lr, "acc_gb": acc_gb, "top_lr": lr.top_features(3), "status": st}))
