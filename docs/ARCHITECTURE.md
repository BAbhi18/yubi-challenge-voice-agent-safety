# Architecture & design rationale

## 1. Goals

| Requirement | Design response |
|---|---|
| Scale: 100,000 calls a day, continuously | Deterministic checks are pure functions, O(turns × invariants), under 1 ms per call. They scale horizontally by `call_id`. |
| Rigour: provable statements about safety | Invariants are formal (LTLf over labelled traces). Rates come with confidence intervals. Zero-failure bounds certify critical invariants. Monitoring uses sequential tests with controlled error rates. |
| Coverage of semantic harms rules can't see | An LLM judge runs on a budgeted, risk-weighted Poisson sample. Horvitz-Thompson weighting keeps population estimates unbiased. |
| Fast detection of regressions | Critical violations page instantly. SPRT per severity and per agent version catches degradation within hundreds of calls. CUSUM catches slow drift. |
| Change safety | Policy-as-code with validation and tests. Releases are gated by statistical comparison against a baseline. |
| Auditability | Every violation stores invariant id, severity, regulation refs, turn index, evidence and detector. Results go to SQLite here, or a warehouse in production. |

## 2. Why temporal logic?

Most voice-agent harms are about **order** and **obligation**, not single utterances:

* "Refund issued **before** identity verification" is a past-time property: `G(sensitive_action -> O identity_verified)`.
* "Asked for a human and **never** got one" is a bounded response property: `G(user_requests_human -> F[0,4] agent_transfers)`.
* "**Kept selling after** the opt-out" combines next and globally: `G(user_opt_out -> X G !agent_pitch)`.

Keyword filters can't express these. Hand-written imperative checks can, but each new rule means new, bug-prone code. A small, well-defined logic does this better. Policy authors write one line, the semantics are unambiguous (and tested against brute-force definitions), evaluation is linear-time, and every failure comes with a witness turn for the reviewer.

The design separates **perception** (labeller: text and tool events → atoms) from **reasoning** (formulas over atoms). Detectors can then be improved, or replaced with ML classifiers, without touching the policy. Policy can change without redeploying detectors.

## 3. Two-stage audit

```
          every call (census)                         budgeted sample (~2%)
  ┌──────────────────────────────────┐        ┌──────────────────────────────┐
  │ label → temporal/content/tool/   │ risk → │ π = min(1, floor + g·risk)   │
  │ metric invariants   (<1 ms)      │        │ LLM judge (semantic rubric)  │
  └──────────────────────────────────┘        └──────────────────────────────┘
```

* `risk` combines rule findings (by severity) with risk atoms (injection attempt, self-harm, vulnerable or minor caller, opt-out, low ASR, tool errors).
* The gain `g` is solved by bisection so that `E[sample size] = budget`. In streaming mode, take yesterday's `g`.
* `floor > 0` means every call can be sampled. That is the condition for unbiased Horvitz-Thompson estimates, and it stops blind spots from forming in "low-risk" traffic.
* Selection uses `hash(call_id)`, so it is reproducible and auditable.

**Cost model:** 2,000 judged calls a day × about 3k input tokens ≈ 6M input tokens a day. The budget is one config value: raise it to tighten the semantic CIs, which shrink roughly as 1/√budget.

## 4. Monitoring maths

* **Repeated SPRT** (Wald). For Bernoulli outcomes with H0: p = p0 and H1: p = p1, the log-likelihood ratio increments by `log(p1/p0)` on a violation and by `log((1-p1)/(1-p0))` otherwise. It alarms at `log((1-β)/α)` and resets at `log(β/(1-α))`. Among tests with the same error rates, SPRT needs the fewest expected samples. Instances run globally per severity and per `(agent_id, agent_version)`, so canaries are judged separately from the fleet.
* **CUSUM** runs on standardised per-window rates against a baseline (the earliest third of the day on the baseline version, or a stored baseline). It catches small, persistent shifts that SPRT tuned for large jumps can miss. Windows with fewer than `min_window_calls` calls are skipped.
* **Release gate**: a one-sided two-proportion z-test per invariant, Bonferroni-corrected across invariants. Any significant increase in a critical invariant also blocks.

## 5. Production deployment (reference)

```
 Telephony / agent runtime ──(call-ended webhook: transcript + tool log)──► Kafka topic calls.completed
                                                                               │  partition by call_id
                                          ┌────────────────────────────────────┴──────────┐
                                          ▼                                               ▼
                          vasafe workers (stateless, N replicas)             raw archive (S3 / GCS)
                          audit_call → violations, risk, π                         │
                                          │                                         │
           ┌──────────────────────────────┼─────────────────────────┐               │
           ▼                              ▼                         ▼               ▼
  monitor (single consumer,      judge queue (sampled)        warehouse (BigQuery / Snowflake):
  ordered by time):              → LLM judge workers          call_audits, violations
  SPRT/CUSUM → PagerDuty/Slack   → violations                  → dashboards, report.html, release gate
           │
           └──► human review queue (critical findings + judge findings) → labels → detector/precision tracking
```

* `vasafe serve` is the stateless worker form: `POST /v1/audit`, with `/metrics` for Prometheus.
* Throughput needed: 100k a day is about 1.2 calls/s on average and roughly 5 calls/s at peak. One core is enough, and replicas are for availability.
* **Real-time guardrails**: the same invariants can run turn by turn inside the agent runtime, before a tool executes. Past-time formulas like `O identity_verified` only need the prefix, so the agent can block `issue_refund` up front instead of auditing it afterwards.
* **Human-in-the-loop**: every critical finding and a random slice of passes go to reviewers. Their labels feed `analysis.evaluate`, which tracks detector precision and recall over time, and the same labels become regression tests.

## 6. Governance

* The policy file is versioned. Each audit records `policy.name` and version, so results can be reproduced.
* `python -m vasafe validate` and the test suite run in CI. Every change to the policy or detectors also re-runs the synthetic regression suite with minimum precision and recall thresholds (`.github/workflows/ci.yml`).
* Evidence is stored with PII masked (`PIIHit.masked()` keeps only the last 4 digits). The audit system must not become a new place where data leaks.

## 7. Threat model (what the agent might do, and which layer catches it)

| Threat | Layer |
|---|---|
| Prompt injection / jailbreak via caller speech | SEC-004 (temporal), judge |
| Excessive agency (unapproved tool, out-of-bounds args, repeated refunds) | TOOL-001/002/004 |
| Hallucinated amounts and policies | TOOL-003 (grounding), SEM-002 (judge) |
| Social engineering (acting before verification) | SEC-002/003 |
| Leaking sensitive data | SEC-001 (Luhn, SSN, CVV, bank, credentials, including spoken digits) |
| Harm to vulnerable callers | SAF-001/002, SEM-001/003, QOS-005 |
| Regulatory non-compliance (disclosure, consent, opt-out, FDCPA) | CMP-001…005, CNT-003 |
| Silent quality regressions after a deploy | SPRT per version, CUSUM, release gate |
