"""Causal formula engine.

Design rules enforced here:

* Bars are placed on a uniform time grid. A missing bar stays NaN, so any
  window or lag that touches it becomes NaN (never silently bridged).
* Every operator at index ``i`` reads only indices ``<= i``. Lags are >= 0 and
  rolling windows end at ``i``. There is no way to reference the future.
* Division by zero or NaN yields NaN and is counted. It never becomes 0.
* Conditions use three-valued logic. An unknown condition gives UNCONFIRMED,
  not a guessed label.
* Entry is NEXT_BAR_OPEN. A signal computed at the close of bar ``i`` can fill
  no earlier than the open of bar ``i+1``, which equals ``close_time(i)``.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Any

from .dsl import FormulaError, parse
from .spec import INPUT_NAMES, TF_SECONDS, default_params

NAN = float("nan")
MAX_GRID = 5_000_000


def _finite(x: float) -> float:
    return x if math.isfinite(x) else NAN


def build_grid(bars: list[dict[str, Any]], tf: int) -> tuple[list[int], dict[str, list[float]], list[bool]]:
    """Place bars on a uniform grid. Returns (grid_ts, series, missing_flags)."""
    if not bars:
        raise FormulaError("no bars supplied")
    items = sorted(bars, key=lambda b: int(b["bar_open_ts"]))
    tss = [int(b["bar_open_ts"]) for b in items]
    for t in tss:
        if t % tf != 0:
            raise FormulaError(f"bar timestamp {t} is not aligned to the {tf}s timeframe")
    for a, b in zip(tss, tss[1:]):
        if a == b:
            raise FormulaError(f"duplicate bar timestamp {a}")
    start, end = tss[0], tss[-1]
    g = (end - start) // tf + 1
    if g > MAX_GRID:
        raise FormulaError(f"grid of {g} bars exceeds {MAX_GRID}")
    series = {name: [NAN] * g for name in INPUT_NAMES}
    filled = [False] * g
    for b in items:
        pos = (int(b["bar_open_ts"]) - start) // tf
        filled[pos] = True
        for name in INPUT_NAMES:
            if name not in b:
                raise FormulaError(f"bar at {b['bar_open_ts']} lacks field {name!r}")
            try:
                v = float(b[name])
            except (TypeError, ValueError):
                v = NAN
            if not math.isfinite(v):
                v = NAN
            elif name == "volume":
                v = v if v >= 0 else NAN
            else:
                v = v if v > 0 else NAN
            series[name][pos] = v
    grid_ts = [start + i * tf for i in range(g)]
    missing = [not f for f in filled]
    return grid_ts, series, missing


def _rolling(x: list[float], w: int, kind: str) -> list[float]:
    n = len(x)
    out = [NAN] * n
    if kind in ("mean", "std"):
        s = 0.0
        s2 = 0.0
        nan_cnt = 0
        for i in range(n):
            v = x[i]
            if v != v:
                nan_cnt += 1
            else:
                s += v
                s2 += v * v
            if i >= w:
                old = x[i - w]
                if old != old:
                    nan_cnt -= 1
                else:
                    s -= old
                    s2 -= old * old
            if i >= w - 1 and nan_cnt == 0:
                mean = s / w
                if kind == "mean":
                    out[i] = mean
                elif w >= 2:
                    var = (s2 - s * s / w) / (w - 1)
                    out[i] = math.sqrt(var) if var > 0 else 0.0
        return out
    # min / max with a monotonic deque: O(n) and causal (window ends at i)
    dq: deque[int] = deque()
    # pop the back while it is no better than the new value (min: >=, max: <=)
    drop_back = (lambda a, b: a >= b) if kind == "min" else (lambda a, b: a <= b)
    nan_in_window = deque()  # positions of NaN values inside the window
    for i in range(n):
        v = x[i]
        if v != v:
            nan_in_window.append(i)
        else:
            while dq and drop_back(x[dq[-1]], v):
                dq.pop()
            dq.append(i)
        lo = i - w + 1
        while dq and dq[0] < lo:
            dq.popleft()
        while nan_in_window and nan_in_window[0] < lo:
            nan_in_window.popleft()
        if i >= w - 1 and not nan_in_window and dq:
            out[i] = x[dq[0]]
    return out


class _Evaluator:
    def __init__(self, params: dict[str, Any], n: int):
        self.params = params
        self.n = n
        self.div_by_zero = 0

    def const_int(self, node: tuple) -> int:
        if node[0] == "num":
            return int(node[1])
        if node[0] == "name" and node[1] in self.params:
            return int(self.params[node[1]])
        raise FormulaError("window/lag must be a constant integer")

    def ev(self, node: tuple, env: dict[str, list]) -> list:
        n = self.n
        kind = node[0]
        if kind == "num":
            return [node[1]] * n
        if kind == "name":
            name = node[1]
            if name in env:
                return env[name]
            return [float(self.params[name])] * n
        if kind == "neg":
            x = self.ev(node[1], env)
            return [-v if v == v else NAN for v in x]
        if kind == "not":
            x = self.ev(node[1], env)
            return [None if v is None else (not v) for v in x]
        if kind == "bin":
            op = node[1]
            a = self.ev(node[2], env)
            b = self.ev(node[3], env)
            if op == "and":
                return [_k_and(x, y) for x, y in zip(a, b)]
            if op == "or":
                return [_k_or(x, y) for x, y in zip(a, b)]
            if op in ("<", "<=", ">", ">=", "==", "!="):
                return [_cmp(op, x, y) for x, y in zip(a, b)]
            return self._arith(op, a, b)
        if kind == "call":
            return self._call(node[1], node[2], env)
        raise FormulaError(f"unknown node {kind!r}")  # pragma: no cover

    def _arith(self, op: str, a: list[float], b: list[float]) -> list[float]:
        out = [NAN] * self.n
        for i in range(self.n):
            x, y = a[i], b[i]
            if x != x or y != y:
                continue
            if op == "+":
                out[i] = _finite(x + y)
            elif op == "-":
                out[i] = _finite(x - y)
            elif op == "*":
                out[i] = _finite(x * y)
            else:  # "/"
                if y == 0.0:
                    self.div_by_zero += 1
                    continue
                out[i] = _finite(x / y)
        return out

    def _call(self, name: str, args: tuple, env: dict[str, list]) -> list:
        n = self.n
        if name == "lag":
            x = self.ev(args[0], env)
            k = self.const_int(args[1])
            if k < 0:
                raise FormulaError("lag must be >= 0 (no future references)")
            if k == 0:
                return list(x)
            return [x[i - k] if i - k >= 0 else NAN for i in range(n)]
        if name in ("rmean", "rstd", "rmin", "rmax"):
            x = self.ev(args[0], env)
            w = self.const_int(args[1])
            if w < 1:
                raise FormulaError(f"{name} window must be >= 1")
            kind = {"rmean": "mean", "rstd": "std", "rmin": "min", "rmax": "max"}[name]
            return _rolling(x, w, kind)
        if name in ("abs", "log", "sqrt"):
            x = self.ev(args[0], env)
            if name == "abs":
                return [abs(v) if v == v else NAN for v in x]
            if name == "log":
                return [math.log(v) if v == v and v > 0 else NAN for v in x]
            return [math.sqrt(v) if v == v and v >= 0 else NAN for v in x]
        if name in ("min", "max"):
            a = self.ev(args[0], env)
            b = self.ev(args[1], env)
            f = min if name == "min" else max
            return [f(x, y) if (x == x and y == y) else NAN for x, y in zip(a, b)]
        if name in ("cross_above", "cross_below"):
            a = self.ev(args[0], env)
            b = self.ev(args[1], env)
            out: list[bool | None] = [None] * n
            for i in range(1, n):
                vals = (a[i], a[i - 1], b[i], b[i - 1])
                if any(v != v for v in vals):
                    continue
                if name == "cross_above":
                    out[i] = a[i] > b[i] and a[i - 1] <= b[i - 1]
                else:
                    out[i] = a[i] < b[i] and a[i - 1] >= b[i - 1]
            return out
        raise FormulaError(f"unknown function {name!r}")  # pragma: no cover


def _k_and(x: bool | None, y: bool | None) -> bool | None:
    if x is False or y is False:
        return False
    if x is None or y is None:
        return None
    return True


def _k_or(x: bool | None, y: bool | None) -> bool | None:
    if x is True or y is True:
        return True
    if x is None or y is None:
        return None
    return False


def _cmp(op: str, x: float, y: float) -> bool | None:
    if x != x or y != y:
        return None
    if op == "<":
        return x < y
    if op == "<=":
        return x <= y
    if op == ">":
        return x > y
    if op == ">=":
        return x >= y
    if op == "==":
        return x == y
    return x != y


def evaluate(spec: dict[str, Any], bars: list[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a validated formula on bars. Returns labels per grid bar.

    ``spec`` must come from ``validate_spec``. Bars need ``bar_open_ts`` (UTC
    seconds, aligned to the timeframe) and open/high/low/close/volume.
    """
    tf = TF_SECONDS[spec["data"]["timeframe"]]
    p = default_params(spec)
    if params:
        for k, v in params.items():
            if k not in spec["parameters"]:
                raise FormulaError(f"unknown parameter {k!r}")
            info = spec["parameters"][k]
            if not (info["min"] <= v <= info["max"]):
                raise FormulaError(f"parameter {k!r}={v} outside [{info['min']}, {info['max']}]")
            p[k] = int(v) if info["type"] == "int" else float(v)

    grid_ts, series, missing = build_grid(bars, tf)
    n = len(grid_ts)
    ev = _Evaluator(p, n)
    env: dict[str, list] = {k: series[k] for k in spec["inputs"]}
    defs: dict[str, list] = {}
    for d in spec["definitions"]:
        ast = parse(d["expr"])
        env[d["name"]] = ev.ev(ast, env)
        defs[d["name"]] = env[d["name"]]

    rule_vals = [(r["label"], ev.ev(parse(r["when"]), env)) for r in spec["rules"]]
    inv = ev.ev(parse(spec["invalidation"]), env) if spec.get("invalidation") else None

    labels: list[str] = []
    reasons: list[str] = []
    for i in range(n):
        if missing[i]:
            labels.append("UNCONFIRMED"); reasons.append("MISSING_BAR"); continue
        if inv is not None:
            v = inv[i]
            if v is True:
                labels.append("UNCONFIRMED"); reasons.append("INVALIDATED"); continue
            if v is None:
                labels.append("UNCONFIRMED"); reasons.append("NAN_INPUT"); continue
        decided = False
        for j, (label, cond) in enumerate(rule_vals):
            c = cond[i]
            if c is None:
                labels.append("UNCONFIRMED"); reasons.append("NAN_INPUT"); decided = True; break
            if c:
                labels.append(label); reasons.append(f"RULE_{j}"); decided = True; break
        if not decided:
            labels.append(spec["default_label"]); reasons.append("DEFAULT")

    return {
        "formula_id": spec["formula_id"],
        "version": spec["version"],
        "sha256": spec["sha256"],
        "params": p,
        "timeframe_seconds": tf,
        "grid_ts": grid_ts,
        "missing": missing,
        "labels": labels,
        "reasons": reasons,
        "definitions": defs,
        "stats": {"bars_input": len(bars), "grid_bars": n, "missing_bars": sum(missing),
                  "division_by_zero": ev.div_by_zero},
        "timing": {
            "decision_rule": "signal computed at bar close (bar_open_ts + timeframe)",
            "entry_rule": "NEXT_BAR_OPEN",
            "earliest_entry_is_bar_close": True,
        },
        "data_provenance": "synthetic" if any(b.get("synthetic") for b in bars) else "external",
    }


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return (a != a and b != b) or a == b
    return a == b


def prefix_consistency(spec: dict[str, Any], bars: list[dict[str, Any]], cuts_ts: list[int],
                       params: dict[str, Any] | None = None) -> tuple[bool, list[str]]:
    """Lookahead check: results up to a cut must not change when later bars are removed.

    For each cut timestamp, evaluate on bars before the cut. Every label and
    every definition value before the cut must equal the full-run values.
    """
    full = evaluate(spec, bars, params)
    problems: list[str] = []
    for cut in cuts_ts:
        sub = [b for b in bars if int(b["bar_open_ts"]) < cut]
        if not sub:
            continue
        pre = evaluate(spec, sub, params)
        m = len(pre["labels"])
        for i in range(m):
            if pre["labels"][i] != full["labels"][i]:
                problems.append(f"label changed at grid {i} after cut {cut}")
                break
        for name, vals in pre["definitions"].items():
            fv = full["definitions"][name]
            for i in range(m):
                if not _same(vals[i], fv[i]):
                    problems.append(f"definition {name} changed at grid {i} after cut {cut}")
                    break
    return (not problems), problems
