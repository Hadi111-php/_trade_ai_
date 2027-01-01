"""Safe Formula DSL: tokenizer, recursive-descent parser, static type checker.

No Python ``eval``/``exec``. The grammar has no attributes, no strings, no
imports, no loops and no user functions. Only whitelisted functions exist.
Every expression is checked before it can run.

Grammar (lowest to highest precedence)::

    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | cmp
    cmp     := add (('<'|'<='|'>'|'>='|'=='|'!=') add)?      # no chaining
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := '-' unary | primary
    primary := NUMBER | NAME | NAME '(' args ')' | '(' expr ')'

Types: ``num`` (float, NaN allowed at runtime) and ``bool``.
"""
from __future__ import annotations

import re
from typing import Any

MAX_EXPR_CHARS = 1000
MAX_NODES = 300
MAX_DEPTH = 40

COMPARISON_OPS = ("<", "<=", ">", ">=", "==", "!=")
KEYWORDS = ("and", "or", "not")

# name -> (argument kinds, return type, minimum value for a const-int argument)
#   kind "num"       : numeric expression
#   kind "const_int" : integer literal, or integer parameter (bounds checked)
FUNCS: dict[str, tuple[tuple[str, ...], str, int | None]] = {
    "lag": (("num", "const_int"), "num", 0),
    "rmean": (("num", "const_int"), "num", 1),
    "rstd": (("num", "const_int"), "num", 2),      # sample std needs >= 2 values
    "rmin": (("num", "const_int"), "num", 1),
    "rmax": (("num", "const_int"), "num", 1),
    "abs": (("num",), "num", None),
    "log": (("num",), "num", None),
    "sqrt": (("num",), "num", None),
    "min": (("num", "num"), "num", None),
    "max": (("num", "num"), "num", None),
    "cross_above": (("num", "num"), "bool", None),
    "cross_below": (("num", "num"), "bool", None),
}

_TOKEN_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<name>[a-z_][a-z0-9_]*)"
    r"|(?P<op><=|>=|==|!=|[-+*/<>(),])"
)


class FormulaError(ValueError):
    """Invalid formula: syntax, type, or safety rule violated."""


def tokenize(src: str) -> list[tuple[str, Any, int]]:
    if not isinstance(src, str):
        raise FormulaError("expression must be a string")
    if len(src) > MAX_EXPR_CHARS:
        raise FormulaError(f"expression longer than {MAX_EXPR_CHARS} characters")
    tokens: list[tuple[str, Any, int]] = []
    pos = 0
    while pos < len(src):
        ch = src[pos]
        if ch.isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise FormulaError(f"illegal character {ch!r} at position {pos}")
        if m.lastgroup == "num":
            tokens.append(("num", m.group("num"), pos))
        elif m.lastgroup == "name":
            tokens.append(("name", m.group("name"), pos))
        else:
            tokens.append(("op", m.group("op"), pos))
        pos = m.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any, int]]):
        self.t = tokens
        self.i = 0
        self.nodes = 0
        self.depth = 0

    # -- helpers -------------------------------------------------------
    def _peek(self) -> tuple[str, Any, int]:
        if self.i < len(self.t):
            return self.t[self.i]
        return ("eof", None, -1)

    def _is_op(self, *vals: str) -> bool:
        kind, val, _ = self._peek()
        return kind == "op" and val in vals

    def _is_kw(self, val: str) -> bool:
        kind, v, _ = self._peek()
        return kind == "name" and v == val

    def _node(self, *parts: Any) -> tuple:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise FormulaError(f"formula has more than {MAX_NODES} nodes")
        return parts

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"nesting deeper than {MAX_DEPTH}")

    def _leave(self) -> None:
        self.depth -= 1

    def _expect(self, op: str) -> None:
        if not self._is_op(op):
            raise FormulaError(f"expected {op!r} at position {self._peek()[2]}")
        self.i += 1

    # -- grammar -------------------------------------------------------
    def parse(self) -> tuple:
        if not self.t:
            raise FormulaError("empty expression")
        node = self._or()
        if self.i != len(self.t):
            raise FormulaError(f"unexpected token {self._peek()[1]!r} at position {self._peek()[2]}")
        return node

    def _or(self) -> tuple:
        left = self._and()
        while self._is_kw("or"):
            self.i += 1
            left = self._node("bin", "or", left, self._and())
        return left

    def _and(self) -> tuple:
        left = self._not()
        while self._is_kw("and"):
            self.i += 1
            left = self._node("bin", "and", left, self._not())
        return left

    def _not(self) -> tuple:
        if self._is_kw("not"):
            self.i += 1
            self._enter()
            inner = self._not()
            self._leave()
            return self._node("not", inner)
        return self._cmp()

    def _cmp(self) -> tuple:
        left = self._add()
        if self._is_op(*COMPARISON_OPS):
            op = self._peek()[1]
            self.i += 1
            right = self._add()
            return self._node("bin", op, left, right)
        return left

    def _add(self) -> tuple:
        left = self._mul()
        while self._is_op("+", "-"):
            op = self._peek()[1]
            self.i += 1
            left = self._node("bin", op, left, self._mul())
        return left

    def _mul(self) -> tuple:
        left = self._unary()
        while self._is_op("*", "/"):
            op = self._peek()[1]
            self.i += 1
            left = self._node("bin", op, left, self._unary())
        return left

    def _unary(self) -> tuple:
        if self._is_op("-"):
            self.i += 1
            self._enter()
            inner = self._unary()
            self._leave()
            return self._node("neg", inner)
        return self._primary()

    def _primary(self) -> tuple:
        kind, val, pos = self._peek()
        if kind == "num":
            self.i += 1
            return self._node("num", float(val), "." not in val)
        if kind == "name":
            if val in KEYWORDS:
                raise FormulaError(f"keyword {val!r} used as value at position {pos}")
            self.i += 1
            if self._is_op("("):
                if val not in FUNCS:
                    raise FormulaError(f"unknown function {val!r}")
                self.i += 1
                self._enter()
                args: list[tuple] = []
                if not self._is_op(")"):
                    args.append(self._or())
                    while self._is_op(","):
                        self.i += 1
                        args.append(self._or())
                self._expect(")")
                self._leave()
                return self._node("call", val, tuple(args))
            return self._node("name", val)
        if kind == "op" and val == "(":
            self.i += 1
            self._enter()
            inner = self._or()
            self._leave()
            self._expect(")")
            return inner
        if kind == "eof":
            raise FormulaError("unexpected end of expression")
        raise FormulaError(f"unexpected token {val!r} at position {pos}")


def parse(src: str) -> tuple:
    """Parse an expression into an AST. Raises FormulaError."""
    return _Parser(tokenize(src)).parse()


def _is_zero_literal(node: tuple) -> bool:
    return node[0] == "num" and node[1] == 0.0


def check(ast: tuple, scope: dict[str, str], params: dict[str, dict]) -> str:
    """Static type check. ``scope`` maps names to 'num'/'bool'.

    ``params`` maps parameter names to {'type': 'int'|'float', 'min': ...}.
    Returns the expression type. Raises FormulaError.
    """
    kind = ast[0]
    if kind == "num":
        return "num"
    if kind == "name":
        name = ast[1]
        if name not in scope:
            raise FormulaError(f"unknown name {name!r}")
        return scope[name]
    if kind == "neg":
        _require(check(ast[1], scope, params), "num", "unary minus")
        return "num"
    if kind == "not":
        _require(check(ast[1], scope, params), "bool", "not")
        return "bool"
    if kind == "bin":
        op, a, b = ast[1], ast[2], ast[3]
        ta, tb = check(a, scope, params), check(b, scope, params)
        if op in ("and", "or"):
            _require(ta, "bool", op)
            _require(tb, "bool", op)
            return "bool"
        if op in COMPARISON_OPS:
            _require(ta, "num", op)
            _require(tb, "num", op)
            return "bool"
        _require(ta, "num", op)
        _require(tb, "num", op)
        if op == "/" and _is_zero_literal(b):
            raise FormulaError("division by literal zero")
        return "num"
    if kind == "call":
        name, args = ast[1], ast[2]
        kinds, ret, minimum = FUNCS[name]
        if len(args) != len(kinds):
            raise FormulaError(f"{name}() takes {len(kinds)} argument(s), got {len(args)}")
        for arg, k in zip(args, kinds):
            if k == "const_int":
                _check_const_int(arg, name, minimum, params)
            else:
                _require(check(arg, scope, params), "num", f"argument of {name}()")
        return ret
    raise FormulaError(f"unknown node {kind!r}")  # pragma: no cover - parser guarantees


def _require(got: str, want: str, where: str) -> None:
    if got != want:
        raise FormulaError(f"type error in {where}: expected {want}, got {got}")


def _check_const_int(node: tuple, fname: str, minimum: int | None, params: dict[str, dict]) -> None:
    if node[0] == "num":
        value = node[1]
        if value != int(value):
            raise FormulaError(f"{fname}(): window/lag must be an integer")
        if minimum is not None and value < minimum:
            raise FormulaError(f"{fname}(): value {int(value)} is below minimum {minimum}")
        return
    if node[0] == "name" and node[1] in params:
        info = params[node[1]]
        if info.get("type") != "int":
            raise FormulaError(f"{fname}(): parameter {node[1]!r} must be of type int")
        if minimum is not None and info["min"] < minimum:
            raise FormulaError(
                f"{fname}(): parameter {node[1]!r} min {info['min']} is below minimum {minimum}"
            )
        return
    raise FormulaError(
        f"{fname}(): window/lag must be an integer literal or an integer parameter"
    )
