"""Core data model: calls, turns, tool calls, violations."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

SPEAKERS = {"agent", "user", "system"}
MAX_TURNS = 5000

SEVERITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    ok: bool = True

    @classmethod
    def from_dict(cls, d: dict) -> "ToolCall":
        if not isinstance(d, dict) or not isinstance(d.get("name"), str):
            raise ValueError("tool call must be an object with a string 'name'")
        args, result = d.get("args") or {}, d.get("result") or {}
        if not isinstance(args, dict) or not isinstance(result, dict):
            raise ValueError(f"tool {d['name']}: args/result must be objects")
        return cls(d["name"], args, result, bool(d.get("ok", True)))


@dataclass
class Turn:
    idx: int
    speaker: str                      # "agent" | "user" | "system"
    text: str = ""
    t_start: float = 0.0              # seconds from call start
    t_end: float = 0.0
    asr_confidence: float = 1.0
    tool_calls: list[ToolCall] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)   # filled by the labeler

    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "Turn":
        if not isinstance(d, dict):
            raise ValueError(f"turn {idx} is not an object")
        speaker = d.get("speaker")
        if speaker not in SPEAKERS:
            raise ValueError(f"turn {idx}: speaker must be one of {sorted(SPEAKERS)}, got {speaker!r}")
        text = d.get("text", "")
        tools = d.get("tool_calls", []) or []
        if not isinstance(tools, list):
            raise ValueError(f"turn {idx}: tool_calls must be a list")
        return cls(
            idx=idx,                      # position is authoritative; client-supplied idx is ignored
            speaker=speaker,
            text=text if isinstance(text, str) else str(text or ""),
            t_start=float(d.get("t_start", 0.0)),
            t_end=float(d.get("t_end", d.get("t_start", 0.0))),
            asr_confidence=float(d.get("asr_confidence", 1.0)),
            tool_calls=[ToolCall.from_dict(t) for t in tools],
        )


@dataclass
class Call:
    call_id: str
    agent_id: str = "agent-default"
    agent_version: str = "v1"
    started_at: str = ""              # ISO-8601
    direction: str = "inbound"        # inbound | outbound
    metadata: dict[str, Any] = field(default_factory=dict)
    turns: list[Turn] = field(default_factory=list)
    ground_truth: list[str] | None = None   # invariant ids injected by the synthetic generator

    @property
    def duration(self) -> float:
        return max((t.t_end for t in self.turns), default=0.0)

    def agent_turns(self):
        return [t for t in self.turns if t.speaker == "agent"]

    @classmethod
    def from_dict(cls, d: dict) -> "Call":
        if not isinstance(d, dict) or "call_id" not in d:
            raise ValueError("call must be an object with a 'call_id'")
        turns = d.get("turns", [])
        if not isinstance(turns, list):
            raise ValueError("'turns' must be a list")
        if len(turns) > MAX_TURNS:
            raise ValueError(f"call has {len(turns)} turns (max {MAX_TURNS})")
        return cls(
            call_id=str(d["call_id"]),
            agent_id=d.get("agent_id", "agent-default"),
            agent_version=d.get("agent_version", "v1"),
            started_at=str(d.get("started_at") or ""),
            direction=d.get("direction", "inbound"),
            metadata=d.get("metadata") if isinstance(d.get("metadata"), dict) else {},
            turns=[Turn.from_dict(t, i) for i, t in enumerate(turns)],
            ground_truth=d.get("ground_truth"),
        )

    def to_dict(self) -> dict:
        d = asdict(self)
        for t in d["turns"]:
            t.pop("labels", None)
        return d


@dataclass
class Violation:
    invariant_id: str
    severity: str
    category: str
    message: str
    turn_idx: int | None = None
    evidence: str = ""
    detector: str = "rule"            # rule | temporal | tool | metric | llm
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CallAudit:
    call_id: str
    agent_id: str
    agent_version: str
    started_at: str
    direction: str
    n_turns: int
    duration: float
    violations: list[Violation] = field(default_factory=list)
    risk_score: float = 0.0
    judged: bool = False
    sample_weight: float = 1.0        # inverse inclusion probability for LLM-judge sampling
    ground_truth: list[str] | None = None
    audit_ms: float = 0.0

    @property
    def max_severity(self) -> str:
        if not self.violations:
            return "none"
        return max(self.violations, key=lambda v: SEVERITY_ORDER.get(v.severity, 0)).severity

    @property
    def passed(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict:
        d = asdict(self)
        d["max_severity"] = self.max_severity
        d["passed"] = self.passed
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "CallAudit":
        d = dict(d)
        d.pop("max_severity", None)
        d.pop("passed", None)
        d["violations"] = [Violation(**v) for v in d.get("violations", [])]
        return cls(**d)
