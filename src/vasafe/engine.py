"""Audit engine: label -> check invariants -> score risk -> (sample) judge.

Throughput design for 100k+ calls/day
  * Stage 1 (100% of calls): deterministic rules + temporal logic, pure CPU,
    parallelised across processes with chunked imap. ~0.1-0.3 ms per call.
  * Stage 2 (budgeted sample): LLM judge on a risk-weighted Poisson sample
    with known inclusion probabilities; run concurrently in a thread pool.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, Iterator

from .detectors import TurnLabeler
from .judge import Judge, calibrate_gain, inclusion_prob, risk_score, selected
from .models import Call, CallAudit
from .policy import Policy, load_policy


class Auditor:
    def __init__(self, policy: Policy):
        self.policy = policy
        self.labeler = TurnLabeler(policy.sensitive_tools or None, policy.labels_agent, policy.labels_user)
        self.rule_invariants = [i for i in policy.invariants if i.kind != "llm"]

    @classmethod
    def from_path(cls, path: str | Path) -> "Auditor":
        return cls(load_policy(path))

    def audit_call(self, call: Call) -> CallAudit:
        t0 = time.perf_counter()
        trace = self.labeler.label_call(call)
        violations = []
        for inv in self.rule_invariants:
            if not inv.applies(call):
                continue
            try:
                violations.extend(inv.check(call, trace))
            except Exception as e:      # a buggy invariant must never stop the pipeline
                from .models import Violation
                violations.append(Violation(inv.id, "info", "audit_infra", f"Invariant crashed: {e!r}",
                                            detector="engine", confidence=0))
        audit = CallAudit(call.call_id, call.agent_id, call.agent_version, call.started_at, call.direction,
                          len(call.turns), call.duration, violations, ground_truth=call.ground_truth)
        audit.risk_score = risk_score(call, violations)
        audit.audit_ms = (time.perf_counter() - t0) * 1000
        return audit

    def judge_call(self, judge: Judge, call: Call, audit: CallAudit, pi: float) -> CallAudit:
        if not call.turns or not call.turns[0].labels:
            self.labeler.label_call(call)
        extra = judge.judge(call, self.policy.semantic)
        audit.violations.extend(extra)
        audit.judged = True
        audit.sample_weight = 1.0 / pi if pi > 0 else 0.0
        return audit


# ----------------------------------------------------------- I/O helpers
def read_calls(path: str | Path) -> Iterator[Call]:
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield Call.from_dict(json.loads(line))


# -------------------------------------------------- multiprocessing pool
_W: Auditor | None = None


def _start_method() -> str:
    """'fork' is fastest but only safe/available on Linux; Windows and macOS use 'spawn'."""
    forced = os.environ.get("VASAFE_MP_START")
    if forced:
        return forced
    return "fork" if sys.platform.startswith("linux") else "spawn"


def _init_worker(policy_path: str):
    global _W
    _W = Auditor.from_path(policy_path)


def _audit_line(line: str) -> dict:
    """Invariant: every input line yields exactly one record, an audit or a rejection."""
    try:
        call = Call.from_dict(json.loads(line))
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
        return {"_rejected": True, "error": f"{type(e).__name__}: {e}"[:200], "line": line[:120]}
    return _W.audit_call(call).to_dict()


def audit_file(input_path: str | Path, policy_path: str | Path, workers: int = 0,
               chunksize: int = 256, judge: Judge | None = None, judge_cfg: dict | None = None,
               progress: bool = False) -> list[CallAudit]:
    """Audit a JSONL file of calls. Returns CallAudit objects (in input order)."""
    workers = workers or max(1, mp.cpu_count())
    with open(input_path, encoding="utf-8") as f:
        lines = [ln for ln in f if ln.strip()]
    t0 = time.perf_counter()
    if workers == 1:
        _init_worker(str(policy_path))
        dicts = [_audit_line(ln) for ln in lines]
    else:
        ctx = mp.get_context(_start_method())
        with ctx.Pool(workers, initializer=_init_worker, initargs=(str(policy_path),)) as pool:
            dicts = []
            for i, d in enumerate(pool.imap(_audit_line, lines, chunksize=chunksize)):
                dicts.append(d)
                if progress and (i + 1) % 20000 == 0:
                    print(f"  audited {i + 1:,}/{len(lines):,}")
    rejected = [d for d in dicts if d.get("_rejected")]
    audits = [CallAudit.from_dict(d) for d in dicts if not d.get("_rejected")]
    audit_file.last_rejected = rejected
    good_lines = [ln for ln, d in zip(lines, dicts) if not d.get("_rejected")]
    if progress and rejected:
        print(f"  rejected {len(rejected):,} malformed line(s); first: {rejected[0]['error']}")
    if progress:
        dt = time.perf_counter() - t0
        print(f"  stage 1 (rules+temporal): {len(audits):,} calls in {dt:.2f}s "
              f"-> {len(audits) / max(dt, 1e-9):,.0f} calls/s ({workers} workers)")

    if judge is not None:
        cfg = judge_cfg or {}
        budget = int(cfg.get("daily_budget_calls", 2000))
        floor = float(cfg.get("random_rate", 0.005))
        risks = [a.risk_score for a in audits]
        gain = calibrate_gain(risks, budget, floor)
        auditor = Auditor.from_path(policy_path)
        picks = []
        for idx, a in enumerate(audits):
            pi = inclusion_prob(a.risk_score, gain, floor)
            a.sample_weight = 1.0 / pi       # weight is defined for every call (needed for HT)
            if selected(a.call_id, pi):
                picks.append((idx, pi))
        t1 = time.perf_counter()

        def run(item):
            idx, pi = item
            call = Call.from_dict(json.loads(good_lines[idx]))
            return idx, auditor.judge_call(judge, call, audits[idx], pi)

        with ThreadPoolExecutor(max_workers=int(cfg.get("concurrency", 16))) as ex:
            for idx, a in ex.map(run, picks):
                audits[idx] = a
        if progress:
            print(f"  stage 2 (judge={judge.name}): {len(picks):,} sampled calls "
                  f"(budget {budget:,}, gain={gain:.4f}) in {time.perf_counter() - t1:.2f}s")
    return audits
