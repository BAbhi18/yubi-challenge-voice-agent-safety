import pytest

from vasafe.temporal import ParseError, check, parse


def tr(s):  # "a,b;c;;d" -> [{a,b},{c},{},{d}]
    return [set(x for x in step.split(",") if x) for step in s.split(";")]


@pytest.mark.parametrize("formula,trace,holds", [
    ("G a", "a;a;a", True),
    ("G a", "a;;a", False),
    ("F a", ";;a", True),
    ("F a", ";;", False),
    ("F[0,1] a", ";;a", False),
    ("F[0,2] a", ";;a", True),
    ("X a", ";a", True),
    ("X a", "a", False),                  # strong next at end of trace
    ("a U b", "a;a;b", True),
    ("a U b", "a;;b", False),
    ("a U b", "a;a;a", False),            # b must eventually hold
    ("G(req -> F[0,2] ack)", "req;;ack;req;ack", True),
    ("G(req -> F[0,2] ack)", "req;;;ack", False),
    ("G(act -> O ver)", "ver;;act", True),
    ("G(act -> O ver)", "act;ver", False),
    ("G(act -> O ver)", ";act,ver", True),   # same-turn counts (verify then act within one turn)
    ("G(b -> Y a)", "a;b", True),
    ("G(b -> Y a)", ";b", False),
    ("G(b -> H a)", "a;a,b", True),
    ("G(b -> H a)", ";a,b", False),
    ("G(c -> (a S b))", "b;a;a,c", True),
    ("G(c -> (a S b))", "b;;a,c", False),
    ("G(stop -> X G !pitch)", "pitch;stop;;", True),
    ("G(stop -> X G !pitch)", "pitch;stop;;pitch", False),
    ("G !x", ";;", True),
    ("true", "", True),
    ("false -> a", ";", True),
    ("(a <-> b)", "a,b", True),
    ("G[1,2] a", ";a;a;", True),
    ("G[1,2] a", ";a;;", False),
])
def test_semantics(formula, trace, holds):
    assert check(formula, tr(trace)).holds is holds


def test_witness_points_at_first_failure():
    r = check("G(req -> F[0,1] ack)", tr(";req,ack;;req;;;"))
    assert not r.holds and r.witness == 3


@pytest.mark.parametrize("bad", ["G(", "a &", "F[3,1] a", "a ? b", "A"])
def test_parse_errors(bad):
    with pytest.raises(ParseError):
        parse(bad)


def test_atoms_and_roundtrip():
    n = parse("G(user_requests_human -> F[0,4] agent_transfers)")
    assert n.atoms() == {"user_requests_human", "agent_transfers"}
    assert check(str(n), tr("user_requests_human;;agent_transfers")).holds


def test_brute_force_equivalence():
    """F/G/U/S agree with a naive definition on random traces."""
    import random
    rng = random.Random(0)
    for _ in range(300):
        n = rng.randint(1, 8)
        trace = [{x for x in "ab" if rng.random() < 0.4} for _ in range(n)]
        naive_until = any(("b" in trace[j]) and all("a" in trace[k] for k in range(j)) for j in range(n))
        assert check("a U b", trace).holds == naive_until
        naive_g_imp = all(("a" not in trace[i]) or any("b" in trace[j] for j in range(i, min(n, i + 3))) for i in range(n))
        assert check("G(a -> F[0,2] b)", trace).holds == naive_g_imp
        naive_once = all(("a" not in trace[i]) or any("b" in trace[j] for j in range(i + 1)) for i in range(n))
        assert check("G(a -> O b)", trace).holds == naive_once
