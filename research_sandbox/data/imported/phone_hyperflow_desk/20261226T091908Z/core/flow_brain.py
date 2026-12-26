"""Pure-Python online logistic regression over live order-flow features."""
from __future__ import annotations

import math
import time
from typing import Any

from .db import Database
from .mode_gates import evaluate_gate
from .settings import DEFAULT_SETTINGS, pattern_blocklist_matches, symbol_rule_for

BIAS_LIMIT = 0.35
WEIGHT_DECAY = 0.9995
FEATURE_ACTIVE_EPSILON = 1e-9
FEATURE_WEIGHT_HISTORY_INTERVAL = 250
FEATURE_WEIGHT_HISTORY_LIMIT = 40

FEATURES = (
    "imbalance_5",
    "imbalance_20",
    "wall_imbalance",
    "wall_persistence",
    "funding_scaled",
    "oi_1m_scaled",
    "oi_5m_scaled",
    "spoof_trap",
    "stop_hunt",
)

# Risk flags remain available to the guard/penalty logic and audit feature
# vectors, but they are never inputs to the directional logistic regression.
RISK_FEATURES = ("spoof_trap", "stop_hunt")
TRAINABLE_FEATURES = tuple(name for name in FEATURES if name not in RISK_FEATURES)
MIN_WALL_AGE_SECONDS = 6.0


def _clip(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _has_derivatives_context(snapshot: dict[str, Any]) -> bool:
    """Trading requires valid funding and open-interest values from this tick."""
    if snapshot.get("derivatives_context_available") is False:
        return False
    for name in ("funding_rate", "open_interest"):
        value = snapshot.get(name)
        if value is None or isinstance(value, bool):
            return False
        try:
            if not math.isfinite(float(value)):
                return False
        except (TypeError, ValueError, OverflowError):
            return False
    return True


def _has_risk_flag(snapshot: dict[str, Any], name: str) -> bool:
    flags = snapshot.get("risk_flags") or []
    if isinstance(flags, str):
        flag_names = {flags.upper()}
    elif isinstance(flags, (list, tuple, set)):
        flag_names = {str(flag).upper() for flag in flags}
    else:
        flag_names = set()
    if name in flag_names:
        return True
    if name == "SPOOF_TRAP":
        events = snapshot.get("wall_events") or []
        return isinstance(events, list) and any(
            isinstance(event, dict) and str(event.get("status", "")).upper() == name
            for event in events
        )
    return False


def spoof_trap_sides(snapshot: dict[str, Any]) -> set[str]:
    """Return spoofed book sides, failing closed when any event lacks direction."""
    sides: set[str] = set()
    explicit = snapshot.get("spoof_trap_sides")
    if isinstance(explicit, (list, tuple, set)):
        sides.update(str(side).upper() for side in explicit)
        sides.intersection_update({"BID", "ASK"})

    events = snapshot.get("wall_events") or []
    spoof_event_found = False
    unknown_side = False
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, dict) or str(event.get("status", "")).upper() != "SPOOF_TRAP":
                continue
            spoof_event_found = True
            event_side = str(event.get("side", "")).upper()
            if event_side in {"BID", "ASK"}:
                sides.add(event_side)
            else:
                unknown_side = True
    if unknown_side:
        return {"BID", "ASK"}
    if sides:
        return sides

    flags = snapshot.get("risk_flags") or []
    if isinstance(flags, str):
        has_spoof_flag = flags.upper() == "SPOOF_TRAP"
    elif isinstance(flags, (list, tuple, set)):
        has_spoof_flag = "SPOOF_TRAP" in {str(flag).upper() for flag in flags}
    else:
        has_spoof_flag = False
    if spoof_event_found or has_spoof_flag:
        return {"BID", "ASK"}
    return set()


def spoof_trap_blocks_side(snapshot: dict[str, Any], side: str) -> bool:
    """Only block entries trading into the side of a short-lived fake wall."""
    normalized_side = str(side).upper()
    spoof_sides = spoof_trap_sides(snapshot)
    if normalized_side == "LONG":
        return "BID" in spoof_sides
    if normalized_side == "SHORT":
        return "ASK" in spoof_sides
    return False


def spoof_trap_event_count(snapshot: dict[str, Any], window_seconds: float = 60.0) -> int:
    """SPOOF_TRAP wall events inside the trailing window.

    Events without a parseable ``event_ts`` count as in-window (fail closed);
    WallTracker events always carry one and are already 60s-windowed.
    """
    events = snapshot.get("wall_events") or []
    if not isinstance(events, list):
        return 0
    now = _safe_float(snapshot.get("ts"), time.time())
    if now <= 0:
        now = time.time()
    window = max(0.0, float(window_seconds))
    count = 0
    for event in events:
        if not isinstance(event, dict) or str(event.get("status", "")).upper() != "SPOOF_TRAP":
            continue
        event_ts = event.get("event_ts")
        try:
            stamp = float(event_ts) if event_ts is not None else None
        except (TypeError, ValueError, OverflowError):
            stamp = None
        if stamp is None or stamp >= now - window:
            count += 1
    return count


def extract_features(
    snapshot: dict[str, Any],
    wall_min_age_sec: float = MIN_WALL_AGE_SECONDS,
) -> dict[str, float]:
    """Build a fixed, bounded feature vector from book/whale/derivatives data.

    بخش‌ها (sections):
    1) وزن‌دهی دیوارها (wall weighting) — فقط دیوارهای «پایدار» (سن >= آستانه)
       وارد فیچر می‌شوند؛ آستانه از تنظیم wall_min_age_sec می‌آید.
    2) فیچرهای جریان/نهنگ/OI (flow/whale/OI features).
    3) فیچرهای ریسک (spoof/stop_hunt) — هرگز آموزش داده نمی‌شوند.
    """
    walls = snapshot.get("walls") or []
    bid_weight = 0.0
    ask_weight = 0.0
    persistence_weight = 0.0
    total_weight = 0.0
    for wall in walls:
        if not isinstance(wall, dict):
            continue
        size = max(0.0, _safe_float(wall.get("size")))
        age = max(0.0, _safe_float(wall.get("age_seconds")))
        # Unconfirmed WATCH walls are excluded until they persist long enough
        # (تنظیم‌پذیر: wall_min_age_sec، پیش‌فرض ۶ ثانیه).
        if age < wall_min_age_sec:
            continue
        durable_weight = min(1.0, 0.25 + age / 16.0)
        weight = size * durable_weight
        total_weight += weight
        persistence_weight += weight * min(1.0, age / 30.0)
        side = str(wall.get("side", "")).upper()
        if side == "BID":
            bid_weight += weight
        elif side == "ASK":
            ask_weight += weight
    wall_total = bid_weight + ask_weight
    wall_imbalance = (bid_weight - ask_weight) / wall_total if wall_total else 0.0
    wall_persistence = persistence_weight / total_weight if total_weight else 0.0

    funding = _safe_float(snapshot.get("funding_rate"))
    oi_1m = _safe_float(snapshot.get("oi_change_1m"))
    oi_5m = _safe_float(snapshot.get("oi_change_5m"))
    return {
        "imbalance_5": _clip(_safe_float(snapshot.get("imbalance_5"))),
        "imbalance_20": _clip(_safe_float(snapshot.get("imbalance_20"))),
        "wall_imbalance": _clip(wall_imbalance),
        "wall_persistence": _clip(wall_persistence, 0.0, 1.0),
        # Funding arrives as a fraction (0.0001 means 0.01%). OI changes are %.
        "funding_scaled": _clip(funding * 1000.0),
        "oi_1m_scaled": _clip(oi_1m / 2.0),
        "oi_5m_scaled": _clip(oi_5m / 5.0),
        "spoof_trap": 1.0 if _has_risk_flag(snapshot, "SPOOF_TRAP") else 0.0,
        "stop_hunt": 1.0 if _has_risk_flag(snapshot, "STOP_HUNT") else 0.0,
    }


def pattern_key(features: dict[str, float]) -> str:
    """Coarse, stable signature used for pattern statistics and blocking."""
    def sign_bucket(value: float, edge: float = 0.15) -> str:
        return "+" if value >= edge else "-" if value <= -edge else "0"

    i5 = sign_bucket(_safe_float(features.get("imbalance_5")))
    i20 = sign_bucket(_safe_float(features.get("imbalance_20")))
    wall = sign_bucket(_safe_float(features.get("wall_imbalance")), 0.20)
    funding = sign_bucket(_safe_float(features.get("funding_scaled")), 0.10)
    oi = sign_bucket(_safe_float(features.get("oi_1m_scaled")), 0.10)
    persistence = "P" if _safe_float(features.get("wall_persistence")) >= 0.35 else "N"
    key = f"I5{i5}_I20{i20}_W{wall}{persistence}_F{funding}_OI{oi}"
    risk_tags = []
    if _safe_float(features.get("spoof_trap")) >= 0.5:
        risk_tags.append("ST")
    if _safe_float(features.get("stop_hunt")) >= 0.5:
        risk_tags.append("SH")
    return f"{key}_{'_'.join(risk_tags)}" if risk_tags else key


class FlowBrain:
    """Online logistic regression predicting the next-horizon price direction.

    A sample is only labelled once its configured horizon has elapsed and a
    real later market tick exists. Small, nearly flat moves are resolved but
    excluded from training. Weights are persisted in SQLite settings, so the
    model survives a restart without numpy/scikit-learn or model downloads.
    """

    def __init__(
        self,
        db: Database,
        horizon_seconds: float = 300.0,
        sample_interval: float = 8.0,
        learning_rate: float | None = None,
        l2: float = 0.0005,
        label_threshold: float = 0.00015,
    ) -> None:
        self.db = db
        self.horizon_seconds = max(0.0, float(horizon_seconds))
        self.sample_interval = max(0.0, float(sample_interval))
        if learning_rate is None:
            cfg_lr = db.get_setting("flow_brain_lr", DEFAULT_SETTINGS.get("flow_brain_lr", 0.02))
            self.learning_rate = float(cfg_lr if cfg_lr is not None else 0.02)
        else:
            self.learning_rate = float(learning_rate)
        self.l2 = float(l2)
        self.label_threshold = max(0.0, float(label_threshold))
        self.bias_limit = BIAS_LIMIT
        self.weight_decay = WEIGHT_DECAY
        horizon_key = format(self.horizon_seconds, ".12g")
        self.weights_key = f"flow_brain_weights_{horizon_key}s"
        legacy_weights_key: str | None = None
        saved = db.get_setting(self.weights_key)
        if saved is None and self.horizon_seconds == 60.0:
            # Read the pre-versioned model only for its original 60s horizon.
            legacy_weights_key = "flow_brain_weights"
            saved = db.get_setting(legacy_weights_key, {}) or {}
        if isinstance(saved, dict):
            try:
                saved_horizon = float(saved.get("horizon_seconds", self.horizon_seconds))
            except (TypeError, ValueError, OverflowError):
                saved_horizon = -1.0
            if saved_horizon != self.horizon_seconds:
                saved = {}
                legacy_weights_key = None
        else:
            saved = {}
            legacy_weights_key = None
        saved_weights = saved.get("weights", {})
        self.weights = {name: _safe_float(saved_weights.get(name)) for name in FEATURES}
        legacy_risk_weights_changed = any(
            self.weights[name] != 0.0 for name in RISK_FEATURES
        )
        for name in RISK_FEATURES:
            self.weights[name] = 0.0
        saved_bias = _safe_float(saved.get("bias"))
        self.bias = _clip(saved_bias, -self.bias_limit, self.bias_limit)
        self.update_count = int(saved.get("updates", 0))
        self.last_resolutions: list[dict[str, Any]] = []
        if (
            self.bias != saved_bias
            or legacy_risk_weights_changed
            or legacy_weights_key is not None
        ):
            # Clamp and migrate legacy saved models immediately, not only after
            # their next training update. Old risk-feature weights are zeroed.
            self._save()
            if legacy_weights_key is not None:
                legacy_clean = dict(saved)
                legacy_clean_weights = dict(saved_weights)
                for name in RISK_FEATURES:
                    legacy_clean_weights[name] = 0.0
                legacy_clean["weights"] = legacy_clean_weights
                db.set_setting(legacy_weights_key, legacy_clean)
        self.db.initialize_feature_observability(
            TRAINABLE_FEATURES, active_epsilon=FEATURE_ACTIVE_EPSILON
        )
        # Preserve a starting checkpoint (or current persisted model baseline)
        # before recording the regular every-250-update history.
        self.db.append_feature_weight_history(
            {name: self.weights[name] for name in TRAINABLE_FEATURES},
            self.update_count,
            max_points=FEATURE_WEIGHT_HISTORY_LIMIT,
            only_if_empty=True,
        )

    @staticmethod
    def _sigmoid(value: float) -> float:
        value = max(-30.0, min(30.0, value))
        return 1.0 / (1.0 + math.exp(-value))

    def predict_features(self, features: dict[str, float]) -> float:
        self.bias = _clip(_safe_float(self.bias), -self.bias_limit, self.bias_limit)
        for name in RISK_FEATURES:
            self.weights[name] = 0.0
        z = self.bias
        for name in TRAINABLE_FEATURES:
            z += self.weights[name] * _safe_float(features.get(name))
        return self._sigmoid(z)

    def predict(self, snapshot: dict[str, Any], mode: str = "LIVE") -> dict[str, Any]:
        # === PREDICTION / پیش‌بینی مغز اول ===
        # مراحل: (۱) فیچرها ← (۲) احتمال خام مدل ← (۳) جریمه تله اسپوف هم‌جهت
        # ← (۴) گیت‌های مود-محور (PAPER: برچسب فقط؛ LIVE: مسدودسازی کامل) ← خروجی سیگنال.
        norm_mode = str(mode or "LIVE").upper()
        wall_min_age = _safe_float(
            self.db.get_setting("wall_min_age_sec", MIN_WALL_AGE_SECONDS),
            MIN_WALL_AGE_SECONDS,
        )
        features = extract_features(snapshot, wall_min_age_sec=wall_min_age)
        raw_probability = self.predict_features(features)
        raw_score = (raw_probability - 0.5) * 2.0
        spoof_sides = spoof_trap_sides(snapshot)
        raw_direction = "LONG" if raw_score > 0 else "SHORT" if raw_score < 0 else "NEUTRAL"
        spoof_matches_direction = (
            (raw_direction == "LONG" and "BID" in spoof_sides)
            or (raw_direction == "SHORT" and "ASK" in spoof_sides)
        )
        # جریمه تله اسپوف هم‌جهت — از تنظیم spoof_score_penalty (پیش‌فرض 0.20).
        spoof_penalty = _safe_float(
            self.db.get_setting("spoof_score_penalty", 0.20), 0.20
        )
        score_penalty = max(0.0, min(0.5, spoof_penalty)) if spoof_matches_direction else 0.0
        if score_penalty and raw_score:
            score = math.copysign(max(0.0, abs(raw_score) - score_penalty), raw_score)
        else:
            score = raw_score
        probability = 0.5 + score / 2.0
        configured_threshold = self.db.get_setting(
            "min_signal_confidence_pct", DEFAULT_SETTINGS["min_signal_confidence_pct"]
        )
        if isinstance(configured_threshold, bool):
            configured_threshold = DEFAULT_SETTINGS["min_signal_confidence_pct"]
        live_threshold_pct = _safe_float(
            configured_threshold, float(DEFAULT_SETTINGS["min_signal_confidence_pct"])
        )
        if not 50.0 <= live_threshold_pct <= 99.0:
            live_threshold_pct = float(DEFAULT_SETTINGS["min_signal_confidence_pct"])
        symbol = str(snapshot.get("symbol", "")).upper()
        symbol_rules = symbol_rule_for(self.db.get_setting("symbol_rules", {}), symbol)
        symbol_threshold = symbol_rules.get("min_signal_confidence_pct")
        if symbol_threshold is not None:
            live_threshold_pct = _safe_float(symbol_threshold, live_threshold_pct)
        if features["spoof_trap"] >= 0.5:
            boost = _safe_float(
                self.db.get_setting(
                    "spoof_trap_confidence_boost_pct",
                    DEFAULT_SETTINGS["spoof_trap_confidence_boost_pct"],
                ),
                float(DEFAULT_SETTINGS["spoof_trap_confidence_boost_pct"]),
            )
            live_threshold_pct = min(99.0, live_threshold_pct + max(0.0, boost))
        paper_threshold_pct = _safe_float(
            self.db.get_setting(
                "paper_min_signal_confidence_pct",
                DEFAULT_SETTINGS.get("paper_min_signal_confidence_pct", 45.0),
            ),
            45.0,
        )
        paper_threshold_pct = max(0.0, min(99.0, paper_threshold_pct))
        raw_confidence = max(probability, 1.0 - probability)
        confidence_threshold_pct = paper_threshold_pct if norm_mode == "PAPER" else live_threshold_pct
        confidence_threshold = confidence_threshold_pct / 100.0
        if norm_mode == "PAPER":
            # In PAPER free-learning, observe weak directional edges down to paper_threshold_pct
            # (still requiring a non-trivial move off exact 0.50 so pure zero/tied ticks stay NEUTRAL).
            eff_edge = max(0.51, confidence_threshold) if confidence_threshold <= 0.50 else confidence_threshold
            if probability >= eff_edge:
                side = "LONG"
            elif probability <= 1.0 - eff_edge:
                side = "SHORT"
            else:
                side = "NEUTRAL"
        else:
            side = (
                "LONG" if probability >= confidence_threshold
                else "SHORT" if probability <= 1.0 - confidence_threshold
                else "NEUTRAL"
            )
        conf_live_gate = evaluate_gate(
            "MIN_SIGNAL_CONFIDENCE",
            raw_confidence * 100.0 < live_threshold_pct,
            {
                "raw_confidence": round(raw_confidence, 4),
                "min_confidence_live_pct": live_threshold_pct,
                "min_confidence_for_paper_pct": paper_threshold_pct,
            },
            mode=norm_mode,
        )
        gate_tags: dict[str, Any] = {
            **conf_live_gate["tags"],
            "raw_confidence": round(raw_confidence, 4),
            "min_confidence_for_paper": round(paper_threshold_pct / 100.0, 4),
            "would_be_blocked_by_conf": bool(raw_confidence * 100.0 < live_threshold_pct),
            "mode": norm_mode,
        }
        risk_flags = [
            name for name, active in (
                ("SPOOF_TRAP", features["spoof_trap"] >= 0.5),
                ("STOP_HUNT", features["stop_hunt"] >= 0.5),
            ) if active
        ]
        # Safety gates: ALWAYS enforced in both PAPER and LIVE.
        spoof_blocked = (
            (side == "LONG" and "BID" in spoof_sides)
            or (side == "SHORT" and "ASK" in spoof_sides)
        )
        block_reason = (
            "STOP_HUNT" if "STOP_HUNT" in risk_flags
            else "SPOOF_TRAP" if spoof_blocked
            else None
        )
        if block_reason is None and not _has_derivatives_context(snapshot):
            block_reason = "DERIVATIVES_DATA_MISSING"
        # Strategy gate: ORDERBOOK_ALIGNMENT (PAPER: tag-only, LIVE: enforce at ±0.10)
        ob_thr = _safe_float(
            self.db.get_setting(
                "orderbook_alignment_threshold_live",
                DEFAULT_SETTINGS.get("orderbook_alignment_threshold_live", 0.10),
            ),
            0.10,
        )
        ob_failed = (
            (side == "LONG" and not (features["imbalance_5"] > ob_thr or features["imbalance_20"] > ob_thr))
            or (side == "SHORT" and not (features["imbalance_5"] < -ob_thr or features["imbalance_20"] < -ob_thr))
        )
        ob_res = evaluate_gate(
            "ORDERBOOK_ALIGNMENT",
            ob_failed and side in {"LONG", "SHORT"},
            {"imbalance_5": features["imbalance_5"], "imbalance_20": features["imbalance_20"], "threshold": ob_thr, "side": side},
            mode=norm_mode,
        )
        gate_tags.update(ob_res["tags"])
        if block_reason is None and not ob_res["allowed"]:
            block_reason = ob_res["reason"]
        # Strategy gate: NEGATIVE_PATTERN_BLOCKED (PAPER: tag-only, LIVE: enforce)
        pkey = pattern_key(features)
        neg_reason = self.db.pattern_entry_block_reason(pkey) if side in {"LONG", "SHORT"} else None
        neg_res = evaluate_gate(
            "NEGATIVE_PATTERN_BLOCKED",
            neg_reason is not None,
            {"pattern_key": pkey, "blocked": neg_reason is not None},
            mode=norm_mode,
        )
        gate_tags.update(neg_res["tags"])
        if block_reason is None and not neg_res["allowed"]:
            block_reason = neg_res["reason"]
        # Strategy gate: PATTERN_BLOCKLIST_BLOCKED (PAPER: tag-only, LIVE: enforce)
        bl_hit = side in {"LONG", "SHORT"} and pattern_blocklist_matches(
            self.db.get_setting("pattern_blocklist", ""), pkey
        )
        bl_res = evaluate_gate(
            "PATTERN_BLOCKLIST_BLOCKED", bl_hit, {"pattern_key": pkey}, mode=norm_mode
        )
        gate_tags.update(bl_res["tags"])
        if block_reason is None and not bl_res["allowed"]:
            block_reason = bl_res["reason"]
        # Strategy gate: SYMBOL_PATTERN_RULE (PAPER: tag-only, LIVE: enforce)
        allow = [str(entry) for entry in (symbol_rules.get("pattern_allow") or [])]
        deny = [str(entry) for entry in (symbol_rules.get("pattern_deny") or [])]
        sym_rule_hit = False
        sym_rule_name = None
        if side in {"LONG", "SHORT"}:
            for prefix in deny:
                if pkey.startswith(prefix):
                    sym_rule_hit, sym_rule_name = True, f"{symbol}_deny_{prefix}"
                    break
            if not sym_rule_hit and allow and not any(pkey.startswith(prefix) for prefix in allow):
                sym_rule_hit, sym_rule_name = True, f"{symbol}_allow_{','.join(allow)}"
            if symbol_threshold is not None and raw_confidence * 100.0 < _safe_float(symbol_threshold, 0.0):
                gate_tags["would_be_blocked_by_symbol_conf_rule"] = f"{symbol}_min_conf_{symbol_threshold}"
        sr_res = evaluate_gate(
            "SYMBOL_PATTERN_RULE",
            sym_rule_hit,
            {"symbol": symbol, "pattern_key": pkey, "applied_rule": sym_rule_name},
            mode=norm_mode,
        )
        gate_tags.update(sr_res["tags"])
        if block_reason is None and not sr_res["allowed"]:
            block_reason = sr_res["reason"]
        # Safety gate: SPOOF_TRAP_FLOOD (ALWAYS enforced)
        if block_reason is None and side in {"LONG", "SHORT"}:
            flood_count = int(_safe_float(
                self.db.get_setting(
                    "spoof_trap_event_block_count",
                    DEFAULT_SETTINGS["spoof_trap_event_block_count"],
                ),
                float(DEFAULT_SETTINGS["spoof_trap_event_block_count"]),
            ))
            if flood_count > 0:
                window_seconds = _safe_float(
                    self.db.get_setting(
                        "spoof_trap_event_window_sec",
                        DEFAULT_SETTINGS["spoof_trap_event_window_sec"],
                    ),
                    float(DEFAULT_SETTINGS["spoof_trap_event_window_sec"]),
                )
                if spoof_trap_event_count(snapshot, window_seconds) >= flood_count:
                    block_reason = "SPOOF_TRAP_FLOOD"
        # Strategy gate: PATTERN_RECENT_WIN_RATE (PAPER: tag-only, LIVE: enforce)
        wr_hit = False
        wr_val = None
        wr_samples = 0
        if side in {"LONG", "SHORT"}:
            rolling_floor = _safe_float(
                self.db.get_setting(
                    "min_pattern_recent_win_rate_pct",
                    DEFAULT_SETTINGS["min_pattern_recent_win_rate_pct"],
                ),
                float(DEFAULT_SETTINGS["min_pattern_recent_win_rate_pct"]),
            )
            rolling_window = int(_safe_float(
                self.db.get_setting(
                    "pattern_recent_window", DEFAULT_SETTINGS["pattern_recent_window"]
                ),
                float(DEFAULT_SETTINGS["pattern_recent_window"]),
            ))
            if rolling_floor > 0 and rolling_window > 0:
                wr_val, wr_samples = self.db.pattern_recent_win_rate(pkey, rolling_window)
                if wr_val is not None and wr_val < rolling_floor:
                    wr_hit = True
        wr_res = evaluate_gate(
            "PATTERN_RECENT_WIN_RATE",
            wr_hit,
            {"pattern_key": pkey, "recent_win_rate": wr_val, "samples": wr_samples},
            mode=norm_mode,
        )
        gate_tags.update(wr_res["tags"])
        if block_reason is None and not wr_res["allowed"]:
            block_reason = wr_res["reason"]
        return {
            "prob_up": probability,
            "raw_prob_up": raw_probability,
            "score": score,
            "score_penalty": -score_penalty,
            "confidence": raw_confidence,
            "min_signal_confidence_pct": confidence_threshold_pct,
            "live_min_signal_confidence_pct": live_threshold_pct,
            "gate_tags": gate_tags,
            "spoof_trap_sides": sorted(spoof_sides),
            "side": side,
            "pattern_key": pkey,
            "features": features,
            "risk_flags": risk_flags,
            "entry_blocked": block_reason is not None,
            "block_reason": block_reason,
            "trained_samples": self.update_count,
            "horizon_seconds": self.horizon_seconds,
        }

    def train_one(self, features: dict[str, float], label: int) -> float:
        """Apply one SGD update and return the pre-update probability."""
        if label not in (0, 1):
            raise ValueError("label must be 0 or 1")
        probability = self.predict_features(features)
        error = float(label) - probability
        active_features: list[str] = []
        for name in TRAINABLE_FEATURES:
            x = _safe_float(features.get(name))
            if abs(x) > FEATURE_ACTIVE_EPSILON:
                active_features.append(name)
            old_weight = self.weights[name]
            self.weights[name] = (
                old_weight * self.weight_decay
                + self.learning_rate * (error * x - self.l2 * old_weight)
            )
        self.bias = _clip(
            self.bias + self.learning_rate * error,
            -self.bias_limit,
            self.bias_limit,
        )
        self.update_count += 1
        self._save()
        self.db.record_feature_activity(active_features)
        if self.update_count % FEATURE_WEIGHT_HISTORY_INTERVAL == 0:
            self.db.append_feature_weight_history(
                {name: self.weights[name] for name in TRAINABLE_FEATURES},
                self.update_count,
                max_points=FEATURE_WEIGHT_HISTORY_LIMIT,
            )
        return probability

    def _save(self) -> None:
        for name in RISK_FEATURES:
            self.weights[name] = 0.0
        self.db.set_setting(self.weights_key, {
            "weights": self.weights,
            "bias": self.bias,
            "updates": self.update_count,
            "horizon_seconds": self.horizon_seconds,
            "features": list(FEATURES),
            "trainable_features": list(TRAINABLE_FEATURES),
            "risk_features": list(RISK_FEATURES),
            "weight_decay": self.weight_decay,
            "bias_limit": self.bias_limit,
        })

    def observability_state(self) -> dict[str, Any]:
        """Expose persisted feature activity counters and bounded weight traces."""
        stats = self.db.get_feature_observability(TRAINABLE_FEATURES)
        return {
            "feature_active_count": {
                name: int(stats[name]["feature_active_count"])
                for name in TRAINABLE_FEATURES
            },
            "feature_weight_history": {
                name: list(stats[name]["feature_weight_history"])
                for name in TRAINABLE_FEATURES
            },
        }

    def export_state(self) -> dict[str, Any]:
        """Expose the active model and every persisted horizon's weights."""
        return {
            "schema_version": 1,
            "model": "online_logistic_regression",
            "horizon_seconds": self.horizon_seconds,
            "sample_interval": self.sample_interval,
            "learning_rate": self.learning_rate,
            "l2": self.l2,
            "weight_decay": self.weight_decay,
            "bias_limit": self.bias_limit,
            "label_threshold": self.label_threshold,
            "weights_key": self.weights_key,
            "features": list(FEATURES),
            "trainable_features": list(TRAINABLE_FEATURES),
            "risk_features": list(RISK_FEATURES),
            "weights": dict(self.weights),
            "bias": self.bias,
            "updates": self.update_count,
            **self.observability_state(),
            "persisted_model_settings": self.db.get_settings_by_prefix("flow_brain_weights"),
        }

    def enqueue(
        self,
        snapshot: dict[str, Any],
        signal_id: int | None = None,
        force: bool = False,
    ) -> int | None:
        price = _safe_float(snapshot.get("mark_price") or snapshot.get("mid"))
        if price <= 0:
            return None
        features = extract_features(snapshot)
        features["_derivatives_context_available"] = (
            1.0 if _has_derivatives_context(snapshot) else 0.0
        )
        return self.db.add_training_sample(
            symbol=str(snapshot["symbol"]),
            ts=float(snapshot["ts"]),
            price=price,
            features=features,
            signal_id=signal_id,
            min_interval=self.sample_interval,
            force=force,
        )

    def process_matured(self, symbol: str, now: float | None = None) -> int:
        """Resolve due samples using actual later prices and update online weights."""
        now = float(time.time() if now is None else now)
        due = self.db.pending_training_samples(symbol, now - self.horizon_seconds)
        self.last_resolutions = []
        processed = 0
        for sample in due:
            entry_price = _safe_float(sample.get("price"))
            target_price = self.db.price_at_or_after(
                symbol, float(sample["ts"]) + self.horizon_seconds
            )
            if entry_price <= 0 or target_price is None or target_price <= 0:
                continue
            raw_return = target_price / entry_price - 1.0
            label: int | None
            status: str
            derivatives_available = _safe_float(
                sample["features"].get("_derivatives_context_available"), 1.0
            ) >= 0.5
            if not derivatives_available:
                # Keep the realized signal outcome for evaluation, but do not
                # train on silently imputed zero funding/OI values.
                label, status = None, "SKIPPED_MISSING_CONTEXT"
            elif raw_return >= self.label_threshold:
                label, status = 1, "TRAINED"
                self.train_one(sample["features"], label)
            elif raw_return <= -self.label_threshold:
                label, status = 0, "TRAINED"
                self.train_one(sample["features"], label)
            else:
                label, status = None, "FLAT"
            self.db.resolve_training_sample(
                int(sample["id"]), status, label, raw_return * 100.0, now
            )
            if sample.get("signal_id") is not None:
                signal = self.db.get_signal(int(sample["signal_id"]))
                if signal:
                    direction = 1.0 if signal["side"] == "LONG" else -1.0
                    self.db.resolve_signal(
                        int(sample["signal_id"]), raw_return * 100.0 * direction, now
                    )
            self.last_resolutions.append({
                "sample_id": int(sample["id"]),
                "symbol": symbol,
                "sample_ts": float(sample["ts"]),
                "matured_at": now,
                "entry_price": entry_price,
                "target_price": target_price,
                "return_pct": raw_return * 100.0,
                "label": label,
                "status": status,
                "signal_id": sample.get("signal_id"),
                "features": sample["features"],
                "weights": dict(self.weights),
                "bias": self.bias,
                "trained_samples": self.update_count,
            })
            processed += 1
        return processed
