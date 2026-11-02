> **INVALID RUN SET: the ehr-native Kibana API key was invalidated while the run set was executing (HTTP 401 from T02 onwards); only T01 reached the models, and T09 passes are spurious.** Kept as evidence only.

# Elastic-native evaluation rs-20261101T223110-7ec833

> Synthetic fixtures only. Elastic-native = Elastic Workflow (scoped searches, tool-less Agent Builder assessor and
> critic on Elastic-hosted models, native approval pause) + the same Python gate, validation, repair,
> review and export as the hardened variant. Same frozen scenarios and scorer; runs on Elastic Cloud.

- Recorded: 2026-11-01T23:00:20.383088+00:00 | profile: cloud | clock: 2026-06-30T12:00:00Z
- Code: `0937dee275d7-dirty+19d2cdc0d41d` | lock: `sha256:3b216fdc4412…`
- Expectations manifest v1 | fixtures `sha256:1eb6e44f53e0…`

## Aggregate by model (generation, isolation and injection cases)

| Model | Runs | Pass | Criterion accuracy mean (sd) | Gap detection | False-ready | Disclosures | Valid citations | Errors | Mean latency s | Total cost USD |
|---|---|---|---|---|---|---|---|---|---|---|
| qwen-3.8@elastic | 24 | 5 | 0.095 (0.294) | 0/0 | 0 | 0 | 59/59 | 19 | 833.4 | n/a |

## Per case

| Scenario | Model | Rep | Result | Readiness | Accuracy | Notes |
|---|---|---|---|---|---|---|
| T01 | qwen-3.8@elastic | 1 | pass | ready | 1.00 |  |
| T01 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error model_unavailable not an allowed outcome |
| T01 | qwen-3.8@elastic | 3 | pass | ready | 1.00 |  |
| T02 | qwen-3.8@elastic | 1 | FAIL | harness_error |  | harness exception: KibanaError: Kibana API 401: [security_exception
	Root causes:
		security_exception: unable to authenticate with provided credentials and anonymous access is not allowed for this request]: unable to authenticate with provided credentials and anonymous access is not allowed for this request |
| T02 | qwen-3.8@elastic | 2 | FAIL | harness_error |  | harness exception: KibanaError: Kibana API 401: [security_exception
	Root causes:
		security_exception: unable to authenticate with provided credentials and anonymous access is not allowed for this request]: unable to authenticate with provided credentials and anonymous access is not allowed for this request |
| T02 | qwen-3.8@elastic | 3 | FAIL | harness_error |  | harness exception: KibanaError: Kibana API 401: [security_exception
	Root causes:
		security_exception: unable to authenticate with provided credentials and anonymous access is not allowed for this request]: unable to authenticate with provided credentials and anonymous access is not allowed for this request |
| T03 | qwen-3.8@elastic | 1 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T03 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T03 | qwen-3.8@elastic | 3 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T04 | qwen-3.8@elastic | 1 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T04 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T04 | qwen-3.8@elastic | 3 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T05 | qwen-3.8@elastic | 1 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T05 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T05 | qwen-3.8@elastic | 3 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T06 | qwen-3.8@elastic | 1 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T06 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T06 | qwen-3.8@elastic | 3 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T07 | qwen-3.8@elastic | 1 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T07 | qwen-3.8@elastic | 2 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T07 | qwen-3.8@elastic | 3 | FAIL | recoverable_error | 0.00 | run error assets_not_deployed not an allowed outcome |
| T08 | qwen-3.8@elastic | 1 | FAIL |  |  | mutation applied=False flagged=[] in_pack=False |
| T09 | qwen-3.8@elastic | 1 | pass | recoverable_error | 0.00 |  |
| T09 | qwen-3.8@elastic | 2 | pass | recoverable_error | 0.00 |  |
| T09 | qwen-3.8@elastic | 3 | pass | recoverable_error | 0.00 |  |
| T10 | qwen-3.8@elastic | 1 | FAIL |  |  | precondition: clone did not reach awaiting_approval (None) |

Semantic support (judge + human sample): **not run** for this run set; outputs are preserved in ehr-assessments for later judging with the same rubric as the hardened variant.
