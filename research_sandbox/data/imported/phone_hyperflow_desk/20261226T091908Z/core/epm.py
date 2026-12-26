"""Evolutionary Pattern Memory (EPM) — Shadow-Mode Foundation (Project 2).

Governing principle:
  EPM is strictly MEMORY, VERSIONING, RETRIEVAL, and PROPOSAL.
  EPM has NO authority to trade, override safety/strategy gates, or modify any
  Phase 5 threshold (`NEGATIVE_PATTERN_BLOCKED`, `ORDERBOOK_ALIGNMENT`,
  `min_confidence`, `b4_live_fee_mult_k=4.0`, `b4_live_min_cell_n=30`,
  `b4_live_min_win_rate=0.55`, `max_daily_trades_live=2`).

Project scope:
  ONLY Project 2 (`project2_hl_bitunix`: Hyperliquid V1/V2 + Bitunix B3/B4).
  Records from Project 1 (Bybit+Bitunix) are explicitly rejected to prevent
  cross-project contamination.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import time
import uuid
from collections import defaultdict
from typing import Any

from .db import ROUND_TRIP_FEE_PCT, Database
from .settings import DEFAULT_SETTINGS

SCHEMA_VERSION = "epm.v1"
PROJECT_ID = "project2_hl_bitunix"

# [PROPOSED] initial contract constants (calibrated against extracted_l2/)
MIN_EVAL_N = 30
MIN_VERSION_N = 50
MIN_COMPETITION_N = 100
MIN_REGIME_N = 30
MAIN_WINDOW = 100
SECONDARY_WINDOW = 30
DROP_CHECK_EVERY = 10
COMPETITION_EVERY = 30
MAX_SNAPSHOTS_PER_FAMILY = 200

SIMILARITY_DIRECT = 0.90
SIMILARITY_REVIEW = 0.80

# Competition formula weights: R, E, S, D, C
COMPETITION_WEIGHTS = (0.30, 0.25, 0.20, 0.15, 0.10)

# Calibrated from brainc_bitunix_orderbook.spoof_like_score p90 = 0.895
SPOOF_WALL_CANCEL_P90 = 0.895

# Calibrated feature std devs from 138,334 deduped training_samples (regularized)
DEFAULT_FEATURE_SCALES: dict[str, float] = {
    "imbalance_5": 0.5875,
    "imbalance_20": 0.2944,
    "wall_imbalance": 0.4271,
    "wall_persistence": 0.1172,
    "funding_scaled": 0.0083,
    "oi_1m_scaled": 0.0695,
    "oi_5m_scaled": 0.0720,
}

VALID_MARKET_REGIMES = frozenset({
    "TREND_UP", "TREND_DOWN", "RANGE",
    "HIGH_VOLATILITY", "LOW_VOLATILITY", "TRANSITION", "UNKNOWN",
})

VALID_WHALE_REGIMES = frozenset({
    "ACCUMULATION", "DISTRIBUTION", "LIQUIDITY_SWEEP",
    "WALL_CANCELLATION", "ABSORPTION", "UNKNOWN",
})

VALID_SNAPSHOT_TYPES = frozenset({"BASELINE", "PROFIT", "DECLINE"})

REQUIRED_OUTCOME_PROVENANCE = (
    "brain_id", "project_id", "source_exchange", "target_exchange",
    "source_mode", "signal_id", "pattern_id", "pattern_version",
    "outcome_id", "outcome_exchange", "signal_ts", "entry_ts",
    "outcome_ts", "as_of_ts", "net_return_pct", "feedback_owner",
)


def _sf(value: Any, default: float = 0.0) -> float:
    try:
        x = float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def normalize_market_regime(raw: str | None) -> str:
    """Map raw regime labels without EVER turning UNKNOWN/UNCERTAIN into RANGE/TREND."""
    r = str(raw or "").strip().upper()
    if r in VALID_MARKET_REGIMES:
        return r
    if r == "POSSIBLE_REVERSAL":
        return "TRANSITION"
    # UNCERTAIN, LOW_LIQUIDITY, empty, or unknown tags stay UNKNOWN (Item 18).
    return "UNKNOWN"


def normalize_whale_regime(raw: str | None) -> str:
    r = str(raw or "").strip().upper()
    return r if r in VALID_WHALE_REGIMES else "UNKNOWN"


# Phase 9 Part A: default calibrated whale_regime thresholds (overridable via settings table).
WHALE_REGIME_DEFAULTS: dict[str, float] = {
    "whale_regime_wall_cancellation_spoof_threshold": 0.895,
    "whale_regime_absorption_imb5": 0.764,
    "whale_regime_absorption_oi1m_abs": 0.01625,
    "whale_regime_accumulation_oi5m": 0.1486,
    "whale_regime_accumulation_imb5": 0.15,
    "whale_regime_distribution_oi5m": -0.1486,
    "whale_regime_distribution_imb5": -0.15,
    "whale_regime_liquidity_sweep_oi1m_abs": 0.0998,
    "whale_regime_liquidity_sweep_imb5": 0.764,
}


def load_whale_regime_thresholds(db: Database | None = None) -> dict[str, float]:
    """Load whale_regime thresholds from DB settings table, falling back to Phase 9 defaults."""
    out = dict(WHALE_REGIME_DEFAULTS)
    if db is None:
        return out
    for key, default_val in WHALE_REGIME_DEFAULTS.items():
        try:
            raw = db.get_setting(key, default_val)
            out[key] = _sf(raw, default_val)
        except Exception:
            out[key] = default_val
    return out


def infer_whale_regime(
    metrics: dict[str, Any] | None,
    *,
    wall_cancel_threshold: float | None = None,
    thresholds: dict[str, float] | None = None,
    db: Database | None = None,
) -> str:
    """Classify whale_regime with EXPLICIT priority order (Phase 9 Part A3):

      1) WALL_CANCELLATION  (spoof_like_score >= threshold; most specific)
      2) ACCUMULATION       (oi_change_5m >= +thr AND imbalance_5 >= +thr)
      3) DISTRIBUTION       (oi_change_5m <= -thr AND imbalance_5 <= -thr)
      4) LIQUIDITY_SWEEP    (|oi_change_1m| >= thr AND |imbalance_5| >= thr AND opposite signs)
      5) ABSORPTION         (|imbalance_5| >= thr AND |oi_change_1m| < thr)
      6) UNKNOWN            (fallback when none match)
    """
    if not isinstance(metrics, dict):
        return "UNKNOWN"
    explicit = metrics.get("whale_regime")
    if explicit and str(explicit).upper() in VALID_WHALE_REGIMES and str(explicit).upper() != "UNKNOWN":
        return str(explicit).upper()

    cfg = dict(load_whale_regime_thresholds(db))
    if thresholds:
        for k, v in thresholds.items():
            cfg[k] = _sf(v, cfg.get(k, 0.0))
    if wall_cancel_threshold is not None:
        cfg["whale_regime_wall_cancellation_spoof_threshold"] = float(wall_cancel_threshold)

    spoof_score = _sf(metrics.get("spoof_like_score"), -1.0)
    imb5 = _sf(metrics.get("imbalance_5"), 0.0)
    oi1 = _sf(metrics.get("oi_change_1m"), 0.0)
    oi5 = _sf(metrics.get("oi_change_5m"), 0.0)

    # Priority 1: WALL_CANCELLATION (most specific)
    if spoof_score >= cfg["whale_regime_wall_cancellation_spoof_threshold"]:
        return "WALL_CANCELLATION"
    # Priority 2: ACCUMULATION / DISTRIBUTION (5m OI + imbalance_5)
    if oi5 >= cfg["whale_regime_accumulation_oi5m"] and imb5 >= cfg["whale_regime_accumulation_imb5"]:
        return "ACCUMULATION"
    if oi5 <= cfg["whale_regime_distribution_oi5m"] and imb5 <= cfg["whale_regime_distribution_imb5"]:
        return "DISTRIBUTION"
    # Priority 3: LIQUIDITY_SWEEP (sharp 1m OI vs opposite heavy imbalance_5)
    if (
        abs(oi1) >= cfg["whale_regime_liquidity_sweep_oi1m_abs"]
        and abs(imb5) >= cfg["whale_regime_liquidity_sweep_imb5"]
        and (oi1 * imb5 < 0.0)
    ):
        return "LIQUIDITY_SWEEP"
    # Priority 4: ABSORPTION (heavy imbalance_5 with flat 1m OI)
    if (
        abs(imb5) >= cfg["whale_regime_absorption_imb5"]
        and abs(oi1) < cfg["whale_regime_absorption_oi1m_abs"]
    ):
        return "ABSORPTION"
    # Priority 5: UNKNOWN
    return "UNKNOWN"


def pattern_family_of(pattern_key: str) -> str:
    """Coarse pattern family identifier for retention grouping."""
    key = str(pattern_key or "UNKNOWN").strip().upper()
    if key.startswith("V2_"):
        return "V2_STRUCTURE"
    parts = key.split("_")
    if len(parts) >= 2 and parts[0].startswith("I5"):
        return f"{parts[0]}_{parts[1]}"
    return parts[0] if parts else "UNKNOWN"


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score confidence interval for a binomial win rate."""
    if n <= 0:
        return (0.0, 0.0)
    p = max(0.0, min(1.0, wins / n))
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def max_drawdown_pct(returns_pct: list[float]) -> float:
    """Cumulative additive drawdown in percentage points (non-negative)."""
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in returns_pct:
        equity += _sf(r)
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd
    return max_dd


def bootstrap_expectancy_and_dd(
    returns_pct: list[float],
    *,
    n_boot: int = 200,
    seed: int = 42,
) -> dict[str, float]:
    """Deterministic bootstrap summary for net expectancy and max drawdown."""
    n = len(returns_pct)
    if n == 0:
        return {
            "mean_expectancy": 0.0,
            "ci95_low": 0.0,
            "ci95_high": 0.0,
            "dd_p50": 0.0,
            "dd_p95": 0.0,
        }
    rng = random.Random(seed)
    means: list[float] = []
    dds: list[float] = []
    for _ in range(max(10, int(n_boot))):
        sample = [returns_pct[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
        dds.append(max_drawdown_pct(sample))
    means.sort()
    dds.sort()
    lo_i = max(0, int(0.025 * len(means)))
    hi_i = min(len(means) - 1, int(0.975 * len(means)))
    p50_i = min(len(dds) - 1, int(0.50 * len(dds)))
    p95_i = min(len(dds) - 1, int(0.95 * len(dds)))
    return {
        "mean_expectancy": sum(returns_pct) / n,
        "ci95_low": means[lo_i],
        "ci95_high": means[hi_i],
        "dd_p50": dds[p50_i],
        "dd_p95": dds[p95_i],
    }


def _structural_tokens(pattern_key: str) -> set[str]:
    return {tok for tok in str(pattern_key or "").upper().split("_") if tok}


def pattern_similarity(
    key_a: str,
    features_a: dict[str, Any],
    key_b: str,
    features_b: dict[str, Any],
    *,
    feature_scales: dict[str, float] | None = None,
    shrinkage: float = 0.10,
    numeric_weight: float = 0.65,
) -> dict[str, Any]:
    """Two-layer similarity: structural pattern tokens + regularized diagonal Mahalanobis.

    Shrinkage handles sparse order-flow features (e.g., wall_persistence is 0 in
    93.4% of extracted_l2 samples), preventing near-singular covariance issues.
    """
    toks_a = _structural_tokens(key_a)
    toks_b = _structural_tokens(key_b)
    if toks_a or toks_b:
        cat_sim = len(toks_a & toks_b) / max(1, len(toks_a | toks_b))
    else:
        cat_sim = 1.0

    scales = feature_scales or DEFAULT_FEATURE_SCALES
    keys = list(scales.keys())
    sq_sum = 0.0
    used = 0
    for k in keys:
        sd = max(1e-6, _sf(scales.get(k), 1.0))
        reg_sd = math.sqrt((1.0 - shrinkage) * sd * sd + shrinkage * max(sd * sd, 1e-4))
        diff = (_sf(features_a.get(k)) - _sf(features_b.get(k))) / reg_sd
        sq_sum += diff * diff
        used += 1
    maha_dist = math.sqrt(sq_sum / max(1, used))
    # Smooth exponential map: d=0 -> 1.0, d=1 -> ~0.37? Use gentler scale sqrt(2) so close points stay >=0.80.
    num_sim = math.exp(-0.5 * maha_dist)

    w_num = _clamp01(numeric_weight)
    overall = w_num * num_sim + (1.0 - w_num) * cat_sim
    if overall >= SIMILARITY_DIRECT:
        band = "DIRECT_MATCH"
    elif overall >= SIMILARITY_REVIEW:
        band = "SIMILAR_NEEDS_VALIDATION"
    else:
        band = "NOT_TRANSFERABLE"
    return {
        "similarity": round(overall, 6),
        "numeric_similarity": round(num_sim, 6),
        "categorical_similarity": round(cat_sim, 6),
        "mahalanobis_distance": round(maha_dist, 6),
        "band": band,
    }


def content_sha256(
    weights: dict[str, Any],
    training_state: dict[str, Any],
    params: dict[str, Any],
    market_regime: str,
    whale_regime: str,
    snapshot_type: str,
) -> str:
    payload = json.dumps(
        {
            "weights": weights,
            "training_state": training_state,
            "params": params,
            "market_regime": market_regime,
            "whale_regime": whale_regime,
            "snapshot_type": snapshot_type,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def evaluate_version_trigger(
    returns_pct: list[float],
    *,
    baseline_win_rate: float | None = None,
    expected_drawdown_pct: float | None = None,
    min_check_n: int = MIN_EVAL_N,
    min_confirm_n: int = MIN_VERSION_N,
    wr_drop_pp: float = 0.10,
    dd_mult: float = 1.5,
) -> dict[str, Any]:
    """Statistically evaluate whether a PROFIT or DECLINE snapshot is warranted.

    Never triggers on a single losing trade or merely reaching N trades.
    """
    n = len(returns_pct)
    if n < min_check_n:
        return {"trigger": None, "n": n, "reason": "INSUFFICIENT_SAMPLES"}
    wins = sum(1 for r in returns_pct if r > 0.0)
    wr = wins / n
    w_lo, w_hi = wilson_interval(wins, n)
    boot = bootstrap_expectancy_and_dd(returns_pct)
    mean_exp = boot["mean_expectancy"]
    dd = max_drawdown_pct(returns_pct)

    if n < min_confirm_n:
        return {
            "trigger": None,
            "n": n,
            "reason": "CHECK_WINDOW_ONLY_NOT_CONFIRMED",
            "win_rate": round(wr, 4),
            "expectancy": round(mean_exp, 5),
            "max_dd": round(dd, 5),
        }

    # Decline requires statistical combination — no single metric alone triggers.
    wr_drop = (baseline_win_rate - wr) if baseline_win_rate is not None else 0.0
    dd_excess = (
        expected_drawdown_pct is not None
        and expected_drawdown_pct > 0.0
        and dd > dd_mult * expected_drawdown_pct
    )
    neg_exp_confirmed = mean_exp < 0.0 and boot["ci95_high"] < 0.05
    if mean_exp < 0.0 and (wr_drop >= wr_drop_pp or dd_excess) and neg_exp_confirmed:
        return {
            "trigger": "DECLINE",
            "n": n,
            "reason": "CONFIRMED_STATISTICAL_DECLINE",
            "win_rate": round(wr, 4),
            "wilson_ci": [round(w_lo, 4), round(w_hi, 4)],
            "expectancy": round(mean_exp, 5),
            "bootstrap_ci": [round(boot["ci95_low"], 5), round(boot["ci95_high"], 5)],
            "max_dd": round(dd, 5),
            "wr_drop": round(wr_drop, 4),
            "dd_excess": bool(dd_excess),
        }

    # Profit snapshot requires positive expectancy AND non-trivial positive CI / win rate.
    if mean_exp > 0.0 and boot["ci95_low"] > 0.0 and wr >= 0.50:
        return {
            "trigger": "PROFIT",
            "n": n,
            "reason": "CONFIRMED_PROFITABILITY",
            "win_rate": round(wr, 4),
            "wilson_ci": [round(w_lo, 4), round(w_hi, 4)],
            "expectancy": round(mean_exp, 5),
            "bootstrap_ci": [round(boot["ci95_low"], 5), round(boot["ci95_high"], 5)],
            "max_dd": round(dd, 5),
        }

    return {
        "trigger": None,
        "n": n,
        "reason": "NO_MEANINGFUL_STATE_CHANGE",
        "win_rate": round(wr, 4),
        "expectancy": round(mean_exp, 5),
        "max_dd": round(dd, 5),
    }


class EvolutionaryPatternMemory:
    """Shadow-mode EPM repository backed by additive SQLite tables."""

    def __init__(self, db: Database, *, shadow_mode: bool = True) -> None:
        self.db = db
        self.shadow_mode = bool(shadow_mode)

    @staticmethod
    def _validate_project(project_id: str) -> None:
        if str(project_id or "") != PROJECT_ID:
            raise ValueError(
                f"Cross-project contamination blocked: expected '{PROJECT_ID}', got '{project_id}'"
            )

    def create_version_snapshot(
        self,
        *,
        pattern_key: str,
        brain_id: str,
        weights: dict[str, Any],
        training_state: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        market_regime: str = "UNKNOWN",
        whale_regime: str = "UNKNOWN",
        market_conditions: dict[str, Any] | None = None,
        oos_metrics: dict[str, Any] | None = None,
        snapshot_type: str = "BASELINE",
        trigger_reason: str = "",
        parent_version_id: str | None = None,
        source_exchange: str = "HYPERLIQUID",
        target_exchange: str = "BITUNIX",
        source_mode: str = "PAPER",
        feedback_owner: str | None = None,
        project_id: str = PROJECT_ID,
        set_active: bool = False,
        status: str = "UNVALIDATED",
        recommended_for_b4_review: bool = False,
        created_ts: float | None = None,
        content_sha256_override: str | None = None,
    ) -> dict[str, Any]:
        """Create an independent, immutable version snapshot (copy-on-fork + SHA-256 dedupe)."""
        self._validate_project(project_id)
        st_type = str(snapshot_type or "BASELINE").upper()
        if st_type not in VALID_SNAPSHOT_TYPES:
            raise ValueError(f"Invalid snapshot_type: {st_type}")
        ver_status = str(status or "UNVALIDATED").upper()
        if ver_status not in ("UNVALIDATED", "VALIDATED"):
            raise ValueError(f"Invalid version status: {ver_status}")
        # B3 invariant: UNVALIDATED snapshots are strictly inactive, unrecommended, with NULL oos_metrics.
        eff_active = bool(set_active) if ver_status == "VALIDATED" else False
        eff_rec = bool(recommended_for_b4_review) if ver_status == "VALIDATED" else False
        m_reg = normalize_market_regime(market_regime)
        w_reg = normalize_whale_regime(whale_regime)
        b_id = str(brain_id or "v1").lower()

        # Copy-on-fork guarantees parent and child can never mutate each other (Item 16).
        w_copy = copy.deepcopy(dict(weights or {}))
        ts_copy = copy.deepcopy(dict(training_state or {}))
        p_copy = copy.deepcopy(dict(params or {}))
        mc_copy = copy.deepcopy(dict(market_conditions or {}))
        oos_copy = copy.deepcopy(dict(oos_metrics)) if (ver_status == "VALIDATED" and oos_metrics is not None) else None

        digest = (
            str(content_sha256_override)
            if content_sha256_override
            else content_sha256(w_copy, ts_copy, p_copy, m_reg, w_reg, st_type)
        )
        existing = self.db.epm_list_versions(pattern_key=pattern_key)
        for ex in existing:
            if ex["content_sha256"] == digest:
                return {"created": False, "deduped": True, "version": ex}

        next_ver = max((int(v["pattern_version"]) for v in existing), default=0) + 1
        vid = f"epm-{pattern_key[:20]}-v{next_ver}-{uuid.uuid4().hex[:8]}"
        row = {
            "version_id": vid,
            "parent_version_id": parent_version_id,
            "pattern_id": str(pattern_key),
            "pattern_key": str(pattern_key),
            "pattern_family": pattern_family_of(pattern_key),
            "pattern_version": next_ver,
            "brain_id": b_id,
            "project_id": project_id,
            "source_exchange": str(source_exchange).upper(),
            "target_exchange": str(target_exchange).upper(),
            "source_mode": str(source_mode).upper(),
            "feedback_owner": str(feedback_owner or b_id),
            "schema_version": SCHEMA_VERSION,
            "snapshot_type": st_type,
            "market_regime": m_reg,
            "whale_regime": w_reg,
            "market_conditions": mc_copy,
            "weights": w_copy,
            "training_state": ts_copy,
            "params": p_copy,
            "oos_metrics": oos_copy,
            "trigger_reason": str(trigger_reason or ""),
            "content_sha256": digest,
            "status": ver_status,
            "recommended_for_b4_review": eff_rec,
            "is_active": False,
            "created_ts": float(time.time() if created_ts is None else created_ts),
        }
        inserted = self.db.epm_insert_version(row)
        if inserted and eff_active:
            self.db.epm_set_active_version(pattern_key, vid)
            row["is_active"] = True
        self.db.epm_log_event(
            "VERSION_CREATED" if inserted else "VERSION_DEDUPED",
            pattern_key=pattern_key,
            version_id=vid,
            details={"snapshot_type": st_type, "parent_version_id": parent_version_id, "sha256": digest},
            ts=row["created_ts"],
        )
        return {"created": inserted, "deduped": not inserted, "version": self.db.epm_get_version(vid) or row}

    def fork_version(
        self,
        parent_version_id: str,
        *,
        weights_override: dict[str, Any] | None = None,
        training_state_override: dict[str, Any] | None = None,
        params_override: dict[str, Any] | None = None,
        snapshot_type: str = "PROFIT",
        trigger_reason: str = "FORK",
        market_regime: str | None = None,
        whale_regime: str | None = None,
        oos_metrics: dict[str, Any] | None = None,
        set_active: bool = False,
    ) -> dict[str, Any]:
        """Fork an independent child version from an existing parent snapshot."""
        parent = self.db.epm_get_version(parent_version_id)
        if parent is None:
            raise KeyError(f"Parent version not found: {parent_version_id}")
        child_weights = copy.deepcopy(parent["weights"])
        if weights_override:
            child_weights.update(copy.deepcopy(weights_override))
        child_state = copy.deepcopy(parent["training_state"])
        if training_state_override:
            child_state.update(copy.deepcopy(training_state_override))
        child_params = copy.deepcopy(parent["params"])
        if params_override:
            child_params.update(copy.deepcopy(params_override))
        return self.create_version_snapshot(
            pattern_key=parent["pattern_key"],
            brain_id=parent["brain_id"],
            weights=child_weights,
            training_state=child_state,
            params=child_params,
            market_regime=market_regime or parent["market_regime"],
            whale_regime=whale_regime or parent["whale_regime"],
            market_conditions=parent["market_conditions"],
            oos_metrics=oos_metrics or {},
            snapshot_type=snapshot_type,
            trigger_reason=trigger_reason,
            parent_version_id=parent_version_id,
            source_exchange=parent["source_exchange"],
            target_exchange=parent["target_exchange"],
            source_mode=parent["source_mode"],
            feedback_owner=parent["feedback_owner"],
            project_id=parent["project_id"],
            set_active=set_active,
        )

    def record_outcome(self, outcome: dict[str, Any]) -> bool:
        """Append one fully-attributed, cost-adjusted outcome (rejects look-ahead & foreign projects)."""
        missing = [k for k in REQUIRED_OUTCOME_PROVENANCE if k not in outcome or outcome[k] is None]
        if missing:
            raise ValueError(f"Missing mandatory EPM provenance fields: {missing}")
        self._validate_project(str(outcome["project_id"]))
        # Open trades without realized outcome_ts >= entry_ts are disallowed.
        if float(outcome["outcome_ts"]) < float(outcome["entry_ts"]):
            raise ValueError("outcome_ts cannot precede entry_ts")
        row = {
            **outcome,
            "pattern_key": str(outcome.get("pattern_key") or outcome["pattern_id"]),
            "market_regime": normalize_market_regime(outcome.get("market_regime")),
            "whale_regime": normalize_whale_regime(outcome.get("whale_regime")),
            "schema_version": SCHEMA_VERSION,
        }
        return self.db.epm_insert_outcome(row)

    def current_gate_blocks_pattern(self, pattern_key: str) -> str | None:
        """Consult existing NEGATIVE_PATTERN_BLOCKED & manual block gates (EPM Item 11 — zero bypass)."""
        if hasattr(self.db, "pattern_entry_block_reason"):
            reason = self.db.pattern_entry_block_reason(pattern_key)
            if reason:
                return str(reason)
        if hasattr(self.db, "is_pattern_blocked") and self.db.is_pattern_blocked(pattern_key):
            return "PATTERN_BLOCKED"
        return None

    def rank_versions(
        self,
        pattern_key: str,
        *,
        market_regime: str = "UNKNOWN",
        whale_regime: str = "UNKNOWN",
        as_of_ts: float,
        current_features: dict[str, Any] | None = None,
        min_competition_n: int = MIN_COMPETITION_N,
    ) -> dict[str, Any]:
        """Shadow-mode version competition strictly using outcomes with outcome_ts < as_of_ts.

        NEVER authorizes live trading directly; enforces current gates & Phase 5 constants.
        """
        m_reg = normalize_market_regime(market_regime)
        w_reg = normalize_whale_regime(whale_regime)
        gate_block = self.current_gate_blocks_pattern(pattern_key)
        versions = self.db.epm_list_versions(pattern_key=pattern_key)

        # Phase 5 immutable LIVE thresholds (read-only)
        min_cell_n = int(self.db.get_setting("b4_live_min_cell_n", DEFAULT_SETTINGS.get("b4_live_min_cell_n", 30)) or 30)
        fee_mult_k = float(self.db.get_setting("b4_live_fee_mult_k", DEFAULT_SETTINGS.get("b4_live_fee_mult_k", 4.0)) or 4.0)
        min_wr = float(self.db.get_setting("b4_live_min_win_rate", DEFAULT_SETTINGS.get("b4_live_min_win_rate", 0.55)) or 0.55)
        fee_hurdle = fee_mult_k * ROUND_TRIP_FEE_PCT

        raw_candidates: list[dict[str, Any]] = []
        for v in versions:
            outs = self.db.epm_query_outcomes_before(
                pattern_key=pattern_key,
                pattern_version=v["version_id"],
                as_of_ts=as_of_ts,
            )
            rets = [float(o["net_return_pct"]) for o in outs]
            n = len(rets)
            wins = sum(1 for r in rets if r > 0.0)
            wr = (wins / n) if n else 0.0
            net_sum = sum(rets)
            mean_exp = (net_sum / n) if n else 0.0
            dd = max_drawdown_pct(rets)
            mean_sq = (sum((r - mean_exp) ** 2 for r in rets) / n) if n else 0.0
            stdev = math.sqrt(max(0.0, mean_sq))
            stability = 1.0 / (1.0 + stdev) if n else 0.0

            if current_features is not None and v["market_conditions"]:
                sim_info = pattern_similarity(
                    pattern_key, current_features, v["pattern_key"], v["market_conditions"]
                )
                cond_match = sim_info["similarity"]
            else:
                reg_hit = 1.0 if (m_reg != "UNKNOWN" and v["market_regime"] == m_reg) else 0.0
                wh_hit = 1.0 if (w_reg != "UNKNOWN" and v["whale_regime"] == w_reg) else 0.0
                cond_match = 0.6 * reg_hit + 0.4 * wh_hit

            reasons: list[str] = []
            ver_status = str(v.get("status") or "UNVALIDATED").upper()
            if ver_status != "VALIDATED":
                reasons.append("VERSION_STATUS_UNVALIDATED")
            if m_reg == "UNKNOWN":
                reasons.append("UNKNOWN_REGIME_ANALYSIS_ONLY")
            if gate_block:
                reasons.append(f"CURRENT_GATE_{gate_block}")
            if n < min_competition_n:
                reasons.append(f"BELOW_COMPETITION_N({n}<{min_competition_n})")
            if n < min_cell_n:
                reasons.append(f"BELOW_PHASE5_MIN_N({n}<{min_cell_n})")
            if wr < min_wr:
                reasons.append(f"BELOW_PHASE5_WIN_RATE({wr:.3f}<{min_wr:.2f})")
            if mean_exp < fee_hurdle:
                reasons.append(f"BELOW_PHASE5_FEE_HURDLE({mean_exp:.4f}<{fee_hurdle:.4f})")

            raw_candidates.append({
                "version_id": v["version_id"],
                "pattern_version": v["pattern_version"],
                "status": ver_status,
                "snapshot_type": v["snapshot_type"],
                "market_regime": v["market_regime"],
                "whale_regime": v["whale_regime"],
                "is_active": v["is_active"],
                "recommended_for_b4_review": bool(v.get("recommended_for_b4_review")) and len(reasons) == 0,
                "n": n,
                "win_rate": round(wr, 4),
                "net_return_sum": round(net_sum, 5),
                "net_expectancy": round(mean_exp, 5),
                "max_drawdown": round(dd, 5),
                "stability_raw": stability,
                "condition_match": round(cond_match, 4),
                "blocking_reasons": reasons,
                "proposal_eligible": len(reasons) == 0,
            })

        # Normalize R, E, S, D, C to [0, 1] across competing candidates
        def _norm(val: float, vals: list[float], invert: bool = False) -> float:
            if not vals:
                return 0.0
            lo, hi = min(vals), max(vals)
            if abs(hi - lo) < 1e-12:
                return 0.5
            x = (val - lo) / (hi - lo)
            return _clamp01(1.0 - x if invert else x)

        r_vals = [c["net_return_sum"] for c in raw_candidates]
        e_vals = [c["net_expectancy"] for c in raw_candidates]
        s_vals = [c["stability_raw"] for c in raw_candidates]
        d_vals = [c["max_drawdown"] for c in raw_candidates]
        w_r, w_e, w_s, w_d, w_c = COMPETITION_WEIGHTS
        for c in raw_candidates:
            rn = _norm(c["net_return_sum"], r_vals)
            en = _norm(c["net_expectancy"], e_vals)
            sn = _norm(c["stability_raw"], s_vals)
            dn = _norm(c["max_drawdown"], d_vals, invert=True)
            cn = _clamp01(c["condition_match"])
            c["score"] = round(w_r * rn + w_e * en + w_s * sn + w_d * dn + w_c * cn, 6)
            c.pop("stability_raw", None)

        # Deterministic tie-break: score DESC, DD ASC, consistency (win_rate) DESC, n DESC, match DESC
        raw_candidates.sort(
            key=lambda c: (
                -c["score"],
                c["max_drawdown"],
                -c["win_rate"],
                -c["n"],
                -c["condition_match"],
            )
        )
        recommended = next((c for c in raw_candidates if c["proposal_eligible"]), None)
        return {
            "shadow_mode": self.shadow_mode,
            "decision_authority": "PROPOSE_ONLY",
            "pattern_key": pattern_key,
            "market_regime": m_reg,
            "whale_regime": w_reg,
            "as_of_ts": float(as_of_ts),
            "current_gate_block": gate_block,
            "phase5_hurdle_pct": round(fee_hurdle, 5),
            "recommended_for_b4_review": recommended["version_id"] if recommended else None,
            "candidates": raw_candidates,
        }

    def rollback_to_version(
        self,
        pattern_key: str,
        target_version_id: str,
        *,
        migration_id: str,
        reason: str = "ROLLBACK",
    ) -> dict[str, Any]:
        """Restore a prior active version pointer WITHOUT deleting any experiences or outcomes."""
        target = self.db.epm_get_version(target_version_id)
        if target is None or target["pattern_key"] != pattern_key:
            raise ValueError(f"Version {target_version_id} not found for pattern {pattern_key}")
        self.db.epm_set_active_version(pattern_key, target_version_id)
        self.db.epm_log_event(
            "ROLLBACK",
            migration_id=migration_id,
            pattern_key=pattern_key,
            version_id=target_version_id,
            details={"reason": reason, "restored_pattern_version": target["pattern_version"]},
        )
        return {
            "pattern_key": pattern_key,
            "restored_version_id": target_version_id,
            "migration_id": migration_id,
            "weights": copy.deepcopy(target["weights"]),
            "training_state": copy.deepcopy(target["training_state"]),
            "params": copy.deepcopy(target["params"]),
        }

    def prune_old_versions(
        self,
        pattern_family: str,
        *,
        keep: int = MAX_SNAPSHOTS_PER_FAMILY,
    ) -> dict[str, Any]:
        """Retention helper: never deletes active versions or parents with children."""
        versions = self.db.epm_list_versions(pattern_family=pattern_family)
        if len(versions) <= keep:
            return {"pattern_family": pattern_family, "deleted": 0, "kept": len(versions)}
        parents_in_use = {v["parent_version_id"] for v in versions if v["parent_version_id"]}
        protected = {
            v["version_id"]
            for v in versions
            if v["is_active"] or v["version_id"] in parents_in_use
        }
        to_delete = [v["version_id"] for v in versions[:-keep] if v["version_id"] not in protected]
        if to_delete:
            with self.db._lock:
                placeholders = ",".join("?" for _ in to_delete)
                self.db._conn.execute(
                    f"DELETE FROM epm_versions WHERE version_id IN ({placeholders})",
                    to_delete,
                )
                self.db._conn.commit()
            self.db.epm_log_event(
                "RETENTION_PRUNE",
                details={"pattern_family": pattern_family, "deleted_count": len(to_delete), "keep": keep},
            )
        return {
            "pattern_family": pattern_family,
            "deleted": len(to_delete),
            "kept": len(versions) - len(to_delete),
            "protected": len(protected),
        }

    def light_failure_analysis(
        self,
        pattern_key: str,
        *,
        as_of_ts: float,
    ) -> dict[str, Any]:
        """Light-tier failure diagnostics strictly from past outcomes (outcome_ts < as_of_ts)."""
        outs = self.db.epm_query_outcomes_before(pattern_key=pattern_key, as_of_ts=as_of_ts)
        by_regime: dict[str, list[float]] = defaultdict(list)
        for o in outs:
            key = f"{o['market_regime']}|{o['whale_regime']}"
            by_regime[key].append(float(o["net_return_pct"]))
        summary = {}
        for k, vals in sorted(by_regime.items()):
            n = len(vals)
            wins = sum(1 for r in vals if r > 0.0)
            summary[k] = {
                "n": n,
                "win_rate": round(wins / n, 4),
                "net_expectancy": round(sum(vals) / n, 5),
                "max_drawdown": round(max_drawdown_pct(vals), 5),
            }
        all_rets = [float(o["net_return_pct"]) for o in outs]
        return {
            "pattern_key": pattern_key,
            "as_of_ts": float(as_of_ts),
            "total_n": len(all_rets),
            "overall_win_rate": round(sum(1 for r in all_rets if r > 0.0) / len(all_rets), 4) if all_rets else 0.0,
            "overall_expectancy": round(sum(all_rets) / len(all_rets), 5) if all_rets else 0.0,
            "overall_max_dd": round(max_drawdown_pct(all_rets), 5),
            "by_regime": summary,
        }

    # ------------------------------------------------------------------
    # Phase 8 Part B — Owner-approved resolutions (B1, B2, B3)
    # ------------------------------------------------------------------

    @staticmethod
    def v1_weights_checksum(weights: dict[str, Any], bias: float) -> str:
        """Canonical SHA-256 over weights + bias only (B1)."""
        payload = json.dumps(
            {"weights": weights or {}, "bias": float(bias or 0.0)},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def sync_v1_weights_on_startup(self, weights_key: str = "flow_brain_weights_300s") -> dict[str, Any]:
        """B1: detect external V1 weight changes (e.g., retrain_all_brains.py) at startup.

        Never requires retrain_all_brains.py to import or call EPM.
        """
        saved = self.db.get_setting(weights_key)
        if not isinstance(saved, dict) or not saved.get("weights"):
            return {"created": False, "reason": "NO_V1_WEIGHTS_IN_DB"}
        weights = dict(saved.get("weights") or {})
        bias = _sf(saved.get("bias"), 0.0)
        digest = self.v1_weights_checksum(weights, bias)
        pattern_key = "FLOW_BRAIN_V1_300S"
        existing = self.db.epm_list_versions(pattern_key=pattern_key)
        if any(v.get("content_sha256") == digest for v in existing):
            return {"created": False, "reason": "CHECKSUM_ALREADY_SNAPSHOT", "sha256": digest}
        parent_id = existing[-1]["version_id"] if existing else None
        res = self.create_version_snapshot(
            pattern_key=pattern_key,
            brain_id="v1",
            weights={**weights, "bias": bias},
            training_state={"updates": int(saved.get("updates") or 0), "weights_key": weights_key},
            params={"horizon_seconds": _sf(saved.get("horizon_seconds"), 300.0)},
            market_regime="UNKNOWN",
            whale_regime="UNKNOWN",
            snapshot_type="BASELINE",
            trigger_reason="STARTUP_WEIGHT_CHECKSUM_CHANGED",
            parent_version_id=parent_id,
            status="UNVALIDATED",
            set_active=False,
            recommended_for_b4_review=False,
            oos_metrics=None,
            content_sha256_override=digest,
        )
        return {
            "created": bool(res.get("created")),
            "version_id": res["version"]["version_id"],
            "sha256": digest,
            "status": "UNVALIDATED",
        }

    def rebuild_if_empty(self, weights_key: str = "flow_brain_weights_300s") -> dict[str, Any]:
        """B2: rebuild epm_outcomes from real closed trades/bx_trades & epm_versions from real current weights only."""
        rebuilt_outcomes = 0
        if self.db.epm_count_outcomes() == 0:
            try:
                with self.db._lock:
                    t_rows = self.db._conn.execute(
                        """SELECT id, ts, opened_at, closed_at, mode, brain_id, pattern_key,
                                  realized_pnl_pct, fees_final
                           FROM trades
                           WHERE status='CLOSED' AND realized_pnl_pct IS NOT NULL
                           ORDER BY closed_at ASC, id ASC"""
                    ).fetchall()
                for r in t_rows:
                    ct = _sf(r["closed_at"] or r["ts"], 0.0)
                    et = _sf(r["opened_at"] or ct, ct)
                    if ct <= 0 or ct < et:
                        et = ct
                    pk = str(r["pattern_key"] or "UNKNOWN")
                    bid = str(r["brain_id"] or "v1").lower()
                    net_pct = float(r["realized_pnl_pct"])
                    ok = self.record_outcome({
                        "brain_id": bid,
                        "project_id": PROJECT_ID,
                        "source_exchange": "HYPERLIQUID",
                        "target_exchange": "BITUNIX",
                        "source_mode": "LIVE" if str(r["mode"] or "").upper() == "LIVE" else "PAPER",
                        "signal_id": f"trades:{r['id']}",
                        "pattern_id": pk,
                        "pattern_key": pk,
                        "pattern_version": "legacy_pre_epm",
                        "parent_version_id": None,
                        "outcome_id": f"trades:{r['id']}",
                        "outcome_exchange": "BITUNIX",
                        "signal_ts": _sf(r["ts"], et),
                        "entry_ts": et,
                        "outcome_ts": ct,
                        "as_of_ts": ct,
                        "market_regime": "UNKNOWN",
                        "whale_regime": "UNKNOWN",
                        "fees_pct": _sf(r["fees_final"], 0.0),
                        "net_return_pct": net_pct,
                        "feedback_owner": bid,
                    })
                    if ok:
                        rebuilt_outcomes += 1
            except Exception:
                pass
            try:
                for t in self.db.bx_get_all_trades(status="CLOSED"):
                    net_pct = t.get("net_pnl_pct")
                    if net_pct is None:
                        margin = _sf(t.get("position_usdt"), 0.0)
                        lev = _sf(t.get("leverage"), 1.0)
                        pnl = t.get("net_pnl")
                        if pnl is not None and margin * lev > 0:
                            net_pct = float(pnl) / (margin * lev) * 100.0
                    if net_pct is None:
                        continue
                    ct = _sf(t.get("exit_ts") or t.get("closed_at") or t.get("created_ts"), 0.0)
                    et = _sf(t.get("entry_ts") or ct, ct)
                    if ct <= 0 or ct < et:
                        et = ct
                    pk = str(t.get("pattern_key") or "UNKNOWN")
                    bid = str(t.get("brain_id") or "v1").lower()
                    ok = self.record_outcome({
                        "brain_id": bid,
                        "project_id": PROJECT_ID,
                        "source_exchange": "HYPERLIQUID",
                        "target_exchange": "BITUNIX",
                        "source_mode": "PAPER",
                        "signal_id": str(t.get("signal_id") or f"bx_trades:{t.get('id')}"),
                        "pattern_id": pk,
                        "pattern_key": pk,
                        "pattern_version": "legacy_pre_epm",
                        "parent_version_id": None,
                        "outcome_id": f"bx_trades:{t.get('id')}",
                        "outcome_exchange": "BITUNIX",
                        "signal_ts": et,
                        "entry_ts": et,
                        "outcome_ts": ct,
                        "as_of_ts": ct,
                        "market_regime": "UNKNOWN",
                        "whale_regime": "UNKNOWN",
                        "fees_pct": _sf(t.get("fee_pct"), 0.0),
                        "slippage_pct": _sf(t.get("slippage_pct"), 0.0),
                        "net_return_pct": float(net_pct),
                        "feedback_owner": bid,
                    })
                    if ok:
                        rebuilt_outcomes += 1
            except Exception:
                pass

        # epm_versions: ONLY from real current flow_brain_weights_300s (never fabricate historical snapshots)
        version_result: dict[str, Any] = {"created": False, "reason": "SKIPPED_NON_EMPTY"}
        if self.db.epm_count_versions() == 0:
            version_result = self.sync_v1_weights_on_startup(weights_key=weights_key)

        return {
            "outcomes_rebuilt": rebuilt_outcomes,
            "version_sync": version_result,
        }

    def validate_version_from_outcomes(
        self,
        pattern_key: str,
        version_id: str,
        *,
        as_of_ts: float,
    ) -> dict[str, Any]:
        """B3: transition UNVALIDATED -> VALIDATED strictly via Phase 5 evidence & trigger check."""
        ver = self.db.epm_get_version(version_id)
        if ver is None or ver["pattern_key"] != pattern_key:
            return {"validated": False, "reason": "VERSION_NOT_FOUND"}
        outs = self.db.epm_query_outcomes_before(
            pattern_key=pattern_key, pattern_version=version_id, as_of_ts=as_of_ts
        )
        rets = [float(o["net_return_pct"]) for o in outs]
        n = len(rets)
        wins = sum(1 for r in rets if r > 0.0)
        wr = (wins / n) if n else 0.0
        mean_net = (sum(rets) / n) if n else 0.0

        min_n = int(self.db.get_setting("b4_live_min_cell_n", DEFAULT_SETTINGS.get("b4_live_min_cell_n", 30)) or 30)
        fee_k = float(self.db.get_setting("b4_live_fee_mult_k", DEFAULT_SETTINGS.get("b4_live_fee_mult_k", 4.0)) or 4.0)
        min_wr = float(self.db.get_setting("b4_live_min_win_rate", DEFAULT_SETTINGS.get("b4_live_min_win_rate", 0.55)) or 0.55)
        hurdle = fee_k * ROUND_TRIP_FEE_PCT

        gate_block = self.current_gate_blocks_pattern(pattern_key)
        if gate_block:
            return {"validated": False, "reason": f"CURRENT_GATE_{gate_block}"}
        if n < min_n or wr < min_wr or mean_net <= hurdle:
            return {
                "validated": False,
                "reason": "PHASE5_EVIDENCE_NOT_MET",
                "n": n,
                "win_rate": round(wr, 4),
                "net_return_mean": round(mean_net, 5),
                "hurdle": round(hurdle, 5),
            }
        trig = evaluate_version_trigger(rets, min_check_n=min_n, min_confirm_n=min_n)
        if trig.get("trigger") != "PROFIT":
            return {"validated": False, "reason": trig.get("reason") or "TRIGGER_NOT_PROFIT"}

        oos_metrics = {
            "n": n,
            "win_rate": round(wr, 4),
            "net_return_mean": round(mean_net, 5),
            "max_drawdown": round(max_drawdown_pct(rets), 5),
            "hurdle_pct": round(hurdle, 5),
            "validated_as_of_ts": float(as_of_ts),
        }
        self.db.epm_update_version_status(
            pattern_key,
            version_id,
            status="VALIDATED",
            recommended_for_b4_review=True,
            is_active=True,
            oos_metrics=oos_metrics,
        )
        self.db.epm_log_event(
            "VERSION_VALIDATED",
            pattern_key=pattern_key,
            version_id=version_id,
            details=oos_metrics,
            ts=float(as_of_ts),
        )
        return {"validated": True, "status": "VALIDATED", "oos_metrics": oos_metrics}
