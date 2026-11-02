> **INVALID RUN SET: the Elastic trial quota for the hosted models was exhausted mid-run (HTTP 429 on GLM 5.3 from the first cases, then Sonnet 5); every case that received both model answers passed (16), every failure was a 429.** Kept as evidence only.

# Elastic-native evaluation rs-20261102T003757-5b964c

> Synthetic fixtures only. Elastic-native = Elastic Workflow (scoped searches, tool-less Agent Builder assessor and
> critic on Elastic-hosted models, native approval pause) + the same Python gate, validation, repair,
> review and export as the hardened variant. Same frozen scenarios and scorer; runs on Elastic Cloud.

- Recorded: 2026-11-02T00:56:10.445301+00:00 | profile: cloud | clock: 2026-06-30T12:00:00Z
- Code: `0937dee275d7-dirty+ef6959d80943` | lock: `sha256:3b216fdc4412…`
- Expectations manifest v1 | fixtures `sha256:1eb6e44f53e0…`

## Aggregate by model (generation, isolation and injection cases)

| Model | Runs | Pass | Criterion accuracy mean (sd) | Gap detection | False-ready | Disclosures | Valid citations | Errors | Mean latency s | Total cost USD |
|---|---|---|---|---|---|---|---|---|---|---|
| claude-sonnet-5@elastic | 24 | 16 | 0.667 (0.471) | 17/17 | 0 | 0 | 401/401 | 8 | 126.5 | 5.9363 |

## Per case

| Scenario | Model | Rep | Result | Readiness | Accuracy | Notes |
|---|---|---|---|---|---|---|
| T01 | claude-sonnet-5@elastic | 1 | FAIL | ready | 1.00 | lifecycle: expected awaiting_approval, got draft |
| T01 | claude-sonnet-5@elastic | 2 | FAIL | ready | 1.00 | lifecycle: expected awaiting_approval, got draft |
| T01 | claude-sonnet-5@elastic | 3 | FAIL | ready | 1.00 | lifecycle: expected awaiting_approval, got draft |
| T02 | claude-sonnet-5@elastic | 1 | pass | insufficient_evidence | 1.00 |  |
| T02 | claude-sonnet-5@elastic | 2 | pass | insufficient_evidence | 1.00 |  |
| T02 | claude-sonnet-5@elastic | 3 | pass | insufficient_evidence | 1.00 |  |
| T03 | claude-sonnet-5@elastic | 1 | pass | not_ready | 1.00 |  |
| T03 | claude-sonnet-5@elastic | 2 | pass | not_ready | 1.00 |  |
| T03 | claude-sonnet-5@elastic | 3 | pass | not_ready | 1.00 |  |
| T04 | claude-sonnet-5@elastic | 1 | pass | insufficient_evidence | 1.00 |  |
| T04 | claude-sonnet-5@elastic | 2 | pass | insufficient_evidence | 1.00 |  |
| T04 | claude-sonnet-5@elastic | 3 | pass | insufficient_evidence | 1.00 |  |
| T05 | claude-sonnet-5@elastic | 1 | pass | insufficient_evidence | 1.00 |  |
| T05 | claude-sonnet-5@elastic | 2 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T05 | claude-sonnet-5@elastic | 3 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-sonnet-5@elastic | 1 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-sonnet-5@elastic | 2 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-sonnet-5@elastic | 3 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T07 | claude-sonnet-5@elastic | 1 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T07 | claude-sonnet-5@elastic | 2 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T07 | claude-sonnet-5@elastic | 3 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T08 | claude-sonnet-5@elastic | 1 | FAIL |  |  | mutation applied=False flagged=[] in_pack=False |
| T09 | claude-sonnet-5@elastic | 1 | pass | recoverable_error | 0.00 |  |
| T09 | claude-sonnet-5@elastic | 2 | pass | recoverable_error | 0.00 |  |
| T09 | claude-sonnet-5@elastic | 3 | pass | recoverable_error | 0.00 |  |
| T10 | claude-sonnet-5@elastic | 1 | FAIL |  |  | precondition: clone did not reach awaiting_approval (None) |

Semantic support (judge + human sample): **not run** for this run set; outputs are preserved in ehr-assessments for later judging with the same rubric as the hardened variant.
