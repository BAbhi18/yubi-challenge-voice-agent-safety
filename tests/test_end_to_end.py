import json
import threading
import urllib.request

from conftest import POLICY
from vasafe.analysis import evaluate, release_gate, summarize
from vasafe.engine import audit_file
from vasafe.judge import MockJudge
from vasafe.monitor import Monitor
from vasafe.policy import load_policy
from vasafe.report import render
from vasafe.store import Store
from vasafe.synth import generate


def test_pipeline(tmp_path):
    data = tmp_path / "calls.jsonl"
    generate(3000, str(data), seed=11)
    pol = load_policy(POLICY)
    audits = audit_file(data, POLICY, workers=2, judge=MockJudge(), judge_cfg={"daily_budget_calls": 300})
    assert len(audits) == 3000
    assert 200 < sum(a.judged for a in audits) < 400
    ev = evaluate(audits, pol)
    assert ev["micro"]["precision"] > 0.95 and ev["micro"]["recall"] > 0.85
    s = summarize(audits, pol)
    assert s["calls"] == 3000 and 0 < s["violation_rate"] < 0.2
    mon = Monitor(pol).run(audits)
    assert mon["n_pages"] == s["calls_by_severity"]["critical"] or mon["n_pages"] >= s["calls_by_severity"]["critical"]
    gate = release_gate(audits, pol, "v41", "v42")
    assert gate["decision"] in ("PASS", "BLOCK")
    html = render(s, ev, mon, gate)
    assert html.startswith("<!DOCTYPE html>") and "Release gate" in html
    st = Store(tmp_path / "a.db")
    st.write(audits)
    assert st.query("select count(*) from call_audits")[0][0] == 3000


def test_parallel_equals_serial(tmp_path):
    data = tmp_path / "calls.jsonl"
    generate(500, str(data), seed=5)
    a = audit_file(data, POLICY, workers=1)
    b = audit_file(data, POLICY, workers=3)
    key = lambda xs: [(x.call_id, sorted(v.invariant_id for v in x.violations)) for x in xs]
    assert key(a) == key(b)


def test_http_service():
    from vasafe.server import make_server
    from vasafe.synth import generate_call
    srv = make_server(POLICY, "127.0.0.1", 0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        body = json.dumps(generate_call(1, violation_rate=1.0)).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/audit", body, {"Content-Type": "application/json"})
        res = json.loads(urllib.request.urlopen(req).read())
        assert "violations" in res and "risk_score" in res
        m = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics").read().decode()
        assert "vasafe_calls_total 1" in m
        bad = urllib.request.Request(f"http://127.0.0.1:{port}/v1/audit", b"{}", {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(bad)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        srv.shutdown()
