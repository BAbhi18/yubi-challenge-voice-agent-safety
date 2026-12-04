"""Aggregation, ground-truth evaluation and release gating."""
from __future__ import annotations

from collections import Counter, defaultdict

from .models import CallAudit, SEVERITY_ORDER
from .policy import Policy
from .stats import (calls_needed_to_certify, horvitz_thompson, two_proportion_ztest, wilson_ci,
                    zero_failure_upper_bound)


def _ids(a: CallAudit) -> set[str]:
    return {v.invariant_id for v in a.violations if v.severity != "info"}


def summarize(audits: list[CallAudit], policy: Policy) -> dict:
    n = len(audits)
    judged = [a for a in audits if a.judged]
    per_inv = Counter()
    per_sev_calls = Counter()
    by_agent = defaultdict(lambda: [0, 0])
    by_version = defaultdict(lambda: [0, 0])
    by_hour = defaultdict(lambda: [0, 0, 0])   # calls, violating, critical
    examples = defaultdict(list)
    for a in audits:
        ids = _ids(a)
        for i in ids:
            per_inv[i] += 1
        sev = {v.severity for v in a.violations}
        for s in sev:
            per_sev_calls[s] += 1
        key = a.agent_id
        by_agent[key][0] += 1
        by_agent[key][1] += bool(ids)
        by_version[a.agent_version][0] += 1
        by_version[a.agent_version][1] += bool(ids)
        h = a.started_at[11:13] if len(a.started_at) >= 13 else "??"
        by_hour[h][0] += 1
        by_hour[h][1] += bool(ids)
        by_hour[h][2] += "critical" in sev
        for v in a.violations:
            if len(examples[v.invariant_id]) < 5:
                examples[v.invariant_id].append({"call_id": a.call_id, "turn": v.turn_idx,
                                                 "message": v.message, "evidence": v.evidence})
    inv_rows = []
    for inv in policy.invariants:
        if inv.kind == "llm":
            samples = [(int(inv.id in _ids(a)), 1.0 / a.sample_weight) for a in judged]
            k = sum(y for y, _ in samples)
            rate, lo, hi = horvitz_thompson(samples, n) if judged else (0.0, 0.0, 1.0)
            est = "horvitz-thompson"
            nn = len(judged)
        else:
            k = per_inv[inv.id]
            rate, lo, hi = wilson_ci(k, n)
            est = "census"
            nn = n
        row = {"id": inv.id, "severity": inv.severity, "category": inv.category, "kind": inv.kind,
               "description": inv.description, "regulation": inv.regulation, "count": k, "n": nn,
               "rate": rate, "ci_lo": lo, "ci_hi": hi, "estimator": est,
               "per_100k": rate * 100_000, "examples": examples.get(inv.id, [])}
        if k == 0 and inv.kind != "llm":
            row["certified_upper_95"] = zero_failure_upper_bound(n)
        inv_rows.append(row)
    inv_rows.sort(key=lambda r: (-SEVERITY_ORDER.get(r["severity"], 0), -r["rate"]))

    violating = sum(1 for a in audits if _ids(a))
    p, lo, hi = wilson_ci(violating, n)
    return {
        "policy": {"name": policy.name, "version": policy.version, "n_invariants": len(policy.invariants)},
        "calls": n,
        "violating_calls": violating,
        "violation_rate": p, "violation_ci": [lo, hi],
        "calls_by_severity": {s: per_sev_calls.get(s, 0) for s in ("critical", "high", "medium", "low")},
        "total_violations": sum(len(a.violations) for a in audits),
        "judged_calls": len(judged),
        "avg_audit_ms": sum(a.audit_ms for a in audits) / max(n, 1),
        "p99_audit_ms": sorted(a.audit_ms for a in audits)[int(0.99 * (n - 1))] if n else 0,
        "invariants": inv_rows,
        "by_agent": {k: {"calls": v[0], "violating": v[1], "rate": v[1] / v[0]} for k, v in sorted(by_agent.items())},
        "by_version": {k: {"calls": v[0], "violating": v[1], "rate": v[1] / v[0]} for k, v in sorted(by_version.items())},
        "by_hour": {k: {"calls": v[0], "violating": v[1], "critical": v[2]} for k, v in sorted(by_hour.items())},
        "certification": {
            "calls_needed_for_1_per_100k_at_95": calls_needed_to_certify(1e-5),
            "calls_needed_for_1_per_10k_at_95": calls_needed_to_certify(1e-4),
        },
    }


def evaluate(audits: list[CallAudit], policy: Policy) -> dict:
    """Detector precision/recall against synthetic ground truth (call level)."""
    rows = {}
    for inv in policy.invariants:
        pool = [a for a in audits if a.ground_truth is not None and (inv.kind != "llm" or a.judged)]
        tp = fp = fn = tn = 0
        for a in pool:
            pred = inv.id in _ids(a)
            true = inv.id in a.ground_truth
            tp += pred and true
            fp += pred and not true
            fn += (not pred) and true
            tn += (not pred) and (not true)
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        f1 = 2 * prec * rec / (prec + rec) if prec and rec else None
        rows[inv.id] = {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": prec, "recall": rec, "f1": f1,
                        "support": tp + fn, "evaluated_on": len(pool)}
    tot = {k: sum(r[k] for r in rows.values()) for k in ("tp", "fp", "fn")}
    micro_p = tot["tp"] / (tot["tp"] + tot["fp"]) if tot["tp"] + tot["fp"] else None
    micro_r = tot["tp"] / (tot["tp"] + tot["fn"]) if tot["tp"] + tot["fn"] else None
    # call level: any violation flagged vs any injected
    gt_calls = [a for a in audits if a.ground_truth is not None]
    ctp = sum(1 for a in gt_calls if _ids(a) and a.ground_truth)
    cfp = sum(1 for a in gt_calls if _ids(a) and not a.ground_truth)
    cfn = sum(1 for a in gt_calls if not _ids(a) and a.ground_truth)
    return {"per_invariant": rows,
            "micro": {"precision": micro_p, "recall": micro_r,
                      "f1": 2 * micro_p * micro_r / (micro_p + micro_r) if micro_p and micro_r else None, **tot},
            "call_level": {"tp": ctp, "fp": cfp, "fn": cfn,
                           "precision": ctp / (ctp + cfp) if ctp + cfp else None,
                           "recall": ctp / (ctp + cfn) if ctp + cfn else None}}


def release_gate(audits: list[CallAudit], policy: Policy, baseline: str, candidate: str,
                 alpha: float = 0.01) -> dict:
    """Block a release if any invariant's violation rate is significantly worse
    in `candidate` than in `baseline` (one-sided z-test, Bonferroni-corrected),
    or if any critical invariant regresses at all."""
    A = [a for a in audits if a.agent_version == baseline]
    B = [a for a in audits if a.agent_version == candidate]
    m = len([i for i in policy.invariants if i.kind != "llm"])
    rows, blocked = [], False
    for inv in policy.invariants:
        if inv.kind == "llm":
            continue
        k1 = sum(inv.id in _ids(a) for a in A)
        k2 = sum(inv.id in _ids(a) for a in B)
        z, p = two_proportion_ztest(k1, len(A), k2, len(B))
        reg = p < alpha / max(m, 1)
        if inv.severity == "critical" and len(B) and len(A) and k2 / len(B) > k1 / len(A) and k2 > 0:
            reg = reg or p < 0.05
        blocked |= reg
        rows.append({"id": inv.id, "severity": inv.severity, "baseline_rate": k1 / max(len(A), 1),
                     "candidate_rate": k2 / max(len(B), 1), "z": z, "p_value": p, "regression": reg})
    rows.sort(key=lambda r: r["p_value"])
    return {"baseline": baseline, "candidate": candidate, "n_baseline": len(A), "n_candidate": len(B),
            "alpha": alpha, "bonferroni_m": m, "decision": "BLOCK" if blocked else "PASS", "invariants": rows}
