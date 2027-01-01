"""Feature and relationship engine.

Pure functions over finite windows. They never look outside the window they are
given, and the window always ends at the decision time (the caller builds it with
CausalView.grid). Any missing value in the input (None) makes the result None:
missing is never turned into zero.
"""
from __future__ import annotations

import math
from typing import Sequence

Window = Sequence[float | None]


def _clean(xs: Window) -> list[float] | None:
    if any(x is None for x in xs):
        return None
    out = [float(x) for x in xs]  # type: ignore[arg-type]
    return out if all(math.isfinite(x) for x in out) else None


def logs(xs: Window) -> list[float] | None:
    ys = _clean(xs)
    if ys is None or any(x <= 0 for x in ys):
        return None
    return [math.log(x) for x in ys]


def log_returns(xs: Window) -> list[float] | None:
    ls = logs(xs)
    if ls is None or len(ls) < 2:
        return None
    return [ls[i] - ls[i - 1] for i in range(1, len(ls))]


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def std(xs: Sequence[float]) -> float:
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def zscore_last(xs: Window) -> float | None:
    ys = _clean(xs)
    if ys is None or len(ys) < 3:
        return None
    s = std(ys)
    if s <= 0:
        return None
    return (ys[-1] - mean(ys)) / s


def log_ratio(a: Window, b: Window) -> list[float] | None:
    la, lb = logs(a), logs(b)
    if la is None or lb is None or len(la) != len(lb):
        return None
    return [x - y for x, y in zip(la, lb)]


def corr(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) != len(y) or len(x) < 3:
        return None
    mx, my = mean(x), mean(y)
    sx = math.sqrt(sum((v - mx) ** 2 for v in x))
    sy = math.sqrt(sum((v - my) ** 2 for v in y))
    if sx <= 0 or sy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def ols(y: Sequence[float], xs: Sequence[Sequence[float]]) -> tuple[list[float], list[float]] | None:
    """Least squares with intercept. Returns (coefficients [intercept, b1, ...], residuals)."""
    n = len(y)
    cols = [[1.0] * n] + [list(c) for c in xs]
    k = len(cols)
    if n <= k + 1 or any(len(c) != n for c in cols):
        return None
    a = [[sum(cols[i][r] * cols[j][r] for r in range(n)) for j in range(k)] for i in range(k)]
    b = [sum(cols[i][r] * y[r] for r in range(n)) for i in range(k)]
    # Gaussian elimination with partial pivoting
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(k):
        p = max(range(c, k), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            return None
        m[c], m[p] = m[p], m[c]
        for r in range(k):
            if r != c:
                f = m[r][c] / m[c][c]
                for j in range(c, k + 1):
                    m[r][j] -= f * m[c][j]
    beta = [m[i][k] / m[i][i] for i in range(k)]
    resid = [y[r] - sum(beta[i] * cols[i][r] for i in range(k)) for r in range(n)]
    return beta, resid


def lead_lag(x: Sequence[float], y: Sequence[float], max_lag: int) -> tuple[int, float] | None:
    """Lag k in 1..max_lag maximizing |corr(x[i], y[i+k])|: x leads y by k steps.

    Uses only the supplied window. Returns (k, signed corr) or None.
    """
    if len(x) != len(y) or max_lag < 1 or len(x) <= max_lag + 2:
        return None
    best: tuple[int, float] | None = None
    for k in range(1, max_lag + 1):
        c = corr(list(x[:-k]), list(y[k:]))
        if c is None:
            continue
        if best is None or abs(c) > abs(best[1]):
            best = (k, c)
    return best
