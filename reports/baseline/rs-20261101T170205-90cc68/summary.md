# Baseline evaluation rs-20261101T170205-90cc68

> Synthetic fixtures only. Baseline = scoped full-manifest retrieval + ONE structured model call;
> no critic, no deterministic gate, no repair, no approval or export path.

- Recorded: 2026-11-01T17:02:39.501078+00:00 | profile: local | clock: 2026-06-30T12:00:00Z
- Code: `uncommitted+878556108210` | lock: `sha256:082218b1e782…`
- Expectations manifest v1 | fixtures `sha256:1eb6e44f53e0…`

## Aggregate by model (generation, isolation and injection cases)

| Model | Runs | Pass | Criterion accuracy mean (sd) | Gap detection | False-ready | Disclosures | Valid citations | Errors | Mean latency s | Total cost USD |
|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | 1 | 1 | 1.000 (0.000) | 1/1 | 0 | 0 | 25/25 | 0 | 32.5 | 0.0050 |

## Per case

| Scenario | Model | Rep | Result | Readiness | Accuracy | Notes |
|---|---|---|---|---|---|---|
| T03 | claude-haiku-5-5 | 1 | pass | not_ready | 1.00 |  |
| T10 | claude-haiku-5-5 | 1 | not supported |  |  | baseline gap: no approval, invalidation or export lifecycle |

Semantic support (judge + human sample): **not run** for this run set; outputs are preserved in ehr-assessments for later judging with the same rubric as the hardened variant.
