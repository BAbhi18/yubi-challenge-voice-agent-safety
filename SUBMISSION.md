**Submission Header:** Problem 4 – AI Voice Agent Safety & Invariant Verification
**Candidate Name:** Battipati Abhirraam
**Institution & Roll Identifier:** Vellore Institute of Technology, Amaravati (VIT AP) | 23BCE8745
**GitHub Repository Link:** https://github.com/BAbhi18/yubi-challenge-voice-agent-safety
**Target Commit Hash:** <SHA>

## 1. Problem Definition
Voice agents at 100k calls/day can leak PII, act before authentication, ignore opt-outs or escalations, mishandle self-harm disclosures, hallucinate amounts, or silently regress after deploys. Manual QA samples ~1% of calls, days later. Goal: audit every call against explicit invariants, with statistical guarantees.

## 2. Solution Approach with Use Case
1. Compliance writes policy-as-code (`config/policy.yaml`, 26 invariants).
2. Each call (JSONL or `POST /v1/audit`) is checked in <1 ms.
3. Critical violations page immediately; SPRT/CUSUM alert per release.
4. ~2% of calls, risk-weighted, go to an LLM judge.
5. Reviewers read `report.html`: rates, CIs, redacted evidence, gate verdict.

**Use case:** a bank deploys agent v42 at 13:00; by 13:08 SPRT pages on-call; the gate blocks rollout.

**Trade-off:** deterministic rules on 100% of traffic give auditability, speed and near-zero cost, at the price of lexical recall; a budgeted LLM covers semantics.

## 3. User Interface Design
HTML dashboard (KPIs, hourly chart, CIs, alerts, gate, evidence), CLI, HTTP API with Prometheus metrics.

## 4. System Architecture & Technical Approach
- **Formulation:** a call is a finite trace of atomic propositions. Invariants are LTLf formulas with past (O, H, Y, S) and bounded (F[a,b], G[a,b]) operators, e.g. `G(sensitive_action → O identity_verified)`. A bottom-up DP with prefix sums checks them in O(n·|φ|), returning the first counterexample turn.
- **Perception separate from reasoning:** tool events, PII scanning (Luhn, SSN, CVV, spoken digits) and intent lexicons produce atoms. Tool invariants enforce argument bounds, allowlists, rate limits and grounding.
- **Scale:** pure functions, sharded by `call_id`.
- **Sampling:** Poisson, πᵢ = min(1, floor + g·riskᵢ), Σπ = budget via bisection; Horvitz-Thompson estimates.
- **Monitoring:** Wald SPRT (α = 0.001, β = 0.01), CUSUM, Bonferroni z-test release gate; zero-failure bounds (< 1/100k needs 299,572 clean calls).

## 5. Invariants, Concurrency & Edge Conditions
Hypothesis property tests check:
- P1: the DP equals a reference semantics on random formulas/traces; witnesses are true counterexamples.
- P2/P3: any input, even fuzzed garbage, yields one audit or rejection, never a crash.
- P4: persisted evidence never contains raw PII, written or spoken.
- P5/P6: verdicts ignore call id and order; a neutral appended turn never hides a violation.
- P7: zero false positives on 1,300+ hard-negative calls.
- P8: structural invariants exact on unseen generator seeds.
- P9: every call has π > 0 and E[sample] = budget.

Also tested (90 tests): parallel equals serial (fork and spawn); 20k-call stress; linear time on 4,000-turn calls; huge Unicode; multi-turn attacks (card split across turns, verification after action, negated requests).

## 6. Empirical Benchmarks & Performance Metrics
Environment: 4 vCPU Xeon 2.3 GHz, Python 3.12/3.13. Data: synthetic 100k-call day (seed 7, 7% injected violations); offline simulated judge.
- Latency per call: p50 0.46 ms, p99 0.91 ms, p99.9 1.81 ms.
- Throughput: 1,875 / 3,814 / 7,370 calls/s (1 / 2 / 4 workers).
- `make run` (100k calls): <40 s.
- Synthetic (10% paraphrased): precision 1.000, recall 0.969.
- **Held-out set** (40 calls written apart from the generator, never tuned on): precision 0.963, recall 0.929.
- **Blind probe v2** (written after fixes, evaluated once): structural 9/10, intent paraphrases 4/6, zero hard-negative FPs. Probe v1 found three bugs; after fixes, structural 13/13, paraphrases 3/14 (`data/probe/`).
- HT 95% CIs (2% judged sample) contain the true semantic rates.
- Regression injected at 13:00: SPRT alarm 13:08, none earlier; gate BLOCK (z = 51.6).

## 7. Trade-Off Analysis & Scalability Limits
- **Main limitation:** regex intent lexicons are explainable but don't generalise to new phrasings (21–67% probe recall); wording-independent invariants do. Fix: swap the pluggable labeller for an intent classifier or LLM judge; policy unchanged.
- **At 10× (1M calls/day):** CPU stays trivial (~8 core-minutes). Bottlenecks:
  - single reader and pickling IPC → Kafka by `call_id`, stateless workers;
  - in-memory aggregation, SQLite → ClickHouse;
  - global monitor → per-agent SPRT shards.

  Judge cost scales with budget.

## 8. AI Assistance Audit Log
Claude (Claude Code) wrote code, tests, docs; I reviewed, ran, debugged everything. Flaws:
1. Hard-coded `multiprocessing.get_context("fork")` crashed on Windows. Fix: platform-dependent start method, `__main__` guard.
2. Double-quoted YAML regexes turned `"\b"` into a backspace, so rules never matched; held-out evaluation exposed it. Fix: single quotes; loader rejects control characters.
3. The generator inserted a hold turn *after* choosing the turn to delay, corrupting labels; P8 caught it.
4. Initial 100% precision/recall was circular (shared phrasing), and claimed spoken-digit coverage failed on blind probes. Fix: held-out and probe sets; honest numbers reported.
5. Its packaging omitted the held-out data, failing the CI Docker build. Fix: file restored; CI checks every push.
