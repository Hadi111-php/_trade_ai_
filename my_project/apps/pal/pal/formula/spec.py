"""Formula specification (``pal_formula_v1``): validation, hashing, grids.

A formula is a JSON document. It is validated completely before it can be
registered or run. The content hash covers everything except the hash and
registration fields, so any change to the definition changes the hash.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import re
from typing import Any

from .dsl import FormulaError, check, parse

SCHEMA = "pal_formula_v1"
LABELS_RULE = ("BUY", "SELL", "NEUTRAL", "ANOMALY", "REVERSAL")
LABELS_ALL = LABELS_RULE + ("UNCONFIRMED",)
DEFAULT_LABELS = ("NEUTRAL", "UNCONFIRMED")
SIGNAL_TYPES = ("MEAN_REVERSION", "MOMENTUM", "ANOMALY", "BREAKOUT")
INPUT_NAMES = ("open", "high", "low", "close", "volume")
EXCHANGES = ("hyperliquid", "bitunix", "bybit")
TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
RESERVED = set(INPUT_NAMES) | {"and", "or", "not"}
MAX_HORIZON_BARS = 10000
MAX_GRID_COMBINATIONS = 10000
ID_RE = re.compile(r"^[A-Z][A-Z0-9_-]{2,40}$")
VERSION_RE = re.compile(r"^\d{1,3}\.\d{1,3}$")
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,31}$")
HASH_EXCLUDED = ("sha256", "registered_utc")


def canonical_bytes(doc: dict[str, Any]) -> bytes:
    body = {k: v for k, v in doc.items() if k not in HASH_EXCLUDED}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_sha256(doc: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(doc)).hexdigest()


def _req(doc: dict, key: str, typ: type | tuple, where: str = "") -> Any:
    if key not in doc:
        raise FormulaError(f"missing required field {where}{key}")
    val = doc[key]
    if not isinstance(val, typ) or isinstance(val, bool) and typ is not bool:
        raise FormulaError(f"field {where}{key} has wrong type")
    return val


def _validate_params(params: Any) -> dict[str, dict]:
    if not isinstance(params, dict) or not params:
        raise FormulaError("parameters must be a non-empty object")
    out: dict[str, dict] = {}
    for name, body in params.items():
        if not NAME_RE.match(name) or name in RESERVED:
            raise FormulaError(f"invalid parameter name {name!r}")
        if not isinstance(body, dict):
            raise FormulaError(f"parameter {name!r} must be an object")
        typ = body.get("type")
        if typ not in ("int", "float"):
            raise FormulaError(f"parameter {name!r}: type must be 'int' or 'float'")
        lo, hi, default = body.get("min"), body.get("max"), body.get("default")
        for label, v in (("min", lo), ("max", hi), ("default", default)):
            if not _is_num(v):
                raise FormulaError(f"parameter {name!r}: {label} must be a number")
            if typ == "int" and v != int(v):
                raise FormulaError(f"parameter {name!r}: {label} must be an integer")
        if lo > hi:
            raise FormulaError(f"parameter {name!r}: min greater than max")
        if not (lo <= default <= hi):
            raise FormulaError(f"parameter {name!r}: default outside [min, max]")
        grid = body.get("grid")
        if grid is not None:
            if not isinstance(grid, list) or not grid or len(grid) > 50:
                raise FormulaError(f"parameter {name!r}: grid must be a non-empty list (<=50)")
            for g in grid:
                if not _is_num(g) or not (lo <= g <= hi):
                    raise FormulaError(f"parameter {name!r}: grid value {g!r} outside range")
                if typ == "int" and g != int(g):
                    raise FormulaError(f"parameter {name!r}: grid value {g!r} is not an integer")
            if len(set(grid)) != len(grid):
                raise FormulaError(f"parameter {name!r}: duplicate grid values")
        out[name] = {"type": typ, "min": lo, "max": hi, "default": default, "grid": grid}
    return out


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e15


def validate_spec(doc: Any) -> dict[str, Any]:
    """Validate a formula document. Returns a normalized copy with ``sha256``.

    Raises FormulaError on any problem. Nothing is executed here.
    """
    if not isinstance(doc, dict):
        raise FormulaError("formula must be a JSON object")
    if doc.get("schema") != SCHEMA:
        raise FormulaError(f"schema must be {SCHEMA!r}")
    fid = _req(doc, "formula_id", str)
    if not ID_RE.match(fid):
        raise FormulaError("formula_id must match ^[A-Z][A-Z0-9_-]{2,40}$")
    version = _req(doc, "version", str)
    if not VERSION_RE.match(version):
        raise FormulaError("version must look like '1.0'")
    _req(doc, "name", str)
    _req(doc, "author", str)
    description = doc.get("description", "")
    if not isinstance(description, str) or len(description) > 2000:
        raise FormulaError("description must be a string of at most 2000 characters")
    if doc.get("signal_type") not in SIGNAL_TYPES:
        raise FormulaError(f"signal_type must be one of {SIGNAL_TYPES}")

    inputs = _req(doc, "inputs", list)
    if not inputs or any(i not in INPUT_NAMES for i in inputs) or len(set(inputs)) != len(inputs):
        raise FormulaError(f"inputs must be unique names from {INPUT_NAMES}")

    params = _validate_params(doc.get("parameters"))
    scope: dict[str, str] = {i: "num" for i in inputs}
    for p in params:
        if p in scope:
            raise FormulaError(f"parameter {p!r} clashes with another name")
        scope[p] = "num"

    definitions = _req(doc, "definitions", list)
    defs_out = []
    for d in definitions:
        if not isinstance(d, dict) or set(d) - {"name", "expr", "type"} or "name" not in d or "expr" not in d:
            raise FormulaError("each definition needs 'name' and 'expr' (optional 'type' must match)")
        name = d["name"]
        if not isinstance(name, str) or not NAME_RE.match(name) or name in RESERVED:
            raise FormulaError(f"invalid definition name {name!r}")
        if name in scope:
            raise FormulaError(f"definition {name!r} clashes with an existing name")
        ast = parse(d["expr"])
        t = check(ast, scope, params)  # only earlier names are visible: no forward references
        if "type" in d and d["type"] != t:
            raise FormulaError(f"definition {name!r}: declared type {d['type']} but inferred {t}")
        scope[name] = t
        defs_out.append({"name": name, "expr": d["expr"], "type": t})

    rules = _req(doc, "rules", list)
    if not rules:
        raise FormulaError("at least one rule is required")
    rules_out = []
    for r in rules:
        if not isinstance(r, dict) or set(r) != {"label", "when"}:
            raise FormulaError("each rule needs exactly 'label' and 'when'")
        if r["label"] not in LABELS_RULE:
            raise FormulaError(f"rule label must be one of {LABELS_RULE}")
        if check(parse(r["when"]), scope, params) != "bool":
            raise FormulaError(f"rule condition must be boolean: {r['when']!r}")
        rules_out.append({"label": r["label"], "when": r["when"]})

    default_label = doc.get("default_label", "NEUTRAL")
    if default_label not in DEFAULT_LABELS:
        raise FormulaError(f"default_label must be one of {DEFAULT_LABELS}")

    invalidation = doc.get("invalidation")
    if invalidation is not None:
        if not isinstance(invalidation, str) or check(parse(invalidation), scope, params) != "bool":
            raise FormulaError("invalidation must be a boolean expression or null")

    horizons = _req(doc, "horizons_bars", list)
    if not horizons or len(set(horizons)) != len(horizons):
        raise FormulaError("horizons_bars must be a non-empty list of unique integers")
    for h in horizons:
        if not isinstance(h, int) or isinstance(h, bool) or not (1 <= h <= MAX_HORIZON_BARS):
            raise FormulaError(f"horizon {h!r} must be an integer in [1, {MAX_HORIZON_BARS}]")

    data = _req(doc, "data", dict)
    if not isinstance(data.get("exchanges"), list) or not data["exchanges"]:
        raise FormulaError("data.exchanges must be a non-empty list")
    for ex in data["exchanges"]:
        if ex not in EXCHANGES:
            raise FormulaError(f"unknown exchange {ex!r}")
    if data.get("timeframe") not in TF_SECONDS:
        raise FormulaError(f"data.timeframe must be one of {list(TF_SECONDS)}")
    if data.get("synthetic") is not False:
        raise FormulaError("data.synthetic must be false: formulas run on real data only")

    entry = doc.get("entry")
    if entry != {"rule": "NEXT_BAR_OPEN"}:
        raise FormulaError("entry must be exactly {\"rule\": \"NEXT_BAR_OPEN\"} (no fill at signal close)")

    if doc.get("output_schema") != "pal_event_v1":
        raise FormulaError("output_schema must be 'pal_event_v1'")

    combos = 1
    for p in params.values():
        combos *= len(p["grid"]) if p["grid"] else 1
    if combos > MAX_GRID_COMBINATIONS:
        raise FormulaError(f"parameter grid has {combos} combinations (max {MAX_GRID_COMBINATIONS})")

    normalized = {
        "schema": SCHEMA,
        "formula_id": fid,
        "version": version,
        "name": doc["name"],
        "description": description,
        "author": doc["author"],
        "signal_type": doc["signal_type"],
        "inputs": list(inputs),
        "parameters": params,
        "definitions": defs_out,
        "rules": rules_out,
        "default_label": default_label,
        "invalidation": invalidation,
        "horizons_bars": sorted(horizons),
        "data": {"exchanges": list(data["exchanges"]), "timeframe": data["timeframe"], "synthetic": False},
        "entry": {"rule": "NEXT_BAR_OPEN"},
        "output_schema": "pal_event_v1",
    }
    digest = content_sha256(normalized)
    if "sha256" in doc and doc["sha256"] != digest:
        raise FormulaError("sha256 does not match the formula content")
    normalized["sha256"] = digest
    return normalized


def default_params(spec: dict[str, Any]) -> dict[str, Any]:
    return {k: v["default"] for k, v in spec["parameters"].items()}


def expand_grid(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """All parameter combinations. Parameters without a grid use their default."""
    names = list(spec["parameters"])
    axes = []
    for n in names:
        p = spec["parameters"][n]
        axes.append(p["grid"] if p["grid"] else [p["default"]])
    out = []
    for combo in itertools.product(*axes):
        out.append(dict(zip(names, combo)))
    return out


def param_set_id(spec: dict[str, Any], params: dict[str, Any]) -> str:
    payload = json.dumps(
        {"formula_id": spec["formula_id"], "version": spec["version"], "sha256": spec["sha256"], "params": params},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]
