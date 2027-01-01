"""Algorithm record contract.

Each algorithm is described by one record with the fields required by the project
definition: name, ID, version, formula, input variables, parameters, parameter
ranges, signal conditions, invalidation conditions, evaluation horizons, required
data sources, and output schema. Validation is fail-closed.

A record says WHAT an algorithm is. The ``implementation`` field names an SDK class
in the reviewed builtin catalog (pal.lab.builtin). Records never cause code to be
loaded or executed from a file. User-written formulas go through the safe DSL in
pal.formula instead.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

FAMILIES = ("ratio", "spread", "relationship", "lead_lag", "triangle", "rule", "adaptive", "ml")
ALLOWED_SOURCES = ("bitunix", "bybit", "synthetic")  # hyperliquid is set aside by the owner
ALLOWED_TYPES = ("str", "float", "int", "bool", "enum:LONG|SHORT", "ms", "list[str]")
REQUIRED_OUTPUT_FIELDS = ("decision_ts_ms", "venue", "symbol", "side", "horizon_s", "reason")
REQUIRED_FIELDS = (
    "algorithm_id", "name", "version", "family", "formula", "input_variables", "parameters",
    "parameter_ranges", "signal_conditions", "invalidation_conditions", "evaluation_horizons_s",
    "required_sources", "output_schema", "implementation", "notes",
)
ID_RE = re.compile(r"^[A-Z][A-Z0-9-]{2,40}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class ContractError(ValueError):
    pass


def canonical_bytes(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def content_sha256(doc: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(doc)).hexdigest()


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def validate_record(doc: Any, known_implementations: set[str]) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ContractError("record must be a JSON object")
    missing = [k for k in REQUIRED_FIELDS if k not in doc]
    if missing:
        raise ContractError(f"missing fields: {missing}")
    extra = [k for k in doc if k not in REQUIRED_FIELDS and k != "content_sha256"]
    if extra:
        raise ContractError(f"unknown fields: {extra}")

    if not (isinstance(doc["algorithm_id"], str) and ID_RE.match(doc["algorithm_id"])):
        raise ContractError("algorithm_id must match ^[A-Z][A-Z0-9-]{2,40}$")
    if not (isinstance(doc["version"], str) and VERSION_RE.match(doc["version"])):
        raise ContractError("version must be MAJOR.MINOR.PATCH")
    if not (isinstance(doc["name"], str) and doc["name"].strip()):
        raise ContractError("name is required")
    if doc["family"] not in FAMILIES:
        raise ContractError(f"family must be one of {FAMILIES}")
    if not (isinstance(doc["formula"], str) and doc["formula"].strip()):
        raise ContractError("formula must be a non-empty description of the math")

    ivars = doc["input_variables"]
    if not (isinstance(ivars, list) and ivars and all(isinstance(v, str) and v for v in ivars)):
        raise ContractError("input_variables must be a non-empty list of names")

    params = doc["parameters"]
    ranges = doc["parameter_ranges"]
    if not (isinstance(params, dict) and params):
        raise ContractError("parameters must be a non-empty object")
    if not isinstance(ranges, dict) or set(ranges) != set(params):
        raise ContractError("parameter_ranges must have exactly the keys of parameters")
    for k, v in params.items():
        if not _is_num(v):
            raise ContractError(f"parameter {k} default must be a finite number")
        lo, hi = ranges[k]
        if not (_is_num(lo) and _is_num(hi) and lo <= v <= hi):
            raise ContractError(f"parameter {k} default {v} is outside its range [{lo}, {hi}]")

    for key in ("signal_conditions", "invalidation_conditions"):
        val = doc[key]
        if not (isinstance(val, list) and val and all(isinstance(s, str) and s.strip() for s in val)):
            raise ContractError(f"{key} must be a non-empty list of statements")

    hz = doc["evaluation_horizons_s"]
    if not (isinstance(hz, list) and hz and all(isinstance(h, int) and not isinstance(h, bool) and 0 < h <= 3600 for h in hz)):
        raise ContractError("evaluation_horizons_s must be integers in (0, 3600]")
    if len(set(hz)) != len(hz):
        raise ContractError("evaluation_horizons_s must be unique")

    srcs = doc["required_sources"]
    if not (isinstance(srcs, list) and srcs):
        raise ContractError("required_sources must be a non-empty list")
    for s in srcs:
        if s == "hyperliquid":
            raise ContractError("hyperliquid is set aside and cannot be a required source")
        if s not in ALLOWED_SOURCES:
            raise ContractError(f"required source {s!r} not in {ALLOWED_SOURCES}")

    out = doc["output_schema"]
    if not (isinstance(out, dict) and out):
        raise ContractError("output_schema must be a non-empty object")
    for f in REQUIRED_OUTPUT_FIELDS:
        if f not in out:
            raise ContractError(f"output_schema must define {f!r}")
    for f, t in out.items():
        if t not in ALLOWED_TYPES:
            raise ContractError(f"output_schema.{f} has unsupported type {t!r}")

    if doc["implementation"] not in known_implementations:
        raise ContractError(f"implementation {doc['implementation']!r} is not in the builtin catalog")
    if not isinstance(doc["notes"], str):
        raise ContractError("notes must be a string")
    return doc
