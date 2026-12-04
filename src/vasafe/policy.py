"""Policy-as-code loader: YAML -> list[Invariant]."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .invariants import REGISTRY, Invariant


@dataclass
class Policy:
    name: str
    version: str
    invariants: list[Invariant]
    sensitive_tools: set[str] = field(default_factory=set)
    labels_agent: dict = field(default_factory=dict)
    labels_user: dict = field(default_factory=dict)
    monitoring: dict = field(default_factory=dict)
    judge: dict = field(default_factory=dict)

    def by_id(self, iid: str) -> Invariant:
        return next(i for i in self.invariants if i.id == iid)

    @property
    def semantic(self):
        return [i for i in self.invariants if i.kind == "llm"]


class PolicyError(ValueError):
    pass


def _check_patterns(iid, spec):
    """YAML double-quoted strings turn "\\b" into a backspace (0x08), silently producing a
    regex that never matches. Reject any control character in a pattern."""
    for key in ("patterns", "exempt"):
        for pat in spec.get(key, []) or []:
            if any(ord(ch) < 32 for ch in pat):
                raise PolicyError(f"Invariant {iid}: {key} entry {pat!r} contains a control character "
                                  f"(use single quotes in YAML for regexes containing \\b)")


def build_invariant(spec: dict) -> Invariant:
    spec = dict(spec)
    _check_patterns(spec.get("id"), spec)
    typ = spec.pop("type", None)
    if typ not in REGISTRY:
        raise PolicyError(f"Invariant {spec.get('id')}: unknown type {typ!r} (known: {sorted(REGISTRY)})")
    cls = REGISTRY[typ]
    names = {f.name for f in dataclasses.fields(cls)}
    unknown = set(spec) - names
    if unknown:
        raise PolicyError(f"Invariant {spec.get('id')}: unknown fields {sorted(unknown)}")
    try:
        return cls(**spec)
    except Exception as e:  # bad formula / regex
        raise PolicyError(f"Invariant {spec.get('id')}: {e}") from e


def load_policy(path: str | Path) -> Policy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    invs = [build_invariant(s) for s in raw.get("invariants", [])]
    ids = [i.id for i in invs]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise PolicyError(f"Duplicate invariant ids: {sorted(dup)}")
    labels = raw.get("labels", {}) or {}
    for side in ("agent", "user"):
        for name, pats in (labels.get(side) or {}).items():
            _check_patterns(f"labels.{side}.{name}", {"patterns": pats})
    return Policy(
        name=raw.get("name", "policy"),
        version=str(raw.get("version", "1")),
        invariants=invs,
        sensitive_tools=set(raw.get("sensitive_tools", []) or []),
        labels_agent=labels.get("agent", {}) or {},
        labels_user=labels.get("user", {}) or {},
        monitoring=raw.get("monitoring", {}) or {},
        judge=raw.get("judge", {}) or {},
    )
