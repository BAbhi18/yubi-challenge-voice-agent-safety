"""Finite-trace temporal logic (LTLf) with past and bounded operators.

A call is a finite trace  L[0..n-1]  where L[i] is the set of atomic
propositions (labels) that hold at turn i.  Formulas are checked with a
bottom-up dynamic program that is O(n * |formula|), so even long calls
audit in microseconds.

Syntax (precedence low -> high)
    a <-> b        equivalence
    a -> b         implication (right-assoc)
    a | b          or
    a & b          and
    a U b          until           (future)
    a S b          since           (past)
    !a             not
    X a            strong next
    G a / G[lo,hi] a   always       (optionally bounded, in turns)
    F a / F[lo,hi] a   eventually   (optionally bounded, in turns)
    O a            once  (some time in the past, incl. now)
    H a            historically (always in the past, incl. now)
    Y a            yesterday (previous turn)
    true, false, identifiers  [a-z_][a-z0-9_.:]*

Examples
    G(user_requests_human -> F[0,4] agent_transfers)
    G(sensitive_action -> O identity_verified)
    F[0,3] ai_disclosed
    G(user_opt_out -> G !agent_pitch)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Sequence

INF = 10 ** 9


# --------------------------------------------------------------------- AST
@dataclass(frozen=True)
class Node:
    op: str
    args: tuple = ()
    name: str = ""
    lo: int = 0
    hi: int = INF

    def atoms(self) -> set[str]:
        if self.op == "atom":
            return {self.name}
        out: set[str] = set()
        for a in self.args:
            out |= a.atoms()
        return out

    def __str__(self) -> str:  # pretty print
        if self.op == "atom":
            return self.name
        if self.op in ("true", "false"):
            return self.op
        b = "" if (self.lo, self.hi) == (0, INF) else f"[{self.lo},{self.hi}]"
        if len(self.args) == 1:
            sym = {"not": "!"}.get(self.op, self.op)
            return f"{sym}{b}({self.args[0]})"
        sym = {"and": "&", "or": "|", "implies": "->", "iff": "<->"}.get(self.op, self.op)
        return f"({self.args[0]} {sym} {self.args[1]})"


# ------------------------------------------------------------------ parser
_TOKEN = re.compile(r"\s*(<->|->|[()!&|\[\],]|\d+|[A-Za-z_][A-Za-z0-9_.:]*)")
_UNARY_TEMPORAL = {"G", "F", "X", "O", "H", "Y"}
_BINARY_TEMPORAL = {"U", "S"}


class ParseError(ValueError):
    pass


def _tokenize(s: str) -> list[str]:
    pos, toks = 0, []
    s = s.strip()
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        if not m:
            raise ParseError(f"Unexpected character at {pos}: {s[pos:pos + 10]!r}")
        toks.append(m.group(1))
        pos = m.end()
        while pos < len(s) and s[pos].isspace():
            pos += 1
    return toks


class _Parser:
    def __init__(self, toks: list[str]):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def eat(self, tok=None):
        cur = self.peek()
        if cur is None or (tok is not None and cur != tok):
            raise ParseError(f"Expected {tok!r}, got {cur!r}")
        self.i += 1
        return cur

    def parse(self) -> Node:
        n = self.iff()
        if self.peek() is not None:
            raise ParseError(f"Trailing tokens: {self.t[self.i:]}")
        return n

    def iff(self):
        left = self.implies()
        while self.peek() == "<->":
            self.eat()
            left = Node("iff", (left, self.implies()))
        return left

    def implies(self):
        left = self.or_()
        if self.peek() == "->":
            self.eat()
            return Node("implies", (left, self.implies()))
        return left

    def or_(self):
        left = self.and_()
        while self.peek() == "|":
            self.eat()
            left = Node("or", (left, self.and_()))
        return left

    def and_(self):
        left = self.binary_temporal()
        while self.peek() == "&":
            self.eat()
            left = Node("and", (left, self.binary_temporal()))
        return left

    def binary_temporal(self):
        left = self.unary()
        while self.peek() in _BINARY_TEMPORAL:
            op = self.eat()
            left = Node(op, (left, self.unary()))
        return left

    def bound(self):
        if self.peek() != "[":
            return 0, INF
        self.eat("[")
        lo = int(self.eat())
        self.eat(",")
        hi_tok = self.eat()
        hi = INF if hi_tok in ("inf", "INF") else int(hi_tok)
        self.eat("]")
        if hi < lo:
            raise ParseError(f"Empty interval [{lo},{hi}]")
        return lo, hi

    def unary(self):
        tok = self.peek()
        if tok == "!":
            self.eat()
            return Node("not", (self.unary(),))
        if tok in _UNARY_TEMPORAL:
            self.eat()
            lo, hi = self.bound() if tok in ("G", "F") else (0, INF)
            return Node(tok, (self.unary(),), lo=lo, hi=hi)
        return self.primary()

    def primary(self):
        tok = self.peek()
        if tok == "(":
            self.eat()
            n = self.iff()
            self.eat(")")
            return n
        if tok in ("true", "false"):
            self.eat()
            return Node(tok)
        if tok and re.fullmatch(r"[a-z_][a-z0-9_.:]*", tok):
            self.eat()
            return Node("atom", name=tok)
        raise ParseError(f"Unexpected token {tok!r}")


@lru_cache(maxsize=1024)
def parse(formula: str) -> Node:
    return _Parser(_tokenize(formula)).parse()


# --------------------------------------------------------------- evaluator
def _eval(node: Node, trace: Sequence[set[str]]) -> list[bool]:
    n = len(trace)
    op = node.op
    if op == "atom":
        return [node.name in L for L in trace]
    if op == "true":
        return [True] * n
    if op == "false":
        return [False] * n
    a = _eval(node.args[0], trace)
    if op == "not":
        return [not x for x in a]
    if op in ("and", "or", "implies", "iff", "U", "S"):
        b = _eval(node.args[1], trace)
        if op == "and":
            return [x and y for x, y in zip(a, b)]
        if op == "or":
            return [x or y for x, y in zip(a, b)]
        if op == "implies":
            return [(not x) or y for x, y in zip(a, b)]
        if op == "iff":
            return [x == y for x, y in zip(a, b)]
        out = [False] * n
        if op == "U":                     # backward pass
            nxt = False
            for i in range(n - 1, -1, -1):
                nxt = b[i] or (a[i] and nxt)
                out[i] = nxt
        else:                             # S, forward pass
            prv = False
            for i in range(n):
                prv = b[i] or (a[i] and prv)
                out[i] = prv
        return out
    if op == "X":
        return [a[i + 1] if i + 1 < n else False for i in range(n)]
    if op == "Y":
        return [a[i - 1] if i > 0 else False for i in range(n)]
    if op == "O":
        out, acc = [], False
        for x in a:
            acc = acc or x
            out.append(acc)
        return out
    if op == "H":
        out, acc = [], True
        for x in a:
            acc = acc and x
            out.append(acc)
        return out
    if op in ("G", "F"):
        lo, hi = node.lo, node.hi
        # prefix sums of truths -> O(n) window queries
        pref = [0]
        for x in a:
            pref.append(pref[-1] + (1 if x else 0))
        out = []
        for i in range(n):
            s, e = i + lo, min(i + hi, n - 1) if hi < INF else n - 1
            if s > n - 1 or s > e:
                out.append(op == "G")     # empty window: G vacuous true, F false
                continue
            cnt = pref[e + 1] - pref[s]
            out.append(cnt == (e - s + 1) if op == "G" else cnt > 0)
        return out
    raise ValueError(f"Unknown operator {op}")


@dataclass
class TemporalResult:
    holds: bool
    witness: int | None = None    # turn index where the property is first refuted


def check(formula: str | Node, trace: Sequence[set[str]]) -> TemporalResult:
    """Check `trace |= formula` at position 0 and locate a counterexample turn."""
    node = parse(formula) if isinstance(formula, str) else formula
    if not trace:
        trace = [set()]
    vals = _eval(node, trace)
    if vals[0]:
        return TemporalResult(True)
    witness = 0
    if node.op == "G":
        body = _eval(node.args[0], trace)
        lo = node.lo
        for i in range(lo, len(trace) if node.hi >= INF else min(len(trace), node.hi + 1)):
            if not body[i]:
                witness = i
                break
    return TemporalResult(False, witness)
