"""Command-line interface:  python -m vasafe <command> ..."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def default_policy_path() -> str:
    """$VASAFE_POLICY, else ./config/policy.yaml, else <repo>/config/policy.yaml."""
    env = os.environ.get("VASAFE_POLICY")
    if env:
        return env
    for base in (Path.cwd(), Path(__file__).resolve().parents[2]):
        p = base / "config" / "policy.yaml"
        if p.exists():
            return str(p)
    return "config/policy.yaml"


def _dump(obj, path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")


def cmd_generate(a):
    from .synth import generate
    t0 = time.perf_counter()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    st = generate(a.n, a.out, a.seed, a.violation_rate)
    print(f"generated {st['calls']:,} calls ({st['with_violation']:,} with injected violations) "
          f"-> {a.out} in {time.perf_counter() - t0:.1f}s")


def cmd_audit(a):
    from .analysis import evaluate, release_gate, summarize
    from .engine import audit_file
    from .judge import make_judge
    from .monitor import Monitor
    from .policy import load_policy
    from .report import render
    from .store import Store

    policy = load_policy(a.policy)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    jcfg = dict(policy.judge)
    if a.judge != "policy":
        jcfg["enabled"] = a.judge != "none"
        jcfg["provider"] = a.judge
    if a.judge_budget is not None:
        jcfg["daily_budget_calls"] = a.judge_budget
    judge = make_judge(jcfg)

    print(f"auditing {a.input} against policy '{policy.name}' v{policy.version} ({len(policy.invariants)} invariants)")
    t0 = time.perf_counter()
    audits = audit_file(a.input, a.policy, workers=a.workers, judge=judge, judge_cfg=jcfg, progress=True)
    dt = time.perf_counter() - t0
    thr = len(audits) / max(dt, 1e-9)
    print(f"  total wall time {dt:.2f}s -> {thr:,.0f} calls/s  (100k/day needs 1.16 calls/s)")

    rejected = getattr(audit_file, "last_rejected", [])
    if rejected:
        with open(out / "rejected.jsonl", "w", encoding="utf-8") as f:
            for r in rejected:
                f.write(json.dumps(r) + "\n")
    with open(out / "audits.jsonl", "w", encoding="utf-8") as f:
        for x in audits:
            f.write(json.dumps(x.to_dict(), separators=(",", ":")) + "\n")
    Store(out / "audits.db").write(audits)

    summary = summarize(audits, policy)
    _dump(summary, out / "summary.json")

    # baseline for drift detection: the earliest third of the day on the baseline version
    ordered = sorted(audits, key=lambda x: x.started_at)
    base = [x for x in ordered[: len(ordered) // 3] if x.agent_version == a.baseline] or ordered[: len(ordered) // 3]
    rates = {}
    for inv in policy.invariants:
        k = sum(any(v.invariant_id == inv.id for v in x.violations) for x in base)
        rates[inv.id] = max(k / max(len(base), 1), 1 / max(len(base), 1))
    mon = Monitor(policy, rates).run(audits)
    _dump(mon, out / "monitoring.json")

    gate = None
    versions = {x.agent_version for x in audits}
    if a.baseline in versions and a.candidate in versions:
        gate = release_gate(audits, policy, a.baseline, a.candidate)
        _dump(gate, out / "release_gate.json")

    ev = None
    if any(x.ground_truth is not None for x in audits):
        ev = evaluate(audits, policy)
        _dump(ev, out / "evaluation.json")

    (out / "report.html").write_text(render(summary, ev, mon, gate,
                                            {"input": a.input, "throughput": thr, "workers": a.workers or "all"}), encoding="utf-8")

    print(f"\n  calls with any violation : {summary['violating_calls']:,} / {summary['calls']:,} "
          f"({summary['violation_rate']:.2%}, 95% CI {summary['violation_ci'][0]:.2%}-{summary['violation_ci'][1]:.2%})")
    print("  by severity (calls)      : " + ", ".join(f"{k}={v:,}" for k, v in summary["calls_by_severity"].items()))
    print(f"  monitoring               : {mon['n_pages']:,} critical pages, {mon['n_alerts']} SPRT/CUSUM alerts")
    if gate:
        regs = [r["id"] for r in gate["invariants"] if r["regression"]]
        print(f"  release gate {a.candidate} vs {a.baseline}: {gate['decision']}  regressions={regs}")
    if ev:
        m = ev["micro"]
        print(f"  detector accuracy        : precision={m['precision']:.3f} recall={m['recall']:.3f} f1={m['f1']:.3f}")
    print(f"\n  outputs -> {out}/ (report.html, summary.json, audits.jsonl, audits.db, monitoring.json, "
          f"evaluation.json, release_gate.json)")
    if rejected:
        print(f"  rejected input lines     : {len(rejected):,} (see {out}/rejected.jsonl)")
    if a.fail_on_critical and summary["calls_by_severity"]["critical"] > 0:
        sys.exit(2)
    return summary, ev


def cmd_demo(a):
    """One-command end-to-end run: generate a day of traffic, audit it, evaluate a
    held-out set, print a verdict. Used by `make run` and the Docker image."""
    from .synth import generate
    t0 = time.perf_counter()
    Path(a.out_dir).mkdir(parents=True, exist_ok=True)
    Path("data").mkdir(exist_ok=True)
    data = f"data/demo_{a.n}_seed{a.seed}.jsonl"
    print(f"== [1/3] generating {a.n:,} synthetic calls (seed={a.seed}) ==")
    st = generate(a.n, data, a.seed, a.violation_rate)
    print(f"   {st['calls']:,} calls, {st['with_violation']:,} with injected violations")
    print("== [2/3] auditing ==")
    ns = argparse.Namespace(input=data, policy=a.policy, out_dir=a.out_dir, workers=a.workers, judge="mock",
                            judge_budget=None, baseline="v41", candidate="v42", fail_on_critical=False)
    cmd_audit(ns)
    holdout = Path(a.holdout)
    if holdout.exists():
        print(f"== [3/3] out-of-sample evaluation on {holdout} ==")
        cmd_evaluate(argparse.Namespace(input=str(holdout), policy=a.policy, out=str(Path(a.out_dir) / "holdout_eval.json")))
    print(f"\nDEMO COMPLETE in {time.perf_counter() - t0:.1f}s -> open {a.out_dir}/report.html")


def cmd_evaluate(a):
    """Precision/recall of the deterministic layer on any labelled JSONL file."""
    from .analysis import evaluate
    from .engine import audit_file
    from .policy import load_policy
    pol = load_policy(a.policy)
    audits = audit_file(a.input, a.policy, workers=1)
    ev = evaluate(audits, pol)
    _dump(ev, a.out)
    f = lambda x: "  n/a" if x is None else f"{x:5.3f}"
    print(f"   {'invariant':<9} {'support':>7} {'TP':>4} {'FP':>4} {'FN':>4} {'prec':>6} {'recall':>6}")
    for k, r in ev["per_invariant"].items():
        if r["support"] or r["fp"]:
            print(f"   {k:<9} {r['support']:>7} {r['tp']:>4} {r['fp']:>4} {r['fn']:>4} {f(r['precision']):>6} {f(r['recall']):>6}")
    m = ev["micro"]
    print(f"   micro: precision={f(m['precision'])} recall={f(m['recall'])} f1={f(m['f1'])}  -> {a.out}")
    return ev


def cmd_bench(a):
    """Latency percentiles (single core) and pool throughput."""
    from .engine import Auditor, audit_file
    from .models import Call
    from .synth import generate
    Path("data").mkdir(exist_ok=True)
    path = f"data/bench_{a.n}.jsonl"
    generate(a.n, path, seed=a.seed)
    calls = [Call.from_dict(json.loads(l)) for l in open(path, encoding="utf-8")]
    aud = Auditor.from_path(a.policy)
    lat = []
    for c in calls:
        t = time.perf_counter()
        aud.audit_call(c)
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    q = lambda p: lat[min(len(lat) - 1, int(p * len(lat)))]
    turns = sum(len(c.turns) for c in calls) / len(calls)
    print(f"single-core per-call latency over {len(lat):,} calls (mean {turns:.1f} turns):")
    print(f"   p50={q(.5):.3f} ms  p90={q(.9):.3f} ms  p99={q(.99):.3f} ms  p99.9={q(.999):.3f} ms  max={lat[-1]:.3f} ms")
    print(f"   single-core throughput: {len(lat) / (sum(lat) / 1000):,.0f} calls/s")
    import multiprocessing as mp
    for w in sorted({1, 2, mp.cpu_count()}):
        t = time.perf_counter()
        audit_file(path, a.policy, workers=w)
        dt = time.perf_counter() - t
        print(f"   batch pipeline workers={w}: {a.n / dt:,.0f} calls/s ({dt:.2f}s incl. JSON parse + IPC)")


def cmd_test(a):
    import pytest
    root = Path(__file__).resolve().parents[2]
    sys.exit(pytest.main(["-q", str(root / "tests")] + a.pytest_args))


def cmd_check(a):
    from .temporal import check, parse
    node = parse(a.formula)
    trace = [set(x.strip() for x in step.split(",") if x.strip()) for step in a.trace.split(";")]
    r = check(node, trace)
    print(f"formula : {node}\natoms   : {sorted(node.atoms())}\nholds   : {r.holds}"
          + ("" if r.holds else f"\nwitness : turn {r.witness}"))


def cmd_validate(a):
    from .policy import load_policy
    p = load_policy(a.policy)
    print(f"policy '{p.name}' v{p.version}: {len(p.invariants)} invariants OK")
    for i in p.invariants:
        extra = getattr(i, "formula", "") or getattr(i, "metric", "") or getattr(i, "tool", "") or getattr(i, "builtin", "") or ""
        print(f"  {i.id:<9} {i.severity:<9} {i.kind:<9} {extra}")


def cmd_single(a):
    from .engine import Auditor
    from .models import Call
    aud = Auditor.from_path(a.policy)
    res = aud.audit_call(Call.from_dict(json.loads(Path(a.call).read_text(encoding="utf-8"))))
    print(json.dumps(res.to_dict(), indent=2))


def cmd_serve(a):
    from .server import serve
    serve(a.policy, a.host, a.port)


def main(argv=None):
    p = argparse.ArgumentParser(prog="vasafe", description="Voice Agent Safety & Invariant Verification")
    sub = p.add_subparsers(dest="cmd", required=True)
    DEF_POLICY = default_policy_path()

    g = sub.add_parser("generate", help="generate synthetic calls with ground truth")
    g.add_argument("--n", type=int, default=100_000)
    g.add_argument("--out", default="data/calls.jsonl")
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--violation-rate", type=float, default=0.07)
    g.set_defaults(fn=cmd_generate)

    au = sub.add_parser("audit", help="audit a JSONL file of calls")
    au.add_argument("--input", default="data/calls.jsonl")
    au.add_argument("--policy", default=DEF_POLICY)
    au.add_argument("--out-dir", default="out")
    au.add_argument("--workers", type=int, default=0, help="0 = all cores")
    au.add_argument("--judge", choices=["policy", "none", "mock", "anthropic"], default="mock")
    au.add_argument("--judge-budget", type=int, default=None)
    au.add_argument("--baseline", default="v41")
    au.add_argument("--candidate", default="v42")
    au.add_argument("--fail-on-critical", action="store_true", help="exit 2 if any critical violation (CI use)")
    au.set_defaults(fn=cmd_audit)

    d = sub.add_parser("demo", help="ONE-COMMAND end-to-end demo (generate -> audit -> held-out eval)")
    d.add_argument("--n", type=int, default=100_000)
    d.add_argument("--seed", type=int, default=7)
    d.add_argument("--violation-rate", type=float, default=0.07)
    d.add_argument("--policy", default=DEF_POLICY)
    d.add_argument("--out-dir", default="out")
    d.add_argument("--workers", type=int, default=0)
    d.add_argument("--holdout", default="data/holdout/holdout_calls.jsonl")
    d.set_defaults(fn=cmd_demo)

    ev = sub.add_parser("evaluate", help="precision/recall on a labelled JSONL file (e.g. held-out set)")
    ev.add_argument("--input", default="data/holdout/holdout_calls.jsonl")
    ev.add_argument("--policy", default=DEF_POLICY)
    ev.add_argument("--out", default="out/holdout_eval.json")
    ev.set_defaults(fn=cmd_evaluate)

    bn = sub.add_parser("bench", help="latency percentiles + throughput benchmark")
    bn.add_argument("--n", type=int, default=20_000)
    bn.add_argument("--seed", type=int, default=99)
    bn.add_argument("--policy", default=DEF_POLICY)
    bn.set_defaults(fn=cmd_bench)

    ts = sub.add_parser("test", help="run the automated invariant test suite")
    ts.add_argument("pytest_args", nargs=argparse.REMAINDER)
    ts.set_defaults(fn=cmd_test)

    c = sub.add_parser("check", help="evaluate a temporal formula on a trace")
    c.add_argument("formula")
    c.add_argument("--trace", required=True, help='turns separated by ";" atoms by "," e.g. "a;b,c;;d"')
    c.set_defaults(fn=cmd_check)

    v = sub.add_parser("validate", help="validate a policy file")
    v.add_argument("--policy", default=DEF_POLICY)
    v.set_defaults(fn=cmd_validate)

    s1 = sub.add_parser("audit-call", help="audit one call JSON file")
    s1.add_argument("call")
    s1.add_argument("--policy", default=DEF_POLICY)
    s1.set_defaults(fn=cmd_single)

    sv = sub.add_parser("serve", help="run the real-time audit HTTP service")
    sv.add_argument("--policy", default=DEF_POLICY)
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8080)
    sv.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
