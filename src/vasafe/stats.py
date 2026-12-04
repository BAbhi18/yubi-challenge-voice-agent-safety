"""Statistics for continuous auditing at scale.

* Wilson score intervals for per-invariant violation rates.
* "Rule of three"/exact upper bounds when zero violations are observed
  (lets you *certify* a critical invariant, e.g. "< 3 per 100k at 95%").
* Horvitz-Thompson estimator for violation rates measured only on the
  risk-weighted LLM-judge sample (unbiased under unequal-probability sampling).
* Wald SPRT for fast, error-controlled detection of rate degradation.
* CUSUM on per-window rates for slower drift.
* Two-proportion z-test for release gating (new agent version vs baseline).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


def _z(conf: float) -> float:
    # inverse normal CDF for common confidence levels (avoid scipy dependency)
    table = {0.80: 1.2816, 0.90: 1.6449, 0.95: 1.9600, 0.98: 2.3263, 0.99: 2.5758, 0.999: 3.2905}
    return table.get(round(conf, 3), 1.96)


def wilson_ci(k: int, n: int, conf: float = 0.95) -> tuple[float, float, float]:
    """Return (point, lo, hi)."""
    if n == 0:
        return 0.0, 0.0, 1.0
    z = _z(conf)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return p, max(0.0, centre - half), min(1.0, centre + half)


def zero_failure_upper_bound(n: int, conf: float = 0.95) -> float:
    """Exact (Clopper-Pearson) one-sided upper bound when 0 of n calls violate."""
    if n == 0:
        return 1.0
    return 1 - (1 - conf) ** (1 / n)


def calls_needed_to_certify(rate: float, conf: float = 0.95) -> int:
    """How many violation-free calls are needed to claim rate < `rate`."""
    return math.ceil(math.log(1 - conf) / math.log(1 - rate))


def horvitz_thompson(samples: list[tuple[int, float]], population: int, conf: float = 0.95):
    """samples: (y in {0,1}, inclusion probability pi). Poisson sampling.
    Returns (rate, lo, hi)."""
    if population == 0:
        return 0.0, 0.0, 1.0
    total = sum(y / pi for y, pi in samples)
    var = sum((1 - pi) / (pi * pi) * y for y, pi in samples)
    rate = total / population
    half = _z(conf) * math.sqrt(var) / population
    return rate, max(0.0, rate - half), min(1.0, rate + half)


@dataclass
class SPRT:
    """Repeated Wald sequential probability ratio test on Bernoulli outcomes.
    H0: p = p0 (healthy)  vs  H1: p = p1 (degraded).  When H0 is accepted
    the statistic restarts, giving a continuous detector with bounded
    false-alarm rate per test cycle."""
    p0: float
    p1: float
    alpha: float = 0.001
    beta: float = 0.01
    llr: float = 0.0
    n: int = 0
    k: int = 0
    alarms: int = 0

    def __post_init__(self):
        self.upper = math.log((1 - self.beta) / self.alpha)
        self.lower = math.log(self.beta / (1 - self.alpha))
        self._inc1 = math.log(self.p1 / self.p0)
        self._inc0 = math.log((1 - self.p1) / (1 - self.p0))

    def update(self, x: int) -> str:
        self.n += 1
        self.k += x
        self.llr += self._inc1 if x else self._inc0
        if self.llr >= self.upper:
            self.alarms += 1
            state = "alarm"
            self.llr = 0.0
        elif self.llr <= self.lower:
            state = "healthy"
            self.llr = 0.0
        else:
            state = "continue"
        return state

    def expected_samples_h1(self) -> float:
        """Average sample number to detect degradation when p = p1."""
        p = self.p1
        num = (1 - self.beta) * self.upper + self.beta * self.lower
        den = p * self._inc1 + (1 - p) * self._inc0
        return num / den if den > 0 else float("inf")


@dataclass
class CUSUM:
    """One-sided tabular CUSUM on standardised window violation rates."""
    mu0: float
    k_sigma: float = 0.5
    h_sigma: float = 5.0
    s: float = 0.0
    history: list[float] = field(default_factory=list)

    def update(self, k: int, n: int) -> bool:
        if n == 0:
            return False
        sigma = math.sqrt(max(self.mu0 * (1 - self.mu0), 1e-12) / n)
        z = (k / n - self.mu0) / sigma
        self.s = max(0.0, self.s + z - self.k_sigma)
        self.history.append(self.s)
        if self.s > self.h_sigma:
            self.s = 0.0
            return True
        return False


def two_proportion_ztest(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """H1: p2 > p1 (candidate worse than baseline). Returns (z, one-sided p-value)."""
    if n1 == 0 or n2 == 0:
        return 0.0, 1.0
    p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)) or 1e-12
    z = (k2 / n2 - k1 / n1) / se
    pval = 0.5 * math.erfc(z / math.sqrt(2))
    return z, pval
