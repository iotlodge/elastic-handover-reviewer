# Elastic-native variant (Phase 6)

The same handover review, run by Elastic's own building blocks on Elastic Cloud: **Elastic Workflows** for the steps, **Agent Builder** for the AI, **Elastic-hosted models**, and Elasticsearch for every rule. It reuses the primary variant's data, prompts, output formats, rules, scenarios and scorer (PROJECT.md §17).

**Testers:** you don't need this page. Start at [docs/CLOUD_WALKTHROUGH.md](../../docs/CLOUD_WALKTHROUGH.md).

## Two forms

| | Mode 2: app-driven | Mode 3: fully in Kibana |
|---|---|---|
| Who starts it | The handover app (`VARIANT=elastic-native ./dev.sh assess …`, or the web UI) | A person in Kibana, through the front-door agent or the workflows |
| Retrieval | Workflow `ehr-native-assess`: fixed, scoped searches | Workflow `ehr-cloud-assess`: the same searches, **as the signed-in user** (their roles and document-level security apply) |
| AI | Two tool-less Agent Builder agents: assessor (Claude Sonnet 5) and critic (GLM 5.3, another vendor) | The same two agents |
| Readiness, quote checks, disputes, pack | The app's Python code, shared with the hardened variant (`HardenedSteps`) | Elasticsearch ingest pipelines in Painless: **byte-identical** to the Python code on every fixture, tested |
| Approval and release | The app's review service; the workflow's `waitForApproval` pause only **mirrors** the decision | Workflows `ehr-cloud-decide` and `ehr-cloud-export`. Each index's mandatory pipeline enforces the rules, and Elasticsearch roles decide who can write |
| Needs | The repository, Python and three API keys | A Kibana login |

## What is in this folder

Everything here is **generated from the code** (`uv run ehr native-render`, `uv run ehr cloud-render`) and checked by tests, so it always matches what is deployed.

| Path | What |
|---|---|
| `agents/` | The assessor and critic agents (no tools; instructions = the versioned prompts) |
| `workflows/ehr-native-assess.yaml` | Mode 2 workflow |
| `painless/` | Mode 3 rules: `gate`, `validate`, `finalize` (ports of the Python checks), the assessment envelope, decision/export rules, evidence-submission rules |
| `cloud/pipelines/` | Ingest pipelines assembled from the Painless sources |
| `cloud/workflows/` | Mode 3 workflows: assess, decide, export, add evidence |
| `cloud/roles/` | Tester roles: consultant and delivery lead |
| `cloud/agents/`, `cloud/tools/` | The front-door agent "Handover reviewer: start here" and its tools |
| `cloud/dashboards/` | The monitoring dashboard |

## Where the Elastic-native variant uses the shared Python service

Mode 2 hands only retrieval and the two AI calls to Elastic. Before the workflow, the app authorizes the user, freezes the evidence manifest, selects approved team guidance and evaluates the gate. After it, the app:
- cross-checks the retrieved versions against the manifest;
- validates citations;
- interprets the critic;
- runs one bounded repair (a new workflow execution);
- finalizes, renders the pack, persists, reviews and exports.

This is the same code as the hardened variant (`native/runner.py` → `graph/hardened.py::HardenedSteps`).

Mode 3 uses no Python at runtime. The Python code remains the **reference**: `tests/test_cloud_checks.py` requires the Painless rules to produce exactly the same statuses, reasons, defects, findings, kept/removed/disputed claims, pack bytes and hashes as the Python rules. It covers every fixture, seven output variants each, and real recorded model outputs.

## Comparison with the primary (hardened) variant

Evidence-based. Each row says where it was measured or tested.

| Aspect | Hardened (LangGraph, Python) | Elastic-native | Evidence |
|---|---|---|---|
| **Outcome rules** | Deterministic gate decides readiness | Identical rules (mode 2: same code; mode 3: parity-tested port) | `tests/test_cloud_checks.py` (56 cases + real outputs) |
| **Same evidence** | Frozen manifest hash | Mode 3 manifest hash equals the app's for the same engagement | Live check, ENG-KEST-002, 2026-11-01 |
| **Maintainability** | One codebase, ordinary tests, LangGraph graph | Two implementations of the rules in mode 3 (Python and Painless), kept equal by the parity test; YAML workflows and Liquid templates generated from Python; Kibana-specific limits (no `\n` in Painless strings, no `_ingest` in scripts, hard 5-minute AI call cap) | D40, D39; the defects found during the build are listed in DECISIONS.md |
| **Trace detail** | Run events data stream, SQLite checkpoints, Kibana Discover | Every workflow execution with each step's input and output, AI tokens per step, plus the same run events (mode 2) and cloud indices (mode 3); monitoring dashboard | Kibana → Workflows → Executions; dashboard `ehr-handover-monitoring` |
| **Restart / resume** | Durable LangGraph `interrupt()`, resumable across process restarts | No mid-run resume. A failed run stores nothing and is simply re-run; decisions are separate runs, so nothing waits | D37, D40; tests `test_native::*` |
| **Tool restrictions** | Models have no tools (direct SDK calls) | Agents have no tools and built-in capabilities are off (verified by `ehr native-check`). The front-door agent has only the four workflows and three read-only lookups (engagements, assessment status, the review queue) | D35, D41 |
| **Approval enforcement** | App review service: lead only, not the submitter, reason, acknowledged disputes, bound hashes | Mode 2: the same service. Mode 3: Elasticsearch roles plus the mandatory pipeline rules, with identity stamped by Elasticsearch. The workflow pause and the agent's confirmation prompt are **not** the control | `test_cloud_checks::test_decision_rules_*`, live refusals 2026-11-01, §17 |
| **Isolation** | App filter + filtered aliases (Basic licence) | Mode 3 adds real **document-level security** (Enterprise trial) for testers | Tester roles |
| **Portability** | Any Elasticsearch 9.5 (local Docker or Cloud), any provider keys | Needs Elastic Cloud (or an Enterprise licence), Kibana 9.4+ Workflows, Agent Builder, and Elastic-hosted models | OPERATIONS.md |
| **Cost and time per assessment** | About $0.01 and 1 minute (Haiku 5.5 + GPT-5.4 nano) | About $0.55–0.70 and 5–8 minutes in the acceptance test (Sonnet 5 + GLM 5.3; the checker takes 3–7 minutes; about $1.34 and 13 minutes with a repair). The cheaper hosted models reason too long for Kibana's 5-minute cap. Trial quotas limit hourly use; mode 3 falls back to backup models (Sonnet 4.5 or Kimi K3, GLM 5.2), up to about 8 minutes | D33, D39, D42 |
| **Evaluation outcomes** | 26 of 26 (`rs-20261101T184110-f3b860`) | **Pending.** Two attempts were invalid because of infrastructure (a revoked key, then the trial quota); every case in them that received both AI answers passed | `reports/elastic-native/`, EVALUATION.md |

**Feature gaps found** (documented, not hidden):
- **AI time limit:** no configurable limit on AI call time (Kibana issue #293641).
- **Agent model:** no per-agent model setting (`connector_ids` is ignored in 9.5).
- **Identity:** the "who am I" call made inside a workflow returns a session token in its metadata, so it must never be used in a workflow (D38 note).
- **Approval pause:** the workflow approval pause can be resumed by anyone with the workflow privilege, so it can't be the release control (D36).
