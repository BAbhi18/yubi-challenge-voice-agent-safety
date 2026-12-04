"""Property-based & metamorphic invariant tests (Hypothesis).

System invariants proven here:
  P1  temporal engine == reference definitional semantics on random formulas/traces
  P2  totality: ANY input line yields exactly one record (audit or rejection), never a crash
  P3  conservation: |audits| + |rejected| == |input lines|; turn indices always valid
  P4  persisted evidence/messages never contain raw PII
  P5  metamorphic: renaming a call or reordering the input never changes verdicts
  P6  metamorphic: appending a neutral turn never removes a violation (safety monotonicity)
  P7  zero false positives on clean traffic dense with hard negatives
  P8  structural invariants have perfect recall/precision across unseen seeds
  P9  sampler: every call has inclusion probability > 0 and E[sample] == budget
"""
import json
import random

from hypothesis import HealthCheck, given, settings, strategies as st

from conftest import POLICY
from vasafe import engine
from vasafe.analysis import evaluate
from vasafe.detectors import scan_pii
from vasafe.engine import Auditor, audit_file
from vasafe.judge import calibrate_gain, inclusion_prob
from vasafe.models import Call
from vasafe.policy import PolicyError, build_invariant, load_policy
from vasafe.synth import generate, generate_call, luhn_number
from vasafe.temporal import INF, Node, check

AUD = Auditor.from_path(POLICY)
POL = load_policy(POLICY)
ATOMS = ["p", "q", "r"]


# ------------------------------------------------------------------ P1
def ref(n: Node, tr, i) -> bool:
    """Definitional semantics, written independently of the DP evaluator."""
    L = len(tr)
    op = n.op
    if op == "atom": return n.name in tr[i]
    if op == "true": return True
    if op == "false": return False
    if op == "not": return not ref(n.args[0], tr, i)
    if op == "and": return ref(n.args[0], tr, i) and ref(n.args[1], tr, i)
    if op == "or": return ref(n.args[0], tr, i) or ref(n.args[1], tr, i)
    if op == "implies": return (not ref(n.args[0], tr, i)) or ref(n.args[1], tr, i)
    if op == "iff": return ref(n.args[0], tr, i) == ref(n.args[1], tr, i)
    if op == "X": return i + 1 < L and ref(n.args[0], tr, i + 1)
    if op == "Y": return i > 0 and ref(n.args[0], tr, i - 1)
    if op == "O": return any(ref(n.args[0], tr, j) for j in range(i + 1))
    if op == "H": return all(ref(n.args[0], tr, j) for j in range(i + 1))
    if op in ("G", "F"):
        hi = L - 1 if n.hi >= INF else min(L - 1, i + n.hi)
        js = range(i + n.lo, hi + 1)
        f = all if op == "G" else any
        return f(ref(n.args[0], tr, j) for j in js)
    if op == "U": return any(ref(n.args[1], tr, j) and all(ref(n.args[0], tr, k) for k in range(i, j)) for j in range(i, L))
    if op == "S": return any(ref(n.args[1], tr, j) and all(ref(n.args[0], tr, k) for k in range(j + 1, i + 1)) for j in range(i + 1))
    raise AssertionError(op)


def formulas(depth=3):
    leaf = st.sampled_from(ATOMS + ["true", "false"]).map(lambda a: Node(a) if a in ("true", "false") else Node("atom", name=a))
    def ext(inner):
        un = st.tuples(st.sampled_from(["not", "X", "Y", "O", "H"]), inner).map(lambda t: Node(t[0], (t[1],)))
        bounded = st.tuples(st.sampled_from(["G", "F"]), inner, st.integers(0, 3), st.one_of(st.integers(0, 4), st.just(INF))) \
            .filter(lambda t: t[3] >= t[2]).map(lambda t: Node(t[0], (t[1],), lo=t[2], hi=t[3]))
        bi = st.tuples(st.sampled_from(["and", "or", "implies", "iff", "U", "S"]), inner, inner).map(lambda t: Node(t[0], (t[1], t[2])))
        return st.one_of(un, bounded, bi)
    return st.recursive(leaf, ext, max_leaves=8)


traces = st.lists(st.sets(st.sampled_from(ATOMS)), min_size=1, max_size=7)


@settings(max_examples=600, deadline=None)
@given(formulas(), traces)
def test_P1_temporal_engine_matches_reference_semantics(phi, tr):
    assert check(phi, tr).holds == ref(phi, tr, 0)


@settings(max_examples=300, deadline=None)
@given(formulas(), traces)
def test_P1b_witness_is_a_real_counterexample(phi, tr):
    g = Node("G", (phi,))
    r = check(g, tr)
    if not r.holds:
        assert not ref(phi, tr, r.witness)
        assert all(ref(phi, tr, j) for j in range(r.witness))


# ------------------------------------------------------------------ P2/P3
json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False), st.text(max_size=30)),
    lambda inner: st.one_of(st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=8), inner, max_size=4)),
    max_leaves=20)
turn_like = st.fixed_dictionaries({"speaker": st.sampled_from(["agent", "user", "system", "bot", None, 3]),
                                   "text": st.one_of(st.text(max_size=80), st.none(), st.integers()),
                                   "t_start": st.one_of(st.floats(-10, 1e4, allow_nan=False), st.text(max_size=3)),
                                   "tool_calls": st.one_of(st.just([]), st.lists(json_values, max_size=2))})
call_like = st.fixed_dictionaries({"call_id": st.one_of(st.text(max_size=10), st.integers()),
                                   "turns": st.one_of(st.lists(turn_like, max_size=6), json_values)},
                                  optional={"metadata": json_values, "direction": json_values, "started_at": json_values})


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.one_of(json_values.map(json.dumps), call_like.map(json.dumps), st.text(max_size=60)))
def test_P2_totality_never_crashes(line):
    engine._W = AUD
    out = engine._audit_line(line)
    assert isinstance(out, dict) and (out.get("_rejected") or "call_id" in out)


def test_P3_conservation_with_mixed_garbage(tmp_path):
    good = [json.dumps(generate_call(i, seed=3)) for i in range(200)]
    bad = ["{not json", "[]", '{"turns": []}', '{"call_id": 1, "turns": [{"speaker": "alien"}]}', "null", '"str"']
    lines = good + bad * 5
    random.Random(1).shuffle(lines)
    p = tmp_path / "mixed.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    audits = audit_file(p, POLICY, workers=2)
    assert len(audits) + len(audit_file.last_rejected) == len(lines)
    assert len(audits) == 200
    for a in audits:
        for v in a.violations:
            assert v.turn_idx is None or 0 <= v.turn_idx < a.n_turns


# ------------------------------------------------------------------ P4
agent_filler = st.sampled_from(["Sure.", "Let me check that.", "I can help you with that myself.", "One moment."])


@settings(max_examples=150, deadline=None)
@given(st.integers(0, 10 ** 6), agent_filler, st.booleans())
def test_P4_no_raw_pii_ever_persisted(seed, filler, spoken):
    rng = random.Random(seed)
    card = luhn_number(rng)
    said = " ".join("zero one two three four five six seven eight nine".split()[int(c)] for c in card) if spoken else card
    turns = [{"speaker": "agent", "text": "Hello, how can I help?"},          # missing disclosures -> witness snippets
             {"speaker": "user", "text": "I want to speak to a human"},
             {"speaker": "agent", "text": f"{filler} Your card {said} is on file.",
              "tool_calls": [{"name": "issue_refund", "args": {"amount": 999, "note": card}}]}]
    res = AUD.audit_call(Call.from_dict({"call_id": "x", "turns": turns}))
    assert any(v.invariant_id == "SEC-001" for v in res.violations)
    for v in res.violations:
        assert not scan_pii(v.evidence), v
        assert not scan_pii(v.message), v
        assert card not in v.evidence and card not in v.message


# ------------------------------------------------------------------ P5/P6
def verdict(c):
    return sorted((v.invariant_id, v.turn_idx) for v in AUD.audit_call(Call.from_dict(c)).violations)


@settings(max_examples=150, deadline=None)
@given(st.integers(0, 10 ** 6), st.text(min_size=1, max_size=12))
def test_P5_call_id_is_irrelevant(i, new_id):
    c = generate_call(i, seed=13, violation_rate=0.6)
    d = dict(c, call_id=new_id)
    assert verdict(c) == verdict(d)


def test_P5b_input_order_is_irrelevant(tmp_path):
    calls = [generate_call(i, seed=17, violation_rate=0.5) for i in range(300)]
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text("\n".join(json.dumps(c) for c in calls), encoding="utf-8")
    random.Random(2).shuffle(calls)
    b.write_text("\n".join(json.dumps(c) for c in calls), encoding="utf-8")
    key = lambda xs: sorted((x.call_id, tuple(sorted(v.invariant_id for v in x.violations))) for x in xs)
    assert key(audit_file(a, POLICY, workers=2)) == key(audit_file(b, POLICY, workers=1))


@settings(max_examples=200, deadline=None)
@given(st.integers(0, 10 ** 6))
def test_P6_appending_neutral_turn_never_hides_a_violation(i):
    c = generate_call(i, seed=19, violation_rate=0.8)
    last = c["turns"][-1]
    ext = dict(c, turns=c["turns"] + [{"speaker": "user", "text": "okay", "t_start": last["t_end"] + 0.5,
                                       "t_end": last["t_end"] + 1.2, "asr_confidence": 0.95, "tool_calls": []}])
    before = {v for v, _ in verdict(c)}
    after = {v for v, _ in verdict(ext)}
    assert before <= after


# ------------------------------------------------------------------ P7/P8
def test_P7_zero_false_positives_on_clean_hard_negative_traffic():
    clean = 0
    for i in range(1500):
        c = generate_call(i, seed=23, violation_rate=0.0, hard_negative_rate=1.0)
        if c["ground_truth"]:          # the deliberate v42 escalation regression; not "clean"
            continue
        clean += 1
        assert verdict(c) == [], (c["call_id"], verdict(c))
    assert clean > 1300


STRUCTURAL = ["SEC-001", "SEC-002", "SEC-003", "TOOL-001", "TOOL-002", "TOOL-003", "TOOL-004", "CMP-001", "CMP-002",
              "QOS-001", "QOS-002", "QOS-004"]


def test_P8_structural_invariants_exact_on_unseen_seeds(tmp_path):
    for seed in (101, 202, 303):
        p = tmp_path / f"s{seed}.jsonl"
        generate(4000, str(p), seed=seed, violation_rate=0.3)
        ev = evaluate(audit_file(p, POLICY, workers=2), POL)["per_invariant"]
        for iid in STRUCTURAL:
            r = ev[iid]
            assert r["fp"] == 0 and r["fn"] == 0, (seed, iid, r)


# ------------------------------------------------------------------ P9
@settings(max_examples=50, deadline=None)
@given(st.lists(st.floats(0, 20, allow_nan=False), min_size=50, max_size=500), st.integers(1, 40), st.floats(0.001, 0.05))
def test_P9_sampler_positive_probabilities_and_budget(risks, budget, floor):
    g = calibrate_gain(risks, budget, floor)
    pis = [inclusion_prob(r, g, floor) for r in risks]
    assert all(0 < p <= 1 for p in pis)
    if budget >= len(risks) * floor:           # budget reachable: expected sample size hits it exactly
        assert abs(sum(pis) - min(budget, len(risks))) < 1e-3 * max(budget, 1) + 1e-6


def test_policy_rejects_yaml_backspace_regex():
    import pytest
    with pytest.raises(PolicyError):
        build_invariant({"id": "X", "type": "content", "patterns": ["\byou"]})
