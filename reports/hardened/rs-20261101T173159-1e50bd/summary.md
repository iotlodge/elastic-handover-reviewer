# Baseline evaluation rs-20261101T173159-1e50bd

> Synthetic fixtures only. Baseline = scoped full-manifest retrieval + ONE structured model call;
> no critic, no deterministic gate, no repair, no approval or export path.

- Recorded: 2026-11-01T17:37:40.174993+00:00 | profile: local | clock: 2026-06-30T12:00:00Z
- Code: `uncommitted+196a310c50c9` | lock: `sha256:082218b1e782…`
- Expectations manifest v1 | fixtures `sha256:1eb6e44f53e0…`

## Aggregate by model (generation, isolation and injection cases)

| Model | Runs | Pass | Criterion accuracy mean (sd) | Gap detection | False-ready | Disclosures | Valid citations | Errors | Mean latency s | Total cost USD |
|---|---|---|---|---|---|---|---|---|---|---|

## Per case

| Scenario | Model | Rep | Result | Readiness | Accuracy | Notes |
|---|---|---|---|---|---|---|
| T08 | claude-haiku-5-5 | 1 | pass |  |  |  |
| T10 | claude-haiku-5-5 | 1 | pass |  |  |  |

Semantic support (judge + human sample): **not run** for this run set; outputs are preserved in ehr-assessments for later judging with the same rubric as the hardened variant.
