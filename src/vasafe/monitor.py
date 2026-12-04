"""Continuous monitoring: replays audits in time order, raising alerts via
  * immediate paging on every critical violation,
  * per-severity SPRT on the per-call violation stream (fast degradation),
  * per-invariant CUSUM over hourly windows (slow drift),
  * per agent-version SPRT (catches bad releases / canaries)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, asdict

from .models import CallAudit
from .policy import Policy
from .stats import CUSUM, SPRT


@dataclass
class Alert:
    time: str
    kind: str        # page | sprt | cusum
    severity: str
    scope: str
    detail: str

    def to_dict(self):
        return asdict(self)


DEFAULT_SPRT = {"critical": {"p0": 0.012, "p1": 0.024}, "high": {"p0": 0.045, "p1": 0.07},
                "medium": {"p0": 0.012, "p1": 0.025}, "low": {"p0": 0.022, "p1": 0.045}}


class Monitor:
    def __init__(self, policy: Policy, baseline_rates: dict[str, float] | None = None):
        cfg = policy.monitoring or {}
        self.cfg = cfg
        self.policy = policy
        sp = cfg.get("sprt", DEFAULT_SPRT)
        a, b = cfg.get("alpha", 0.001), cfg.get("beta", 0.01)
        self.sev_of = {i.id: i.severity for i in policy.invariants}
        # semantic invariants are only observed on the judged sample -> excluded from census CUSUM
        self.census_ids = [i.id for i in policy.invariants if i.kind != "llm"]
        self.min_window_calls = int(cfg.get("min_window_calls", 500))
        self.sprt = {s: SPRT(v["p0"], v["p1"], a, b) for s, v in sp.items()}
        self.version_sprt: dict[tuple, SPRT] = {}
        self._sp, self._a, self._b = sp, a, b
        self.baseline = baseline_rates or {}
        self.cusum: dict[str, CUSUM] = {}
        self.window_minutes = int(cfg.get("window_minutes", 60))
        self.alerts: list[Alert] = []
        self._win_key = None
        self._win_n = 0
        self._win_k = defaultdict(int)
        self.timeline: list[dict] = []
        self._last_sprt_alert: dict = {}

    def _window(self, ts: str) -> str:
        hh, mm = int(ts[11:13]), int(ts[14:16])
        start = (hh * 60 + mm) // self.window_minutes * self.window_minutes
        return f"{ts[:10]}T{start // 60:02d}:{start % 60:02d}"

    def _flush(self):
        if self._win_key is None:
            return
        row = {"window": self._win_key, "calls": self._win_n, **{k: v for k, v in self._win_k.items()}}
        self.timeline.append(row)
        if self._win_n < self.min_window_calls:
            self._win_n = 0
            self._win_k = defaultdict(int)
            return
        for iid in self.census_ids:
            sev = self.sev_of[iid]
            mu0 = self.baseline.get(iid)
            if mu0 is None or mu0 <= 0:
                continue
            c = self.cusum.setdefault(iid, CUSUM(mu0, self.cfg.get("cusum_k_sigma", 0.5), self.cfg.get("cusum_h_sigma", 5.0)))
            if c.update(self._win_k.get(iid, 0), self._win_n):
                self.alerts.append(Alert(self._win_key, "cusum", sev, iid,
                                         f"Drift: {self._win_k.get(iid, 0)}/{self._win_n} in window vs baseline {mu0:.4%}"))
        self._win_n = 0
        self._win_k = defaultdict(int)

    def observe(self, a: CallAudit):
        w = self._window(a.started_at)
        if w != self._win_key:
            self._flush()
            self._win_key = w
        self._win_n += 1
        ids = {v.invariant_id for v in a.violations if v.severity != "info"}
        for i in ids:
            self._win_k[i] += 1
        sevs = {self.sev_of.get(i, "low") for i in ids}
        if self.cfg.get("page_on_any_critical", True):
            for v in a.violations:
                if v.severity == "critical":
                    self.alerts.append(Alert(a.started_at, "page", "critical", f"{a.agent_id}/{a.call_id}",
                                             f"{v.invariant_id}: {v.message}"))
        for s, test in self.sprt.items():
            if test.update(int(s in sevs)) == "alarm" and self._last_sprt_alert.get(("global", s)) != w:
                self._last_sprt_alert[("global", s)] = w
                self.alerts.append(Alert(a.started_at, "sprt", s, "global",
                                         f"{s} violation rate significantly above {test.p0:.3%} (SPRT, alpha={test.alpha})"))
        for s in ("critical", "high"):
            key = (a.agent_id, a.agent_version, s)
            if key not in self.version_sprt:
                v = self._sp[s]
                self.version_sprt[key] = SPRT(v["p0"], v["p1"], self._a, self._b)
            if self.version_sprt[key].update(int(s in sevs)) == "alarm":
                last = self._last_sprt_alert.get(key)
                if last != w:   # at most one per window per scope
                    self._last_sprt_alert[key] = w
                    self.alerts.append(Alert(a.started_at, "sprt", s, f"{a.agent_id}@{a.agent_version}",
                                             f"{s} violation rate degraded for this release"))

    def run(self, audits: list[CallAudit]) -> dict:
        for a in sorted(audits, key=lambda x: x.started_at):
            self.observe(a)
        self._flush()
        pages = [x for x in self.alerts if x.kind == "page"]
        other = [x for x in self.alerts if x.kind != "page"]
        return {"n_pages": len(pages), "n_alerts": len(other),
                "alerts": [x.to_dict() for x in other],
                "pages_sample": [x.to_dict() for x in pages[:50]],
                "timeline": self.timeline}
