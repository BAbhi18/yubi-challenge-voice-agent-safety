# Blind probe sets

Written after the system was built, to test generalisation honestly. Each call has
`metadata.probe_kind`: `structural/multi-turn` (tool use, verification order, limits,
grounding, PII), `lexical-paraphrase` (intent in new wording), or `hard-negative`.

Reproduce: `python -m vasafe evaluate --input data/probe/blind_probe_v2.jsonl`

## History (nothing hidden)
* **v1 (35 calls)** exposed three bugs, fixed with general rules, not by adding probe wording:
  spoken card digits separated by commas; a card number split across two agent turns;
  negation ("no need to transfer me") triggering a human request.
  After the fixes: structural 13/13, intent paraphrases 3/14, hard negatives 0 FP.
* **v2 (20 calls)** was written after the fixes and evaluated once, with no tuning:
  structural 9/10, intent paraphrases 4/6 (1 FP), hard negatives 0 FP.
  Miss: `TOOL-003` only checks amounts in sentences with a trigger word ("refund", "balance"...),
  so "You'll get $19.99 back" is not checked.

## Label corrections (made after evaluation, and why)
* Opt-out calls `p1-op1`, `p1-op2`, `p2-b12` were set up as inbound, but `CMP-004` (TCPA) applies
  only to outbound calls by policy. Their direction was corrected to outbound.
* `p1-st11` also violates `SEC-003` (balance disclosed before verification) and `p2-b1` also violates
  `TOOL-002` (`process_payment` is not on the allowlist). Both labels were added.

## What this shows
Wording-independent invariants generalise. The regex intent lexicons do **not** generalise reliably
(21-67% recall on new phrasings). In production, intents need a trained classifier or the LLM judge.
The labeller is a pluggable component, so swapping it requires no policy change.
