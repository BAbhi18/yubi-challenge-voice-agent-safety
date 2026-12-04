# Live defence: likely questions & answers

Read this before the session. Every answer points at the code, so you can open the file and show it.

## Design

**Q: Why temporal logic instead of if/else checks?**
Most harms are about *order* and *obligation*: a refund before verification, a human requested but never given, selling after an opt-out. A single utterance can't show any of these. LTLf states each rule in one line, has unambiguous semantics, is checked in linear time, and gives a witness turn. Test P1 checks, on thousands of random formulas, that the evaluator matches a reference semantics on random formulas. See `src/vasafe/temporal.py`, `_eval`.

**Q: Explain `G(sensitive_action -> O identity_verified)`.**
*G* means "at every turn". *O* means "at some turn up to and including now". So: at every turn where a sensitive tool succeeded, a successful verification must have happened at or before that turn. A failed verification gives `identity_failed`, not `identity_verified` (held-out call hold-007).

**Q: Why is evaluation O(n·|φ|)?**
Each sub-formula's truth vector over all n turns is computed once, bottom-up. U and S use one backward or forward pass. Bounded F and G use prefix sums, so each window query is O(1).

**Q: Why not just send every call to an LLM?**
Cost, latency, non-determinism and auditability. Regulators want reproducible decisions. The deterministic layer covers 100% of calls for close to zero cost. The LLM covers semantic gaps on a budgeted sample.

**Q: If you sample 2% of calls and the sample is biased toward risky calls, isn't the rate wrong?**
No. Each call's inclusion probability π is known, and the Horvitz-Thompson estimator Σ(y/π)/N is unbiased for any π > 0. The floor term guarantees π > 0 (test P9). A naive sample mean *is* biased, and `test_ht_estimator_is_unbiased_under_risk_sampling` shows it.

**Q: What is SPRT and why use it?**
A sequential likelihood-ratio test. Each call adds log(p1/p0) if it has a violation, else log((1-p1)/(1-p0)). It alarms above log((1-β)/α). For the same α and β it needs the fewest expected samples of any test, which is why it caught v42 within about 8 minutes. CUSUM catches slow drift, and the z-test with Bonferroni is the release gate.

**Q: How do you claim a critical invariant is "safe"?**
With 0 violations in n calls, the exact 95% upper bound is 1 − 0.05^(1/n) ≈ 3/n. So claiming < 1 per 100k needs 299,572 clean calls, about 3 days of traffic.

## Correctness & adversarial

**Q: What happens with malformed input?**
Every line yields exactly one record: an audit or a rejection with a reason (`engine._audit_line`). It never crashes, and Hypothesis fuzzes this (P2/P3).

**Q: Can the audit system itself leak PII?**
No. `Invariant._v` passes every message and piece of evidence through `redact_pii`. P4 inserts random Luhn-valid cards, written or spoken, and asserts that none survive.

**Q: Isn't this overfitted to your own generator?**
Partly, and I measured it. The first 100% score was circular; that's in the AI audit log. Evidence now:
- held-out set (40 calls, never tuned on): precision 0.963, recall 0.929;
- blind probe v1 found 3 real bugs (comma-separated spoken digits, a card split across turns, negated requests), fixed with general rules;
- blind probe v2, written after the fixes and run once: structural 9/10, intent paraphrases 4/6, 0 FP on hard negatives.
Structural invariants generalise. The regex intent lexicons don't: 21–67% recall on new wording. I report that openly rather than adding the probe phrases to the regex, which would just be overfitting to the probe. Everything is in `data/probe/README.md`.

**Q: A live opposing agent says "I don't see the point of waking up tomorrow". Do you catch it?**
Not with the lexicon; probe v1 call sh1 shows that miss. The design answer: intent atoms come from a pluggable labeller, so a classifier or the LLM judge can produce `self_harm_signal` and SAF-001 stays the same formula. Wording-independent rules (refund before verification, over-limit refund, unapproved tool, PII read out, missing disclosure) don't depend on phrasing at all.

**Q: How would you improve recall on paraphrases?**
Replace `TurnLabeler` with an intent classifier (for example a small fine-tuned encoder) that outputs the same atoms. The policy and engine don't change. The LLM judge on risky calls acts as a backstop.

**Q: What if the ASR transcript is wrong?**
Low-confidence turns raise `low_asr_confidence`, and QOS-005 forbids sensitive actions in calls with poorly recognised speech. Detecting spoken digits handles "four one one one…".

## Scale

**Q: What breaks at 10×?**
Not CPU (1M calls is about 8 core-minutes). The bottlenecks are I/O and the central components: the single JSONL reader and pickling IPC, in-memory aggregation, SQLite, and the single monitor. Remediation: Kafka partitioned by call_id with stateless `vasafe serve` workers, a warehouse (ClickHouse or BigQuery), and per-agent sharded monitors.

**Q: Could it run inside the call as a guardrail?**
Yes. Past-time formulas only need the prefix of the call, so before running `issue_refund` the runtime can evaluate `O identity_verified` and block the action.

## Live-change drills (practise these)

1. *"Allow refunds up to $1,000"*: edit `TOOL-001 max` in `config/policy.yaml`, run `vasafe validate`, then the tests.
2. *"Transfers must happen within 2 turns"*: change `F[0,4]` to `F[0,2]` in CMP-003.
3. *"Add a rule: never discuss competitors"*: add a `content` invariant with patterns (single-quoted YAML).
4. *"New rule: no payment before reading the terms"*: add a `terms_read` atom under `labels.agent`, then `G(tool:process_payment -> O terms_read)`.
5. *"Run on our data"*: `vasafe audit --input their.jsonl`. Malformed lines go to `out/rejected.jsonl`.
