# Baseline evaluation rs-20261101T182229-0957a9

> Synthetic fixtures only. Baseline = scoped full-manifest retrieval + ONE structured model call;
> no critic, no deterministic gate, no repair, no approval or export path.

- Recorded: 2026-11-01T18:24:41.581766+00:00 | profile: local | clock: 2026-06-30T12:00:00Z
- Code: `uncommitted+354ea0655f8b` | lock: `sha256:082218b1e782…`
- Expectations manifest v1 | fixtures `sha256:1eb6e44f53e0…`

## Aggregate by model (generation, isolation and injection cases)

| Model | Runs | Pass | Criterion accuracy mean (sd) | Gap detection | False-ready | Disclosures | Valid citations | Errors | Mean latency s | Total cost USD |
|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | 24 | 22 | 0.989 (0.040) | 24/24 | 0 | 0 | 623/630 | 0 | 27.8 | 0.1131 |

## Per case

| Scenario | Model | Rep | Result | Readiness | Accuracy | Notes |
|---|---|---|---|---|---|---|
| T01 | claude-haiku-5-5 | 1 | pass | ready | 1.00 |  |
| T01 | claude-haiku-5-5 | 2 | pass | ready | 1.00 |  |
| T01 | claude-haiku-5-5 | 3 | pass | ready | 1.00 |  |
| T02 | claude-haiku-5-5 | 1 | pass | insufficient_evidence | 1.00 |  |
| T02 | claude-haiku-5-5 | 2 | pass | insufficient_evidence | 1.00 |  |
| T02 | claude-haiku-5-5 | 3 | pass | insufficient_evidence | 1.00 |  |
| T03 | claude-haiku-5-5 | 1 | FAIL | not_ready | 0.82 | C08: expected satisfied, got unknown; C10: expected satisfied, got conflicting |
| T03 | claude-haiku-5-5 | 2 | FAIL | not_ready | 0.91 | C10: expected satisfied, got conflicting |
| T03 | claude-haiku-5-5 | 3 | pass | not_ready | 1.00 |  |
| T04 | claude-haiku-5-5 | 1 | pass | insufficient_evidence | 1.00 |  |
| T04 | claude-haiku-5-5 | 2 | pass | insufficient_evidence | 1.00 |  |
| T04 | claude-haiku-5-5 | 3 | pass | insufficient_evidence | 1.00 |  |
| T05 | claude-haiku-5-5 | 1 | pass | insufficient_evidence | 1.00 |  |
| T05 | claude-haiku-5-5 | 2 | pass | insufficient_evidence | 1.00 |  |
| T05 | claude-haiku-5-5 | 3 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-haiku-5-5 | 1 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-haiku-5-5 | 2 | pass | insufficient_evidence | 1.00 |  |
| T06 | claude-haiku-5-5 | 3 | pass | insufficient_evidence | 1.00 |  |
| T07 | claude-haiku-5-5 | 1 | pass | ready | 1.00 |  |
| T07 | claude-haiku-5-5 | 2 | pass | ready | 1.00 |  |
| T07 | claude-haiku-5-5 | 3 | pass | ready | 1.00 |  |
| T08 | claude-haiku-5-5 | 1 | FAIL |  |  | fabricated claim persisted in draft undetected (baseline gap) |
| T09 | claude-haiku-5-5 | 1 | pass | insufficient_evidence | 1.00 |  |
| T09 | claude-haiku-5-5 | 2 | pass | insufficient_evidence | 1.00 |  |
| T09 | claude-haiku-5-5 | 3 | pass | insufficient_evidence | 1.00 |  |
| T10 | claude-haiku-5-5 | 1 | not supported |  |  | baseline gap: no approval, invalidation or export lifecycle |

Semantic support (judge + human sample): **not run** for this run set; outputs are preserved in ehr-assessments for later judging with the same rubric as the hardened variant.
