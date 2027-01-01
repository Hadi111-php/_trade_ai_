"""Builtin SYNTHETIC-TESTED sample algorithms and their registry records.

These show how to use the SDK and check the relation types the project asked for
(ratios, relative changes, spread/beta/residual, lead-lag, pair and triple
relations, a rule, and an adaptive threshold). They are examples, not validated
strategies. Their thresholds are configurable and must be calibrated by experiment.

Roles: A, B, C are configuration (venue + symbol per run), not market data.
Three-venue algorithms need a third venue; with only Bitunix and Bybit in scope, they
run only on synthetic fixtures until a third source is authorized.
"""
from __future__ import annotations

import copy
import math
from typing import Any

from . import features as F
from .dataset import CausalView
from .sdk import Algorithm

HORIZONS = [10, 30, 60, 180, 300, 900]
OUTPUT_SCHEMA = {
    "decision_ts_ms": "ms", "venue": "str", "symbol": "str",
    "side": "enum:LONG|SHORT", "horizon_s": "int", "reason": "str", "score": "float",
    "hedge_venue": "str", "hedge_symbol": "str",  # optional: opposite-side leg, equal notional
}
WINDOW_RANGE = [10, 900]
SAMPLE_RANGE = [1, 900]  # 1.1.0: extended for 1-minute offline bars (1.0.0 kept at [1,10])
Z_RANGE = [0.5, 5.0]


def _n_points(params: dict[str, float]) -> int:
    return max(3, int(round(params["window_s"] / params["sample_s"])) + 1)


def _emit(view: CausalView, role: dict[str, str], side: str, score: float, reason: str,
          hedge: dict[str, str] | None = None) -> list[dict[str, Any]]:
    out = []
    for h in HORIZONS:
        sig: dict[str, Any] = {"decision_ts_ms": view.t, "venue": role["venue"], "symbol": role["symbol"],
                               "side": side, "horizon_s": h, "reason": reason, "score": float(score)}
        if hedge is not None:
            sig["hedge_venue"] = hedge["venue"]
            sig["hedge_symbol"] = hedge["symbol"]
        out.append(sig)
    return out


def _window(view: CausalView, role: dict[str, str], params: dict[str, float]) -> list[float | None]:
    return view.grid(role["venue"], role["symbol"], _n_points(params), int(params["sample_s"] * 1000))


class RatioZScore(Algorithm):
    """SYN-ALG-01: z-score of log(A/B) over the window; fades extreme deviations on A."""
    implementation_id = "RatioZScore"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        lr = F.log_ratio(_window(view, ra, params), _window(view, rb, params))
        if lr is None:
            return None
        z = F.zscore_last(lr)
        if z is None:
            return None
        if z >= params["z_threshold"]:
            return _emit(view, ra, "SHORT", z, f"log(A/B) z={z:.2f} >= {params['z_threshold']}", rb)
        if z <= -params["z_threshold"]:
            return _emit(view, ra, "LONG", z, f"log(A/B) z={z:.2f} <= -{params['z_threshold']}", rb)
        return None


class BetaResidual(Algorithm):
    """SYN-ALG-02: OLS of log A on log B over the window; fades the last residual z-score on A."""
    implementation_id = "BetaResidual"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        la, lb = F.logs(_window(view, ra, params)), F.logs(_window(view, rb, params))
        if la is None or lb is None:
            return None
        fit = F.ols(la, [lb])
        if fit is None:
            return None
        _, resid = fit
        sd = F.std(resid)
        if sd <= 0:
            return None
        z = resid[-1] / sd
        if z >= params["z_threshold"]:
            return _emit(view, ra, "SHORT", z, f"residual z={z:.2f} vs B", rb)
        if z <= -params["z_threshold"]:
            return _emit(view, ra, "LONG", z, f"residual z={z:.2f} vs B", rb)
        return None


class LeadLagFollow(Algorithm):
    # Three-source by contract (owner decision): planted lead is A<->C, so it needs a valid third source.
    # On a two-venue dataset it is NOT_TESTABLE_YET, not run.
    """SYN-ALG-03: if A leads B at lag k with enough correlation and B has not yet moved, trade B."""
    implementation_id = "LeadLagFollow"
    REQUIRED_ROLES = ("A", "B", "C")

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        xa = F.log_returns(_window(view, ra, params))
        xb = F.log_returns(_window(view, rb, params))
        if xa is None or xb is None:
            return None
        ll = F.lead_lag(xa, xb, int(params["max_lag"]))
        if ll is None:
            return None
        k, c = ll
        if abs(c) < params["min_corr"]:
            return None
        recent_a = sum(xa[-k:])
        recent_b = sum(xb[-k:])
        if recent_a == 0 or abs(recent_b) >= 0.5 * abs(recent_a):
            return None
        direction = math.copysign(1.0, recent_a) * math.copysign(1.0, c)
        side = "LONG" if direction > 0 else "SHORT"
        return _emit(view, rb, side, c, f"A leads B lag={k} corr={c:.2f}; B lagging")


class TriangleResidual(Algorithm):
    """SYN-ALG-04: OLS of log A on log B and log C; fades the last residual z-score on A (three venues)."""
    implementation_id = "TriangleResidual"
    REQUIRED_ROLES = ("A", "B", "C")

    def decide(self, view, params, roles):
        ra, rb, rc = roles["A"], roles["B"], roles["C"]
        la = F.logs(_window(view, ra, params))
        lb = F.logs(_window(view, rb, params))
        lc = F.logs(_window(view, rc, params))
        if la is None or lb is None or lc is None:
            return None
        fit = F.ols(la, [lb, lc])
        if fit is None:
            return None
        _, resid = fit
        sd = F.std(resid)
        if sd <= 0:
            return None
        z = resid[-1] / sd
        if z >= params["z_threshold"]:
            return _emit(view, ra, "SHORT", z, f"triangle residual z={z:.2f}", rb)
        if z <= -params["z_threshold"]:
            return _emit(view, ra, "LONG", z, f"triangle residual z={z:.2f}", rb)
        return None


class CorrMomentumRule(Algorithm):
    """SYN-ALG-05 (rule): when A and B are correlated and A's last return is a k-sigma move, follow it on A."""
    implementation_id = "CorrMomentumRule"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        xa = F.log_returns(_window(view, ra, params))
        xb = F.log_returns(_window(view, rb, params))
        if xa is None or xb is None:
            return None
        c = F.corr(xa, xb)
        if c is None or c < params["min_corr"]:
            return None
        sd = F.std(xa)
        if sd <= 0 or abs(xa[-1]) < params["k_sigma"] * sd:
            return None
        side = "LONG" if xa[-1] > 0 else "SHORT"
        return _emit(view, ra, side, xa[-1] / sd, f"corr={c:.2f}; last move {xa[-1] / sd:.2f} sigma")


class AdaptiveEwmaZ(Algorithm):
    """SYN-ALG-06 (adaptive): EWMA mean and variance of log(A/B) over the window, fading deviations on A."""
    implementation_id = "AdaptiveEwmaZ"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        lr = F.log_ratio(_window(view, ra, params), _window(view, rb, params))
        if lr is None:
            return None
        alpha = 1.0 - 0.5 ** (params["sample_s"] / params["halflife_s"])
        mean_ = lr[0]
        var_ = 0.0
        z = 0.0
        for x in lr[1:]:
            dev = x - mean_
            var_ = (1 - alpha) * (var_ + alpha * dev * dev)
            mean_ = mean_ + alpha * dev
            sd = math.sqrt(var_)
            z = (x - mean_) / sd if sd > 0 else 0.0
        if abs(z) < params["z_threshold"]:
            return None
        side = "SHORT" if z > 0 else "LONG"
        return _emit(view, ra, side, z, f"EWMA z={z:.2f} halflife={params['halflife_s']}s", rb)


class CausalLogisticRegressor(Algorithm):
    """SYN-ALG-07 (ml): logistic regression refit at each decision using only resolved labels.

    Features at an earlier grid point k: z-score of log(A/B) over the window ending at k,
    5-step log return of A, 5-step log return of B. Label at k: sign of A's log return over
    learn_horizon points after k. A sample is used only if its label point is at or before
    the current decision time t. Fit is deterministic (fixed iterations, zero start).
    """
    implementation_id = "CausalLogisticRegressor"
    ITER = 60
    LR = 0.5
    RET_LAG = 5

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        step = int(params["sample_s"] * 1000)
        n_hist = int(round(params["history_s"] / params["sample_s"]))
        win = max(3, int(round(params["window_s"] / params["sample_s"])) + 1)
        lh = max(1, int(round(params["learn_horizon_s"] / params["sample_s"])))
        total = n_hist + win + lh  # grid points, oldest first, ending at t
        pa = view.grid(ra["venue"], ra["symbol"], total, step)
        pb = view.grid(rb["venue"], rb["symbol"], total, step)
        la, lb = F.logs(pa), F.logs(pb)
        if la is None or lb is None:
            return None
        lr = [x - y for x, y in zip(la, lb)]
        # sample k: feature index k; needs full window ending at k, lags, and label index k+lh <= last (t)
        X, Y = [], []
        last = total - 1
        for k in range(win - 1, last - lh + 1):
            if k - self.RET_LAG < 0:
                continue
            w = lr[k - win + 1:k + 1]
            m = F.mean(w)
            sd = F.std(w)
            if sd <= 0:
                continue
            z = (lr[k] - m) / sd
            ra5 = la[k] - la[k - self.RET_LAG]
            rb5 = lb[k] - lb[k - self.RET_LAG]
            X.append([1.0, z, ra5 * 1e3, rb5 * 1e3])
            Y.append(1.0 if la[k + lh] - la[k] > 0 else 0.0)
        if len(X) < 10:
            return None
        w_ = [0.0, 0.0, 0.0, 0.0]
        for _ in range(self.ITER):
            g = [0.0, 0.0, 0.0, 0.0]
            for xi, yi in zip(X, Y):
                zz = sum(a * b for a, b in zip(w_, xi))
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, zz))))
                for j in range(4):
                    g[j] += (p - yi) * xi[j]
            for j in range(4):
                w_[j] -= self.LR * g[j] / len(X)
        k = last
        wlast = lr[k - win + 1:k + 1]
        sd = F.std(wlast)
        if sd <= 0 or k - self.RET_LAG < 0:
            return None
        z = (lr[k] - F.mean(wlast)) / sd
        x_now = [1.0, z, (la[k] - la[k - self.RET_LAG]) * 1e3, (lb[k] - lb[k - self.RET_LAG]) * 1e3]
        prob = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, sum(a * b for a, b in zip(w_, x_now))))))
        if prob >= 0.5 + params["margin"]:
            return _emit(view, ra, "LONG", prob, f"p(up)={prob:.2f} n_train={len(X)}", rb)
        if prob <= 0.5 - params["margin"]:
            return _emit(view, ra, "SHORT", prob, f"p(up)={prob:.2f} n_train={len(X)}", rb)
        return None


SPECS: dict[str, dict[str, Any]] = {
    "SYN-ALG-01": {
        "cls": RatioZScore, "name": "Ratio z-score (A/B log ratio)", "family": "ratio",
        "formula": "z_t = (r_t - mean(r)) / std(r) over the window; r_t = ln(pA_t) - ln(pB_t); "
                   "SHORT A if z >= z_threshold; LONG A if z <= -z_threshold",
        "inputs": ["pA(t-k)", "pB(t-k)", "k in window"],
        "params": {"window_s": 300, "sample_s": 1, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE},
        "signal": ["|z_t| >= z_threshold with full window and no missing prices"],
        "invalid": ["window has missing price (None)", "std of window is zero", "result is not finite"],
        "sources": ["bitunix", "bybit"],
        "notes": "Pair relation, hedged: SHORT/LONG A with opposite equal-notional leg on B (v2 evaluation). Not validated.",
    },
    "SYN-ALG-02": {
        "cls": BetaResidual, "name": "OLS beta residual (A on B)", "family": "spread",
        "formula": "ln pA = a + b ln pB + e over the window; z_t = e_t / std(e); fade |z_t| >= z_threshold on A",
        "inputs": ["pA", "pB", "window"],
        "params": {"window_s": 300, "sample_s": 1, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE},
        "signal": ["|z of last residual| >= z_threshold"],
        "invalid": ["singular regression", "std(residuals)=0", "missing prices"],
        "sources": ["bitunix", "bybit"],
        "notes": "Spread relation, hedged with an equal-notional leg on B (beta-weighted hedge not yet implemented). Not validated.",
    },
    "SYN-ALG-03": {
        "cls": LeadLagFollow, "name": "Lead-lag follow (A leads B)", "family": "lead_lag",
        "formula": "k* = argmax_k |corr(rA[i], rB[i+k])|, k in 1..max_lag; if |corr| >= min_corr and B has moved "
                   "less than half of A's move over the last k steps: trade B in direction sign(corr)*sign(sum rA[-k:])",
        "inputs": ["rA window", "rB window"],
        "params": {"window_s": 300, "sample_s": 1, "max_lag": 5, "min_corr": 0.3},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "max_lag": [1, 20], "min_corr": [0.0, 1.0]},
        "signal": ["best lag found with |corr| >= min_corr", "B has not yet reflected A's recent move"],
        "invalid": ["window too short for max_lag", "zero A move in lag window", "missing prices"],
        "sources": ["bitunix", "bybit"],
        "notes": "Lead-lag uses only the window ending at t. Timing follows the available_ts rules. Not validated.",
    },
    "SYN-ALG-04": {
        "cls": TriangleResidual, "name": "Triangle residual (A on B and C)", "family": "triangle",
        "formula": "ln pA = a + b ln pB + c ln pC + e over the window; z_t = e_t / std(e); fade |z_t| >= z_threshold on A",
        "inputs": ["pA", "pB", "pC", "window"],
        "params": {"window_s": 300, "sample_s": 1, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE},
        "signal": ["|z of last residual| >= z_threshold"],
        "invalid": ["singular regression", "std(residuals)=0", "missing prices in any venue"],
        "sources": ["bitunix", "bybit"],
        "notes": "Three-venue relation. Hedge is an equal-notional leg on B only (C is not hedged; regression weights not applied). Needs a third venue: synthetic fixtures only until one is authorized.",
    },
    "SYN-ALG-05": {
        "cls": CorrMomentumRule, "name": "Correlation-gated momentum (rule)", "family": "rule",
        "formula": "c = corr(rA, rB) over window; if c >= min_corr and |rA_last| >= k_sigma * std(rA): follow rA_last on A",
        "inputs": ["rA window", "rB window"],
        "params": {"window_s": 300, "sample_s": 1, "min_corr": 0.5, "k_sigma": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "min_corr": [0.0, 1.0], "k_sigma": [0.5, 5.0]},
        "signal": ["corr >= min_corr", "last return >= k_sigma standard deviations"],
        "invalid": ["zero std", "missing prices"],
        "sources": ["bitunix", "bybit"],
        "notes": "Rule-based. Not validated.",
    },
    "SYN-ALG-06": {
        "cls": AdaptiveEwmaZ, "name": "Adaptive EWMA z-score of log(A/B)", "family": "adaptive",
        "formula": "EWMA mean and variance of r with half-life h over the window; z_t = (r_t - m_t) / sqrt(v_t); "
                   "fade |z_t| >= z_threshold on A",
        "inputs": ["pA", "pB", "window"],
        "params": {"window_s": 300, "sample_s": 1, "halflife_s": 60, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "halflife_s": [10, 900], "z_threshold": Z_RANGE},
        "signal": ["|adaptive z| >= z_threshold"],
        "invalid": ["missing prices", "zero variance"],
        "sources": ["bitunix", "bybit"],
        "notes": "Adaptive threshold, hedged with an equal-notional leg on B. Not validated.",
    },
    "SYN-ALG-07": {
        "cls": CausalLogisticRegressor, "name": "Causal online logistic regression (ML)", "family": "ml",
        "formula": "p_t = sigmoid(w . x_t), w fit on samples (x_k, y_k) for k with k + learn_horizon <= t; "
                   "x = [1, z(log A/B), 5-step ret A, 5-step ret B]; y_k = 1 if ret A over learn_horizon after k > 0; "
                   "LONG A if p_t >= 0.5 + margin, SHORT A if p_t <= 0.5 - margin; hedged on B",
        "inputs": ["pA", "pB", "history window"],
        "params": {"window_s": 300, "sample_s": 5, "history_s": 600, "learn_horizon_s": 60, "margin": 0.1},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": [1, 10], "history_s": [120, 3600],
                   "learn_horizon_s": [10, 900], "margin": [0.0, 0.4]},
        "signal": ["p_t beyond 0.5 +/- margin", "at least 10 resolved training samples in history"],
        "invalid": ["missing prices in history", "zero window variance", "fewer than 10 samples"],
        "sources": ["bitunix", "bybit"],
        "notes": "ML family, deterministic fixed-iteration logistic fit, trained only on labels resolved by decision time. Not validated.",
    },
}


def catalog() -> dict[str, type]:
    return {spec["cls"].implementation_id: spec["cls"] for spec in SPECS.values()}


def build_record(algorithm_id: str, version: str = "1.0.0") -> dict[str, Any]:
    spec = copy.deepcopy(SPECS[algorithm_id])  # never hand out shared mutable defaults
    if "sample_s" in spec["ranges"]:
        # 1.0.0 keeps the original [1,10]; later versions use the 1-minute-capable range.
        spec["ranges"]["sample_s"] = [1, 10] if version == "1.0.0" else list(SAMPLE_RANGE)
    return {
        "algorithm_id": algorithm_id,
        "name": spec["name"],
        "version": version,
        "family": spec["family"],
        "formula": spec["formula"],
        "input_variables": spec["inputs"],
        "parameters": spec["params"],
        "parameter_ranges": spec["ranges"],
        "signal_conditions": spec["signal"],
        "invalidation_conditions": spec["invalid"],
        "evaluation_horizons_s": HORIZONS,
        "required_sources": spec["sources"],
        "output_schema": OUTPUT_SCHEMA,
        "implementation": spec["cls"].implementation_id,
        "notes": spec["notes"],
    }


def all_records(version: str = "1.0.0") -> list[dict[str, Any]]:
    return [build_record(k, version) for k in SPECS]
