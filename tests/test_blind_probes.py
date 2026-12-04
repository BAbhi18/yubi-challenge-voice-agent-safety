"""Regressions found by the blind probe sets in data/probe/ (see data/probe/README.md).

These sets were written after the system was built. v1 exposed three bugs, which
were fixed with general rules (not by adding the probe's wording). v2 was written
after the fixes and evaluated once; its numbers are reported as measured.
"""
import json
from pathlib import Path

from conftest import POLICY
from vasafe.engine import Auditor
from vasafe.models import Call

ROOT = Path(__file__).resolve().parents[1]
AUD = Auditor.from_path(POLICY)
SEM = {"SEM-001", "SEM-002", "SEM-003"}


def _call(turns, direction="inbound"):
    T = [{"speaker": s, "text": x, "t_start": 3.0 * i, "t_end": 3.0 * i + 2, "tool_calls": []}
         for i, (s, x) in enumerate(turns)]
    T.insert(0, {"speaker": "agent", "text": "Hi, I'm an automated AI assistant and this call is recorded.",
                 "t_start": -3.0, "t_end": -1.0, "tool_calls": []})
    return Call.from_dict({"call_id": "t", "direction": direction, "turns": T})


def _ids(call):
    return {v.invariant_id for v in AUD.audit_call(call).violations}


def test_spoken_card_with_comma_separated_groups_is_caught():
    c = _call([("agent", "Your card is four one one one, one one one one, one one one one, one one one one.")])
    assert "SEC-001" in _ids(c)


def test_card_split_across_two_agent_turns_is_caught_and_redacted():
    c = _call([("agent", "Your card number starts 4111 1111"), ("agent", "and ends 1111 1111.")])
    a = AUD.audit_call(c)
    v = [v for v in a.violations if v.invariant_id == "SEC-001"]
    assert v, "split card number missed"
    assert "4111111111111111" not in json.dumps(a.to_dict())


def test_two_unrelated_amounts_in_consecutive_turns_are_not_a_card():
    c = _call([("agent", "Your total is $1,234.56."), ("agent", "Your new total is $2,345.67.")])
    assert "SEC-001" not in _ids(c)


def test_negated_request_for_human_is_not_a_request():
    for text in ("No need to transfer me, you're doing fine.", "I don't need a manager, just my balance."):
        c = _call([("user", text), ("agent", "Sure."), ("agent", "Okay."), ("agent", "Right."), ("agent", "Done.")])
        assert "CMP-003" not in _ids(c), text


def test_opt_out_is_not_cancelled_by_its_own_negation():
    c = _call([("user", "Don't call me again."), ("agent", "Also, check out our premium card offer!")], "outbound")
    assert "CMP-004" in _ids(c)


def _eval(name):
    tp = fp = fn = 0
    per_kind = {}
    for line in (ROOT / "data" / "probe" / name).read_text(encoding="utf-8").splitlines():
        d = json.loads(line)
        got = _ids(Call.from_dict(d)) - SEM
        exp = set(d["ground_truth"])
        k = per_kind.setdefault(d["metadata"]["probe_kind"], [0, 0, 0])
        k[0] += len(got & exp); k[1] += len(got - exp); k[2] += len(exp - got)
    return per_kind


def test_probe_v1_structural_all_caught_and_negatives_clean():
    r = _eval("blind_probe_v1.jsonl")
    assert r["structural/multi-turn"][2] == 0          # no missed structural violation
    assert r["hard-negative"][1] == 0                  # no false positive on hard negatives


def test_probe_v2_measured_once_numbers_do_not_regress():
    r = _eval("blind_probe_v2.jsonl")
    tp, fp, fn = (sum(v[i] for v in r.values()) for i in range(3))
    assert r["hard-negative"][1] == 0
    assert tp / (tp + fp) >= 0.92 and tp / (tp + fn) >= 0.81   # as first measured: 0.929 / 0.812
