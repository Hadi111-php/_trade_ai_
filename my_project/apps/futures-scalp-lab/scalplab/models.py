"""خانواده‌های مدل سیگنال — عمداً متنوع تا «توافق» معنادار باشد.

هر مدل فقط از اسنپ‌شات لحظهٔ t (و نه آینده) استفاده می‌کند و
(direction ∈ {-1,0,1}, confidence ∈ [0,1], reason) برمی‌گرداند.
مدل random_control به‌عنوان خط پایهٔ آماری همیشه حضور دارد.
"""
from __future__ import annotations

import json
import math
import os
import random
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

MODEL_VERSION = "2026-11-23.4"


@dataclass
class Signal:
    i: int
    ts: int
    model_id: str
    family: str
    direction: int
    confidence: float
    reason: str
    entry_price: float
    snapshot: dict
    params: dict = field(default_factory=dict)


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


class BaseModel:
    id = "base"
    family = "base"

    def __init__(self, params: dict, rng: random.Random):
        self.params = params
        self.rng = rng

    def maybe_signal(self, i: int, ts: int, snap: dict, prev: Optional[dict],
                     price: float) -> Optional[Tuple[int, float, str]]:
        raise NotImplementedError


class EmaCross(BaseModel):
    id, family = "ema_cross", "trend"

    def maybe_signal(self, i, ts, snap, prev, price):
        gap = (snap["ema_fast"] - snap["ema_slow"]) / price
        scale = max(snap["atr_pct"] / 100, 1e-6)
        if abs(gap) < 0.25 * scale:
            return None
        d = 1 if gap > 0 else -1
        return d, _clip(0.5 + abs(gap) / (2 * scale)), "ema gap"


class RsiReversion(BaseModel):
    id, family = "rsi_reversion", "meanrev"

    def maybe_signal(self, i, ts, snap, prev, price):
        r = snap["rsi"]
        lo, hi = self.params["rsi_low"], self.params["rsi_high"]
        if r <= lo:
            return 1, _clip(0.5 + (lo - r) / 40), "rsi oversold"
        if r >= hi:
            return -1, _clip(0.5 + (r - hi) / 40), "rsi overbought"
        return None


class DonchianBreakout(BaseModel):
    id, family = "donchian_breakout", "momentum"

    def maybe_signal(self, i, ts, snap, prev, price):
        atr_abs = snap["atr_pct"] / 100 * price
        if price > snap["donch_up"]:
            m = (price - snap["donch_up"]) / atr_abs if atr_abs else 0
            return 1, _clip(0.55 + 0.2 * m), "breakout up"
        if price < snap["donch_dn"]:
            m = (snap["donch_dn"] - price) / atr_abs if atr_abs else 0
            return -1, _clip(0.55 + 0.2 * m), "breakout down"
        return None


class BollingerSqueeze(BaseModel):
    id, family = "bb_squeeze", "volatility"

    def __init__(self, params, rng):
        super().__init__(params, rng)
        self.widths: List[float] = []

    def maybe_signal(self, i, ts, snap, prev, price):
        self.widths.append(snap["bb_width"])
        if len(self.widths) > self.params["bb_lookback"]:
            self.widths.pop(0)
        if len(self.widths) < self.params["bb_lookback"]:
            return None
        rank = sorted(self.widths).index(snap["bb_width"]) / len(self.widths)
        if rank > 0.25:                      # فقط وقتی پیچش volatilite جدی است
            return None
        d = 1 if snap["bb_pos"] > 0.5 else -1
        return d, _clip(0.55 + 0.4 * (0.25 - rank)), "vol squeeze"


class MacdFlip(BaseModel):
    id, family = "macd_flip", "trend"

    def maybe_signal(self, i, ts, snap, prev, price):
        h, hp = snap.get("macd_hist"), prev.get("macd_hist") if prev else None
        if h is None or hp is None:
            return None
        scale = max(snap["atr_pct"] / 100 * price, 1e-9)
        if hp <= 0 < h:
            return 1, _clip(0.5 + abs(h) / scale * 0.5), "macd flip up"
        if hp >= 0 > h:
            return -1, _clip(0.5 + abs(h) / scale * 0.5), "macd flip down"
        return None


class AdaptiveMlModel(BaseModel):
    """سه رگرسیون آنلاین مستقل، یکی برای هر رژیم بازار.

    هر برچسب تأخیری فقط مدل رژیمِ کندل ورود را به‌روزرسانی می‌کند؛
    پیش‌بینی holdout نیز فقط وزن‌های همان رژیم را می‌خواند.
    """
    id, family = "adaptive_ml", "online_ml"
    REGIMES = ("bull", "bear", "range")
    FEATURE_NAMES = ("bias", "ema_spread", "rsi_centered", "bb_position",
                     "macd_atr_scaled", "volume_z", "atr_pct", "ret_3",
                     "candle_body_ratio", "trend_vol_interaction",
                     "trend_24", "trend_96", "vol_regime_ratio",
                     "ob_imbalance_5", "ob_imbalance_10", "funding_rate",
                     "oi_change_pct", "hl_available")
    LEGACY_FEATURE_NAMES = FEATURE_NAMES[:13]

    def __init__(self, params, rng, ml_weights_path: Optional[str] = None,
                 load_weights: bool = True):
        super().__init__(params, rng)
        self.ml_weights_path = (ml_weights_path or
                                params.get("ml_weights_path", "ml_weights.json"))
        self.learning_rate = float(params.get("ml_learning_rate", 0.015))
        self.l2 = float(params.get("ml_l2", 0.001))
        self.horizon = max(1, int(params.get("ml_horizon", 12)))
        self.fee_frac = max(0.0, float(params.get("ml_fee_frac", 0.0008)))
        self.min_probability = float(params.get("ml_min_probability", 0.55))
        self.weights = {regime: [0.0] * len(self.FEATURE_NAMES)
                        for regime in self.REGIMES}
        self.pending: List[dict] = []
        self.updates: List[dict] = []
        self.step = 0
        if load_weights:
            self.load_weights()

    @staticmethod
    def _regime(snap: dict) -> str:
        value = snap.get("regime", "range")
        return {"uptrend": "bull", "downtrend": "bear", "sideways": "range",
                "bull": "bull", "bear": "bear", "range": "range"}.get(value, "range")

    def load_weights(self) -> bool:
        """Load a compatible regime-specific model state; invalid files are non-fatal."""
        try:
            with open(self.ml_weights_path, encoding="utf-8") as f:
                state = json.load(f)
            if not isinstance(state, dict):
                raise ValueError("weight file root must be an object")
            by_regime = state.get("weights_by_regime")
            saved_features = state.get("feature_names")
            if (state.get("model_id") != self.id or
                    saved_features not in (list(self.FEATURE_NAMES),
                                            list(self.LEGACY_FEATURE_NAMES)) or
                    not isinstance(by_regime, dict) or set(by_regime) != set(self.REGIMES)):
                raise ValueError("weight file model/features/regimes do not match")
            parsed = {}
            for regime in self.REGIMES:
                values = by_regime[regime]
                if not isinstance(values, list) or len(values) != len(saved_features):
                    raise ValueError(f"invalid {regime} weight vector")
                old_values = [float(value) for value in values]
                if not all(math.isfinite(value) and -8.0 <= value <= 8.0
                           for value in old_values):
                    raise ValueError(f"{regime} weights must be finite and in [-8, 8]")
                if saved_features == list(self.LEGACY_FEATURE_NAMES):
                    by_name = dict(zip(saved_features, old_values))
                    parsed[regime] = [by_name.get(name, 0.0)
                                      for name in self.FEATURE_NAMES]
                else:
                    parsed[regime] = old_values
            self.weights = parsed
            return True
        except FileNotFoundError:
            return False
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"⚠️ بارگذاری وزن‌های Adaptive ML ناموفق بود ({self.ml_weights_path}): {exc}")
            return False

    def save_weights(self, path: Optional[str] = None) -> str:
        """Atomically persist regime-specific model weights as JSON."""
        target = os.path.abspath(path or self.ml_weights_path)
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        state = {"model_id": self.id, "model_version": MODEL_VERSION,
                 "feature_names": list(self.FEATURE_NAMES),
                 "weights_by_regime": {
                     regime: [round(value, 12) for value in self.weights[regime]]
                     for regime in self.REGIMES}}
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory,
                                             prefix=".ml_weights.", suffix=".tmp",
                                             delete=False) as f:
                temp_path = f.name
                json.dump(state, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(temp_path, target)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)
        self.ml_weights_path = target
        return target

    @staticmethod
    def _bounded(value: float, scale: float = 1.0) -> float:
        if not math.isfinite(value):
            return 0.0
        return max(-1.0, min(1.0, value / scale))

    @classmethod
    def features(cls, snap: dict, price: float) -> Tuple[float, ...]:
        """نسب/فیچرهای محدود و بدون قیمت مطلق."""
        safe_price = max(abs(float(price)), 1e-12)
        ema_fast = float(snap.get("ema_fast") or price)
        ema_slow = max(abs(float(snap.get("ema_slow") or price)), 1e-12)
        rsi = float(snap.get("rsi", 50.0))
        bb_pos = float(snap.get("bb_pos", 0.5))
        atr_pct = max(0.0, float(snap.get("atr_pct", 0.0)))
        macd_hist = float(snap.get("macd_hist") or 0.0)
        vol_z = float(snap.get("vol_z", 0.0))
        atr_fraction = max(atr_pct / 100.0, 1e-8)
        macd_atr = (macd_hist / safe_price) / atr_fraction
        ema_spread = cls._bounded((ema_fast / ema_slow - 1.0) * 100.0, 2.0)
        volume_z = math.tanh(vol_z / 3.0)
        return (
            1.0,
            ema_spread,
            cls._bounded((rsi - 50.0) / 50.0),
            cls._bounded((bb_pos - 0.5) * 2.0),
            math.tanh(macd_atr),
            volume_z,
            cls._bounded(atr_pct, 5.0),
            math.tanh(float(snap.get("ret_3", 0.0))),
            cls._bounded(float(snap.get("candle_body_ratio", 0.0))),
            ema_spread * volume_z,
            math.tanh(float(snap.get("trend_24", 0.0))),
            math.tanh(float(snap.get("trend_96", 0.0))),
            math.tanh(float(snap.get("vol_regime_ratio", 0.0))),
            cls._bounded(float(snap.get("ob_imbalance_5", 0.0))),
            cls._bounded(float(snap.get("ob_imbalance_10", 0.0))),
            math.tanh(float(snap.get("funding_rate", 0.0)) / 0.0005),
            math.tanh(float(snap.get("oi_change_pct", 0.0)) / 5.0),
            _clip(float(snap.get("hl_available", 0.0))),
        )

    @staticmethod
    def _sigmoid(value: float) -> float:
        if value >= 0:
            z = math.exp(-min(value, 60.0))
            return 1.0 / (1.0 + z)
        z = math.exp(max(value, -60.0))
        return z / (1.0 + z)

    def _probability_up(self, features: Tuple[float, ...], regime: str) -> float:
        return self._sigmoid(sum(w * x for w, x in zip(self.weights[regime], features)))

    def _train(self, features: Tuple[float, ...], label_up: int, regime: str) -> None:
        weights = self.weights[regime]
        for j in range(len(weights)):
            weights[j] *= 0.992
        probability = self._probability_up(features, regime)
        error = label_up - probability
        for j, x in enumerate(features):
            decay = 0.0 if j == 0 else self.l2 * weights[j]
            weights[j] = max(-8.0, min(8.0,
                weights[j] + self.learning_rate * (error * x - decay)))

    def predict(self, i, ts, snap, prev, price):
        """Pure pre-update prediction used by online holdout evaluation."""
        regime = self._regime(snap)
        return self._signal_for_features(self.features(snap, price), regime, snap)

    def _signal_for_features(self, features: Tuple[float, ...], regime: str,
                             snap: Optional[dict] = None):
        if regime == "range":
            return None
        probability_up = self._probability_up(features, regime)
        if regime == "bull":
            if probability_up >= self.min_probability:
                return 1, probability_up, f"bull logistic p_up={probability_up:.3f}"
            return None
        probability_down = 1.0 - probability_up
        if probability_down >= self.min_probability:
            return -1, probability_down, f"bear logistic p_down={probability_down:.3f}"
        return None

    def observe(self, i: int, snap: dict, price: float) -> None:
        """Resolve past triple barriers using only the just-closed candle, then queue it.

        If both barriers trade inside one OHLC candle, event ordering is unknowable;
        conservatively label it as the lower barrier (0). Unresolved samples expire
        after the horizon without contributing a gradient update.
        """
        self.step += 1
        high = float(snap.get("high", price))
        low = float(snap.get("low", price))
        waiting = []
        for sample in self.pending:
            age = i - sample["source_i"]
            if age <= 0:
                waiting.append(sample)
                continue
            hit_upper = high >= sample["upper_barrier"]
            hit_lower = low <= sample["lower_barrier"]
            if hit_upper or hit_lower:
                if hit_upper and not hit_lower and not sample["positive_net_target"]:
                    # The gross upper move is too small to cover round-trip fees.
                    continue
                label = 0 if hit_lower else 1
                regime = sample["regime"]
                self._train(sample["features"], label, regime)
                self.updates.append({
                    "signal_i": sample["signal_step"],
                    "source_i": sample["source_i"], "outcome_i": i,
                    "label_up": bool(label), "regime": regime,
                    "barrier": "lower" if label == 0 else "upper",
                    "ambiguous_same_bar": bool(hit_upper and hit_lower),
                    "probability_up": round(self._probability_up(
                        sample["features"], regime), 6)})
            elif age < self.horizon:
                waiting.append(sample)
            # At the horizon, no barrier means neutral/ignored sample.
        self.pending = waiting

        features = self.features(snap, price)
        regime = self._regime(snap)
        atr_abs = max(float(snap.get("atr_abs", 0.0)),
                      abs(float(price)) * max(float(snap.get("atr_pct", 0.0)), 0.0) / 100.0,
                      1e-12)
        fee_quote = abs(float(price)) * self.fee_frac
        self.pending.append({
            "signal_step": self.step, "source_i": i,
            "due_step": i + self.horizon, "entry": float(price),
            "features": features, "regime": regime,
            "upper_barrier": float(price) + 1.2 * atr_abs,
            "lower_barrier": float(price) - 1.2 * atr_abs,
            "positive_net_target": 1.2 * atr_abs > fee_quote,
        })

    def maybe_signal(self, i, ts, snap, prev, price):
        # Score the current candle on the pre-update model; only after the
        # decision is formed may this candle resolve older labels.
        regime = self._regime(snap)
        result = self._signal_for_features(self.features(snap, price), regime, snap)
        self.observe(i, snap, price)
        return result


class RandomControl(BaseModel):
    """خط پایه: جهت تصادفی با کادنس مشابه؛ هر برتری باید از این بهتر باشد."""
    id, family = "random_control", "control"

    def maybe_signal(self, i, ts, snap, prev, price):
        if self.rng.random() > self.params["control_rate"]:
            return None
        d = 1 if self.rng.random() < 0.5 else -1
        return d, 0.5 + 0.5 * self.rng.random(), "coin flip"


REAL_MODELS = [EmaCross, RsiReversion, DonchianBreakout, BollingerSqueeze,
               MacdFlip, AdaptiveMlModel]
ALL_MODELS = REAL_MODELS + [RandomControl]


def build_models(params: dict, seed: int, load_ml_weights: bool = True) -> List[BaseModel]:
    import zlib  # seed پایدار بین اجراها (hash رشته در پایتون salt دارد!)
    models = []
    for cls in ALL_MODELS:
        rng = random.Random(seed + zlib.crc32(cls.id.encode()))
        if cls is AdaptiveMlModel:
            models.append(cls(params, rng, load_weights=load_ml_weights))
        else:
            models.append(cls(params, rng))
    return models
