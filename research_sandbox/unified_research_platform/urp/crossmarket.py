"""Cross-market lead-lag experiment on 1-minute log returns.

Definition: for lag k (minutes), r(k) = Pearson corr( rA[t], rB[t + k] ) over the window.
  k > 0 means A leads B by k minutes; k < 0 means B leads A; k = 0 is synchronous.

Protocol (no lookahead, no test-set selection):
  1. Dev window: compute r(k) for all k in LAGS. Choose k* = argmax |r_dev(k)| (ties -> smaller |k|, then smaller k).
  2. Test window: compute r_test(k) for all k; Holm-adjust the p-values across all tested lags.
  3. Null: circularly shift B's test-window series by seeded offsets >= 1 day; p_null = share of |r| >= |r_obs|.
  4. Verdict SUPPORTED_ON_TEST only if k*'s Holm p < 0.05, p_null < 0.05, and dev and test signs agree.
     Otherwise NOT_SUPPORTED. Every outcome, including NOT_SUPPORTED, is recorded.
"""
from __future__ import annotations

import csv
import datetime as dt
import math
import random
from pathlib import Path
from typing import Any, Iterable

from .config import DEV_WINDOW, TEST_WINDOW

LAGS = tuple(range(-3, 4))
PROTOCOL = "LL-v2"  # v2: lag 0 (synchronous) is reported but never selected as a lead-lag; v1 (superseded) included it
ALPHA = 0.05
MIN_N = 30


def _epoch(iso: str) -> int:
    return int(dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp())


def _ts_seconds(v: float) -> int:
    return int(v // 1000) if v > 1e12 else int(v)  # Bybit uses ms; Bitunix uses s


def load_minute_closes(paths: Iterable[Path]) -> tuple[dict[int, float], dict[str, int]]:
    """Merge CSV files into {minute_epoch: close}. First occurrence wins; duplicates are counted."""
    closes: dict[int, float] = {}
    stats = {"rows": 0, "bad": 0, "duplicates": 0}
    for path in paths:
        with open(path, newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f)
            col = "timestamp" if "timestamp" in (rd.fieldnames or []) else "ts"
            for row in rd:
                stats["rows"] += 1
                try:
                    ts = _ts_seconds(float(row[col]))
                    c = float(row["close"])
                except (KeyError, TypeError, ValueError):
                    stats["bad"] += 1
                    continue
                if not c > 0:
                    stats["bad"] += 1
                    continue
                minute = ts // 60 * 60
                if minute in closes:
                    stats["duplicates"] += 1
                    continue
                closes[minute] = c
    return closes, stats


def minute_log_returns(closes: dict[int, float]) -> dict[int, float]:
    """r[t] = ln(C_t / C_{t-60}) only when the previous minute exists (no gap filling)."""
    out = {}
    for t, c in closes.items():
        p = closes.get(t - 60)
        if p:
            out[t] = math.log(c / p)
    return out


def _pairs(ra: dict[int, float], rb: dict[int, float], start: int, end: int, k: int):
    xs, ys = [], []
    shift = 60 * k
    for t, x in ra.items():
        if start <= t < end and start <= t + shift < end:  # both legs inside the window: no cross-window reads
            y = rb.get(t + shift)
            if y is not None:
                xs.append(x)
                ys.append(y)
    return xs, ys


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < MIN_N or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sxx = syy = 0.0
    for x, y in zip(xs, ys):
        dx, dy = x - mx, y - my
        sxy += dx * dy
        sxx += dx * dx
        syy += dy * dy
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def corr_p_value(r: float, n: int) -> float:
    if n <= 3 or abs(r) >= 1.0:
        return 0.0 if abs(r) >= 1.0 else 1.0
    t = r * math.sqrt((n - 2) / (1 - r * r))
    return math.erfc(abs(t) / math.sqrt(2))  # two-sided normal approximation


def holm(pvals: dict[int, float]) -> dict[int, float]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    adj: dict[int, float] = {}
    running = 0.0
    for i, (k, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        adj[k] = running
    return adj


def _window(iso_pair: tuple[str, str]) -> tuple[int, int]:
    return _epoch(iso_pair[0]), _epoch(iso_pair[1])


def run_lead_lag(closes_a: dict[int, float], closes_b: dict[int, float], *,
                 label_a: str, label_b: str, n_null: int = 100, seed: int = 20261230,
                 dev=DEV_WINDOW, test=TEST_WINDOW, lags=LAGS) -> dict[str, Any]:
    ra = minute_log_returns(closes_a)
    rb = minute_log_returns(closes_b)
    d0, d1 = _window(dev)
    t0, t1 = _window(test)

    dev_r: dict[int, float | None] = {}
    for k in lags:
        xs, ys = _pairs(ra, rb, d0, d1, k)
        dev_r[k] = pearson(xs, ys)
    candidates = [k for k in lags if k != 0 and dev_r[k] is not None]  # lead-lag needs k != 0
    if not candidates:
        return {"verdict": "INCONCLUSIVE", "reason": "no non-zero lag has enough dev samples", "dev_r": dev_r,
                "protocol": PROTOCOL}
    k_star = min(candidates, key=lambda k: (-abs(dev_r[k]), abs(k), k))

    test_r: dict[int, float | None] = {}
    test_n: dict[int, int] = {}
    test_p: dict[int, float] = {}
    for k in lags:
        xs, ys = _pairs(ra, rb, t0, t1, k)
        r = pearson(xs, ys)
        test_r[k] = r
        test_n[k] = len(xs)
        if r is not None:
            test_p[k] = corr_p_value(r, len(xs))
    holm_p = holm(test_p)

    xs, ys = _pairs(ra, rb, t0, t1, k_star)
    r_obs = test_r[k_star]
    null_hits = 0
    null_n = 0
    if r_obs is not None and len(ys) > 2 * 1440:
        rng = random.Random(seed)
        n = len(ys)
        for _ in range(n_null):
            s = rng.randrange(1440, n - 1440)
            shifted = ys[s:] + ys[:s]
            rn = pearson(xs, shifted)
            if rn is None:
                continue
            null_n += 1
            if abs(rn) >= abs(r_obs):
                null_hits += 1
    p_null = (null_hits + 1) / (null_n + 1) if null_n else None

    same_sign = (dev_r[k_star] is not None and r_obs is not None
                 and (dev_r[k_star] > 0) == (r_obs > 0))
    if p_null is None:
        return {"verdict": "INCONCLUSIVE", "reason": "circular-shift null not computable (window too short "
                "or no valid test correlation)", "pair": f"{label_a} -> {label_b}",
                "protocol": PROTOCOL, "selected_lag_k_star": k_star, "dev_r": dev_r, "test_r": test_r, "test_n": test_n,
                "test_p_raw": test_p, "test_p_holm": holm_p, "test_r_selected": r_obs,
                "null_shifts_used": null_n, "lags_minutes": list(lags),
                "dev_window": list(dev), "test_window": list(test)}
    supported = (holm_p.get(k_star, 1.0) < ALPHA and p_null < ALPHA and same_sign)
    return {
        "pair": f"{label_a} -> {label_b}",
        "protocol": PROTOCOL,
        "synchronous_r_lag0": {"dev": dev_r.get(0), "test": test_r.get(0)},
        "lags_minutes": list(lags),
        "dev_window": list(dev), "test_window": list(test),
        "dev_r": dev_r,
        "selected_lag_k_star": k_star,
        "test_r": test_r, "test_n": test_n,
        "test_p_raw": test_p, "test_p_holm": holm_p,
        "test_r_selected": r_obs,
        "p_null_selected": p_null,
        "null_shifts_used": null_n,
        "sign_agrees_dev_test": same_sign,
        "verdict": "SUPPORTED_ON_TEST" if supported else "NOT_SUPPORTED",
        "interpretation": (f"A leads B by {k_star} min" if k_star > 0 else
                           f"B leads A by {-k_star} min" if k_star < 0 else "synchronous"),
        "multiple_testing": f"Holm over {len(test_p)} tested lags; selection on dev only",
        "limits": ["correlation of returns is not a tradable result; no costs applied",
                   "1m bars; gaps are not filled",
                   "provenance UNVERIFIED (integrity only) for PAL manifests"],
    }
