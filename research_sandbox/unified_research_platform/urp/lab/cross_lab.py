"""Cross-Market Research Engine: Hyperliquid, Bitunix, Bybit on a common 15m grid.

Data model: each market is a list of 15m bars (bar-open timestamps). 1m sources are resampled only when all
15 minutes exist; otherwise the 15m bar is dropped (never filled). The panel is the intersection of the
three markets. Every result is EXPLORATORY: Hyperliquid provenance is unattested, the overlap is about
30 days, and the Bitunix/Bybit 1m data in the overlap was observed in earlier phases.
"""
from __future__ import annotations

import math
from typing import Any

from . import pal_lab as P
from .sources import load_bars
from .stats import holm, p_two_sided, tstat

TF = 900
BLOCKS = {  # four independent, non-overlapping weekly blocks of the overlap
    "B1_oct31_nov07": (P.EPOCH("2026-10-31T00:00:00Z"), P.EPOCH("2026-11-07T00:00:00Z")),
    "B2_nov07_nov14": (P.EPOCH("2026-11-07T00:00:00Z"), P.EPOCH("2026-11-14T00:00:00Z")),
    "B3_nov14_nov21": (P.EPOCH("2026-11-14T00:00:00Z"), P.EPOCH("2026-11-21T00:00:00Z")),
    "B4_nov21_nov30": (P.EPOCH("2026-11-21T00:00:00Z"), P.EPOCH("2026-12-01T00:00:00Z")),
}
EXPLORATORY_REASONS = [
    "Hyperliquid provenance not attested (HyperFlow PROVENANCE labels HL OHLCV as APPROXIMATION)",
    "overlap window is about 30 days (Oct 31 to Nov 30)",
    "Bitunix and Bybit 1m in this window were observed in earlier phases: no clean holdout",
    "correlations are not tradable results: no costs, no execution model",
]


def resample_15m(bars_1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    i = 0
    n = len(bars_1m)
    while i < n:
        t0 = bars_1m[i]["bar_open_ts"]
        if t0 % TF != 0:
            i += 1
            continue
        chunk = bars_1m[i:i + 15]
        ok = (len(chunk) == 15 and all(chunk[k]["bar_open_ts"] == t0 + 60 * k for k in range(15)))
        if ok:
            out.append({"bar_open_ts": t0, "open": chunk[0]["open"], "high": max(b["high"] for b in chunk),
                        "low": min(b["low"] for b in chunk), "close": chunk[-1]["close"],
                        "volume": sum(b["volume"] for b in chunk)})
            i += 15
        else:
            i += 1
    return out


def load_markets() -> dict[str, list[dict[str, Any]]]:
    return {
        "bybit": resample_15m(load_bars("bybit_btc_1m")),
        "bitunix": resample_15m(load_bars("bitunix_btc_1m")),
        "hyperliquid": load_bars("hyperliquid_btc_15m"),
    }


def source_crosscheck() -> dict[str, Any]:
    """Bitunix 1m (resampled) vs Bitunix 15m snapshot on overlapping bars. Tests source consistency."""
    one = resample_15m(load_bars("bitunix_btc_1m"))
    snap = {b["bar_open_ts"]: b for b in load_bars("bitunix_btc_15m_snapshot")}
    common = [b for b in one if b["bar_open_ts"] in snap]
    if not common:
        return {"status": "NO_OVERLAP"}
    exact = sum(1 for b in common if abs(b["close"] - snap[b["bar_open_ts"]]["close"]) < 1e-9)
    close_rel = [abs(b["close"] - snap[b["bar_open_ts"]]["close"]) / b["close"] for b in common]
    return {"status": "COMPARED", "common_bars": len(common), "exact_close_match": exact,
            "max_rel_close_diff": round(max(close_rel), 6),
            "note": "different sources of the same venue may disagree; disagreement is reported, not fixed"}


def panel(markets: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    common = None
    for bars in markets.values():
        ts = {b["bar_open_ts"] for b in bars}
        common = ts if common is None else common & ts
    common = sorted(common or [])
    out = {}
    for k, bars in markets.items():
        idx = {b["bar_open_ts"]: b for b in bars}
        out[k] = [idx[t] for t in common]
    return out


def _logret(bars: list[dict[str, Any]]) -> list[float | None]:
    out: list[float | None] = [None]
    for a, b in zip(bars, bars[1:]):
        contiguous = b["bar_open_ts"] - a["bar_open_ts"] == TF
        out.append(math.log(b["close"] / a["close"]) if contiguous else None)
    return out


def _corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 20:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def _pairs(a: list[float | None], b: list[float | None], lag: int) -> tuple[list[float], list[float]]:
    """corr(a[t], b[t+lag]) pairs. lag>0: a leads b."""
    xs, ys = [], []
    for t in range(len(a)):
        u = t + lag
        if 0 <= u < len(b) and a[t] is not None and b[u] is not None:
            xs.append(a[t])
            ys.append(b[u])
    return xs, ys


def _block_mask(ts: list[int], lo: int, hi: int) -> list[bool]:
    return [lo <= t < hi for t in ts]


def analyse(pan: dict[str, list[dict[str, Any]]], mask: list[bool] | None = None) -> dict[str, Any]:
    names = list(pan)
    ts = [b["bar_open_ts"] for b in pan[names[0]]]
    keep = mask if mask is not None else [True] * len(ts)
    rets = {k: _logret(v) for k, v in pan.items()}
    vols = {k: [math.log(b["volume"]) if b["volume"] > 0 else None for b in v] for k, v in pan.items()}
    out: dict[str, Any] = {"n_bars": sum(keep)}
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]

    def masked(x: list) -> list:
        return [v if k else None for v, k in zip(x, keep)]

    sync: dict[str, Any] = {}
    lead: dict[str, Any] = {}
    pvals: dict[str, float] = {}
    for a, b in pairs:
        key = f"{a}-{b}"
        ra, rb = masked(rets[a]), masked(rets[b])
        xs, ys = _pairs(ra, rb, 0)
        r0 = _corr(xs, ys)
        sync[key] = {"pearson_15m_returns": None if r0 is None else round(r0, 4), "n": len(xs)}
        lead[key] = {}
        for lag in (-2, -1, 1, 2):
            xs, ys = _pairs(ra, rb, lag)
            r = _corr(xs, ys)
            lead[key][f"lag{lag}"] = {"r": None if r is None else round(r, 4), "n": len(xs)}
            if r is not None and len(xs) > 20:
                pvals[f"{key}|lag{lag}"] = p_two_sided(r * math.sqrt((len(xs) - 2) / max(1e-12, 1 - r * r)))
        # volume / volatility relations (synchronous and volume-leads-volatility)
        va, vb = masked(vols[a]), masked(vols[b])
        xs, ys = _pairs(va, vb, 0)
        vv = _corr(xs, ys)
        aa = [abs(x) if x is not None else None for x in ra]
        bb = [abs(x) if x is not None else None for x in rb]
        xs2, ys2 = _pairs(aa, bb, 0)
        vol_ret = _corr(xs2, ys2)
        xs3, ys3 = _pairs(va, bb, 1)
        lead_vol = _corr(xs3, ys3)
        sync[key].update({"log_volume_corr": None if vv is None else round(vv, 4),
                          "abs_return_corr": None if vol_ret is None else round(vol_ret, 4),
                          "volume_leads_abs_return_r": None if lead_vol is None else round(lead_vol, 4),
                          "volume_leads_n": len(xs3)})
    adj = holm(pvals)
    out["synchronous"] = sync
    out["lead_lag"] = lead
    out["lead_lag_holm"] = {k: round(v, 4) for k, v in adj.items()}
    out["lead_lag_family_size"] = len(pvals)
    return out


def regimes(pan: dict[str, list[dict[str, Any]]], dev_hi: int) -> dict[str, Any]:
    """Regime = Bitunix 96-bar (24h) realised-vol tercile, causal; cut points from bars before dev_hi."""
    names = list(pan)
    ts = [b["bar_open_ts"] for b in pan[names[0]]]
    r_ref = _logret(pan["bitunix"])
    mu, sd = P.rolling(r_ref, 96)
    dev = sorted(s for s, t in zip(sd, ts) if s is not None and t < dev_hi)
    if len(dev) < 30:
        return {"status": "NOT_COMPUTABLE", "reason": "too few dev bars"}
    q1, q2 = dev[len(dev) // 3], dev[2 * len(dev) // 3]
    reg = [None if s is None else ("LOW_VOL" if s <= q1 else ("MID_VOL" if s <= q2 else "HIGH_VOL")) for s in sd]
    out = {}
    for r in ("LOW_VOL", "MID_VOL", "HIGH_VOL"):
        mask = [x == r for x in reg]
        out[r] = analyse(pan, mask=mask)["synchronous"]
    return out


def pump_dump_across(pan: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Distinct tasks per market: pump (ret z>3, volume z>2) and dump (ret z<-3, volume z>2) on 15m bars.
    Forward = next 1 and 4 bars after NEXT_OPEN entry. Cross-market: does the other market move the same way?"""
    names = list(pan)
    ts = [b["bar_open_ts"] for b in pan[names[0]]]
    res: dict[str, Any] = {}
    for kind in ("pump", "dump"):
        res[kind] = {}
        events = {}
        for m in names:
            bars = pan[m]
            r = _logret(bars)
            mu, sd = P.rolling(r, 96)
            vol = [b["volume"] for b in bars]
            vmu, vsd = P.rolling(vol, 96)
            ev = []
            for i in range(len(bars)):
                if r[i] is None or mu[i] is None or not sd[i] or vmu[i] is None or not vsd[i]:
                    continue
                z = (r[i] - mu[i]) / sd[i]
                vz = (vol[i] - vmu[i]) / vsd[i]
                if vz > 2 and ((kind == "pump" and z > 3) or (kind == "dump" and z < -3)):
                    ev.append(i)
            events[m] = ev
            res[kind][m] = {}
            for h in (1, 4):
                fw = []
                for i in ev:
                    a, b = i + 1, i + 1 + h
                    if b < len(bars) and bars[b]["bar_open_ts"] - bars[i]["bar_open_ts"] == TF * (h + 1):
                        fw.append(math.log(bars[b]["open"] / bars[a]["open"]))
                res[kind][m][f"h{h}"] = {"n": len(fw),
                                         "mean_signed_bps": None if not fw else round(sum(fw) / len(fw) * 1e4, 3),
                                         "t": None if tstat(fw) is None else round(tstat(fw), 3)}
        # same-bar co-occurrence: event in market A and market B at the same bar
        if len(names) >= 2:
            a, b = names[0], names[1]
            co = len(set(events[a]) & set(events[b]))
            res[kind]["cooccurring_events"] = {f"{a}&{b}": co, f"{a}": len(events[a]), f"{b}": len(events[b])}
    return res


def stability(pan: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    names = list(pan)
    ts = [b["bar_open_ts"] for b in pan[names[0]]]
    per_block = {}
    for name, (lo, hi) in BLOCKS.items():
        mask = _block_mask(ts, lo, hi)
        if sum(mask) < 50:
            per_block[name] = {"status": "TOO_FEW_BARS", "n_bars": sum(mask)}
            continue
        per_block[name] = analyse(pan, mask=mask)
    signs: dict[str, list] = {}
    for blk, v in per_block.items():
        if "synchronous" not in v:
            continue
        for k, s in v["synchronous"].items():
            signs.setdefault(k, []).append(None if s["pearson_15m_returns"] is None else
                                           (1 if s["pearson_15m_returns"] > 0 else -1))
    agree = {k: {"blocks_with_value": sum(1 for x in v if x is not None),
                 "same_sign_as_majority": (max(sum(1 for x in v if x == 1), sum(1 for x in v if x == -1))
                                           if any(x is not None for x in v) else 0)}
             for k, v in signs.items()}
    return {"blocks": per_block, "sign_stability": agree,
            "note": "blocks are independent calendar weeks; four blocks, so stability is descriptive"}


def _iso(ts: int) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_all() -> dict[str, Any]:
    mk = load_markets()
    pan = panel(mk)
    ts = [b["bar_open_ts"] for b in pan["bybit"]]
    out: dict[str, Any] = {
        "status": "EXPLORATORY", "exploratory_reasons": EXPLORATORY_REASONS,
        "source_crosscheck_bitunix_1m_vs_15m_snapshot": source_crosscheck(),
        "markets_15m_bars": {k: len(v) for k, v in mk.items()},
        "panel": {"bars": len(ts), "first_utc": _iso(ts[0]) if ts else None, "last_utc": _iso(ts[-1]) if ts else None,
                  "markets": list(pan)},
        "full_overlap": analyse(pan),
        "regimes": regimes(pan, dev_hi=BLOCKS["B2_nov07_nov14"][0]),
        "pump_dump": pump_dump_across(pan),
        "stability": stability(pan),
    }
    return out
