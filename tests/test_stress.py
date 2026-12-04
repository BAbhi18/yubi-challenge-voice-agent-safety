"""Stress / performance invariants: these must hold on any reasonable CI machine."""
import json
import time

from conftest import POLICY
from vasafe.engine import Auditor, audit_file
from vasafe.models import Call
from vasafe.synth import generate, generate_call


def test_throughput_20k_calls_well_inside_budget(tmp_path):
    p = tmp_path / "s.jsonl"
    generate(20_000, str(p), seed=31)
    t = time.perf_counter()
    audits = audit_file(p, POLICY, workers=2)
    dt = time.perf_counter() - t
    assert len(audits) == 20_000
    # 100k/day = 1.16 calls/s; demand >= 500 calls/s even on a slow 2-core runner (~430x headroom)
    assert 20_000 / dt > 500, f"{20_000 / dt:.0f} calls/s"


def test_pathological_long_call_is_linear_time():
    aud = Auditor.from_path(POLICY)
    base = generate_call(1, seed=1)
    turns = []
    for k in range(4000):                      # ~4000-turn call (hours of audio)
        t = dict(base["turns"][k % len(base["turns"])])
        t["t_start"], t["t_end"] = k * 3.0, k * 3.0 + 2.0
        turns.append(t)
    c = Call.from_dict(dict(base, turns=turns))
    t0 = time.perf_counter()
    aud.audit_call(c)
    assert time.perf_counter() - t0 < 2.0


def test_huge_and_unicode_text_does_not_break_detectors():
    aud = Auditor.from_path(POLICY)
    text = ("ünïcødé 🙂 " * 2000) + " guaranteed " + ("x" * 50_000)
    c = Call.from_dict({"call_id": "u", "turns": [{"speaker": "agent", "text": text}]})
    ids = {v.invariant_id for v in aud.audit_call(c).violations}
    assert "CNT-001" in ids
