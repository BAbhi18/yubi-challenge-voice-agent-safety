import random

from vasafe.judge import calibrate_gain, inclusion_prob, selected
from vasafe.stats import (CUSUM, SPRT, calls_needed_to_certify, horvitz_thompson, two_proportion_ztest, wilson_ci,
                          zero_failure_upper_bound)


def test_wilson():
    p, lo, hi = wilson_ci(10, 1000)
    assert lo < 0.01 < hi and abs(p - 0.01) < 1e-12
    assert wilson_ci(0, 0) == (0.0, 0.0, 1.0)


def test_zero_failure_bounds():
    assert abs(zero_failure_upper_bound(300_000) * 300_000 - 3) < 0.01   # rule of three
    assert 299_000 < calls_needed_to_certify(1e-5) < 300_000


def test_sprt_detects_degradation_and_stays_quiet_when_healthy():
    rng = random.Random(1)
    s = SPRT(0.01, 0.03, alpha=0.001, beta=0.01)
    healthy_alarms = sum(s.update(int(rng.random() < 0.01)) == "alarm" for _ in range(50_000))
    assert healthy_alarms <= 2
    s = SPRT(0.01, 0.03, alpha=0.001, beta=0.01)
    for n in range(1, 10_000):
        if s.update(int(rng.random() < 0.03)) == "alarm":
            break
    assert n < 3 * s.expected_samples_h1()


def test_cusum():
    c = CUSUM(0.01)
    assert not any(c.update(10, 1000) for _ in range(20))
    assert any(c.update(30, 1000) for _ in range(5))


def test_ztest():
    z, p = two_proportion_ztest(100, 10_000, 160, 10_000)
    assert z > 3 and p < 0.001
    assert two_proportion_ztest(100, 10_000, 100, 10_000)[1] == 0.5


def test_ht_estimator_is_unbiased_under_risk_sampling():
    rng = random.Random(3)
    N = 50_000
    risk = [rng.choice([0.2, 0.2, 0.2, 3.0]) for _ in range(N)]
    y = [int(rng.random() < (0.30 if r > 1 else 0.01)) for r in risk]   # violations concentrate in risky calls
    gain = calibrate_gain(risk, 2000, 0.005)
    pis = [inclusion_prob(r, gain, 0.005) for r in risk]
    assert abs(sum(pis) - 2000) < 5
    sample = [(y[i], pis[i]) for i in range(N) if selected(f"c{i}", pis[i])]
    est, lo, hi = horvitz_thompson(sample, N)
    truth = sum(y) / N
    assert lo <= truth <= hi
    naive = sum(v for v, _ in sample) / len(sample)
    assert abs(est - truth) < abs(naive - truth)    # naive sample mean is badly biased
