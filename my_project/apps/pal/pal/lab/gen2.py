"""Generation 2 relationship algorithms (ALG-G2-01 .. ALG-G2-08) and an independent null baseline.

Every algorithm here follows the PAL SDK contract:
  * decide(view, params, roles) reads only through CausalView, so it sees no price after t;
  * each is a separately versioned registry record (build_record / all_records);
  * parameters are numeric and range-checked by the registry (check_params).

Timing rules (all algorithms): a price is usable at t only if its availability time
(bar close, see timeline.available_ts) is <= t. Windows end at t. Nothing is normalized
with future data.

Venue roles: A and B are the two exchanges (configuration, not market data). Signals
on the pair use the same equal-notional hedge convention as SYN-ALG-01/02/06, so the
two evaluation arms (base, hedged) remain comparable.

Nothing in this module runs on historical data at import time. Historical runs are
prepared in pal/lab/gen2_run.py and are executed only by an explicit command.
"""
from __future__ import annotations

import copy
import hashlib
import math
from typing import Any

from . import features as F
from .builtin import HORIZONS, OUTPUT_SCHEMA, _emit
from .dataset import CausalView
from .sdk import Algorithm

GEN2_VERSION = "1.0.0"
WINDOW_RANGE = [60, 7200]
SAMPLE_RANGE = [1, 900]
Z_RANGE = [0.5, 5.0]
ADF_CRIT_5PCT = -3.34  # Engle-Granger 5% critical value, two variables with constant (large-sample)
BETA_TOL = 0.2         # cointegration: max relative change of hedge ratio between halves (structural-break check)


def _n_points(params: dict[str, float]) -> int:
    return max(4, int(round(params["window_s"] / params["sample_s"])) + 1)


def _step_ms(params: dict[str, float]) -> int:
    return int(params["sample_s"] * 1000)


def _logs(view: CausalView, role: dict[str, str], n: int, step: int) -> list[float] | None:
    return F.logs(view.grid(role["venue"], role["symbol"], n, step))


def _pair_emit(view, ra, rb, side, score, reason):
    return _emit(view, ra, side, score, reason, rb)


def _adf_t(e: list[float]) -> float | None:
    """Dickey-Fuller t-stat of de_t on e_{t-1} (no constant) for residuals e."""
    if len(e) < 9:
        return None
    x = e[:-1]
    de = [e[i] - e[i - 1] for i in range(1, len(e))]
    sxx = sum(v * v for v in x)
    if sxx <= 0:
        return None
    gamma = sum(a * b for a, b in zip(x, de)) / sxx
    resid = [d - gamma * v for d, v in zip(de, x)]
    s2 = sum(r * r for r in resid) / max(1, len(de) - 1)
    se = math.sqrt(s2 / sxx) if s2 > 0 else 0.0
    if se <= 0:
        return None
    return gamma / se


# ---------------------------------------------------------------- ALG-G2-01
class CrossExchangeRatio(Algorithm):
    """ALG-G2-01: log ratio log(A/B) normalized over the window; fades extremes unless the ratio regime shifted."""
    implementation_id = "CrossExchangeRatio"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        r = [x - y for x, y in zip(la, lb)]
        z = F.zscore_last(r)
        sd = F.std(r)
        if z is None or sd <= 0:
            return None
        half = len(r) // 2
        shift = abs(F.mean(r[half:]) - F.mean(r[:half])) / sd  # regime change inside the window
        if shift > params["max_regime_shift"]:
            return None
        if z >= params["z_threshold"]:
            return _pair_emit(view, ra, rb, "SHORT", z, f"ratio z={z:.2f}, regime shift={shift:.2f}")
        if z <= -params["z_threshold"]:
            return _pair_emit(view, ra, rb, "LONG", z, f"ratio z={z:.2f}, regime shift={shift:.2f}")
        return None


# ---------------------------------------------------------------- ALG-G2-02
class RelativeReturn(Algorithm):
    """ALG-G2-02: cumulative return gap d_t = (cumA - cumB). Trades the turn back toward zero after divergence."""
    implementation_id = "RelativeReturn"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        d = [(x - la[0]) - (y - lb[0]) for x, y in zip(la, lb)]
        z = F.zscore_last(d)
        z_prev = F.zscore_last(d[:-1])
        if z is None or z_prev is None:
            return None
        diverged = abs(z_prev) >= params["z_threshold"] or abs(z) >= params["z_threshold"]
        converging = abs(z) < abs(z_prev)  # turn back toward the mean
        if not (diverged and converging and abs(z) >= 0.5 * params["z_threshold"]):
            return None
        side = "SHORT" if z > 0 else "LONG"  # A outperformed (z>0): expect convergence, short A
        return _pair_emit(view, ra, rb, side, z, f"divergence z={z:.2f} converging (prev {z_prev:.2f})")


# ---------------------------------------------------------------- ALG-G2-03
class RollingBeta(Algorithm):
    """ALG-G2-03: OLS beta of returns A on B over the window; trades residual when beta is stable."""
    implementation_id = "RollingBeta"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        xa = [la[i] - la[i - 1] for i in range(1, len(la))]
        xb = [lb[i] - lb[i - 1] for i in range(1, len(lb))]
        c = F.corr(xa, xb)
        if c is None or c < params["min_corr"]:
            return None
        fit = F.ols(xa, [xb])
        h = len(xa) // 2
        fit_old = F.ols(xa[:h], [xb[:h]])
        fit_new = F.ols(xa[h:], [xb[h:]])
        if fit is None or fit_old is None or fit_new is None:
            return None
        beta_full = fit[0][1]
        shift = abs(fit_new[0][1] - fit_old[0][1])
        if shift > params["max_beta_shift"]:
            return None  # relationship not stable across the window halves
        resid = fit[1]
        sd = F.std(resid)
        if sd <= 0:
            return None
        z = resid[-1] / sd
        if z >= params["z_threshold"]:
            return _pair_emit(view, ra, rb, "SHORT", z, f"beta={beta_full:.2f} residual z={z:.2f}, shift={shift:.2f}")
        if z <= -params["z_threshold"]:
            return _pair_emit(view, ra, rb, "LONG", z, f"beta={beta_full:.2f} residual z={z:.2f}, shift={shift:.2f}")
        return None


# ---------------------------------------------------------------- ALG-G2-04
class SpreadResidual(Algorithm):
    """ALG-G2-04: causal out-of-sample spread. Fit on the window ENDING at t-W, evaluate the residual at t."""
    implementation_id = "SpreadResidual"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        est_end = view.t - int(params["window_s"] * 1000)
        est_a, est_b = [], []
        for k in range(n):
            at = est_end - (n - 1 - k) * step
            pa = view.price_asof(ra["venue"], ra["symbol"], at)
            pb = view.price_asof(rb["venue"], rb["symbol"], at)
            if pa is None or pb is None or pa <= 0 or pb <= 0:
                return None
            est_a.append(math.log(pa))
            est_b.append(math.log(pb))
        fit = F.ols(est_a, [est_b])
        if fit is None:
            return None
        coef, resid = fit
        sigma = F.std(resid)
        if sigma <= 0:
            return None
        pa_t = view.price_asof(ra["venue"], ra["symbol"])
        pb_t = view.price_asof(rb["venue"], rb["symbol"])
        if pa_t is None or pb_t is None or pa_t <= 0 or pb_t <= 0:
            return None
        e = math.log(pa_t) - (coef[0] + coef[1] * math.log(pb_t))  # out-of-sample residual at t
        z = e / sigma
        if z >= params["z_threshold"]:
            return _pair_emit(view, ra, rb, "SHORT", z, f"oos spread z={z:.2f} (est ends t-W)")
        if z <= -params["z_threshold"]:
            return _pair_emit(view, ra, rb, "LONG", z, f"oos spread z={z:.2f} (est ends t-W)")
        return None


# ---------------------------------------------------------------- ALG-G2-05
class Cointegration(Algorithm):
    """ALG-G2-05: rolling Engle-Granger test with stability and structural-break checks.

    A signal needs ALL of: >= min_samples points; ADF rejects on the full window AND on both
    halves; the hedge ratio does not shift by more than BETA_TOL between halves.
    One passing test is not treated as persistence; the halves must agree.
    """
    implementation_id = "Cointegration"

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        if n < int(params["min_samples"]):
            return None
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        coef, e = F.ols(la, [lb]) or (None, None)
        if coef is None:
            return None
        t_full = _adf_t(e)
        if t_full is None or t_full >= ADF_CRIT_5PCT:
            return None
        h = n // 2
        f1, f2 = F.ols(la[:h], [lb[:h]]), F.ols(la[h:], [lb[h:]])
        if f1 is None or f2 is None:
            return None
        t1, t2 = _adf_t(f1[1]), _adf_t(f2[1])
        if t1 is None or t2 is None or t1 >= ADF_CRIT_5PCT or t2 >= ADF_CRIT_5PCT:
            return None
        if abs(f1[0][1] - f2[0][1]) > BETA_TOL * abs(coef[1]):
            return None  # hedge ratio broke between halves
        sd = F.std(e)
        if sd <= 0:
            return None
        z = e[-1] / sd
        if z >= params["z_threshold"]:
            return _pair_emit(view, ra, rb, "SHORT", z, f"coint t={t_full:.2f} stable halves beta={coef[1]:.2f} z={z:.2f}")
        if z <= -params["z_threshold"]:
            return _pair_emit(view, ra, rb, "LONG", z, f"coint t={t_full:.2f} stable halves beta={coef[1]:.2f} z={z:.2f}")
        return None


# ---------------------------------------------------------------- ALG-G2-06
class LeadLag(Algorithm):
    """ALG-G2-06: directional lead-lag. direction=+1: A leads B; direction=-1: B leads A (tested separately).

    Point-in-time: lead k is measured on returns inside the window ending at t, and a lead
    is accepted only if k*sample_s exceeds timing_uncertainty_s + processing_delay_s.
    Candle timestamps are not used to infer the lead: only availability-based grid prices.
    """
    implementation_id = "LeadLag"

    def decide(self, view, params, roles):
        d = int(round(params["direction"]))
        if d not in (1, -1):
            raise ValueError("direction must be +1 (A leads B) or -1 (B leads A)")
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        xa = [la[i] - la[i - 1] for i in range(1, len(la))]
        xb = [lb[i] - lb[i - 1] for i in range(1, len(lb))]
        lead_r, fol_r, xl, xf = (ra, rb, xa, xb) if d == 1 else (rb, ra, xb, xa)
        best = None
        for k in range(1, int(round(params["max_lag"])) + 1):
            if len(xl) - k < 4:
                continue
            c = F.corr(xl[:-k], xf[k:])
            if c is not None and (best is None or abs(c) > abs(best[1])):
                best = (k, c)
        if best is None:
            return None
        k, c = best
        lead_s = k * params["sample_s"]
        if lead_s <= params["timing_uncertainty_s"] + params["processing_delay_s"]:
            return None  # lead not resolvable within timestamp uncertainty
        if abs(c) < params["min_corr"]:
            return None
        move_l = sum(xl[-k:])
        move_f = sum(xf[-k:])
        if move_l == 0 or abs(move_f) >= 0.5 * abs(move_l):
            return None  # follower already moved, or leader move is zero
        side = "LONG" if math.copysign(1, c) * math.copysign(1, move_l) > 0 else "SHORT"
        return _emit(view, fol_r, side, c,
                     f"{'A' if d == 1 else 'B'} leads {'B' if d == 1 else 'A'} by {lead_s:.0f}s corr={c:.2f}")


# ---------------------------------------------------------------- ALG-G2-07
def replay_models(times: list[int], la: list[float], lb: list[float], halflife_s: float,
                  sample_s: float, cusum_h: float, min_seg: int) -> dict[str, Any]:
    """Replay an adaptive relationship (exponentially weighted OLS with CUSUM break detection).

    Returns the full model history (one entry per version, with start/end times) and the
    one-step-ahead standardized residual at the last point. Uses only points before each
    prediction, so it is causal by construction.
    """
    lam = 0.5 ** (sample_s / halflife_s)
    k_slack = 0.5
    history: list[dict[str, Any]] = []
    version, seg_start = 1, 0
    Sw = Sx = Sy = Sxx = Sxy = 0.0
    s_pos = s_neg = 0.0
    seg_resid: list[float] = []
    z_last = None
    e_last = None
    for i, (x, y) in enumerate(zip(lb, la)):
        z_i = None
        e_i = None
        if i - seg_start >= 3 and Sw > 0:
            den = Sw * Sxx - Sx * Sx
            if abs(den) > 1e-12:
                b = (Sw * Sxy - Sx * Sy) / den
                a = (Sy - b * Sx) / Sw
                e_i = y - (a + b * x)
                if len(seg_resid) >= 3:
                    sd = F.std(seg_resid)
                    if sd > 0:
                        z_i = e_i / sd
        if z_i is not None:
            s_pos = max(0.0, s_pos + z_i - k_slack)
            s_neg = max(0.0, s_neg - z_i - k_slack)
            if s_pos > cusum_h or s_neg > cusum_h:
                history.append(_model_entry(version, seg_start, i - 1, times, Sw, Sx, Sy, Sxx, Sxy,
                                            break_score=max(s_pos, s_neg)))
                version += 1
                seg_start = i
                Sw = Sx = Sy = Sxx = Sxy = 0.0
                s_pos = s_neg = 0.0
                seg_resid = []
                z_i = None
                e_i = None
        if e_i is not None:
            seg_resid.append(e_i)
        Sw = lam * Sw + 1.0
        Sx = lam * Sx + x
        Sy = lam * Sy + y
        Sxx = lam * Sxx + x * x
        Sxy = lam * Sxy + x * y
        z_last, e_last = z_i, e_i
    history.append(_model_entry(version, seg_start, len(lb) - 1, times, Sw, Sx, Sy, Sxx, Sxy, break_score=None))
    seg_len = len(lb) - seg_start
    return {"history": history, "z_last": z_last, "segment_points": seg_len,
            "usable": seg_len >= min_seg, "version": version}


def _model_entry(version, start, end, times, Sw, Sx, Sy, Sxx, Sxy, break_score):
    den = Sw * Sxx - Sx * Sx
    beta = (Sw * Sxy - Sx * Sy) / den if abs(den) > 1e-12 and Sw > 0 else None
    alpha = (Sy - beta * Sx) / Sw if beta is not None else None
    return {"version": version, "start_ts_ms": times[start] if start < len(times) else None,
            "end_ts_ms": times[end] if 0 <= end < len(times) else None,
            "n_points": end - start + 1, "alpha": alpha, "beta": beta, "break_score_at_end": break_score}


class AdaptiveRelationship(Algorithm):
    """ALG-G2-07: exponentially weighted relationship with CUSUM-based model versioning.

    Each break starts a new model version. Only the current version is traded, and only once it
    has min_segment points. The full version history is returned by model_history().
    """
    implementation_id = "AdaptiveRelationship"

    def _replay(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        n, step = _n_points(params), _step_ms(params)
        la, lb = _logs(view, ra, n, step), _logs(view, rb, n, step)
        if la is None or lb is None:
            return None
        times = [view.t - (n - 1 - k) * step for k in range(n)]
        return replay_models(times, la, lb, params["halflife_s"], params["sample_s"],
                             params["cusum_h"], int(params["min_segment"]))

    def model_history(self, view, params, roles):
        out = self._replay(view, params, roles)
        return None if out is None else out["history"]

    def decide(self, view, params, roles):
        ra, rb = roles["A"], roles["B"]
        out = self._replay(view, params, roles)
        if out is None or not out["usable"] or out["z_last"] is None:
            return None
        z = out["z_last"]
        v = out["version"]
        if z >= params["z_threshold"]:
            return _pair_emit(view, ra, rb, "SHORT", z, f"model v{v} z={z:.2f}")
        if z <= -params["z_threshold"]:
            return _pair_emit(view, ra, rb, "LONG", z, f"model v{v} z={z:.2f}")
        return None


# ---------------------------------------------------------------- ALG-G2-08
ENSEMBLE_COMPONENTS: list[tuple[str, dict[str, float]]] = [
    ("ALG-G2-01", {}), ("ALG-G2-02", {}), ("ALG-G2-03", {}), ("ALG-G2-04", {}),
    ("ALG-G2-05", {}), ("ALG-G2-06", {"direction": 1}), ("ALG-G2-06", {"direction": -1}), ("ALG-G2-07", {}),
]


class RelationshipEnsemble(Algorithm):
    """ALG-G2-08: transparent vote over the components above.

    A side on venue A/B is emitted only if at least min_agree distinct component signals agree on it
    at the same decision time. Ensemble signals are unhedged. Component signals are recorded in the reason.
    No component weights are fitted: each vote counts 1.
    """
    implementation_id = "RelationshipEnsemble"

    def decide(self, view, params, roles):
        min_agree = int(round(params["min_agree"]))
        votes: dict[tuple[str, str, str], set[str]] = {}
        for idx, (cid, over) in enumerate(ENSEMBLE_COMPONENTS):
            cls = SPECS[cid]["cls"]
            p = dict(SPECS[cid]["params"])
            p.update({"window_s": params["window_s"], "sample_s": params["sample_s"]})
            p.update(over)
            if cid == "ALG-G2-05":
                p["window_s"] = max(p["window_s"], 600.0)
            out = cls().decide(view, p, roles)
            if out is None:
                continue
            for s in (out if isinstance(out, list) else [out]):
                key = (s["venue"], s["symbol"], s["side"])
                votes.setdefault(key, set()).add(f"{cid}{'' if not over else str(over)}")
        if not votes:
            return None
        best_by_venue: dict[tuple[str, str], tuple[str, set[str]]] = {}
        for (venue, sym, side), who in votes.items():
            cur = best_by_venue.get((venue, sym))
            if cur is None or len(who) > len(cur[1]):
                best_by_venue[(venue, sym)] = (side, who)
            elif len(who) == len(cur[1]):
                best_by_venue[(venue, sym)] = (side, set())  # tie: no trade
        chosen = [(v, s, side, who) for (v, s), (side, who) in best_by_venue.items()
                  if len(who) >= min_agree]
        if not chosen:
            return None
        out_sigs = []
        for venue, sym, side, who in chosen:
            role = next(r for r in roles.values() if r["venue"] == venue and r["symbol"] == sym)
            out_sigs += _emit(view, role, side, float(len(who)),
                              f"ensemble {len(who)}/{len(ENSEMBLE_COMPONENTS)} agree: {sorted(who)}")
        return out_sigs


# ---------------------------------------------------------------- independent null baseline
class RandomSideNull(Algorithm):
    """BASELINE-NULL-01: trades a pseudo-random side at every decision time (seeded, no data read).

    Independent of prices. Any candidate must beat this on the same evaluation assumptions.
    """
    implementation_id = "RandomSideNull"

    def decide(self, view, params, roles):
        seed = int(params["seed"])
        digest = hashlib.sha256(f"{seed}:{view.t}".encode()).digest()
        side = "LONG" if digest[0] & 1 else "SHORT"
        return _emit(view, roles["A"], side, 0.0, f"null side seed={seed}")


# ---------------------------------------------------------------- records
_STD_PARAMS = {"window_s": 900, "sample_s": 60}
SPECS: dict[str, dict[str, Any]] = {
    "ALG-G2-01": {
        "cls": CrossExchangeRatio, "name": "Cross-exchange ratio (log A/B, normalized, regime filter)", "family": "ratio",
        "formula": "r_t = ln pA - ln pB over window; z = (r_t - mean)/std; skip if |mean(second half)-mean(first half)|/std > max_regime_shift; fade |z| >= z_threshold on A (hedged on B)",
        "inputs": ["pA", "pB", "window"],
        "params": {**_STD_PARAMS, "z_threshold": 2.0, "max_regime_shift": 1.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE, "max_regime_shift": [0.1, 5.0]},
        "signal": ["|z| >= z_threshold", "ratio regime shift <= max_regime_shift"],
        "invalid": ["missing price in window", "non-positive price", "zero std"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Causal window ending at t. Regime filter is the only extra condition.",
    },
    "ALG-G2-02": {
        "cls": RelativeReturn, "name": "Relative return divergence and convergence", "family": "relationship",
        "formula": "d_t = (lnA_t - lnA_0) - (lnB_t - lnB_0) over window; z_t = (d_t - mean)/std; trade when |z_{t-1}| >= z and |z_t| < |z_{t-1}|; side = -sign(z_t) on A (hedged on B)",
        "inputs": ["pA", "pB", "window"],
        "params": {**_STD_PARAMS, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE},
        "signal": ["divergence reached threshold", "gap turning back toward mean"],
        "invalid": ["missing price", "non-positive price", "zero std"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Divergence and convergence are both recorded in the reason string.",
    },
    "ALG-G2-03": {
        "cls": RollingBeta, "name": "Rolling beta residual with stability gate", "family": "relationship",
        "formula": "beta = OLS slope of r_A on r_B over window; residual z of last point; gate: corr >= min_corr and |beta(2nd half)-beta(1st half)| <= max_beta_shift; fade |z| >= z_threshold",
        "inputs": ["rA window", "rB window"],
        "params": {**_STD_PARAMS, "z_threshold": 2.0, "min_corr": 0.5, "max_beta_shift": 0.5},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE,
                   "min_corr": [0.0, 1.0], "max_beta_shift": [0.05, 2.0]},
        "signal": ["corr >= min_corr", "beta stable across halves", "|residual z| >= z_threshold"],
        "invalid": ["singular regression", "zero residual std", "missing price"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Stability gate uses only data in the window ending at t.",
    },
    "ALG-G2-04": {
        "cls": SpreadResidual, "name": "Out-of-sample spread residual", "family": "spread",
        "formula": "fit ln pA = a + b ln pB on [t-2W, t-W] (estimation window ends at t-W); sigma = std(fit residual); z = (ln pA_t - a - b ln pB_t)/sigma; fade |z| >= z_threshold",
        "inputs": ["pA", "pB", "window"],
        "params": {**_STD_PARAMS, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE},
        "signal": ["|oos residual z| >= z_threshold"],
        "invalid": ["missing price in estimation window", "singular fit", "zero sigma"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Unlike SYN-ALG-02 (in-sample), the estimation window strictly precedes the evaluated point.",
    },
    "ALG-G2-05": {
        "cls": Cointegration, "name": "Rolling cointegration (Engle-Granger) with stability and break checks", "family": "relationship",
        "formula": "ln pA = a + b ln pB + e on window; ADF t on e_t = gamma e_{t-1} + u must be < -3.34 on the full window AND both halves; |b1-b2| <= 0.2|b|; signal fade |e_t/std(e)| >= z_threshold",
        "inputs": ["pA", "pB", "window"],
        "params": {"window_s": 1800, "sample_s": 60, "z_threshold": 2.0, "min_samples": 60},
        "ranges": {"window_s": [600, 7200], "sample_s": SAMPLE_RANGE, "z_threshold": Z_RANGE, "min_samples": [30, 900]},
        "signal": ["ADF rejects on window and both halves", "hedge ratio stable across halves", "|z| >= z_threshold"],
        "invalid": ["fewer than min_samples points", "singular regression", "zero residual std", "missing price"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. One passing test is not accepted: full window and both halves must reject and agree on the hedge ratio. Critical value is the large-sample Engle-Granger 5% value.",
    },
    "ALG-G2-06": {
        "cls": LeadLag, "name": "Directional lead-lag with timing-uncertainty rejection", "family": "lead_lag",
        "formula": "for k in 1..max_lag: c_k = corr(x_leader[:-k], x_follower[k:]) on window ending at t; k* = argmax |c_k|; reject if k*sample_s <= timing_uncertainty_s + processing_delay_s; trade follower if leader moved over last k* and follower moved < 0.5 of it",
        "inputs": ["pA", "pB", "window", "availability timing"],
        "params": {**_STD_PARAMS, "max_lag": 3, "min_corr": 0.3, "timing_uncertainty_s": 60, "processing_delay_s": 0, "direction": 1},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "max_lag": [1, 10], "min_corr": [0.0, 1.0],
                   "timing_uncertainty_s": [0, 600], "processing_delay_s": [0, 600], "direction": [-1, 1]},
        "signal": ["lead resolvable above timing uncertainty", "|c| >= min_corr", "follower lagging"],
        "invalid": ["direction not +1/-1", "zero leader move", "missing price"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Both directions are separate runs (direction +1 and -1). Lead is accepted only above the measured timestamp uncertainty.",
    },
    "ALG-G2-07": {
        "cls": AdaptiveRelationship, "name": "Adaptive relationship with CUSUM model versioning", "family": "adaptive",
        "formula": "exponentially weighted OLS ln pA on ln pB with half-life; one-step residuals; CUSUM on standardized residuals resets the model and starts a new version when S+ or S- > cusum_h; trade z_t of current version if its points >= min_segment",
        "inputs": ["pA", "pB", "window"],
        "params": {**_STD_PARAMS, "halflife_s": 600, "cusum_h": 5.0, "min_segment": 30, "z_threshold": 2.0},
        "ranges": {"window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE, "halflife_s": [10, 7200], "cusum_h": [2.0, 10.0],
                   "min_segment": [10, 600], "z_threshold": Z_RANGE},
        "signal": ["current model version has min_segment points", "|z| >= z_threshold"],
        "invalid": ["singular weighted fit", "zero residual std", "missing price"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Model history (versions, start/end times, coefficients, break scores) is available through AdaptiveRelationship.model_history().",
    },
    "ALG-G2-08": {
        "cls": RelationshipEnsemble, "name": "Transparent vote ensemble of Generation 2 relationships", "family": "relationship",
        "formula": "each component (G2-01..G2-07, with both lead-lag directions) emits side votes; a side on a venue is emitted if >= min_agree distinct votes agree and no opposite side ties it",
        "inputs": ["component signals"],
        "params": {"window_s": 900, "sample_s": 60, "min_agree": 3},
        "ranges": {"window_s": [600, 7200], "sample_s": SAMPLE_RANGE, "min_agree": [1, 8]},
        "signal": ["at least min_agree component votes on one side"],
        "invalid": ["component raised an error (propagated)"],
        "sources": ["bitunix", "bybit"],
        "notes": "Generation 2. Unweighted vote, no fitted weights. Signals are unhedged. Leave-one-out variants are NOT in 1.0.0; they will be new versions.",
    },
    "BASELINE-NULL-01": {
        "cls": RandomSideNull, "name": "Independent null: seeded random side at every decision", "family": "rule",
        "formula": "side = LONG if parity(SHA-256(seed, t)[0]) = 1 else SHORT; no price is read",
        "inputs": ["decision time"],
        "params": {"seed": 17, "window_s": 60, "sample_s": 60},
        "ranges": {"seed": [0, 1000000], "window_s": WINDOW_RANGE, "sample_s": SAMPLE_RANGE},
        "signal": ["always"],
        "invalid": ["none from market data: the null reads no price; only a missing decision time would invalidate it"],
        "sources": ["bitunix", "bybit"],
        "notes": "Baseline only, not a candidate. Unhedged, so costs are the base arm. Used as the independent null in gen2 runs.",
    },
}
_CLASSES = {spec["cls"].implementation_id: spec["cls"] for spec in SPECS.values()}


def catalog() -> dict[str, type]:
    return dict(_CLASSES)


def gen2_ids() -> list[str]:
    return [k for k in SPECS if k.startswith("ALG-G2-")]


# Corrected versions. 1.0.0 stays registered unchanged (negative/NOT_TESTED evidence is never removed).
# 1.1.0 changes ONLY the window so that the algorithm's own decision gate can be reached at the
# registered sample spacing. Thresholds, tests and signal rules are unchanged. Development data only.
#   ALG-G2-05: n = window/sample + 1 must be >= min_samples (1.0.0: 31 < 60 -> never decides)
#   ALG-G2-07: current model version must have >= min_segment points (1.0.0: 16 < 30 -> never usable)
VERSION_OVERRIDES: dict[str, dict[str, dict[str, Any]]] = {
    "1.1.0": {
        "ALG-G2-05": {"window_s": 3600},  # n = 61 >= 60
        "ALG-G2-07": {"window_s": 3600},  # 61 points available; min_segment 30 reachable
    },
}
# Versions whose parameter set is known to make decisions impossible (recorded, never deleted).
KNOWN_NO_DECISION: dict[str, dict[str, str]] = {
    "1.0.0": {
        "ALG-G2-05": "window 1800s gives 31 points < min_samples 60: decide() returns None always",
        "ALG-G2-07": "window 900s gives 16 points < min_segment 30: usable is always False",
    },
}


def build_record(algorithm_id: str, version: str = GEN2_VERSION) -> dict[str, Any]:
    spec = copy.deepcopy(SPECS[algorithm_id])  # never share mutable defaults
    spec["params"].update(VERSION_OVERRIDES.get(version, {}).get(algorithm_id, {}))
    if algorithm_id in ("ALG-G2-05", "ALG-G2-07") and version != GEN2_VERSION:
        spec["notes"] = spec["notes"] + f" Version {version}: window corrected (see VERSION_OVERRIDES)."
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


def versioned_records() -> list[dict[str, Any]]:
    """Every registrable record: the base version for all algorithms, plus only the algorithms whose
    version is overridden. Unchanged algorithms are not re-registered under a new version number."""
    out = list(all_records(GEN2_VERSION))
    for version, overrides in VERSION_OVERRIDES.items():
        for aid in overrides:
            out.append(build_record(aid, version))
    return out


def all_records(version: str = GEN2_VERSION) -> list[dict[str, Any]]:
    return [build_record(k, version) for k in SPECS]
