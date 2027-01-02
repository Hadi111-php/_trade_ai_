"""PAL suite runner: discovery per venue, dev-winner combinations, ratio lab, pump/dump (separate),
anomaly detection, formula builder. Every output is written to the PAL registry (append-only)."""
from __future__ import annotations

import json
from typing import Any

from ..config import PROTECTED_ROOTS  # noqa: F401
from ..registry import Registry
from . import formula_bridge, pal_lab as P
from .sources import inspect_source, load_bars
from .stats import MIN_N, COST_BASE_BPS

VENUE_SOURCES = {"bybit": "bybit_btc_1m", "bitunix": "bitunix_btc_1m"}
STATUS_FOR = {"SUPPORTED_ON_TEST": "OK", "CONFIRMED_ON_CLEAN_WINDOW": "OK", "NOT_SUPPORTED": "NEGATIVE",
              "NOT_CONFIRMED": "NEGATIVE", "INCONCLUSIVE": "INCONCLUSIVE", "NOT_RUN": "INCONCLUSIVE"}


def _inputs(*keys: str) -> dict[str, Any]:
    out = {}
    for k in keys:
        info = inspect_source(k)
        out[k] = {"integrity": info["integrity"], "provenance": info["provenance"],
                  "files": [{"file": f["file"], "sha256": f.get("sha256")} for f in info["files"]],
                  "coverage": info["coverage"]}
    return out


def combos(s: P.Series, fam: dict, results: dict, k: int = 3) -> dict:
    """Pairwise AND-combinations (same direction required) of the top-k DEV configs. Dev selects them."""
    top = sorted((n for n, v in results.items() if v["dev"]["n"] >= MIN_N and v["dev"]["t_net"] is not None),
                 key=lambda n: -results[n]["dev"]["t_net"])[:k]
    new = {}
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            a, b = top[i], top[j]
            da, ha = fam[a]
            db, _ = fam[b]
            d = [x if x == y else 0 for x, y in zip(da, db)]
            new[f"COMBO[{a}&{b}]"] = (d, ha)
    return new


def discovery(venue: str) -> dict[str, Any]:
    key = VENUE_SOURCES[venue]
    s = P.Series(load_bars(key))
    fam = P.signal_family(s)
    res = P.evaluate_family(s, fam)
    base_sel = P.select_and_test(res)
    cb = combos(s, fam, res)
    if cb:
        fam.update(cb)
        res.update(P.evaluate_family(s, cb))
    sel = P.select_and_test(res)
    conf = P.confirm(s, fam, sel.get("selected"), sel.get("family_size", len(res)))
    if venue != "bybit":
        conf = {"verdict": "NOT_RUN", "reason": "no clean confirmation window: Bitunix file ends 2026-11-30"}
        # the Bybit full file gives Dec; run the Bybit confirmation only for the bybit venue
    regime = P.regime_report(s, fam, sel["selected"]) if sel.get("selected") else None
    return {"venue": venue, "source": key, "family_version": P.FAMILY_VERSION, "cost_base_bps": COST_BASE_BPS,
            "windows": {w: list(v) for w, v in P.WINDOWS.items()}, "window_status": P.WINDOW_STATUS,
            "results": res, "combinations_added": list(cb), "selection_before_combos": {
                "selected": base_sel.get("selected"), "verdict": base_sel.get("verdict")},
            "selection": sel, "confirmation": conf, "regime_test": regime,
            "family_note": "33 preregistered configs + combinations of the top-3 DEV configs"}


def confirm_bybit_dec(selected: str | None, family_size: int) -> dict[str, Any]:
    if selected is None:
        return {"verdict": "NOT_RUN", "reason": "no selection"}
    s = P.Series(load_bars("bybit_btc_1m_full"))
    fam = P.signal_family(s)
    if selected.startswith("COMBO"):
        return {"verdict": "NOT_RUN", "reason": "combination confirmation not implemented in this phase"}
    return P.confirm(s, fam, selected, family_size)


def ratio_suite() -> dict[str, Any]:
    base = P.Series(load_bars("bybit_btc_1m"))
    eth = P.Series(load_bars("bybit_eth_1m"))
    b, e = P.align(base, eth)
    out = P.ratio_lab(b, e)
    out["aligned_bars"] = b.n
    return out


def pump_dump(venue: str, kind: str) -> dict[str, Any]:
    s = P.Series(load_bars(VENUE_SOURCES[venue]))
    return P.event_study(s, kind)


def anomaly(venue: str) -> dict[str, Any]:
    s = P.Series(load_bars(VENUE_SOURCES[venue]))
    return P.anomaly_study(s)


# ---------- formula builder ----------

EXAMPLE_FORMULAS = [
    {"schema": "pal_formula_v1", "formula_id": "FML-URP-MR-Z", "version": "1.0", "name": "1m return z-score fade",
     "author": "urp-user", "signal_type": "MEAN_REVERSION", "inputs": ["close", "volume"],
     "parameters": {"window": {"type": "int", "min": 10, "max": 900, "default": 60, "grid": [30, 60]},
                    "threshold": {"type": "float", "min": 1.0, "max": 5.0, "default": 2.0, "grid": [1.5, 2.0]}},
     "definitions": [{"name": "ret", "expr": "log(close / lag(close, 1))"},
                     {"name": "ret_prev", "expr": "lag(ret, 1)"},
                     {"name": "z", "expr": "(ret - rmean(ret_prev, window)) / rstd(ret_prev, window)"}],
     "rules": [{"label": "BUY", "when": "z < -threshold"}, {"label": "SELL", "when": "z > threshold"}],
     "default_label": "NEUTRAL", "invalidation": "volume == 0", "horizons_bars": [5, 15],
     "data": {"exchanges": ["bybit"], "timeframe": "1m", "synthetic": False},
     "entry": {"rule": "NEXT_BAR_OPEN"}, "output_schema": "pal_event_v1"},
    {"schema": "pal_formula_v1", "formula_id": "FML-URP-VOL-FOLLOW", "version": "1.0", "name": "volume spike follow",
     "author": "urp-user", "signal_type": "ANOMALY", "inputs": ["close", "volume"],
     "parameters": {"window": {"type": "int", "min": 10, "max": 900, "default": 240, "grid": [120, 240]},
                    "vth": {"type": "float", "min": 1.0, "max": 10.0, "default": 3.0, "grid": [2.0, 3.0]}},
     "definitions": [{"name": "ret", "expr": "log(close / lag(close, 1))"},
                     {"name": "vz", "expr": "(volume - rmean(volume, window)) / rstd(volume, window)"}],
     "rules": [{"label": "BUY", "when": "vz > vth and ret > 0"}, {"label": "SELL", "when": "vz > vth and ret < 0"}],
     "default_label": "NEUTRAL", "invalidation": "volume == 0", "horizons_bars": [5, 60],
     "data": {"exchanges": ["bybit"], "timeframe": "1m", "synthetic": False},
     "entry": {"rule": "NEXT_BAR_OPEN"}, "output_schema": "pal_event_v1"},
]


def register_formula(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate with the PAL engine and record the version. Identical content returns the same id."""
    spec = formula_bridge.validate(doc)
    reg = Registry("pal")
    try:
        eid = reg.add("pal_formula_version", f"{spec['formula_id']}@{spec['version']}",
                      {"formula_id": spec["formula_id"], "version": spec["version"], "sha256": spec["sha256"]},
                      {"engine": "pal.formula (read-only import)"}, "OK", {"spec": spec, "verdict": "REGISTERED"})
    finally:
        reg.close()
    return {"experiment_id": eid, "formula_id": spec["formula_id"], "version": spec["version"], "sha256": spec["sha256"]}


def evaluate_formula(doc: dict[str, Any], venue: str = "bybit") -> dict[str, Any]:
    spec = formula_bridge.validate(doc)
    s = P.Series(load_bars(VENUE_SOURCES[venue]))
    out = P.run_formula(spec, s)
    out["venue"] = venue
    out["note"] = "default parameters only; no parameter search"
    return out


# ---------- recording ----------

def record(kind: str, name: str, params: dict, inputs: dict, result: dict, status: str) -> str:
    reg = Registry("pal")
    try:
        return reg.add(kind, name, params, inputs, status, result)
    finally:
        reg.close()


def run_all() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for venue in VENUE_SOURCES:
        d = discovery(venue)
        conf = confirm_bybit_dec(d["selection"].get("selected"), d["selection"].get("family_size", 0)) \
            if venue == "bybit" else d["confirmation"]
        d["confirmation"] = conf
        status = STATUS_FOR.get(d["selection"].get("verdict", "INCONCLUSIVE"), "INCONCLUSIVE")
        eid = record("pal_discovery", f"{venue} BTC preregistered family + combos",
                     {"family_version": d["family_version"], "windows": d["windows"], "cost_base_bps": COST_BASE_BPS,
                      "venue": venue}, _inputs(VENUE_SOURCES[venue]), d, status)
        out[f"discovery_{venue}"] = {"experiment_id": eid, "selected": d["selection"].get("selected"),
                                     "verdict": d["selection"].get("verdict"),
                                     "confirmation": conf.get("verdict")}
        for kind in ("pump", "dump"):
            pd = pump_dump(venue, kind)
            eid = record(f"pal_{kind}_research", f"{venue} BTC {kind} event study",
                         {"z_threshold": pd["z_threshold"], "volume_z_threshold": pd["volume_z_threshold"],
                          "venue": venue}, _inputs(VENUE_SOURCES[venue]), pd, "OK")
            out[f"{kind}_{venue}"] = eid
        an = anomaly(venue)
        eid = record("pal_anomaly_detection", f"{venue} BTC anomaly flags",
                     {"rule": an["rule"], "venue": venue}, _inputs(VENUE_SOURCES[venue]), an, "OK")
        out[f"anomaly_{venue}"] = eid
    rt = ratio_suite()
    eid = record("pal_ratio_lab", "bybit ETH/BTC log-ratio z-score fade",
                 {"pair": rt["pair"], "cost_note": rt["cost_note"]}, _inputs("bybit_btc_1m", "bybit_eth_1m"), rt,
                 STATUS_FOR.get(rt["selection"].get("verdict", "INCONCLUSIVE"), "INCONCLUSIVE"))
    out["ratio"] = {"experiment_id": eid, "verdict": rt["selection"].get("verdict")}
    for doc in EXAMPLE_FORMULAS:
        reg_info = register_formula(doc)
        ev = evaluate_formula(doc, "bybit")
        eid = record("pal_formula_evaluation", f"{doc['formula_id']}@{doc['version']} on bybit BTC",
                     {"formula_sha256": reg_info["sha256"], "venue": "bybit"}, _inputs("bybit_btc_1m"), ev, "OK")
        out[doc["formula_id"]] = eid
    return out


def json_dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
