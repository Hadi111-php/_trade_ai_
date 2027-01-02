"""PAL Algorithm Research Lab.

Contents: causal rolling primitives, preregistered signal families, formula builder (existing PAL
formula engine), ratio lab, pump/dump tasks (separate), anomaly detection, regime reporting.

Protocol (fixed here, recorded in every experiment):
  * Signals use only bars <= i. Entry = OPEN of bar i+1. Exit = OPEN of bar i+1+h. Gaps are never filled;
    any trade or window touching a gap is skipped.
  * Trades are non-overlapping per config (conservative t-statistics).
  * Selection uses DEV only. TEST is evaluated for the whole family and Holm-corrected.
  * Every config result is stored, including failed and weak ones.
"""
from __future__ import annotations

import csv  # noqa: F401  (kept for parity with sources)
import math
from typing import Any, Callable

from .sources import load_bars
from .stats import ALPHA, COST_BASE_BPS, COST_SENSITIVITY_BPS, EPOCH, MIN_N, holm, p_two_sided, summarize, tstat

FAMILY_VERSION = "urp-pal-families-1.0"
WINDOWS = {
    "dev": (EPOCH("2026-08-01T00:00:00Z"), EPOCH("2026-10-01T00:00:00Z")),        # Aug-Sep: selection
    "test": (EPOCH("2026-10-01T00:00:00Z"), EPOCH("2026-12-01T00:00:00Z")),       # Oct-Nov: previously observed
    "confirm": (EPOCH("2026-12-01T00:00:00Z"), EPOCH("2026-12-19T00:00:00Z")),    # Dec: single-venue (Bybit file)
}
WINDOW_STATUS = {
    "dev": "SELECTION_WINDOW",
    "test": "PREVIOUSLY_OBSERVED (not a clean holdout: Oct/Nov used in earlier phases)",
    "confirm": "CLEAN_PER_PROJECT_RECORDS (single venue; only Bybit file covers it)",
}
HORIZONS = (5, 15, 60)


class Series:
    """Aligned 1m OHLCV with gap bookkeeping. Index i corresponds to bar open ts[i]."""

    def __init__(self, bars: list[dict[str, Any]]) -> None:
        self.ts = [b["bar_open_ts"] for b in bars]
        self.o = [b["open"] for b in bars]
        self.h = [b["high"] for b in bars]
        self.l = [b["low"] for b in bars]
        self.c = [b["close"] for b in bars]
        self.v = [b["volume"] for b in bars]
        self.n = len(bars)
        gap = [0] * self.n
        for i in range(1, self.n):
            gap[i] = 1 if self.ts[i] - self.ts[i - 1] != 60 else 0
        self.gap_prefix = [0]
        for g in gap:
            self.gap_prefix.append(self.gap_prefix[-1] + g)
        self.ret1 = [None] + [math.log(self.c[i] / self.c[i - 1]) if not gap[i] else None
                              for i in range(1, self.n)]

    def no_gap(self, a: int, b: int) -> bool:
        """True if bars a..b (inclusive) are consecutive one-minute bars."""
        if a < 0 or b >= self.n or a > b:
            return False
        return self.gap_prefix[b + 1] - self.gap_prefix[a + 1] == 0


def rolling(x: list[float | None], w: int) -> tuple[list[float | None], list[float | None]]:
    """Trailing mean and sample std over the last w values ending at i. None if any value is missing."""
    n = len(x)
    inv = [0] * (n + 1)
    s1 = [0.0] * (n + 1)
    s2 = [0.0] * (n + 1)
    for i, v in enumerate(x):
        inv[i + 1] = inv[i] + (v is None)
        s1[i + 1] = s1[i] + (0.0 if v is None else v)
        s2[i + 1] = s2[i] + (0.0 if v is None else v * v)
    mu: list[float | None] = [None] * n
    sig: list[float | None] = [None] * n
    for i in range(w - 1, n):
        a = i - w + 1
        if inv[i + 1] - inv[a] > 0:
            continue
        m = (s1[i + 1] - s1[a]) / w
        var = max((s2[i + 1] - s2[a]) / w - m * m, 0.0) * w / (w - 1)
        mu[i] = m
        sig[i] = math.sqrt(var)
    return mu, sig


def _log_return(x: list[float], a: int, b: int) -> float:
    return math.log(x[b] / x[a])


def trade_returns(s: Series, dirs: list[int], h: int, *, mask: list[bool] | None = None) -> list[tuple[int, float]]:
    """Non-overlapping single-leg trades. Entry open[i+1], exit open[i+1+h]. Returns (entry_index, signed log return)."""
    out: list[tuple[int, float]] = []
    nxt = 0
    for i in range(s.n - h - 1):
        d = dirs[i]
        if d == 0 or i < nxt or (mask is not None and not mask[i]):
            continue
        a, b = i + 1, i + 1 + h
        if not s.no_gap(i, b):
            continue
        out.append((a, d * _log_return(s.o, a, b)))
        nxt = b + 1
    return out


def spread_trade_returns(s: Series, e: Series, dirs: list[int], h: int,
                         mask: list[bool] | None = None) -> list[tuple[int, float]]:
    """Ratio trades: dir=+1 long ETH/short BTC, -1 the reverse. Both legs share the index (aligned series)."""
    out: list[tuple[int, float]] = []
    nxt = 0
    for i in range(s.n - h - 1):
        d = dirs[i]
        if d == 0 or i < nxt or (mask is not None and not mask[i]):
            continue
        a, b = i + 1, i + 1 + h
        if not s.no_gap(i, b):
            continue
        out.append((a, d * (_log_return(e.o, a, b) - _log_return(s.o, a, b))))
        nxt = b + 1
    return out


def in_window(s: Series, name: str) -> list[bool]:
    lo, hi = WINDOWS[name]
    return [lo <= t < hi for t in s.ts]


def _windowed(trades: list[tuple[int, float]], s: Series, name: str) -> list[float]:
    lo, hi = WINDOWS[name]
    return [r for a, r in trades if lo <= s.ts[a] < hi]


# ---------- preregistered signal families (directions are causal) ----------

def dirs_momentum(s: Series, k: int) -> list[int]:
    out = [0] * s.n
    for i in range(k, s.n):
        if s.no_gap(i - k, i):
            r = math.log(s.c[i] / s.c[i - k])
            out[i] = 1 if r > 0 else (-1 if r < 0 else 0)
    return out


def dirs_meanrev(s: Series, k: int, th: float, sd1: list[float | None]) -> list[int]:
    out = [0] * s.n
    for i in range(k, s.n):
        if not s.no_gap(i - k, i) or sd1[i] is None or sd1[i] == 0:
            continue
        z = math.log(s.c[i] / s.c[i - k]) / (sd1[i] * math.sqrt(k))
        out[i] = -1 if z > th else (1 if z < -th else 0)
    return out


def dirs_volspike(s: Series, th: float, mode: str, vmu: list, vsd: list) -> list[int]:
    out = [0] * s.n
    for i in range(s.n):
        if s.ret1[i] is None or vmu[i] is None or not vsd[i]:
            continue
        if (s.v[i] - vmu[i]) / vsd[i] > th and s.ret1[i] != 0:
            follow = 1 if s.ret1[i] > 0 else -1
            out[i] = follow if mode == "follow" else -follow
    return out


def signal_family(s: Series) -> dict[str, tuple[list[int], int]]:
    """All single-venue configs: name -> (directions, holding bars). Fixed grid, preregistered."""
    sd1_mu, sd1 = rolling(s.ret1, 1440)
    vmu, vsd = rolling(s.v, 1440)
    out: dict[str, tuple[list[int], int]] = {}
    for k in (5, 15, 60):
        d = dirs_momentum(s, k)
        for h in HORIZONS:
            out[f"MOM_k{k}_h{h}"] = (d, h)
    for k in (5, 60):
        for th in (2.0, 3.0):
            d = dirs_meanrev(s, k, th, sd1)
            for h in HORIZONS:
                out[f"MR_k{k}_z{th:g}_h{h}"] = (d, h)
    for th in (3.0, 5.0):
        for mode in ("follow", "fade"):
            d = dirs_volspike(s, th, mode, vmu, vsd)
            for h in HORIZONS:
                out[f"VOLSPIKE_{mode}_z{th:g}_h{h}"] = (d, h)
    return out


def evaluate_family(s: Series, fam: dict[str, tuple[list[int], int]], names: list[str] | None = None,
                    cost: float = COST_BASE_BPS) -> dict[str, dict[str, Any]]:
    """Per-config stats for dev and test and confirm windows. Nothing is selected here."""
    results: dict[str, dict[str, Any]] = {}
    for name in (names or list(fam)):
        d, h = fam[name]
        tr = trade_returns(s, d, h)
        row: dict[str, Any] = {"holding_bars": h, "holding_minutes": h}
        for w in WINDOWS:
            rets = _windowed(tr, s, w)
            row[w] = summarize(rets, cost)
            row[w]["sensitivity_net_bps"] = {str(c): summarize(rets, c)["mean_net_bps"] for c in COST_SENSITIVITY_BPS}
        results[name] = row
    return results


def select_and_test(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Select on DEV (n >= MIN_N, max t_net). Holm over all configs on TEST. Sign must agree."""
    eligible = {k: v for k, v in results.items() if v["dev"]["n"] >= MIN_N and v["dev"]["t_net"] is not None}
    if not eligible:
        return {"selected": None, "verdict": "INCONCLUSIVE", "reason": "no config with enough dev trades"}
    sel = max(eligible, key=lambda k: (eligible[k]["dev"]["t_net"], k))
    tp = {k: p_two_sided(v["test"]["t_net"]) for k, v in results.items() if v["test"]["t_net"] is not None}
    adj = holm(tp)
    t_sel = results[sel]["test"]
    same = (results[sel]["dev"]["mean_net_bps"] > 0) == (t_sel["mean_net_bps"] is not None and t_sel["mean_net_bps"] > 0)
    survivors = sorted(k for k, p in adj.items() if p < ALPHA and (results[k]["test"]["mean_net_bps"] or 0) > 0)
    verdict = ("SUPPORTED_ON_TEST" if adj.get(sel, 1.0) < ALPHA and same and (t_sel["mean_net_bps"] or 0) > 0
               else "NOT_SUPPORTED")
    return {"selected": sel, "selected_dev": results[sel]["dev"], "selected_test": t_sel,
            "holm_p_test_selected": round(adj.get(sel, 1.0), 6), "sign_agrees_dev_test": same,
            "family_size": len(results), "test_positive_after_holm": survivors,
            "verdict": verdict, "verdict_scope": "EXPLORATORY_REPLICATION (test window previously observed)"}


def confirm(s: Series, fam: dict[str, tuple[list[int], int]], selected: str | None, family_size: int,
            cost: float = COST_BASE_BPS) -> dict[str, Any]:
    """Run ONLY the selected config on the confirmation window, Bonferroni-adjusted for family size."""
    if selected is None:
        return {"verdict": "NOT_RUN", "reason": "no selection"}
    d, h = fam[selected]
    rets = _windowed(trade_returns(s, d, h), s, "confirm")
    st = summarize(rets, cost)
    p = p_two_sided(st["t_net"] if st["t_net"] is not None else None)
    ok = p * family_size < ALPHA and (st["mean_net_bps"] or 0) > 0
    return {"config": selected, "confirm": st, "bonferroni_p": round(min(1.0, p * family_size), 6),
            "verdict": "CONFIRMED_ON_CLEAN_WINDOW" if ok else "NOT_CONFIRMED",
            "window_status": WINDOW_STATUS["confirm"]}


# ---------- pump / dump: separate analytical tasks ----------

def event_study(s: Series, kind: str, z_th: float = 3.0, vz_th: float = 2.0) -> dict[str, Any]:
    """kind='pump' (ret z > +th with volume z > vz) or 'dump' (ret z < -th with volume z > vz).

    Outcome = signed forward return after NEXT_BAR_OPEN entry, for each horizon, on DEV/TEST windows.
    Reports raw forward return (signed), fade and continuation views, and the unconditional baseline.
    Pump and dump are analysed separately; asymmetry is reported only as a descriptive difference.
    """
    if kind not in ("pump", "dump"):
        raise ValueError("kind must be pump or dump")
    mu, sd = rolling(s.ret1, 1440)
    vmu, vsd = rolling(s.v, 1440)
    ev = [False] * s.n
    for i in range(s.n):
        if s.ret1[i] is None or mu[i] is None or not sd[i] or vmu[i] is None or not vsd[i]:
            continue
        z = (s.ret1[i] - mu[i]) / sd[i]
        vz = (s.v[i] - vmu[i]) / vsd[i]
        if vz > vz_th and ((kind == "pump" and z > z_th) or (kind == "dump" and z < -z_th)):
            ev[i] = True
    out: dict[str, Any] = {"kind": kind, "z_threshold": z_th, "volume_z_threshold": vz_th, "horizons": {}}
    for h in HORIZONS:
        fwd: dict[str, list[float]] = {w: [] for w in WINDOWS}
        base: dict[str, list[float]] = {w: [] for w in WINDOWS}
        for i in range(s.n - h - 1):
            if not s.no_gap(i, i + 1 + h):
                continue
            r = _log_return(s.o, i + 1, i + 1 + h)
            for w in WINDOWS:
                lo, hi = WINDOWS[w]
                if lo <= s.ts[i] < hi:
                    base[w].append(r)
                    if ev[i]:
                        fwd[w].append(r)
        row = {}
        for w in WINDOWS:
            xs = fwd[w]
            bs = base[w]
            t = tstat(xs)
            row[w] = {
                "n_events": len(xs),
                "mean_signed_bps": None if not xs else round(sum(xs) / len(xs) * 1e4, 4),
                "t_signed": None if t is None else round(t, 4),
                "fade_mean_bps_before_cost": None if not xs else round(-sum(xs) / len(xs) * 1e4, 4),
                "baseline_mean_bps": None if not bs else round(sum(bs) / len(bs) * 1e4, 4),
                "excess_vs_baseline_bps": None if not xs or not bs else round(
                    (sum(xs) / len(xs) - sum(bs) / len(bs)) * 1e4, 4),
                "window_status": WINDOW_STATUS[w],
            }
        out["horizons"][f"h{h}"] = row
    return out


# ---------- anomaly detection (non-directional) ----------

def anomaly_study(s: Series, z_th: float = 4.0, vz_th: float = 6.0) -> dict[str, Any]:
    mu, sd = rolling(s.ret1, 1440)
    vmu, vsd = rolling(s.v, 1440)
    flag = [False] * s.n
    for i in range(s.n):
        if s.ret1[i] is None or mu[i] is None or not sd[i] or vmu[i] is None or not vsd[i]:
            continue
        z = abs(s.ret1[i] - mu[i]) / sd[i]
        vz = (s.v[i] - vmu[i]) / vsd[i]
        flag[i] = z > z_th or vz > vz_th
    out: dict[str, Any] = {"rule": f"|ret z|>{z_th} or volume z>{vz_th} (causal 1440-bar stats)", "horizons": {}}
    for h in HORIZONS:
        row = {}
        for w in WINDOWS:
            lo, hi = WINDOWS[w]
            a_abs, b_abs = [], []
            for i in range(s.n - h - 1):
                if not (lo <= s.ts[i] < hi) or not s.no_gap(i, i + 1 + h):
                    continue
                r = abs(_log_return(s.o, i + 1, i + 1 + h))
                (a_abs if flag[i] else b_abs).append(r)
            row[w] = {
                "n_flagged": len(a_abs),
                "mean_abs_fwd_flagged_bps": None if not a_abs else round(sum(a_abs) / len(a_abs) * 1e4, 4),
                "mean_abs_fwd_unflagged_bps": None if not b_abs else round(sum(b_abs) / len(b_abs) * 1e4, 4),
                "ratio_flagged_to_unflagged": None if not a_abs or not b_abs or sum(b_abs) == 0 else round(
                    (sum(a_abs) / len(a_abs)) / (sum(b_abs) / len(b_abs)), 4),
                "window_status": WINDOW_STATUS[w],
            }
        out["horizons"][f"h{h}"] = row
    return out


# ---------- regimes ----------

def vol_regimes(s: Series) -> list[str | None]:
    """Regime per bar from trailing 1440-bar volatility. Cut points from DEV bars only."""
    _, sd = rolling(s.ret1, 1440)
    lo, hi = WINDOWS["dev"]
    dev_vals = sorted(x for x, t in zip(sd, s.ts) if x is not None and lo <= t < hi)
    if len(dev_vals) < 30:
        return [None] * s.n
    q1 = dev_vals[len(dev_vals) // 3]
    q2 = dev_vals[2 * len(dev_vals) // 3]
    out: list[str | None] = []
    for x in sd:
        if x is None:
            out.append(None)
        else:
            out.append("LOW_VOL" if x <= q1 else ("MID_VOL" if x <= q2 else "HIGH_VOL"))
    return out


def regime_report(s: Series, fam: dict[str, tuple[list[int], int]], name: str) -> dict[str, Any]:
    d, h = fam[name]
    reg = vol_regimes(s)
    tr = trade_returns(s, d, h)
    out = {}
    for r in ("LOW_VOL", "MID_VOL", "HIGH_VOL"):
        rets = [x for a, x in tr if reg[a] == r and WINDOWS["test"][0] <= s.ts[a] < WINDOWS["test"][1]]
        out[r] = summarize(rets, COST_BASE_BPS)
    out["note"] = "TEST window, cut points from DEV; small regime samples are not evidence"
    return out


# ---------- ratio lab (same venue, two symbols) ----------

def align(a: Series, b: Series) -> tuple[Series, Series]:
    """Inner join on timestamp. Bars not present in both series are dropped, never filled."""
    bi = {t: i for i, t in enumerate(b.ts)}
    ia, ib = [], []
    for i, t in enumerate(a.ts):
        j = bi.get(t)
        if j is not None:
            ia.append(i)
            ib.append(j)
    return _subset(a, ia), _subset(b, ib)


def _subset(s: Series, idx: list[int]) -> Series:
    bars = [{"bar_open_ts": s.ts[i], "open": s.o[i], "high": s.h[i], "low": s.l[i], "close": s.c[i],
             "volume": s.v[i]} for i in idx]
    return Series(bars)


def ratio_family(base: Series, quote: Series) -> dict[str, tuple[list[int], int, int]]:
    """Ratio z-score fade. quote/base log ratio. Returns name -> (dirs, horizon, window)."""
    lr = [math.log(quote.c[i] / base.c[i]) if base.c[i] > 0 and quote.c[i] > 0 else None for i in range(base.n)]
    out: dict[str, tuple[list[int], int, int]] = {}
    for w in (240, 1440):
        mu, sd = rolling(lr, w)
        for th in (2.0,):
            dirs = [0] * base.n
            for i in range(base.n):
                if mu[i] is None or not sd[i] or not base.no_gap(i - w + 1, i) or lr[i] is None:
                    continue
                z = (lr[i] - mu[i]) / sd[i]
                dirs[i] = -1 if z > th else (1 if z < -th else 0)
            for h in (15, 60):
                out[f"RATIO_z{w}_th{th:g}_h{h}"] = (dirs, h, w)
    return out


def ratio_lab(base: Series, quote: Series) -> dict[str, Any]:
    fam = ratio_family(base, quote)
    results: dict[str, Any] = {}
    for name, (d, h, _w) in fam.items():
        tr = spread_trade_returns(base, quote, d, h)
        row: dict[str, Any] = {"holding_bars": h}
        for w in WINDOWS:
            lo, hi = WINDOWS[w]
            rets = [x for a, x in tr if lo <= base.ts[a] < hi]
            row[w] = summarize(rets, 2 * COST_BASE_BPS)  # two legs
        results[name] = row
    sel = select_and_test(results)
    return {"family": results, "selection": sel, "cost_note": "two legs: cost = 2 x base per trade",
            "pair": "Bybit ETH/BTC 1m (same venue)"}


# ---------- formula lab (existing PAL formula engine) ----------

def run_formula(spec: dict[str, Any], s: Series, h: int | None = None) -> dict[str, Any]:
    """Run a validated PAL formula on one series. Labels BUY/SELL give single-leg trades."""
    from . import formula_bridge  # lazy import: PAL package lives outside this platform
    labels = formula_bridge.labels(spec, s)
    dirs = [1 if x == "BUY" else (-1 if x == "SELL" else 0) for x in labels]
    out: dict[str, Any] = {"formula_id": spec["formula_id"], "version": spec["version"], "sha256": spec["sha256"],
                           "label_counts": {k: labels.count(k) for k in set(labels)}, "horizons": {}}
    for hh in ([h] if h else spec["horizons_bars"]):
        tr = trade_returns(s, dirs, hh)
        row = {}
        for w in WINDOWS:
            row[w] = summarize(_windowed(tr, s, w), COST_BASE_BPS)
        out["horizons"][f"h{hh}"] = row
    return out
