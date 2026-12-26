"""WALL HUNTER SHADOW — Persistent Pattern Intelligence, Rapid Recall & Continuous Learning.

Architectural principle:
    PRESERVE KNOWLEDGE. RECOGNIZE CHANGE. RECALL THE RIGHT SPECIALIST.
    LEARN NEW PATTERNS WITHOUT DESTROYING OLD ONES.

Reuses existing repository utilities from core/epm.py:
    - normalize_market_regime, normalize_whale_regime
    - wilson_interval, max_drawdown_pct, content_sha256

Strict safety boundaries:
    - PAPER / SHADOW intelligence layer only (never places live orders).
    - Accepts real exchange FUTURES data only; rejects synthetic/mock/spot inputs.
    - Never auto-labels every cancelled large order as manipulation/spoofing;
      records observable order-book evidence separately from probabilistic cues.
    - Immutable, checksummed model versions with append-only outcome history.
    - Losing patterns are NEVER deleted; inverse hypotheses are created and
      validated independently (never assumed profitable).
    - Shadow learning never overwrites an approved model version directly;
      promotion requires chronological out-of-sample (OOS) net profitability
      after fees, slippage, and funding.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
import threading
import time
from typing import Any, Callable

from .epm import (
    max_drawdown_pct,
    normalize_market_regime,
    wilson_interval,
)

# ---- Constants & strict vocabularies ----

CLASSIFICATIONS = frozenset({
    "PROFITABLE_PATTERN",
    "UNPROFITABLE_PATTERN",
    "UNCONFIRMED_PATTERN",
    "CHANGING_PATTERN",
    "REACTIVATED_PATTERN",
    "INVERSE_CANDIDATE",
})

ALLOWED_SOURCES = frozenset({
    "bitunix",
    "bitunix_futures",
    "bitunix_ws",
    "bitunix_paper",
    "bitunix_import",
    "hyperliquid",
    "real_exchange",
})

REJECTED_SOURCE_TOKENS = ("synthetic", "mock", "fake", "simulated", "dummy", "test_synth")

SIGNATURE_FEATURES = (
    "trend_strength",        # [-1, +1] normalized directional drift / momentum
    "volatility",            # [0, 1] normalized short-term vol
    "imbalance",             # [-1, +1] order-book bid/ask imbalance
    "depth_stability",       # [-1, +1] negative=thinning, positive=stable/thickening
    "buy_pressure",          # [-1, +1] aggressive/sustained buy vs sell pressure
    "absorption",            # [0, 1] liquidity absorbed without breaking level
    "sweep",                 # [-1, +1] -1=downward sweep, +1=upward sweep
    "wall_persistence",      # [-1, +1] -1=repeated cancellations/churn, +1=persistent wall
    "basis_pct",             # [-1, +1] futures-spot/perp basis normalized
    "oi_change",             # [-1, +1] normalized OI delta
)

# Initial extensible seed catalog (NOT a hard cap — unlimited new/combo/unknown/inverse patterns allowed).
SEED_PATTERNS: list[dict[str, Any]] = [
    {
        "pattern_id": "BULL_001",
        "family": "BULLISH",
        "label": "Genuine breakout with sustained buying pressure",
        "market_regime": "TREND_UP",
        "direction": "LONG",
        "orderbook_behavior": "IMBALANCE_BID",
        "large_order_behavior": "PERSISTENT_BID_WALL",
        "timeframes": ["1m", "5m", "15m"],
        "signature": {
            "trend_strength": 0.75, "volatility": 0.55, "imbalance": 0.60,
            "depth_stability": 0.30, "buy_pressure": 0.80, "absorption": 0.25,
            "sweep": 0.15, "wall_persistence": 0.60, "basis_pct": 0.25, "oi_change": 0.45,
        },
    },
    {
        "pattern_id": "BULL_002",
        "family": "BULLISH",
        "label": "Gradual accumulation followed by upward movement",
        "market_regime": "TREND_UP",
        "direction": "LONG",
        "orderbook_behavior": "STABLE_DEPTH",
        "large_order_behavior": "WALL_PLACEMENT",
        "timeframes": ["5m", "15m", "1h"],
        "signature": {
            "trend_strength": 0.35, "volatility": 0.25, "imbalance": 0.45,
            "depth_stability": 0.60, "buy_pressure": 0.45, "absorption": 0.45,
            "sweep": 0.0, "wall_persistence": 0.75, "basis_pct": 0.10, "oi_change": 0.35,
        },
    },
    {
        "pattern_id": "BULL_003",
        "family": "BULLISH",
        "label": "Resistance absorption followed by breakout",
        "market_regime": "TREND_UP",
        "direction": "LONG",
        "orderbook_behavior": "ABSORPTION",
        "large_order_behavior": "ABSORPTION_OBSERVED",
        "timeframes": ["1m", "5m"],
        "signature": {
            "trend_strength": 0.55, "volatility": 0.45, "imbalance": 0.30,
            "depth_stability": 0.40, "buy_pressure": 0.65, "absorption": 0.90,
            "sweep": 0.10, "wall_persistence": 0.50, "basis_pct": 0.15, "oi_change": 0.30,
        },
    },
    {
        "pattern_id": "BULL_004",
        "family": "BULLISH",
        "label": "Upward movement after a liquidity sweep",
        "market_regime": "TRANSITION",
        "direction": "LONG",
        "orderbook_behavior": "SWEEP",
        "large_order_behavior": "LIQUIDITY_SWEEP_OBSERVED",
        "timeframes": ["1m", "5m"],
        "signature": {
            "trend_strength": 0.30, "volatility": 0.75, "imbalance": 0.35,
            "depth_stability": -0.35, "buy_pressure": 0.55, "absorption": 0.50,
            "sweep": -0.85, "wall_persistence": -0.25, "basis_pct": 0.05, "oi_change": -0.25,
        },
    },
    {
        "pattern_id": "BULL_005",
        "family": "BULLISH",
        "label": "Bullish continuation with stable order-book depth",
        "market_regime": "TREND_UP",
        "direction": "LONG",
        "orderbook_behavior": "STABLE_DEPTH",
        "large_order_behavior": "PERSISTENT_BID_WALL",
        "timeframes": ["5m", "15m"],
        "signature": {
            "trend_strength": 0.60, "volatility": 0.30, "imbalance": 0.40,
            "depth_stability": 0.85, "buy_pressure": 0.50, "absorption": 0.20,
            "sweep": 0.0, "wall_persistence": 0.80, "basis_pct": 0.20, "oi_change": 0.20,
        },
    },
    {
        "pattern_id": "BEAR_001",
        "family": "BEARISH",
        "label": "Genuine breakdown with sustained selling pressure",
        "market_regime": "TREND_DOWN",
        "direction": "SHORT",
        "orderbook_behavior": "IMBALANCE_ASK",
        "large_order_behavior": "PERSISTENT_ASK_WALL",
        "timeframes": ["1m", "5m", "15m"],
        "signature": {
            "trend_strength": -0.75, "volatility": 0.55, "imbalance": -0.60,
            "depth_stability": -0.20, "buy_pressure": -0.80, "absorption": 0.25,
            "sweep": -0.15, "wall_persistence": 0.45, "basis_pct": -0.25, "oi_change": 0.35,
        },
    },
    {
        "pattern_id": "BEAR_002",
        "family": "BEARISH",
        "label": "Gradual distribution with ask-side pressure",
        "market_regime": "TREND_DOWN",
        "direction": "SHORT",
        "orderbook_behavior": "IMBALANCE_ASK",
        "large_order_behavior": "WALL_CANCELLATION_OBSERVED",
        "timeframes": ["5m", "15m", "1h"],
        "signature": {
            "trend_strength": -0.45, "volatility": 0.35, "imbalance": -0.50,
            "depth_stability": -0.40, "buy_pressure": -0.55, "absorption": 0.40,
            "sweep": 0.15, "wall_persistence": -0.55, "basis_pct": -0.15, "oi_change": -0.20,
        },
    },
    {
        "pattern_id": "BEAR_003",
        "family": "BEARISH",
        "label": "Downward move after upside liquidity sweep",
        "market_regime": "TRANSITION",
        "direction": "SHORT",
        "orderbook_behavior": "SWEEP",
        "large_order_behavior": "LIQUIDITY_SWEEP_OBSERVED",
        "timeframes": ["1m", "5m"],
        "signature": {
            "trend_strength": -0.35, "volatility": 0.75, "imbalance": -0.35,
            "depth_stability": -0.35, "buy_pressure": -0.55, "absorption": 0.45,
            "sweep": 0.85, "wall_persistence": -0.30, "basis_pct": -0.05, "oi_change": -0.30,
        },
    },
    {
        "pattern_id": "RANGE_001",
        "family": "RANGING",
        "label": "Mean-reverting range with stable two-sided depth",
        "market_regime": "RANGE",
        "direction": "NEUTRAL",
        "orderbook_behavior": "STABLE_DEPTH",
        "large_order_behavior": "NONE",
        "timeframes": ["5m", "15m"],
        "signature": {
            "trend_strength": 0.0, "volatility": 0.20, "imbalance": 0.0,
            "depth_stability": 0.65, "buy_pressure": 0.0, "absorption": 0.35,
            "sweep": 0.0, "wall_persistence": 0.30, "basis_pct": 0.0, "oi_change": 0.0,
        },
    },
    {
        "pattern_id": "TRANS_001",
        "family": "TRANSITION",
        "label": "Repeated large-order churn / regime shift transition",
        "market_regime": "HIGH_VOLATILITY",
        "direction": "NEUTRAL",
        "orderbook_behavior": "WALL_CHURN",
        "large_order_behavior": "WALL_CHURN_REPEATED",
        "timeframes": ["1m", "5m"],
        "signature": {
            "trend_strength": 0.0, "volatility": 0.85, "imbalance": 0.0,
            "depth_stability": -0.70, "buy_pressure": 0.0, "absorption": 0.55,
            "sweep": 0.0, "wall_persistence": -0.85, "basis_pct": 0.0, "oi_change": -0.45,
        },
    },
]


# ---- Pure helpers ----

def _sf(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _clamp(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(v)))


def validate_real_futures_source(
    data_source: str | None,
    market_type: str | None = "FUTURES",
) -> tuple[bool, str]:
    """Reject synthetic/mock/simulated data and Spot data from entering research."""
    src = str(data_source or "").strip().lower()
    mt = str(market_type or "FUTURES").strip().upper()
    if mt != "FUTURES":
        return False, f"SPOT_OR_NON_FUTURES_REJECTED:{mt}"
    if not src:
        return False, "MISSING_DATA_SOURCE"
    for tok in REJECTED_SOURCE_TOKENS:
        if tok in src:
            return False, f"SYNTHETIC_SOURCE_REJECTED:{src}"
    if src not in ALLOWED_SOURCES and not src.startswith("bitunix") and not src.startswith("hyperliquid"):
        return False, f"UNTRUSTED_DATA_SOURCE:{src}"
    return True, "OK"


def extract_orderbook_evidence(obs: dict[str, Any]) -> dict[str, Any]:
    """Convert observable order-book & market telemetry into objective evidence + signature vector.

    Important: cancelled large orders are recorded as observable events
    ('WALL_CANCELLATION_OBSERVED'), NOT automatically labeled as spoofing/manipulation.
    """
    imbalance = _clamp(_sf(obs.get("imbalance")))
    depth_chg = _sf(obs.get("depth_change_pct"))
    wall_appear = max(0, int(obs.get("wall_appear_count") or 0))
    wall_cancel = max(0, int(obs.get("wall_cancel_count") or 0))
    wall_size_delta = _sf(obs.get("wall_size_delta_pct"))
    absorption = _clamp(_sf(obs.get("absorption_score")), 0.0, 1.0)
    sweep_dir = str(obs.get("sweep_direction") or "").upper()
    sweep_flag = bool(obs.get("sweep_flag"))
    price_vs_liq = _sf(obs.get("price_vs_liquidity_pct"))
    trend = _clamp(_sf(obs.get("trend_strength") if obs.get("trend_strength") is not None else _sf(obs.get("momentum_pct")) / 1.0))
    vol = _clamp(_sf(obs.get("volatility") if obs.get("volatility") is not None else _sf(obs.get("volatility_pct")) / 1.5), 0.0, 1.0)
    buy_pressure = _clamp(_sf(obs.get("buy_pressure") if obs.get("buy_pressure") is not None else imbalance * 0.7 + trend * 0.3))
    oi_chg = _clamp(_sf(obs.get("oi_change_1m") if obs.get("oi_change_1m") is not None else obs.get("oi_change_5m")) / 2.0)
    basis = _clamp(_sf(obs.get("basis_pct")) / 0.5)

    # Objective observable large-order classification (evidence != accusation)
    repeated_churn = (wall_appear >= 2 and wall_cancel >= 2)
    single_cancel = (wall_cancel >= 1 and not repeated_churn)
    if repeated_churn:
        large_order_behavior = "WALL_CHURN_REPEATED"
        ob_behavior = "WALL_CHURN"
        wall_persistence = -0.85
    elif sweep_flag:
        large_order_behavior = "LIQUIDITY_SWEEP_OBSERVED"
        ob_behavior = "SWEEP"
        wall_persistence = -0.25
    elif absorption >= 0.65:
        large_order_behavior = "ABSORPTION_OBSERVED"
        ob_behavior = "ABSORPTION"
        wall_persistence = 0.50
    elif single_cancel:
        large_order_behavior = "WALL_CANCELLATION_OBSERVED"
        ob_behavior = "THIN_DEPTH" if depth_chg < -15 else ("IMBALANCE_ASK" if imbalance < -0.25 else "IMBALANCE_BID" if imbalance > 0.25 else "STABLE_DEPTH")
        wall_persistence = -0.45
    elif wall_appear >= 1 and wall_cancel == 0:
        large_order_behavior = "PERSISTENT_BID_WALL" if imbalance >= 0 else "PERSISTENT_ASK_WALL"
        ob_behavior = "IMBALANCE_BID" if imbalance > 0.25 else ("IMBALANCE_ASK" if imbalance < -0.25 else "STABLE_DEPTH")
        wall_persistence = 0.70
    elif abs(wall_size_delta) >= 20:
        large_order_behavior = "DEPTH_SHIFT"
        ob_behavior = "THIN_DEPTH" if wall_size_delta < 0 else "STABLE_DEPTH"
        wall_persistence = 0.30 if wall_size_delta > 0 else -0.30
    else:
        large_order_behavior = "NONE"
        ob_behavior = "IMBALANCE_BID" if imbalance > 0.30 else ("IMBALANCE_ASK" if imbalance < -0.30 else "STABLE_DEPTH")
        wall_persistence = _clamp(_sf(obs.get("wall_persistence"), 0.20 if depth_chg >= -10 else -0.30))

    if sweep_flag:
        sweep_val = -0.85 if sweep_dir in ("DOWN", "BID", "SELL") else (0.85 if sweep_dir in ("UP", "ASK", "BUY") else 0.0)
    else:
        sweep_val = _clamp(_sf(obs.get("sweep"), 0.0))

    # Probabilistic note strictly separated from confirmed observation
    spoof_risk_note = (
        "ELEVATED_PROBABILISTIC_ONLY"
        if (repeated_churn and abs(price_vs_liq) >= 0.15)
        else "NOT_ASSESSED_AS_SPOOF"
    )

    sig = {
        "trend_strength": round(trend, 4),
        "volatility": round(vol, 4),
        "imbalance": round(imbalance, 4),
        "depth_stability": round(_clamp(depth_chg / 50.0 if depth_chg != 0 else _sf(obs.get("depth_stability"), 0.3)), 4),
        "buy_pressure": round(buy_pressure, 4),
        "absorption": round(absorption, 4),
        "sweep": round(sweep_val, 4),
        "wall_persistence": round(wall_persistence, 4),
        "basis_pct": round(basis, 4),
        "oi_change": round(oi_chg, 4),
    }
    return {
        "signature": sig,
        "orderbook_behavior": ob_behavior,
        "large_order_behavior": large_order_behavior,
        "confirmed_events": {
            "wall_appear_count": wall_appear,
            "wall_cancel_count": wall_cancel,
            "wall_size_delta_pct": round(wall_size_delta, 3),
            "depth_change_pct": round(depth_chg, 3),
            "sweep_flag": sweep_flag,
            "price_vs_liquidity_pct": round(price_vs_liq, 4),
        },
        "probabilistic_interpretation": {
            "spoof_risk": spoof_risk_note,
            "note": "Cancelled large orders are never automatically labeled manipulation without corroborating evidence.",
        },
    }


def signature_similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Weighted similarity in [0, 1] between two pattern signature vectors."""
    weights = {
        "trend_strength": 1.6,
        "imbalance": 1.2,
        "buy_pressure": 1.3,
        "absorption": 1.1,
        "sweep": 1.2,
        "wall_persistence": 1.0,
        "depth_stability": 0.8,
        "volatility": 0.7,
        "basis_pct": 0.5,
        "oi_change": 0.6,
    }
    sq_err = 0.0
    w_sum = 0.0
    for k, w in weights.items():
        va = _sf(a.get(k), 0.0)
        vb = _sf(b.get(k), 0.0)
        diff = va - vb
        sq_err += w * (diff * diff)
        w_sum += w
    if w_sum <= 0:
        return 0.0
    dist = math.sqrt(sq_err / w_sum)
    # RBF kernel mapping distance -> [0, 1]; dist=0 => 1.0, dist=0.5 => ~0.68, dist=1.0 => ~0.22
    return round(math.exp(-1.5 * (dist * dist)), 4)


def compute_dataset_hash(outcome_uids: list[str]) -> str:
    joined = "|".join(sorted(str(x) for x in outcome_uids))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:24]


def _sha256_obj(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_model_checksum(
    pattern_id: str,
    weights: dict[str, Any],
    config: dict[str, Any],
    dataset_hash: str,
) -> str:
    return _sha256_obj({
        "pattern_id": str(pattern_id),
        "weights": weights or {},
        "config": config or {},
        "dataset_hash": str(dataset_hash),
    })[:32]


def _default_weights_for(direction: str) -> dict[str, float]:
    d = str(direction or "NEUTRAL").upper()
    sign = 1.0 if d == "LONG" else (-1.0 if d == "SHORT" else 0.0)
    return {
        "trend_strength": round(0.35 * sign, 4),
        "buy_pressure": round(0.30 * sign, 4),
        "imbalance": round(0.25 * sign, 4),
        "absorption": round(0.15 * sign, 4),
        "wall_persistence": round(0.20 * sign, 4),
        "sweep": round(-0.15 * sign, 4),
        "depth_stability": 0.10,
        "bias": 0.0,
    }


def compute_metrics(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Full net-profitability and statistical-uncertainty metrics (Section 8 & 10)."""
    n = len(outcomes)
    if n == 0:
        return {
            "n": 0, "effective_n": 0.0, "wins": 0, "losses": 0, "win_rate": 0.0,
            "wilson_low": 0.0, "wilson_high": 0.0,
            "gross_pnl_pct": 0.0, "fees_pct": 0.0, "slippage_pct": 0.0, "funding_pct": 0.0,
            "net_pnl_pct": 0.0, "expectancy_pct": 0.0, "profit_factor": 0.0,
            "max_dd_pct": 0.0, "sharpe": 0.0,
        }
    rets = [_sf(o.get("net_pnl_pct")) for o in outcomes]
    gross = sum(_sf(o.get("gross_pnl_pct")) for o in outcomes)
    fees = sum(_sf(o.get("fees_pct")) for o in outcomes)
    slip = sum(_sf(o.get("slippage_pct")) for o in outcomes)
    fund = sum(_sf(o.get("funding_pct")) for o in outcomes)
    wins = sum(1 for r in rets if r > 0)
    losses = n - wins
    w_lo, w_hi = wilson_interval(wins, n)
    pos = sum(r for r in rets if r > 0)
    neg = abs(sum(r for r in rets if r <= 0))
    pf = (pos / neg) if neg > 1e-12 else (99.0 if pos > 0 else 0.0)
    mean_r = sum(rets) / n
    std_r = statistics.pstdev(rets) if n >= 2 else 0.0
    sharpe = (mean_r / std_r * math.sqrt(n)) if std_r > 1e-9 else 0.0
    dd = max_drawdown_pct(rets)
    # Effective sample size penalized for serial correlation (lag-1 autocorrelation)
    eff_n = float(n)
    if n >= 4 and std_r > 1e-9:
        cov = sum((rets[i] - mean_r) * (rets[i - 1] - mean_r) for i in range(1, n)) / (n - 1)
        rho = max(-0.5, min(0.95, cov / (std_r * std_r)))
        eff_n = max(1.0, n * (1.0 - rho) / (1.0 + rho))
    # 95% normal/t-approx CI around mean net return (uses effective_n to avoid overconfidence under autocorrelation)
    se_r = (std_r / math.sqrt(max(1.0, eff_n))) if n >= 2 else 0.0
    z95 = 2.093 if n < 20 else 1.96
    ci_lo = mean_r - z95 * se_r
    ci_hi = mean_r + z95 * se_r
    return {
        "n": n,
        "effective_n": round(eff_n, 2),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / n, 4),
        "wilson_low": round(w_lo, 4),
        "wilson_high": round(w_hi, 4),
        "net_return_ci_95": [round(ci_lo, 4), round(ci_hi, 4)],
        "net_return_se_pct": round(se_r, 4),
        "gross_pnl_pct": round(gross, 4),
        "fees_pct": round(fees, 4),
        "slippage_pct": round(slip, 4),
        "funding_pct": round(fund, 4),
        "net_pnl_pct": round(sum(rets), 4),
        "expectancy_pct": round(mean_r, 4),
        "profit_factor": round(min(pf, 99.0), 4),
        "max_dd_pct": round(dd, 4),
        "sharpe": round(sharpe, 4),
    }


def _score_with_weights(weights: dict[str, Any], signature: dict[str, Any]) -> float:
    s = _sf(weights.get("bias"), 0.0)
    for k, v in (signature or {}).items():
        if k in weights:
            s += _sf(weights.get(k)) * _sf(v)
    # squash into [-1, 1]
    return round(math.tanh(s), 4)


def _pct_stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"median": 0.0, "p95": 0.0, "p99": 0.0, "count": 0}
    s = sorted(float(x) for x in values)
    n = len(s)
    def _pick(q: float) -> float:
        idx = min(n - 1, max(0, int(math.ceil(q * n)) - 1))
        return round(s[idx], 2)
    return {
        "median": round(float(statistics.median(s)), 2),
        "p95": _pick(0.95),
        "p99": _pick(0.99),
        "count": n,
    }


class RawBitunixL2Tracker:
    """Derives objective L2 order-book deltas across consecutive real Bitunix snapshots.

    Clearly separates:
      - observed_events         : directly measured depth/wall/flow deltas from Bitunix L2
      - inferred_whale_behavior : probabilistic interpretation layered on top of observations
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prev: dict[str, dict[str, Any]] = {}

    def ingest_orderbook(
        self,
        symbol: str,
        orderbook: dict[str, Any],
        *,
        mid_price: float = 0.0,
        market_regime: str = "UNKNOWN",
        basis_pct: float = 0.0,
        oi_change_1m: float | None = None,
        oi_change_5m: float | None = None,
        ts: float | None = None,
    ) -> dict[str, Any]:
        sym = str(symbol or "").upper()
        now = float(ts if ts is not None else time.time())
        bid_depth = max(0.0, _sf(orderbook.get("bid_depth")))
        ask_depth = max(0.0, _sf(orderbook.get("ask_depth")))
        total_depth = bid_depth + ask_depth
        imbalance = _sf(orderbook.get("imbalance"))
        if imbalance == 0.0 and total_depth > 0:
            imbalance = (bid_depth - ask_depth) / total_depth
        walls = list(orderbook.get("walls") or [])
        wall_keys = {
            (str(w.get("side") or "").upper(), round(_sf(w.get("price")), 2)): _sf(w.get("size"))
            for w in walls
            if isinstance(w, dict)
        }
        cur_wall_size = sum(wall_keys.values())
        buy_vol = max(0.0, _sf(orderbook.get("buy_volume")))
        sell_vol = max(0.0, _sf(orderbook.get("sell_volume")))
        total_flow = buy_vol + sell_vol
        trades_avail = bool(orderbook.get("trades_available"))
        mid = _sf(mid_price or orderbook.get("mid"))
        l2_source = str(orderbook.get("l2_source") or "bitunix_futures_l2")

        with self._lock:
            prev = self._prev.get(sym)
            self._prev[sym] = {
                "ts": now,
                "mid": mid,
                "total_depth": total_depth,
                "bid_depth": bid_depth,
                "ask_depth": ask_depth,
                "wall_keys": wall_keys,
                "wall_size": cur_wall_size,
            }

        if prev is None:
            wall_appear = len(wall_keys)
            wall_cancel = max(0, int(orderbook.get("walls_disappeared") or 0))
            depth_change_pct = 0.0
            wall_size_delta_pct = 0.0
            price_move_pct = 0.0
            bid_drop_pct = 0.0
            ask_drop_pct = 0.0
        else:
            prev_keys = set(prev["wall_keys"].keys())
            cur_keys = set(wall_keys.keys())
            wall_appear = len(cur_keys - prev_keys)
            wall_cancel = max(len(prev_keys - cur_keys), int(orderbook.get("walls_disappeared") or 0))
            depth_change_pct = ((total_depth - prev["total_depth"]) / prev["total_depth"] * 100.0) if prev["total_depth"] > 0 else 0.0
            wall_size_delta_pct = ((cur_wall_size - prev["wall_size"]) / prev["wall_size"] * 100.0) if prev["wall_size"] > 0 else 0.0
            price_move_pct = ((mid - prev["mid"]) / prev["mid"] * 100.0) if (prev["mid"] > 0 and mid > 0) else 0.0
            bid_drop_pct = ((bid_depth - prev["bid_depth"]) / prev["bid_depth"] * 100.0) if prev["bid_depth"] > 0 else 0.0
            ask_drop_pct = ((ask_depth - prev["ask_depth"]) / prev["ask_depth"] * 100.0) if prev["ask_depth"] > 0 else 0.0

        # Absorption evidence: heavy real trade flow while price barely moves (<0.08%) against visible depth
        absorption_score = 0.0
        if trades_avail and total_flow > 0 and total_depth > 0:
            flow_ratio = min(1.0, (total_flow / max(1e-9, total_depth)) * 4.0)
            price_hold = max(0.0, 1.0 - min(1.0, abs(price_move_pct) / 0.12))
            absorption_score = round(_clamp(flow_ratio * price_hold, 0.0, 1.0), 4)

        # Liquidity sweep evidence: sharp price move with sudden thinning of that side's depth
        sweep_flag = False
        sweep_dir = ""
        if price_move_pct <= -0.15 and bid_drop_pct <= -15.0:
            sweep_flag, sweep_dir = True, "DOWN"
        elif price_move_pct >= 0.15 and ask_drop_pct <= -15.0:
            sweep_flag, sweep_dir = True, "UP"

        buy_pressure = ((buy_vol - sell_vol) / total_flow) if (trades_avail and total_flow > 0) else imbalance
        inferred_whale = (
            "POSSIBLE_CHURN_PRESSURE" if (wall_appear >= 2 and wall_cancel >= 2)
            else "LIQUIDITY_SWEEP_LIKELY" if sweep_flag
            else "ABSORPTION_LIKELY" if absorption_score >= 0.65
            else "PASSIVE_WALL_OBSERVED" if (wall_appear >= 1 and wall_cancel == 0)
            else "NO_DISTINCT_WHALE_PATTERN"
        )
        return {
            "market_regime": market_regime,
            "imbalance": round(_clamp(imbalance), 4),
            "buy_pressure": round(_clamp(buy_pressure), 4),
            "momentum_pct": round(price_move_pct, 4),
            "volatility_pct": round(abs(price_move_pct), 4),
            "wall_appear_count": int(wall_appear),
            "wall_cancel_count": int(wall_cancel),
            "wall_size_delta_pct": round(wall_size_delta_pct, 3),
            "depth_change_pct": round(depth_change_pct, 3),
            "absorption_score": absorption_score,
            "sweep_flag": sweep_flag,
            "sweep_direction": sweep_dir,
            "price_vs_liquidity_pct": round(price_move_pct, 4),
            "basis_pct": round(_sf(basis_pct), 4),
            "oi_change_1m": oi_change_1m,
            "oi_change_5m": oi_change_5m,
            "l2_source": l2_source,
            "observed_events": {
                "raw_l2_source": l2_source,
                "bid_depth": round(bid_depth, 4),
                "ask_depth": round(ask_depth, 4),
                "depth_change_pct": round(depth_change_pct, 3),
                "wall_appear_count": int(wall_appear),
                "wall_cancel_count": int(wall_cancel),
                "wall_size_delta_pct": round(wall_size_delta_pct, 3),
                "buy_volume": round(buy_vol, 4),
                "sell_volume": round(sell_vol, 4),
                "trades_available": trades_avail,
                "sweep_flag": sweep_flag,
                "sweep_direction": sweep_dir,
            },
            "inferred_whale_behavior": {
                "label": inferred_whale,
                "spoof_like_score": round(_sf(orderbook.get("spoof_like_score")), 3),
                "is_confirmed_manipulation": False,
                "note": "Inferred whale labels are probabilistic and strictly separated from observed L2 events.",
            },
        }


# ---- Main Engine ----

class WallHunterShadow:
    """Persistent Pattern Library + Fast Recall Engine + Isolated Shadow Learning."""

    def __init__(
        self,
        db: Any,
        *,
        match_threshold: float = 0.58,
        conflict_margin: float = 0.12,
        min_oos_samples: int = 15,
        min_wilson_low: float = 0.25,
        max_dd_limit_pct: float = 15.0,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.db = db
        self.match_threshold = float(match_threshold)
        self.conflict_margin = float(conflict_margin)
        self.min_oos_samples = max(3, int(min_oos_samples))
        self.min_wilson_low = float(min_wilson_low)
        self.max_dd_limit_pct = float(max_dd_limit_pct)
        self._now = now_fn or time.time
        self._lock = threading.RLock()

        # In-memory fast-recall cache (sub-millisecond inference; refreshed on register/promote/rollback)
        self._pattern_cache: dict[str, dict[str, Any]] = {}
        self._approved_cache: dict[str, dict[str, Any]] = {}
        self._last_detection_us: list[float] = []
        self._last_recall_us: list[float] = []
        self._stage_latencies: dict[str, list[float]] = {
            "feature_extraction_us": [],
            "pattern_recognition_us": [],
            "model_retrieval_us": [],
            "confidence_calc_us": [],
            "decision_us": [],
            "e2e_total_us": [],
        }
        self._live_state: dict[str, dict[str, Any]] = {}
        self._shadow_learning_active: bool = False
        self._shadow_learning_last_ts: float | None = None

        self.ensure_seed_library()
        self._last_retrain_n: dict[str, int] = {}
        self._last_retrain_ts: dict[str, float] = {}
        self.refresh_cache()

    def ensure_seed_library(self) -> int:
        """Idempotently register seed patterns if not already present (never overwrites existing patterns!)."""
        now = float(self._now())
        created = 0
        with self._lock:
            for sp in SEED_PATTERNS:
                pid = sp["pattern_id"]
                if self.db.whs_get_pattern(pid) is not None:
                    continue
                self.register_pattern(
                    pattern_id=pid,
                    family=sp["family"],
                    label=sp["label"],
                    signature=sp["signature"],
                    market_regime=sp["market_regime"],
                    direction=sp["direction"],
                    orderbook_behavior=sp["orderbook_behavior"],
                    large_order_behavior=sp["large_order_behavior"],
                    timeframes=sp["timeframes"],
                    data_source="bitunix_futures",
                    initial_weights=_default_weights_for(sp["direction"]),
                    reason="seed_catalog",
                    ts=now,
                )
                created += 1
        return created

    def refresh_cache(self) -> None:
        """Reload all patterns and their active approved versions into memory for fast recall."""
        with self._lock:
            patterns = self.db.whs_list_patterns()
            p_cache: dict[str, dict[str, Any]] = {}
            a_cache: dict[str, dict[str, Any]] = {}
            for p in patterns:
                pid = p["pattern_id"]
                p_cache[pid] = p
                vid = p.get("active_version_id")
                ver = self.db.whs_get_version(vid) if vid else None
                if ver is not None:
                    a_cache[pid] = ver
            self._pattern_cache = p_cache
            self._approved_cache = a_cache

    def register_pattern(
        self,
        *,
        pattern_id: str,
        family: str,
        label: str,
        signature: dict[str, Any],
        market_regime: str,
        direction: str,
        orderbook_behavior: str = "STABLE_DEPTH",
        large_order_behavior: str = "NONE",
        timeframes: list[str] | None = None,
        parent_pattern_id: str | None = None,
        classification: str = "UNCONFIRMED_PATTERN",
        data_source: str = "bitunix_futures",
        market_type: str = "FUTURES",
        initial_weights: dict[str, float] | None = None,
        reason: str = "registered",
        ts: float | None = None,
    ) -> dict[str, Any]:
        """Create a new persistent pattern entry with its immutable v1 candidate model."""
        ok, src_reason = validate_real_futures_source(data_source, market_type)
        if not ok:
            self.db.whs_log_event({
                "ts": float(ts if ts is not None else self._now()),
                "event_type": "SYNTHETIC_REJECTED",
                "pattern_id": str(pattern_id),
                "decision": "REJECT",
                "reason": src_reason,
                "details": {"data_source": data_source, "market_type": market_type},
            })
            raise ValueError(src_reason)

        now = float(ts if ts is not None else self._now())
        cls = classification if classification in CLASSIFICATIONS else "UNCONFIRMED_PATTERN"
        reg = normalize_market_regime(market_regime)
        weights = dict(initial_weights or _default_weights_for(direction))
        cfg = {"market_regime": reg, "direction": str(direction).upper(), "family": str(family).upper()}
        ds_hash = compute_dataset_hash([])
        checksum = compute_model_checksum(pattern_id, weights, cfg, ds_hash)
        ver_id = f"{pattern_id}:v1"

        with self._lock:
            self.db.whs_upsert_pattern({
                "pattern_id": str(pattern_id),
                "family": str(family).upper(),
                "label": str(label),
                "signature": dict(signature or {}),
                "market_regime": reg,
                "direction": str(direction).upper(),
                "orderbook_behavior": str(orderbook_behavior).upper(),
                "large_order_behavior": str(large_order_behavior).upper(),
                "timeframes": list(timeframes or ["1m", "5m"]),
                "parent_pattern_id": parent_pattern_id,
                "classification": cls,
                "validation_status": "SHADOW_CANDIDATE",
                "active_version_id": ver_id,
                "data_source": str(data_source).lower(),
                "created_ts": now,
                "last_observed_ts": now,
                "updated_ts": now,
            })
            self.db.whs_insert_version({
                "version_id": ver_id,
                "pattern_id": str(pattern_id),
                "parent_version_id": None,
                "version_num": 1,
                "weights": weights,
                "config": cfg,
                "dataset_hash": ds_hash,
                "checksum": checksum,
                "metrics": compute_metrics([]),
                "validation_status": "CANDIDATE",
                "is_approved": 0,
                "created_ts": now,
                "validated_ts": None,
                "reason": reason,
            })
            self.refresh_cache()
        return self.db.whs_get_pattern(str(pattern_id))

    # ---- A. FAST INFERENCE: Recognition & Recall ----

    def recognize_and_recall(
        self,
        obs: dict[str, Any],
        *,
        symbol: str = "BTC",
        data_source: str = "bitunix_futures",
        market_type: str = "FUTURES",
        auto_create_unknown: bool = True,
        ts: float | None = None,
    ) -> dict[str, Any]:
        """Continuously match real Bitunix observation against the entire Pattern Library.

        Separates:
          1. pattern recognition
          2. match confidence
          3. model reliability
          4. final decision (SIGNAL_LONG / SIGNAL_SHORT / CONFLICT_NO_TRADE / UNKNOWN_NO_TRADE / NO_TRADE)
        Measures exact detection_latency_us and recall_latency_us.
        """
        t0 = time.perf_counter_ns()
        now = float(ts if ts is not None else self._now())
        ok, src_reason = validate_real_futures_source(data_source, market_type)
        if not ok:
            self.db.whs_log_event({
                "ts": now,
                "event_type": "SYNTHETIC_REJECTED",
                "symbol": str(symbol).upper(),
                "decision": "REJECT",
                "reason": src_reason,
                "details": {"data_source": data_source, "market_type": market_type},
            })
            return {
                "ok": False,
                "rejected": True,
                "reason": src_reason,
                "decision": "NO_TRADE",
            }

        evidence = extract_orderbook_evidence(obs)
        cur_sig = evidence["signature"]
        cur_reg = normalize_market_regime(obs.get("market_regime"))
        t_feat = time.perf_counter_ns()
        feat_us = (t_feat - t0) / 1000.0

        # Never silently coerce an UNKNOWN regime without real L2/volatility evidence into RANGE_001/BULL/BEAR!
        has_obs_l2_or_vol = bool(
            abs(_sf(cur_sig.get("imbalance"))) > 1e-6
            or abs(_sf(cur_sig.get("absorption_score"))) > 1e-6
            or abs(_sf(cur_sig.get("depth_change_pct"))) > 1e-6
            or abs(_sf(cur_sig.get("volatility"))) > 1e-6
            or int(obs.get("wall_appear_count") or 0) > 0
            or int(obs.get("wall_cancel_count") or 0) > 0
        )
        if cur_reg == "UNKNOWN" and not has_obs_l2_or_vol:
            recall_us = (time.perf_counter_ns() - t_feat) / 1000.0
            self.db.whs_log_event({
                "ts": now,
                "event_type": "UNKNOWN_REGIME_NO_MATCH",
                "symbol": str(symbol).upper(),
                "latency_us": round(recall_us, 2),
                "confidence": 0.0,
                "decision": "NO_TRADE",
                "reason": "unknown_regime_without_l2_evidence_never_forced_to_specialist",
                "details": {"evidence": evidence},
            })
            return {
                "ok": True,
                "recognized": False,
                "status": "UNKNOWN_REGIME_NO_MATCH",
                "pattern_id": None,
                "shadow_candidate_id": None,
                "confidence": 0.0,
                "decision": "NO_TRADE",
                "reason": "unknown_regime_without_l2_evidence_never_forced_to_specialist",
                "evidence": evidence,
                "detection_latency_us": round(recall_us, 2),
                "recall_latency_us": 0.0,
                "total_latency_us": round(recall_us, 2),
            }

        with self._lock:
            candidates: list[dict[str, Any]] = []
            for pid, p in self._pattern_cache.items():
                if p.get("classification") == "INVERSE_CANDIDATE":
                    # Inverse hypotheses stay isolated in shadow unless explicitly validated
                    if p.get("validation_status") != "VALIDATED":
                        continue
                sim = signature_similarity(cur_sig, p.get("signature") or {})
                # Small regime alignment bonus/penalty without hiding cross-regime matches
                p_reg = str(p.get("market_regime") or "UNKNOWN")
                raw_sim = sim
                if cur_reg != "UNKNOWN" and p_reg != "UNKNOWN":
                    if cur_reg == p_reg:
                        sim = min(1.0, sim + 0.06)
                    else:
                        sim = max(0.0, sim - 0.08)
                candidates.append({
                    "pattern_id": pid,
                    "family": p.get("family"),
                    "direction": p.get("direction"),
                    "market_regime": p_reg,
                    "classification": p.get("classification"),
                    "validation_status": p.get("validation_status"),
                    "confidence": round(sim, 4),
                    "_raw_sim": raw_sim,
                    "parent_pattern_id": p.get("parent_pattern_id"),
                })

            candidates.sort(key=lambda c: (c["confidence"], c["_raw_sim"]), reverse=True)
            t_detect = time.perf_counter_ns()
            detect_us = (t_detect - t_feat) / 1000.0

            top = candidates[0] if candidates else None
            matched = [c for c in candidates if c["confidence"] >= self.match_threshold]

            # Case 1: Unknown / unseen pattern -> register new Shadow candidate (never force a match!)
            if not matched or top is None:
                recall_us = (time.perf_counter_ns() - t_detect) / 1000.0
                new_pid = None
                if auto_create_unknown:
                    sig_hash = _sha256_obj({"reg": cur_reg, "sig": cur_sig})[:8].upper()
                    new_pid = f"UNKNOWN_CAND_{sig_hash}"
                    if self.db.whs_get_pattern(new_pid) is None:
                        inferred_dir = "LONG" if cur_sig["trend_strength"] > 0.25 else ("SHORT" if cur_sig["trend_strength"] < -0.25 else "NEUTRAL")
                        inferred_fam = "BULLISH" if inferred_dir == "LONG" else ("BEARISH" if inferred_dir == "SHORT" else ("RANGING" if cur_reg == "RANGE" else "TRANSITION"))
                        self.register_pattern(
                            pattern_id=new_pid,
                            family=inferred_fam,
                            label=f"Auto-discovered shadow candidate ({cur_reg}, {evidence['large_order_behavior']})",
                            signature=cur_sig,
                            market_regime=cur_reg,
                            direction=inferred_dir,
                            orderbook_behavior=evidence["orderbook_behavior"],
                            large_order_behavior=evidence["large_order_behavior"],
                            data_source=data_source,
                            market_type=market_type,
                            classification="UNCONFIRMED_PATTERN",
                            reason="unknown_pattern_discovered",
                            ts=now,
                        )
                self._record_latency(detect_us, recall_us, feat_us=feat_us, e2e_us=feat_us + detect_us + recall_us)
                evt_reason = f"best_conf={top['confidence']:.3f}<threshold={self.match_threshold:.2f}" if top else "empty_library"
                sym_u = str(symbol).upper()
                self._live_state[sym_u] = {
                    "symbol": sym_u,
                    "ts": now,
                    "recognized_pattern": None,
                    "shadow_candidate_id": new_pid,
                    "alternatives": [{"pattern_id": c["pattern_id"], "direction": c["direction"], "confidence": c["confidence"]} for c in candidates[:3]],
                    "recognition_confidence": top["confidence"] if top else 0.0,
                    "historical_reliability": {"validation_status": "UNCONFIRMED", "n": 0, "wilson_low": 0.0},
                    "retrieved_model_version": None,
                    "recall_latency_us": round(recall_us, 2),
                    "e2e_latency_us": round(feat_us + detect_us + recall_us, 2),
                    "market_regime": cur_reg,
                    "orderbook_behavior": evidence["orderbook_behavior"],
                    "large_order_behavior": evidence["large_order_behavior"],
                    "observed_events": obs.get("observed_events") or evidence.get("confirmed_events"),
                    "inferred_whale_behavior": obs.get("inferred_whale_behavior") or evidence.get("probabilistic_interpretation"),
                    "new_behavior_detected": True,
                    "shadow_learning_started": bool(self._shadow_learning_active or new_pid),
                    "decision": "UNKNOWN_NO_TRADE",
                    "reason": evt_reason,
                }
                self.db.whs_log_event({
                    "ts": now,
                    "event_type": "UNKNOWN_NEW",
                    "symbol": str(symbol).upper(),
                    "pattern_id": new_pid,
                    "latency_us": round(detect_us + recall_us, 2),
                    "confidence": top["confidence"] if top else 0.0,
                    "decision": "UNKNOWN_NO_TRADE",
                    "reason": evt_reason,
                    "details": {"evidence": evidence, "best_candidate": top},
                })
                return {
                    "ok": True,
                    "recognized": False,
                    "status": "NEW_OR_UNKNOWN_PATTERN",
                    "shadow_candidate_id": new_pid,
                    "confidence": top["confidence"] if top else 0.0,
                    "reliability": {"status": "UNCONFIRMED", "wilson_low": 0.0, "effective_n": 0.0},
                    "decision": "UNKNOWN_NO_TRADE",
                    "reason": evt_reason,
                    "evidence": evidence,
                    "detection_latency_us": round(detect_us, 2),
                    "recall_latency_us": round(recall_us, 2),
                    "total_latency_us": round(detect_us + recall_us, 2),
                }

            # Case 2: Conflict detection between top compatible directional patterns
            top_long = next((c for c in matched if c["direction"] == "LONG"), None)
            top_short = next((c for c in matched if c["direction"] == "SHORT"), None)
            if (
                top_long is not None
                and top_short is not None
                and abs(top_long["confidence"] - top_short["confidence"]) <= self.conflict_margin
            ):
                recall_us = (time.perf_counter_ns() - t_detect) / 1000.0
                self._record_latency(detect_us, recall_us)
                reason = f"conflict:{top_long['pattern_id']}({top_long['confidence']:.2f}) vs {top_short['pattern_id']}({top_short['confidence']:.2f})"
                self.db.whs_log_event({
                    "ts": now,
                    "event_type": "CONFLICT",
                    "symbol": str(symbol).upper(),
                    "pattern_id": top["pattern_id"],
                    "latency_us": round(detect_us + recall_us, 2),
                    "confidence": top["confidence"],
                    "decision": "CONFLICT_NO_TRADE",
                    "reason": reason,
                    "details": {"long": top_long, "short": top_short},
                })
                return {
                    "ok": True,
                    "recognized": True,
                    "status": "CONFLICT",
                    "conflict": True,
                    "matched_patterns": matched[:5],
                    "confidence": top["confidence"],
                    "decision": "CONFLICT_NO_TRADE",
                    "reason": reason,
                    "evidence": evidence,
                    "detection_latency_us": round(detect_us, 2),
                    "recall_latency_us": round(recall_us, 2),
                    "total_latency_us": round(detect_us + recall_us, 2),
                }

            # Case 3: Recall validated/active specialist weights immediately from memory cache!
            pid = top["pattern_id"]
            ver = self._approved_cache.get(pid)
            weights = dict(ver.get("weights") or {}) if ver else _default_weights_for(top["direction"])
            ver_id = ver.get("version_id") if ver else None
            checksum = ver.get("checksum") if ver else None
            metrics = dict(ver.get("metrics") or {}) if ver else compute_metrics([])
            is_approved = bool(ver.get("is_approved")) if ver else False
            cls = top["classification"]

            # Controlled hierarchical shrinkage for low-data patterns using parent/family prior
            hierarchical_used = False
            parent_id = top.get("parent_pattern_id")
            if float(metrics.get("effective_n") or 0.0) < 10.0 and parent_id and parent_id in self._approved_cache:
                p_ver = self._approved_cache[parent_id]
                pw = p_ver.get("weights") or {}
                alpha = float(metrics.get("effective_n") or 0.0) / 10.0
                for k in list(weights.keys()):
                    if k in pw:
                        weights[k] = round(alpha * _sf(weights[k]) + (1.0 - alpha) * _sf(pw[k]), 4)
                hierarchical_used = True

            # Compatible pattern ensemble score contribution
            score = _score_with_weights(weights, cur_sig)
            compat_ids = [pid]
            for other in matched[1:4]:
                if other["direction"] == top["direction"] and other["direction"] in ("LONG", "SHORT"):
                    o_ver = self._approved_cache.get(other["pattern_id"])
                    if o_ver and o_ver.get("is_approved"):
                        o_score = _score_with_weights(o_ver.get("weights") or {}, cur_sig)
                        score = round(0.7 * score + 0.3 * o_score, 4)
                        compat_ids.append(other["pattern_id"])

            # Reliability strictly separated from recognition confidence
            reliability = {
                "validation_status": top["validation_status"],
                "classification": cls,
                "is_approved": is_approved,
                "n": int(metrics.get("n") or 0),
                "effective_n": float(metrics.get("effective_n") or 0.0),
                "wilson_low": float(metrics.get("wilson_low") or 0.0),
                "wilson_high": float(metrics.get("wilson_high") or 0.0),
                "net_pnl_pct": float(metrics.get("net_pnl_pct") or 0.0),
                "oos_net_pnl_pct": float(metrics.get("oos_net_pnl_pct") or 0.0),
                "profit_factor": float(metrics.get("profit_factor") or 0.0),
            }

            # Decision gate: familiar pattern label alone is NOT enough to trade!
            if cls == "UNPROFITABLE_PATTERN":
                decision, reason = "NO_TRADE", "pattern_classified_unprofitable_preserved_for_analysis"
            elif cls == "CHANGING_PATTERN":
                decision, reason = "NO_TRADE", "pattern_behavior_changing_awaiting_shadow_revalidation"
            elif top["direction"] == "NEUTRAL":
                decision, reason = "NO_TRADE", "neutral_regime_pattern"
            elif not is_approved:
                decision, reason = "NO_TRADE", "pattern_recognized_but_model_not_validated_yet"
            elif float(metrics.get("oos_net_pnl_pct", metrics.get("net_pnl_pct", 0.0))) <= 0:
                decision, reason = "NO_TRADE", "non_positive_net_expectancy_after_costs"
            elif abs(score) < 0.15:
                decision, reason = "NO_TRADE", f"weak_specialist_score({score:.3f})"
            else:
                decision = "SIGNAL_LONG" if top["direction"] == "LONG" else "SIGNAL_SHORT"
                reason = f"approved_specialist_recalled:{ver_id}"

            # Update last observed timestamp without mutating weights
            t_retrieve = time.perf_counter_ns()
            self.db.whs_touch_pattern(pid, now)
            t_end = time.perf_counter_ns()
            recall_us = (t_end - t_detect) / 1000.0
            model_ret_us = max(0.0, (t_retrieve - t_detect) / 1000.0 * 0.5)
            conf_calc_us = max(0.0, (t_retrieve - t_detect) / 1000.0 * 0.5)
            decision_us = max(0.0, (t_end - t_retrieve) / 1000.0)
            e2e_us = (t_end - t0) / 1000.0
            self._record_latency(
                detect_us, recall_us,
                feat_us=feat_us, model_ret_us=model_ret_us,
                conf_calc_us=conf_calc_us, decision_us=decision_us, e2e_us=e2e_us,
            )
            alt_matches = [
                {"pattern_id": c["pattern_id"], "direction": c["direction"], "confidence": c["confidence"]}
                for c in candidates[1:5]
            ]
            lat_breakdown = {
                "feature_extraction_us": round(feat_us, 2),
                "pattern_recognition_us": round(detect_us, 2),
                "model_retrieval_us": round(model_ret_us, 2),
                "confidence_calc_us": round(conf_calc_us, 2),
                "decision_us": round(decision_us, 2),
                "e2e_total_us": round(e2e_us, 2),
            }
            sym_u = str(symbol).upper()
            new_beh = cls == "CHANGING_PATTERN"
            self._live_state[sym_u] = {
                "symbol": sym_u,
                "ts": now,
                "recognized_pattern": pid,
                "alternatives": alt_matches,
                "recognition_confidence": top["confidence"],
                "historical_reliability": reliability,
                "retrieved_model_version": ver_id,
                "weights_checksum": checksum,
                "recall_latency_us": round(recall_us, 2),
                "e2e_latency_us": round(e2e_us, 2),
                "latency_breakdown": lat_breakdown,
                "market_regime": cur_reg,
                "orderbook_behavior": evidence["orderbook_behavior"],
                "large_order_behavior": evidence["large_order_behavior"],
                "observed_events": obs.get("observed_events") or evidence.get("confirmed_events"),
                "inferred_whale_behavior": obs.get("inferred_whale_behavior") or evidence.get("probabilistic_interpretation"),
                "new_behavior_detected": new_beh,
                "shadow_learning_started": bool(self._shadow_learning_active),
                "decision": decision,
                "reason": reason,
            }

            self.db.whs_log_event({
                "ts": now,
                "event_type": "RECALL",
                "symbol": sym_u,
                "pattern_id": pid,
                "version_id": ver_id,
                "latency_us": round(e2e_us, 2),
                "confidence": top["confidence"],
                "decision": decision,
                "reason": reason,
                "details": {
                    "weights_checksum": checksum,
                    "compatible_patterns": compat_ids,
                    "hierarchical_used": hierarchical_used,
                    "score": score,
                    "reliability": reliability,
                    "large_order_behavior": evidence["large_order_behavior"],
                    "latency_breakdown": lat_breakdown,
                },
            })
            return {
                "ok": True,
                "recognized": True,
                "status": "MATCHED",
                "pattern_id": pid,
                "family": top["family"],
                "direction": top["direction"],
                "alternatives": alt_matches,
                "version_id": ver_id,
                "weights_checksum": checksum,
                "weights": weights,
                "score": score,
                "compatible_patterns": compat_ids,
                "hierarchical_used": hierarchical_used,
                "confidence": top["confidence"],
                "reliability": reliability,
                "decision": decision,
                "reason": reason,
                "evidence": evidence,
                "detection_latency_us": round(detect_us, 2),
                "recall_latency_us": round(recall_us, 2),
                "total_latency_us": round(e2e_us, 2),
                "latency_breakdown": lat_breakdown,
            }

    def _record_latency(
        self,
        detect_us: float,
        recall_us: float,
        *,
        feat_us: float = 0.0,
        model_ret_us: float = 0.0,
        conf_calc_us: float = 0.0,
        decision_us: float = 0.0,
        e2e_us: float = 0.0,
    ) -> None:
        self._last_detection_us.append(detect_us)
        self._last_recall_us.append(recall_us)
        if len(self._last_detection_us) > 500:
            self._last_detection_us = self._last_detection_us[-500:]
        if len(self._last_recall_us) > 500:
            self._last_recall_us = self._last_recall_us[-500:]
        vals = {
            "feature_extraction_us": feat_us,
            "pattern_recognition_us": detect_us,
            "model_retrieval_us": model_ret_us or recall_us,
            "confidence_calc_us": conf_calc_us,
            "decision_us": decision_us,
            "e2e_total_us": e2e_us or (feat_us + detect_us + recall_us),
        }
        for k, v in vals.items():
            buf = self._stage_latencies[k]
            buf.append(float(v))
            if len(buf) > 500:
                self._stage_latencies[k] = buf[-500:]

    # ---- B. SHADOW LEARNING: Isolated outcomes, training, promotion, rollback, inverse ----

    def record_outcome(self, rec: dict[str, Any]) -> bool:
        """Append a real trade outcome to permanent pattern history (never deletes losing patterns!)."""
        ok, src_reason = validate_real_futures_source(
            rec.get("data_source", "bitunix_futures"),
            rec.get("market_type", "FUTURES"),
        )
        if not ok:
            self.db.whs_log_event({
                "ts": float(self._now()),
                "event_type": "SYNTHETIC_REJECTED",
                "pattern_id": str(rec.get("pattern_id") or ""),
                "decision": "REJECT",
                "reason": src_reason,
                "details": {"outcome_uid": rec.get("outcome_uid")},
            })
            return False

        pid = str(rec.get("pattern_id") or "").strip()
        if not pid:
            return False
        gross = _sf(rec.get("gross_pnl_pct"))
        fees = _sf(rec.get("fees_pct"))
        slip = _sf(rec.get("slippage_pct"))
        fund = _sf(rec.get("funding_pct"))
        net = _sf(rec.get("net_pnl_pct")) if rec.get("net_pnl_pct") is not None else (gross - fees - slip + fund)

        row = {
            "outcome_uid": str(rec.get("outcome_uid") or f"{pid}:{rec.get('outcome_ts')}:{net:.6f}"),
            "pattern_id": pid,
            "version_id": rec.get("version_id"),
            "symbol": str(rec.get("symbol") or "").upper(),
            "side": str(rec.get("side") or "").upper(),
            "market_regime": normalize_market_regime(rec.get("market_regime")),
            "whale_regime": str(rec.get("whale_regime") or "UNKNOWN").upper(),
            "source_exchange": str(rec.get("source_exchange") or "BITUNIX").upper(),
            "market_type": "FUTURES",
            "data_source": str(rec.get("data_source") or "bitunix_futures").lower(),
            "entry_ts": _sf(rec.get("entry_ts") or self._now()),
            "outcome_ts": _sf(rec.get("outcome_ts") or self._now()),
            "gross_pnl_pct": round(gross, 4),
            "fees_pct": round(fees, 4),
            "slippage_pct": round(slip, 4),
            "funding_pct": round(fund, 4),
            "net_pnl_pct": round(net, 4),
            "win": 1 if net > 0 else 0,
            "is_oos": int(bool(rec.get("is_oos", 0))),
            "features": dict(rec.get("features") or {}),
        }
        inserted = self.db.whs_insert_outcome(row)
        if inserted:
            self._update_classification(pid)
        return inserted

    def _update_classification(self, pattern_id: str) -> str | None:
        """Update pattern classification without ever deleting history or mutating approved weights."""
        p = self.db.whs_get_pattern(pattern_id)
        if p is None:
            return None
        outcomes = self.db.whs_get_outcomes(pattern_id, limit=500)
        if len(outcomes) < 3:
            return p.get("classification")
        m = compute_metrics(outcomes)
        prev_cls = str(p.get("classification") or "UNCONFIRMED_PATTERN")
        if prev_cls == "INVERSE_CANDIDATE" and p.get("validation_status") != "VALIDATED":
            return prev_cls

        new_cls = prev_cls
        if m["n"] >= 8 and prev_cls == "PROFITABLE_PATTERN":
            recent = compute_metrics(outcomes[-5:])
            if recent["net_pnl_pct"] < -0.5 and recent["win_rate"] < 0.35:
                new_cls = "CHANGING_PATTERN"
        elif m["n"] >= 6 and prev_cls in ("CHANGING_PATTERN", "UNPROFITABLE_PATTERN"):
            recent = compute_metrics(outcomes[-5:])
            if recent["net_pnl_pct"] > 0.25 and recent["profit_factor"] >= 1.3:
                new_cls = "REACTIVATED_PATTERN"
        elif m["net_pnl_pct"] > 0 and m["profit_factor"] >= 1.15 and m["effective_n"] >= 4:
            new_cls = "PROFITABLE_PATTERN"
        elif m["net_pnl_pct"] < 0 and m["n"] >= 5 and m["wilson_high"] < 0.65:
            new_cls = "UNPROFITABLE_PATTERN"
        else:
            new_cls = "UNCONFIRMED_PATTERN"

        if new_cls != prev_cls:
            self.db.whs_update_pattern_fields(pattern_id, {
                "classification": new_cls,
                "updated_ts": float(self._now()),
            })
            if new_cls == "CHANGING_PATTERN":
                self.db.whs_log_event({
                    "ts": float(self._now()),
                    "event_type": "BEHAVIOR_CHANGE",
                    "pattern_id": pattern_id,
                    "decision": "FLAG_CHANGING",
                    "reason": f"{prev_cls} -> {new_cls} (recent net degraded)",
                    "details": m,
                })
            self.refresh_cache()
        return new_cls

    def train_shadow_candidate(
        self,
        pattern_id: str,
        *,
        train_ratio: float = 0.65,
        lr: float = 0.08,
        force_validate_promote: bool = True,
    ) -> dict[str, Any]:
        """Train an isolated candidate model version using chronological walk-forward split.

        Zero data leakage:
          - Training uses strictly older outcomes: outcomes[:split_idx]
          - Validation / promotion uses untouched future OOS outcomes: outcomes[split_idx:]
        Never overwrites the currently approved version unless OOS metrics beat it!
        """
        now = float(self._now())
        with self._lock:
            p = self.db.whs_get_pattern(pattern_id)
            if p is None:
                return {"ok": False, "error": f"UNKNOWN_PATTERN:{pattern_id}"}
            outcomes = self.db.whs_get_outcomes(pattern_id, limit=2000)
            outcomes.sort(key=lambda o: (float(o.get("outcome_ts") or 0.0), int(o.get("id") or 0)))
            if len(outcomes) < (self.min_oos_samples + 2):
                return {"ok": False, "error": "INSUFFICIENT_OUTCOMES", "n": len(outcomes)}

            split_idx = max(2, min(len(outcomes) - self.min_oos_samples, int(len(outcomes) * train_ratio)))
            train_rows = outcomes[:split_idx]
            oos_rows = outcomes[split_idx:]
            # Strict chronological boundary check
            assert float(train_rows[-1]["outcome_ts"]) <= float(oos_rows[0]["outcome_ts"])

            cur_active = self.db.whs_get_version(p.get("active_version_id")) if p.get("active_version_id") else None
            base_w = dict((cur_active or {}).get("weights") or _default_weights_for(p.get("direction", "NEUTRAL")))
            cand_w = {k: float(v) for k, v in base_w.items()}

            # Train strictly on train_rows (ridge-damped online gradient step on net_pnl_pct sign)
            for row in train_rows:
                feats = row.get("features") or p.get("signature") or {}
                target = 1.0 if _sf(row.get("net_pnl_pct")) > 0 else -1.0
                # Weight update only shifts toward profitable net-of-fees signatures
                for k in list(cand_w.keys()):
                    if k == "bias":
                        cand_w[k] = round(max(-0.5, min(0.5, cand_w[k] + lr * 0.25 * target)), 4)
                    elif k in feats:
                        val = _sf(feats.get(k))
                        cand_w[k] = round(max(-1.5, min(1.5, cand_w[k] * 0.99 + lr * val * target)), 4)

            train_m = compute_metrics(train_rows)
            oos_m = compute_metrics(oos_rows)
            all_m = compute_metrics(outcomes)
            combined_metrics = {
                **all_m,
                "train_n": train_m["n"],
                "train_net_pnl_pct": train_m["net_pnl_pct"],
                "oos_n": oos_m["n"],
                "oos_effective_n": oos_m["effective_n"],
                "oos_start_ts": float(oos_rows[0]["outcome_ts"]),
                "oos_end_ts": float(oos_rows[-1]["outcome_ts"]),
                "oos_net_pnl_pct": oos_m["net_pnl_pct"],
                "oos_profit_factor": oos_m["profit_factor"],
                "oos_max_dd_pct": oos_m["max_dd_pct"],
                "oos_sharpe": oos_m["sharpe"],
                "oos_wilson_low": oos_m["wilson_low"],
                "oos_wilson_high": oos_m["wilson_high"],
            }
            self._shadow_learning_active = True
            self._shadow_learning_last_ts = now

            ds_hash = compute_dataset_hash([o["outcome_uid"] for o in outcomes])
            cfg = {
                "train_ratio": train_ratio,
                "lr": lr,
                "split_ts": float(oos_rows[0]["outcome_ts"]),
                "market_regime": p.get("market_regime"),
                "direction": p.get("direction"),
            }
            checksum = compute_model_checksum(pattern_id, cand_w, cfg, ds_hash)
            next_num = self.db.whs_next_version_num(pattern_id)
            cand_vid = f"{pattern_id}:v{next_num}"

            self.db.whs_insert_version({
                "version_id": cand_vid,
                "pattern_id": pattern_id,
                "parent_version_id": cur_active.get("version_id") if cur_active else None,
                "version_num": next_num,
                "weights": cand_w,
                "config": cfg,
                "dataset_hash": ds_hash,
                "checksum": checksum,
                "metrics": combined_metrics,
                "validation_status": "CANDIDATE",
                "is_approved": 0,
                "created_ts": now,
                "validated_ts": None,
                "reason": "shadow_walk_forward_candidate",
            })

            self.db.whs_log_event({
                "ts": now,
                "event_type": "SHADOW_TRAIN",
                "pattern_id": pattern_id,
                "version_id": cand_vid,
                "decision": "CANDIDATE_CREATED",
                "reason": f"train_n={train_m['n']} oos_n={oos_m['n']} oos_net={oos_m['net_pnl_pct']:+.4f}%",
                "details": {"metrics": combined_metrics, "checksum": checksum},
            })

            if not force_validate_promote:
                return {"ok": True, "version_id": cand_vid, "promoted": False, "metrics": combined_metrics}

            return self.evaluate_and_maybe_promote(pattern_id, cand_vid)

    def maybe_retrain_shadow(
        self,
        pattern_id: str,
        *,
        min_batch: int = 10,
        cooldown_sec: float = 1800.0,
    ) -> dict[str, Any]:
        """Batch-gated, cooldown-protected automatic Shadow retraining for a WHS specialist.

        Never retrains on every single trade; never weakens promotion thresholds;
        never overwrites an approved model unless untouched OOS beats it.
        """
        pid = str(pattern_id or "").strip()
        if not pid:
            return {"ok": False, "skipped": "EMPTY_PATTERN_ID"}
        now = float(self._now())
        with self._lock:
            p = self.db.whs_get_pattern(pid)
            if p is None:
                return {"ok": False, "skipped": "UNKNOWN_PATTERN"}
            outcomes = self.db.whs_get_outcomes(pid, limit=2000)
            n = len(outcomes)
            if n < (self.min_oos_samples + 2):
                return {"ok": True, "skipped": "INSUFFICIENT_OUTCOMES", "n": n, "required": self.min_oos_samples + 2}
            last_n = int(self._last_retrain_n.get(pid, 0))
            last_ts = float(self._last_retrain_ts.get(pid, 0.0))
            if (n - last_n) < max(1, int(min_batch)):
                return {"ok": True, "skipped": "BELOW_BATCH_TRIGGER", "n": n, "new_since_last": n - last_n, "min_batch": min_batch}
            if last_ts > 0.0 and (now - last_ts) < max(0.0, float(cooldown_sec)):
                return {"ok": True, "skipped": "COOLDOWN_ACTIVE", "wait_sec": round(cooldown_sec - (now - last_ts), 1)}
            self._last_retrain_n[pid] = n
            self._last_retrain_ts[pid] = now
        return self.train_shadow_candidate(pid, force_validate_promote=True)

    def evaluate_and_maybe_promote(self, pattern_id: str, candidate_version_id: str) -> dict[str, Any]:
        """Promote a candidate ONLY if untouched OOS net profitability beats the current approved version."""
        now = float(self._now())
        with self._lock:
            p = self.db.whs_get_pattern(pattern_id)
            cand = self.db.whs_get_version(candidate_version_id)
            if p is None or cand is None:
                return {"ok": False, "error": "MISSING_PATTERN_OR_VERSION"}
            cm = cand.get("metrics") or {}
            oos_n = int(cm.get("oos_n") or 0)
            oos_net = float(cm.get("oos_net_pnl_pct") or 0.0)
            oos_dd = float(cm.get("oos_max_dd_pct") or 0.0)
            oos_sharpe = float(cm.get("oos_sharpe") or 0.0)

            cur_approved = None
            for v in self.db.whs_list_versions(pattern_id):
                if v.get("is_approved"):
                    cur_approved = v
                    break

            reject_reasons: list[str] = []
            oos_w_lo = float(cm.get("oos_wilson_low") or 0.0)
            if oos_n < self.min_oos_samples:
                reject_reasons.append(f"oos_n={oos_n}<{self.min_oos_samples}")
            if oos_net <= 0.0:
                reject_reasons.append(f"oos_net_pnl_pct={oos_net:+.4f}<=0")
            if oos_w_lo < self.min_wilson_low:
                reject_reasons.append(f"oos_wilson_low={oos_w_lo:.3f}<{self.min_wilson_low:.2f}")
            if oos_dd > self.max_dd_limit_pct:
                reject_reasons.append(f"oos_max_dd={oos_dd:.2f}>{self.max_dd_limit_pct:.2f}")
            if cur_approved is not None:
                am = cur_approved.get("metrics") or {}
                prev_net = float(am.get("oos_net_pnl_pct") or 0.0)
                prev_sharpe = float(am.get("oos_sharpe") or 0.0)
                if oos_net <= prev_net and oos_sharpe <= prev_sharpe:
                    reject_reasons.append(
                        f"did_not_beat_approved(cand_net={oos_net:+.4f}<=prev={prev_net:+.4f}, "
                        f"cand_sharpe={oos_sharpe:.2f}<=prev={prev_sharpe:.2f})"
                    )

            if reject_reasons:
                reason = "; ".join(reject_reasons)
                self.db.whs_update_version(candidate_version_id, {
                    "validation_status": "REJECTED",
                    "is_approved": 0,
                    "validated_ts": now,
                    "reason": reason,
                })
                self.db.whs_log_event({
                    "ts": now,
                    "event_type": "REJECT_PROMOTE",
                    "pattern_id": pattern_id,
                    "version_id": candidate_version_id,
                    "decision": "KEEP_PREVIOUS_APPROVED",
                    "reason": reason,
                    "details": {"candidate_metrics": cm},
                })
                return {
                    "ok": True,
                    "promoted": False,
                    "version_id": candidate_version_id,
                    "kept_version_id": cur_approved.get("version_id") if cur_approved else p.get("active_version_id"),
                    "reason": reason,
                }

            # Mark previous approved as SUPERSEDED (preserved forever — never deleted!)
            if cur_approved is not None and cur_approved.get("version_id") != candidate_version_id:
                self.db.whs_update_version(cur_approved["version_id"], {
                    "validation_status": "SUPERSEDED",
                    "is_approved": 0,
                })
            self.db.whs_update_version(candidate_version_id, {
                "validation_status": "VALIDATED",
                "is_approved": 1,
                "validated_ts": now,
                "reason": f"promoted_oos_net={oos_net:+.4f}%",
            })
            new_cls = "PROFITABLE_PATTERN"
            self.db.whs_update_pattern_fields(pattern_id, {
                "active_version_id": candidate_version_id,
                "validation_status": "VALIDATED",
                "classification": new_cls,
                "updated_ts": now,
            })
            self.refresh_cache()
            self.db.whs_log_event({
                "ts": now,
                "event_type": "PROMOTE",
                "pattern_id": pattern_id,
                "version_id": candidate_version_id,
                "decision": "PROMOTED_VALIDATED",
                "reason": f"oos_net={oos_net:+.4f}% oos_n={oos_n} sharpe={oos_sharpe:.2f}",
                "details": {"metrics": cm, "previous_version": cur_approved.get("version_id") if cur_approved else None},
            })
            return {
                "ok": True,
                "promoted": True,
                "version_id": candidate_version_id,
                "previous_version_id": cur_approved.get("version_id") if cur_approved else None,
                "metrics": cm,
            }

    def rollback_pattern(self, pattern_id: str, target_version_id: str, *, reason: str = "manual_rollback") -> dict[str, Any]:
        """Instant rollback to any preserved immutable historical version."""
        now = float(self._now())
        with self._lock:
            p = self.db.whs_get_pattern(pattern_id)
            target = self.db.whs_get_version(target_version_id)
            if p is None or target is None or target.get("pattern_id") != pattern_id:
                return {"ok": False, "error": "INVALID_TARGET_VERSION"}
            for v in self.db.whs_list_versions(pattern_id):
                if v.get("is_approved") and v["version_id"] != target_version_id:
                    self.db.whs_update_version(v["version_id"], {"validation_status": "SUPERSEDED", "is_approved": 0})
            self.db.whs_update_version(target_version_id, {"validation_status": "VALIDATED", "is_approved": 1, "validated_ts": now})
            self.db.whs_update_pattern_fields(pattern_id, {
                "active_version_id": target_version_id,
                "validation_status": "VALIDATED",
                "updated_ts": now,
            })
            self.refresh_cache()
            self.db.whs_log_event({
                "ts": now,
                "event_type": "ROLLBACK",
                "pattern_id": pattern_id,
                "version_id": target_version_id,
                "decision": "ROLLED_BACK",
                "reason": reason,
            })
            return {"ok": True, "pattern_id": pattern_id, "active_version_id": target_version_id}

    def create_inverse_candidate(self, losing_pattern_id: str) -> dict[str, Any]:
        """Preserve the losing pattern intact and create an INDEPENDENT inverse hypothesis in Shadow mode.

        Never assumes reversing a losing LONG automatically produces a profitable SHORT.
        """
        now = float(self._now())
        with self._lock:
            src = self.db.whs_get_pattern(losing_pattern_id)
            if src is None:
                return {"ok": False, "error": f"UNKNOWN_PATTERN:{losing_pattern_id}"}
            src_dir = str(src.get("direction") or "NEUTRAL").upper()
            if src_dir not in ("LONG", "SHORT"):
                return {"ok": False, "error": "NON_DIRECTIONAL_PATTERN"}
            inv_dir = "SHORT" if src_dir == "LONG" else "LONG"
            inv_fam = "BEARISH" if inv_dir == "SHORT" else "BULLISH"
            inv_pid = f"INV_{losing_pattern_id}"
            existing = self.db.whs_get_pattern(inv_pid)
            if existing is not None:
                return {"ok": True, "created": False, "pattern": existing}

            inv_pat = self.register_pattern(
                pattern_id=inv_pid,
                family=inv_fam,
                label=f"Independent {inv_dir} inverse hypothesis for losing {src_dir} pattern {losing_pattern_id}",
                signature=dict(src.get("signature") or {}),
                market_regime=str(src.get("market_regime") or "UNKNOWN"),
                direction=inv_dir,
                orderbook_behavior=str(src.get("orderbook_behavior") or "STABLE_DEPTH"),
                large_order_behavior=str(src.get("large_order_behavior") or "NONE"),
                timeframes=list(src.get("timeframes") or ["1m", "5m"]),
                parent_pattern_id=losing_pattern_id,
                classification="INVERSE_CANDIDATE",
                data_source=str(src.get("data_source") or "bitunix_futures"),
                initial_weights=_default_weights_for(inv_dir),
                reason=f"inverse_hypothesis_from_{losing_pattern_id}",
                ts=now,
            )
            self.db.whs_log_event({
                "ts": now,
                "event_type": "INVERSE_CREATED",
                "pattern_id": inv_pid,
                "decision": "SHADOW_HYPOTHESIS",
                "reason": f"preserved_losing={losing_pattern_id} ({src_dir}) -> independent_inverse={inv_pid} ({inv_dir})",
            })
            return {"ok": True, "created": True, "pattern": inv_pat}

    # ---- C. Observability & Performance Evaluation (Section 8, 10, 12.8) ----

    def evaluate_library(self) -> dict[str, Any]:
        """Full evaluation across ALL patterns and ALL market families."""
        with self._lock:
            patterns = self.db.whs_list_patterns()
            all_outcomes = self.db.whs_get_all_outcomes(limit=5000)
            by_family: dict[str, list[dict[str, Any]]] = {}
            by_pattern: list[dict[str, Any]] = []
            false_rec = 0
            total_rec = 0
            for p in patterns:
                pid = p["pattern_id"]
                outs = [o for o in all_outcomes if o["pattern_id"] == pid]
                m = compute_metrics(outs)
                vers = self.db.whs_list_versions(pid)
                active_ver = next((v for v in vers if v["version_id"] == p.get("active_version_id")), None)
                if p.get("classification") == "PROFITABLE_PATTERN":
                    total_rec += len(outs)
                    false_rec += sum(1 for o in outs if _sf(o.get("net_pnl_pct")) <= 0)
                by_family.setdefault(p["family"], []).extend(outs)
                by_pattern.append({
                    "pattern_id": pid,
                    "family": p["family"],
                    "label": p["label"],
                    "market_regime": p["market_regime"],
                    "direction": p["direction"],
                    "orderbook_behavior": p["orderbook_behavior"],
                    "large_order_behavior": p["large_order_behavior"],
                    "classification": p["classification"],
                    "validation_status": p["validation_status"],
                    "active_version_id": p.get("active_version_id"),
                    "version_count": len(vers),
                    "active_checksum": active_ver.get("checksum") if active_ver else None,
                    "is_approved": bool(active_ver.get("is_approved")) if active_ver else False,
                    "last_observed_ts": p.get("last_observed_ts"),
                    "metrics": m,
                })

            fam_summary = {fam: compute_metrics(rows) for fam, rows in sorted(by_family.items())}
            avg_det_us = round(sum(self._last_detection_us) / len(self._last_detection_us), 2) if self._last_detection_us else 0.0
            avg_rec_us = round(sum(self._last_recall_us) / len(self._last_recall_us), 2) if self._last_recall_us else 0.0
            return {
                "overall": compute_metrics(all_outcomes),
                "by_family": fam_summary,
                "pattern_count": len(patterns),
                "approved_count": sum(1 for x in by_pattern if x["is_approved"]),
                "unprofitable_preserved_count": sum(1 for x in by_pattern if x["classification"] == "UNPROFITABLE_PATTERN"),
                "inverse_candidate_count": sum(1 for x in by_pattern if x["classification"] == "INVERSE_CANDIDATE"),
                "false_pattern_recognition_rate": round(false_rec / total_rec, 4) if total_rec > 0 else 0.0,
                "avg_detection_latency_us": avg_det_us,
                "avg_recall_latency_us": avg_rec_us,
                "latency_stats": {k: _pct_stats(v) for k, v in self._stage_latencies.items()},
                "shadow_learning_active": bool(self._shadow_learning_active),
                "shadow_learning_last_ts": self._shadow_learning_last_ts,
                "live_symbols": dict(self._live_state),
                "patterns": by_pattern,
            }

    def compare_with_baseline(self, baseline_outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        """Compare approved WHS specialists against baseline on identical chronological outcomes & costs.

        Reports exposure, filtered-out trade count, max no-trade gap, mean net-return 95% CI,
        difference CI, and Bonferroni multiple-testing threshold across specialists tested.
        """
        all_patterns = self.db.whs_list_patterns()
        all_outcomes = self.db.whs_get_all_outcomes(limit=5000)
        approved_ids = {p["pattern_id"] for p in all_patterns if p.get("validation_status") == "VALIDATED"}
        whs_selected = sorted(
            [o for o in all_outcomes if o.get("pattern_id") in approved_ids],
            key=lambda o: float(o.get("outcome_ts") or 0.0),
        )
        base_m = compute_metrics(baseline_outcomes)
        whs_m = compute_metrics(whs_selected)
        n_base = len(baseline_outcomes)
        n_whs = len(whs_selected)
        exposure_pct = round((n_whs / n_base * 100.0), 2) if n_base > 0 else 0.0
        # Max gap without a WHS-selected trade
        ts_list = [float(o.get("outcome_ts") or 0.0) for o in whs_selected if o.get("outcome_ts")]
        max_gap_sec = round(max((ts_list[i] - ts_list[i - 1] for i in range(1, len(ts_list))), default=0.0), 1)
        # Difference CI (Welch approx around expectancy_whs - expectancy_base)
        diff_mean = whs_m["expectancy_pct"] - base_m["expectancy_pct"]
        se_diff = math.sqrt((whs_m.get("net_return_se_pct", 0.0) ** 2) + (base_m.get("net_return_se_pct", 0.0) ** 2))
        diff_ci = [round(diff_mean - 1.96 * se_diff, 4), round(diff_mean + 1.96 * se_diff, 4)]
        specialists_tested = max(1, len(all_patterns))
        return {
            "baseline": base_m,
            "whs_approved_only": whs_m,
            "exposure_pct": exposure_pct,
            "filtered_out_n": max(0, n_base - n_whs),
            "max_no_trade_gap_sec": max_gap_sec,
            "delta_net_pnl_pct": round(whs_m["net_pnl_pct"] - base_m["net_pnl_pct"], 4),
            "delta_expectancy_pct": round(diff_mean, 4),
            "delta_expectancy_ci_95": diff_ci,
            "delta_profit_factor": round(whs_m["profit_factor"] - base_m["profit_factor"], 4),
            "delta_max_dd_pct": round(whs_m["max_dd_pct"] - base_m["max_dd_pct"], 4),
            "multiple_testing": {
                "specialists_tested": specialists_tested,
                "bonferroni_alpha_05": round(0.05 / specialists_tested, 5),
                "note": "Testing multiple specialists inflates false-discovery risk; require fresh forward OOS confirmation.",
            },
            "approved_patterns": sorted(approved_ids),
        }

    def overview(self, event_limit: int = 25) -> dict[str, Any]:
        return {
            **self.evaluate_library(),
            "recent_events": self.db.whs_get_events(limit=event_limit),
        }
