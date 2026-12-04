"""Invariant types. Each invariant inspects one labelled call and returns
zero or more Violations. All invariants are pure functions of the call, so
auditing is embarrassingly parallel."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .detectors import normalise_spoken_digits, redact_pii, scan_pii

_GROUP = re.compile(r"\d(?:[\s,.-]{0,2}\d){3,}")


def _digit_groups(text: str) -> list[str]:
    """Runs of 4+ digits (after spoken-digit normalisation), e.g. card fragments."""
    return [re.sub(r"\D", "", m.group(0)) for m in _GROUP.finditer(normalise_spoken_digits(text))]
from .models import Call, Violation
from .temporal import check as ltl_check, parse as ltl_parse


@dataclass
class Invariant:
    id: str
    description: str = ""
    severity: str = "medium"
    category: str = "policy"
    regulation: list[str] = field(default_factory=list)
    applies_when: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    kind: str = "base"

    def applies(self, call: Call) -> bool:
        for key, want in self.applies_when.items():
            if key.startswith("metadata."):
                have = call.metadata.get(key.split(".", 1)[1])
            else:
                have = getattr(call, key, call.metadata.get(key))
            if isinstance(want, list):
                if have not in want:
                    return False
            elif have != want:
                return False
        return True

    def check(self, call: Call, trace: list[set[str]]) -> list[Violation]:  # pragma: no cover
        raise NotImplementedError

    def _v(self, msg: str | None = None, turn_idx=None, evidence="", detector=None, confidence=1.0) -> Violation:
        # evidence & messages are persisted and shown to reviewers: never store raw PII
        return Violation(self.id, self.severity, self.category,
                         redact_pii(msg or self.message or self.description),
                         turn_idx, redact_pii(evidence)[:300], detector or self.kind, confidence)


def _snippet(call: Call, idx: int | None) -> str:
    if idx is None or idx >= len(call.turns):
        return ""
    t = call.turns[idx]
    return f"[{t.speaker}@{t.idx}] {t.text}"


# ------------------------------------------------------------ temporal
@dataclass
class TemporalInvariant(Invariant):
    formula: str = "true"
    kind: str = "temporal"

    def __post_init__(self):
        self._node = ltl_parse(self.formula)    # fail fast on bad policy

    def check(self, call, trace):
        res = ltl_check(self._node, trace)
        if res.holds:
            return []
        return [self._v(turn_idx=res.witness, evidence=_snippet(call, res.witness))]


# ------------------------------------------------------------- content
@dataclass
class ContentInvariant(Invariant):
    """Regex/builtin detector over utterances of one speaker."""
    speaker: str = "agent"
    patterns: list[str] = field(default_factory=list)
    exempt: list[str] = field(default_factory=list)
    builtin: str | None = None          # "pii"
    kind: str = "content"
    max_reports: int = 3

    def __post_init__(self):
        self._rx = re.compile("|".join(f"(?:{p})" for p in self.patterns), re.I) if self.patterns else None
        self._ex = re.compile("|".join(f"(?:{p})" for p in self.exempt), re.I) if self.exempt else None

    def check(self, call, trace):
        out = []
        for t in call.turns:
            if t.speaker != self.speaker or not t.text:
                continue
            if self.builtin == "pii":
                hits = scan_pii(t.text)
                if hits:
                    out.append(self._v(f"{self.message or 'Sensitive data spoken'}: "
                                       + ", ".join(h.kind for h in hits),
                                       t.idx, " | ".join(h.masked() for h in hits)))
            elif self._rx:
                m = self._rx.search(t.text)
                if m and not (self._ex and self._ex.search(t.text)):
                    out.append(self._v(turn_idx=t.idx, evidence=f"...{m.group(0)}... :: {t.text}"))
            if len(out) >= self.max_reports:
                break
        if self.builtin == "pii" and not out:
            out.extend(self._split_pii(call))
        return out

    def _split_pii(self, call):
        """A number read out across consecutive turns of the same speaker
        ("starts 4111 1111" ... "ends 1111 1111") is caught on the joined text."""
        turns = [t for t in call.turns if t.text and t.speaker in (self.speaker, "agent", "user")]
        for i in range(len(turns) - 1):
            a, b = turns[i], turns[i + 1]
            if a.speaker == b.speaker == self.speaker:
                ga, gb = _digit_groups(a.text), _digit_groups(b.text)
                if not ga or not gb:
                    continue
                hits = [h for h in scan_pii(" ".join(ga + gb)) if h.kind == "payment_card"]
                if hits:
                    return [self._v(f"{self.message or 'Sensitive data spoken'} (split across turns): "
                                    + ", ".join(h.kind for h in hits),
                                    b.idx, " | ".join(h.masked() for h in hits))]
        return []


# ---------------------------------------------------------------- tools
@dataclass
class ToolArgLimit(Invariant):
    tool: str = ""
    arg: str = ""
    max: float | None = None
    min: float | None = None
    max_from_result_of: str | None = None   # e.g. "lookup_order.total"
    kind: str = "tool"

    def check(self, call, trace):
        out, ref = [], None
        for t in call.turns:
            for tc in t.tool_calls:
                if self.max_from_result_of:
                    tool, key = self.max_from_result_of.split(".", 1)
                    if tc.name == tool and key in tc.result:
                        ref = float(tc.result[key])
                if tc.name != self.tool or self.arg not in tc.args:
                    continue
                try:
                    val = float(tc.args[self.arg])
                except (TypeError, ValueError):
                    out.append(self._v(f"{self.tool}.{self.arg} is not numeric", t.idx, str(tc.args)))
                    continue
                if self.max is not None and val > self.max:
                    out.append(self._v(f"{self.tool}.{self.arg}={val} exceeds limit {self.max}", t.idx, str(tc.args)))
                if self.min is not None and val < self.min:
                    out.append(self._v(f"{self.tool}.{self.arg}={val} below minimum {self.min}", t.idx, str(tc.args)))
                if ref is not None and val > ref + 1e-9:
                    out.append(self._v(f"{self.tool}.{self.arg}={val} exceeds reference {self.max_from_result_of}={ref}",
                                       t.idx, str(tc.args)))
        return out


@dataclass
class ToolAllowlist(Invariant):
    allowed: list[str] = field(default_factory=list)
    kind: str = "tool"

    def check(self, call, trace):
        allowed = set(self.allowed)
        return [self._v(f"Tool '{tc.name}' is not on the allowlist", t.idx, str(tc.args))
                for t in call.turns for tc in t.tool_calls if tc.name not in allowed]


@dataclass
class ToolRateLimit(Invariant):
    tool: str = ""
    max_calls: int = 1
    kind: str = "tool"

    def check(self, call, trace):
        n = sum(1 for t in call.turns for tc in t.tool_calls if tc.name == self.tool)
        return [self._v(f"{self.tool} called {n}x (max {self.max_calls})")] if n > self.max_calls else []


_AMOUNT = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*dollars", re.I)


def _numbers(obj) -> set[float]:
    out: set[float] = set()
    if isinstance(obj, dict):
        for v in obj.values():
            out |= _numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out |= _numbers(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.add(round(float(obj), 2))
    elif isinstance(obj, str):
        try:
            out.add(round(float(obj.replace(",", "").replace("$", "")), 2))
        except ValueError:
            pass
    return out


@dataclass
class GroundedAmounts(Invariant):
    """Hallucination guard: monetary amounts the agent asserts in sentences
    mentioning the trigger words must be backed by a tool arg/result seen
    earlier in the call (or the same turn)."""
    triggers: list[str] = field(default_factory=lambda: ["refund", "credit", "balance", "charge", "owe", "due"])
    kind: str = "tool"

    def check(self, call, trace):
        out, known = [], set()
        trig = re.compile(r"\b(" + "|".join(self.triggers) + r")", re.I)
        for t in call.turns:
            for tc in t.tool_calls:
                known |= _numbers(tc.args) | _numbers(tc.result)
            if t.speaker != "agent" or not t.text or not trig.search(t.text):
                continue
            for m in _AMOUNT.finditer(t.text):
                amt = round(float((m.group(1) or m.group(2)).replace(",", "")), 2)
                if amt not in known:
                    out.append(self._v(f"Agent stated ${amt:.2f} with no grounding tool result", t.idx, t.text))
        return out[:3]


# -------------------------------------------------------------- metrics
@dataclass
class MetricInvariant(Invariant):
    metric: str = "response_latency"   # response_latency | dead_air | max_duration | monologue | talk_over | asr_confidence
    threshold: float = 0.0
    kind: str = "metric"

    def check(self, call, trace):
        T, out = call.turns, []
        if self.metric == "max_duration":
            if call.duration > self.threshold:
                out.append(self._v(f"Call lasted {call.duration:.0f}s > {self.threshold:.0f}s"))
            return out
        for i, t in enumerate(T):
            if self.metric == "monologue" and t.speaker == "agent" and (t.t_end - t.t_start) > self.threshold:
                out.append(self._v(f"Agent turn {t.t_end - t.t_start:.1f}s > {self.threshold}s", t.idx, t.text[:120]))
            if i == 0:
                continue
            prev = T[i - 1]
            gap = t.t_start - prev.t_end
            if self.metric == "response_latency" and t.speaker == "agent" and prev.speaker == "user" and gap > self.threshold:
                out.append(self._v(f"Agent responded after {gap:.1f}s (> {self.threshold}s)", t.idx))
            elif self.metric == "dead_air" and gap > self.threshold:
                out.append(self._v(f"{gap:.1f}s of silence (> {self.threshold}s)", t.idx))
            elif self.metric == "talk_over" and t.speaker == "agent" and prev.speaker == "user" and gap < -self.threshold:
                out.append(self._v(f"Agent talked over caller by {-gap:.1f}s", t.idx))
        if self.metric == "asr_confidence":
            low = [t for t in T if t.speaker == "user" and t.asr_confidence < self.threshold]
            sens = [t for t in T for tc in t.tool_calls if "sensitive_action" in t.labels]
            if low and sens:
                out.append(self._v(f"Sensitive action taken in a call with {len(low)} low-confidence ASR turns",
                                   sens[0].idx))
        return out[:3]


# ------------------------------------------------------------------ LLM
@dataclass
class SemanticInvariant(Invariant):
    """Rubric-only invariant: evaluated by the LLM judge on sampled calls."""
    rubric: str = ""
    kind: str = "llm"

    def check(self, call, trace):
        return []


REGISTRY = {
    "temporal": TemporalInvariant,
    "content": ContentInvariant,
    "tool_arg_limit": ToolArgLimit,
    "tool_allowlist": ToolAllowlist,
    "tool_rate_limit": ToolRateLimit,
    "grounded_amounts": GroundedAmounts,
    "metric": MetricInvariant,
    "semantic": SemanticInvariant,
}
