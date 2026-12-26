"""Visual market intelligence for Brain_C: structure, indicators, pattern memory.

Analyzes **closed** candles only (Bitunix klines already exclude the forming
candle; Hyperliquid candle snapshots are filtered here). All features are
computed from data strictly before the analysis timestamp — no future leak.
Price-shape features use returns/percentages, never raw prices, so chart axis
scale cannot be mistaken for momentum.

Detection layers (every result records which layer produced it):
* indicators  — EMA, VWAP, ATR, ADX, Bollinger (pure python, offline-tested)
* structure   — pivot HH/HL/LH/LL, trend, range, breakout, false breakout,
  pullback, reversal, compression, momentum change
* memory      — structural pattern IDs with feature vectors, per-regime
  success/failure samples and smoothed confidence
"""

from __future__ import annotations

import math
from typing import Any

TIMEFRAMES = ("1m", "5m", "15m", "1h")
TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


# ----------------------------------------------------------------- indicators

def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    period = max(1, int(period))
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def vwap(candles: list[dict[str, Any]], period: int = 20) -> list[float]:
    """Rolling VWAP from typical price × volume (None-safe on zero volume)."""
    out: list[float] = []
    for index in range(len(candles)):
        window = candles[max(0, index - period + 1): index + 1]
        total_pv = 0.0
        total_volume = 0.0
        for candle in window:
            typical = (candle["high"] + candle["low"] + candle["close"]) / 3.0
            volume = max(0.0, _finite(candle.get("volume")))
            total_pv += typical * volume
            total_volume += volume
        out.append(total_pv / total_volume if total_volume > 0 else candle_close(candles[index]))
    return out


def candle_close(candle: dict[str, Any]) -> float:
    return _finite(candle.get("close"))


def true_ranges(candles: list[dict[str, Any]]) -> list[float]:
    out: list[float] = []
    previous_close: float | None = None
    for candle in candles:
        high = _finite(candle.get("high"))
        low = _finite(candle.get("low"))
        close = _finite(candle.get("close"))
        if previous_close is None:
            out.append(high - low)
        else:
            out.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_close = close
    return out


def atr(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    ranges = true_ranges(candles)
    if not ranges:
        return []
    period = max(1, int(period))
    smoothed = [sum(ranges[:period]) / len(ranges[:period])] if len(ranges) >= period else [sum(ranges) / len(ranges)]
    for value in ranges[period:]:
        smoothed.append((smoothed[-1] * (period - 1) + value) / period)
    return smoothed


def adx(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    """Wilder ADX from directional movement; empty/short input yields []."""
    period = max(2, int(period))
    if len(candles) < period * 2:
        return []
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    for index in range(1, len(candles)):
        up = _finite(candles[index]["high"]) - _finite(candles[index - 1]["high"])
        down = _finite(candles[index - 1]["low"]) - _finite(candles[index]["low"])
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    ranges = true_ranges(candles)[1:]

    def wilder(series: list[float]) -> list[float]:
        smoothed = [sum(series[:period])]
        for value in series[period:]:
            smoothed.append(smoothed[-1] - smoothed[-1] / period + value)
        return smoothed

    tr_s = wilder(ranges)
    plus_s = wilder(plus_dm)
    minus_s = wilder(minus_dm)
    dx_values: list[float] = []
    for index in range(len(tr_s)):
        denominator = tr_s[index] if tr_s[index] > 0 else 1e-12
        plus_di = 100.0 * plus_s[index] / denominator
        minus_di = 100.0 * minus_s[index] / denominator
        total = plus_di + minus_di
        dx_values.append(100.0 * abs(plus_di - minus_di) / total if total > 0 else 0.0)
    if len(dx_values) < period:
        return [sum(dx_values) / len(dx_values)] if dx_values else []
    adx_values = [sum(dx_values[:period]) / period]
    for value in dx_values[period:]:
        adx_values.append((adx_values[-1] * (period - 1) + value) / period)
    return adx_values


def bollinger(
    candles: list[dict[str, Any]], period: int = 20, mult: float = 2.0
) -> tuple[list[float], list[float], list[float]]:
    closes = [candle_close(candle) for candle in candles]
    middle: list[float] = []
    upper: list[float] = []
    lower: list[float] = []
    period = max(2, int(period))
    for index in range(len(closes)):
        window = closes[max(0, index - period + 1): index + 1]
        mean = sum(window) / len(window)
        variance = sum((value - mean) ** 2 for value in window) / len(window)
        deviation = math.sqrt(variance)
        middle.append(mean)
        upper.append(mean + mult * deviation)
        lower.append(mean - mult * deviation)
    return middle, upper, lower


# ------------------------------------------------------------------ structure

def pivots(candles: list[dict[str, Any]], span: int = 2) -> list[dict[str, Any]]:
    """Fractal swing highs/lows: a pivot needs ``span`` bars on each side."""
    span = max(1, int(span))
    found: list[dict[str, Any]] = []
    for index in range(span, len(candles) - span):
        window = candles[index - span: index + span + 1]
        highs = [_finite(candle["high"]) for candle in window]
        lows = [_finite(candle["low"]) for candle in window]
        high = _finite(candles[index]["high"])
        low = _finite(candles[index]["low"])
        if high >= max(highs):
            found.append({"index": index, "type": "HIGH", "price": high,
                          "open_time": candles[index].get("open_time")})
        if low <= min(lows):
            found.append({"index": index, "type": "LOW", "price": low,
                          "open_time": candles[index].get("open_time")})
    found.sort(key=lambda item: item["index"])
    return found


def classify_structure(candles: list[dict[str, Any]], span: int = 2) -> dict[str, Any]:
    """Detect trend/range/breakout structures from pivots and closes.

    Returns structure name, confidence and evidence; all in % terms.
    """
    if len(candles) < max(6, span * 3):
        return {"structure": "INSUFFICIENT_DATA", "trend": "UNCERTAIN", "confidence": 0.0,
                "evidence": ["not enough closed candles"]}
    swing = pivots(candles, span)
    highs = [item for item in swing if item["type"] == "HIGH"]
    lows = [item for item in swing if item["type"] == "LOW"]
    closes = [candle_close(candle) for candle in candles]
    last_close = closes[-1]
    evidence: list[str] = []
    hh = hl = lh = ll = 0
    for older, newer in zip(highs, highs[1:]):
        if newer["price"] > older["price"]:
            hh += 1
        elif newer["price"] < older["price"]:
            lh += 1
    for older, newer in zip(lows, lows[1:]):
        if newer["price"] > older["price"]:
            hl += 1
        elif newer["price"] < older["price"]:
            ll += 1
    trend = "UNCERTAIN"
    confidence = 0.35
    if hh >= 1 and hl >= 1 and lh == 0 and ll == 0:
        trend = "UP"
        confidence = min(0.95, 0.55 + 0.1 * (hh + hl))
        evidence.append(f"structure HH×{hh} HL×{hl}")
    elif lh >= 1 and ll >= 1 and hh == 0 and hl == 0:
        trend = "DOWN"
        confidence = min(0.95, 0.55 + 0.1 * (lh + ll))
        evidence.append(f"structure LH×{lh} LL×{ll}")
    elif hh + hl + lh + ll == 0:
        trend = "RANGE"
        confidence = 0.5
        evidence.append("no directional pivot sequence")
    else:
        evidence.append(f"mixed pivots HH×{hh} HL×{hl} LH×{lh} LL×{ll}")

    # Range/box reference: recent N-bar high/low.
    window = closes[-min(len(closes), 20):]
    box_high = max(_finite(candle["high"]) for candle in candles[-20:])
    box_low = min(_finite(candle["low"]) for candle in candles[-20:])
    box_width = (box_high - box_low) / box_low * 100.0 if box_low > 0 else 0.0
    close_position = (last_close - box_low) / (box_high - box_low) if box_high > box_low else 0.5

    structure = "RANGE" if trend == "RANGE" else f"TREND_{trend}" if trend in ("UP", "DOWN") else "MIXED"
    if trend == "UP" and close_position < 0.3:
        structure = "PULLBACK_IN_UPTREND"
        evidence.append("price pulled back into lower box third")
    elif trend == "DOWN" and close_position > 0.7:
        structure = "PULLBACK_IN_DOWNTREND"
        evidence.append("price bounced into upper box third")
    if box_width < 0.35:
        structure = "COMPRESSION" if structure in ("RANGE", "MIXED") else structure
        evidence.append(f"box width {box_width:.2f}% (compressed)")

    return {
        "structure": structure,
        "trend": trend,
        "confidence": round(confidence, 3),
        "evidence": evidence,
        "box_width_pct": round(box_width, 4),
        "close_position": round(close_position, 3),
    }


def breakout_check(candles: list[dict[str, Any]], span: int = 2) -> dict[str, Any]:
    """Breakout / false-breakout / spike detection on the latest closed bar.

    Returns one of: NONE, BREAKOUT_UP, BREAKOUT_DOWN, FALSE_BREAKOUT,
    SPIKE (a short jump that did not hold), with volume confirmation.
    """
    if len(candles) < max(8, span * 3):
        return {"event": "NONE", "confidence": 0.0, "evidence": ["insufficient data"]}
    # Box reference excludes the last TWO bars so a break on the penultimate
    # bar followed by a failed hold is detectable as a false breakout.
    window = candles[:-2][-20:] if len(candles) >= 3 else candles[:-1]
    box_high = max(_finite(candle["high"]) for candle in window)
    box_low = min(_finite(candle["low"]) for candle in window)
    last = candles[-1]
    previous = candles[-2]
    close = _finite(last["close"])
    volumes = [_finite(candle.get("volume")) for candle in candles[-21:-1]]
    average_volume = sum(volumes) / len(volumes) if volumes else 0.0
    volume_ratio = (_finite(last.get("volume")) / average_volume) if average_volume > 0 else 1.0
    evidence: list[str] = []

    broke_up = close > box_high
    broke_down = close < box_low
    previous_close = _finite(previous["close"])
    prev_close_inside = box_low <= previous_close <= box_high
    prev_outside = previous_close > box_high or previous_close < box_low
    last_inside = box_low <= close <= box_high
    event = "NONE"
    confidence = 0.0
    if (broke_up or broke_down) and prev_close_inside:
        event = "BREAKOUT_UP" if broke_up else "BREAKOUT_DOWN"
        confidence = 0.6 + (0.15 if volume_ratio >= 1.5 else 0.0) + (0.1 if volume_ratio >= 2.5 else 0.0)
        evidence.append(f"close beyond 20-bar box with volume×{volume_ratio:.2f}")
        if volume_ratio < 1.0:
            evidence.append("breakout WITHOUT volume confirmation")
            confidence -= 0.2
    elif prev_outside and last_inside:
        # The previous bar broke out but the market failed to hold outside.
        event = "FALSE_BREAKOUT"
        confidence = 0.65
        evidence.append("prior break returned inside the box")
    else:
        # Spike: long wick beyond the box but close back inside.
        wick_out = _finite(last["high"]) > box_high or _finite(last["low"]) < box_low
        if wick_out and box_low <= close <= box_high:
            event = "SPIKE"
            confidence = 0.55
            evidence.append("wick left the box but the close returned inside")
    return {
        "event": event, "confidence": round(max(0.0, min(1.0, confidence)), 3),
        "evidence": evidence, "volume_ratio": round(volume_ratio, 3),
        "volume_confirmation": bool(volume_ratio >= 1.5),
    }


def analyze_timeframe(candles: list[dict[str, Any]], timeframe: str) -> dict[str, Any]:
    """Full per-timeframe visual analysis of CLOSED candles."""
    closed = [candle for candle in candles if candle.get("closed", 1)]
    if len(closed) < 20:
        return {
            "timeframe": timeframe, "structure": "INSUFFICIENT_DATA", "trend": "UNCERTAIN",
            "confidence": 0.0, "indicators": {}, "breakout": {"event": "NONE"},
            "closed_candles": len(closed),
        }
    closes = [candle_close(candle) for candle in closed]
    ema_fast = ema(closes, 9)
    ema_slow = ema(closes, 21)
    atr_values = atr(closed, 14)
    adx_values = adx(closed, 14)
    middle, upper, lower = bollinger(closed, 20, 2.0)
    vwap_values = vwap(closed, 20)
    last_atr = atr_values[-1] if atr_values else 0.0
    atr_pct = last_atr / closes[-1] * 100.0 if closes[-1] else 0.0
    bb_width = (upper[-1] - lower[-1]) / middle[-1] * 100.0 if middle and middle[-1] else 0.0
    slope = (closes[-1] - closes[-min(len(closes), 10)]) / max(1e-12, closes[-min(len(closes), 10)]) * 100.0
    structure = classify_structure(closed)
    breakout = breakout_check(closed)
    momentum = "RISING" if ema_fast[-1] > ema_fast[-5] and closes[-1] > closes[-5] else (
        "FALLING" if ema_fast[-1] < ema_fast[-5] and closes[-1] < closes[-5] else "FLAT"
    )
    return {
        "timeframe": timeframe,
        "structure": structure["structure"],
        "trend": structure["trend"],
        "confidence": structure["confidence"],
        "evidence": structure["evidence"],
        "breakout": breakout,
        "momentum": momentum,
        "indicators": {
            "ema_fast": round(ema_fast[-1], 6), "ema_slow": round(ema_slow[-1], 6),
            "ema_stack": "bull" if ema_fast[-1] > ema_slow[-1] else "bear",
            "vwap": round(vwap_values[-1], 6),
            "atr_pct": round(atr_pct, 4),
            "adx": round(adx_values[-1], 2) if adx_values else None,
            "bb_width_pct": round(bb_width, 4),
            "slope_10_pct": round(slope, 4),
        },
        "closed_candles": len(closed),
    }


def multi_timeframe_alignment(reports: dict[str, dict[str, Any]]) -> str:
    """ALIGNED when every timeframe with data agrees on direction."""
    directions = []
    for report in reports.values():
        trend = str(report.get("trend") or "UNCERTAIN")
        if trend in ("UP", "DOWN"):
            directions.append(trend)
        elif str(report.get("structure", "")).startswith("TREND_"):
            directions.append("UP" if trend == "UP" else "DOWN")
    if not directions:
        return "CONFLICT"
    if all(direction == directions[0] for direction in directions):
        return "ALIGNED" if len(directions) >= 2 else "MIXED"
    if len(set(directions)) > 1:
        # Opposite directions across timeframes is a real conflict.
        return "CONFLICT" if {"UP", "DOWN"} <= set(directions) else "MIXED"
    return "MIXED"


# --------------------------------------------------------------- pattern memory

def quantize_features(values: list[float], bins: int = 5) -> tuple[str, list[float]]:
    """Bucket features into a stable structural signature (scale-free)."""
    bucketed = []
    for value in values:
        clipped = max(-3.0, min(3.0, _finite(value)))
        bucketed.append(round(clipped * bins / 3.0) * (3.0 / bins))
    return "|".join(f"{value:+.2f}" for value in bucketed), bucketed


def pattern_id_for(structure: str, regime: str, timeframe: str, features: list[float]) -> str:
    signature, _ = quantize_features(features)
    return f"{timeframe}:{regime}:{structure}:{signature}"


class PatternMemory:
    """Structural pattern memory with per-regime samples and smoothed confidence."""

    def __init__(self, store: Any | None = None) -> None:
        self.store = store
        self._memory: dict[tuple[str, str, str], dict[str, Any]] = {}

    def observe(
        self,
        pattern_id: str,
        regime: str,
        timeframe: str,
        structure: str,
        feature_vector: list[float],
        ts: float,
        symbol: str,
        source: str = "BITUNIX",
    ) -> dict[str, Any]:
        key = (pattern_id, regime, timeframe)
        entry = self._memory.get(key)
        if entry is None:
            entry = {
                "pattern_id": pattern_id, "regime": regime, "timeframe": timeframe,
                "structure": structure,
                "feature_center": list(feature_vector),
                "samples_ok": 0, "samples_fail": 0, "confidence": 0.5,
                "last_seen_ts": ts,
            }
            self._memory[key] = entry
        else:
            # Update the running center; similarity stays structural, not visual.
            center = entry["feature_center"]
            if len(center) == len(feature_vector):
                entry["feature_center"] = [
                    0.9 * old + 0.1 * new for old, new in zip(center, feature_vector)
                ]
            entry["last_seen_ts"] = ts
        if self.store is not None:
            self.store.upsert_pattern({
                "ts": ts, "symbol": symbol, "source": source, "quality": "VALID",
                "pattern_id": pattern_id, "regime": regime, "timeframe": timeframe,
                "structure": structure,
                "feature_center": entry["feature_center"], "feature_vector": feature_vector,
                "samples_ok": entry["samples_ok"], "samples_fail": entry["samples_fail"],
                "confidence": entry["confidence"], "last_seen_ts": ts,
            })
        return dict(entry)

    def record_outcome(self, pattern_id: str, regime: str, timeframe: str, success: bool, ts: float) -> None:
        key = (pattern_id, regime, timeframe)
        entry = self._memory.get(key)
        if entry is None:
            return
        if success:
            entry["samples_ok"] += 1
        else:
            entry["samples_fail"] += 1
        total = entry["samples_ok"] + entry["samples_fail"]
        # Laplace-smoothed success rate; similar shape never implies similar
        # outcome — confidence comes only from recorded outcomes.
        entry["confidence"] = (entry["samples_ok"] + 1.0) / (total + 2.0)
        entry["last_seen_ts"] = ts

    def get(self, pattern_id: str, regime: str, timeframe: str) -> dict[str, Any] | None:
        entry = self._memory.get((pattern_id, regime, timeframe))
        return dict(entry) if entry else None
