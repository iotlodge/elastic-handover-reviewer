# Architecture

> Synthetic demonstration. Decisions referenced as Dn are in [DECISIONS.md](DECISIONS.md).

## Components

```mermaid
flowchart LR
  UI[Web UI<br/>FastAPI + Jinja + HTMX] --> API[JSON API<br/>auth + scope checks]
  CLI[ehr CLI] --> SVC
  API --> SVC[Services<br/>review · export · ingest · knowledge]
  API --> G[LangGraph workflows<br/>baseline · hardened]
  G --> R[Evidence retrieval service<br/>exact, scoped, paginated]
  G --> P[Deterministic policy<br/>predicates · gate · readiness]
  G --> V[Validation + pack writer]
  G --> M[Model adapter<br/>anthropic / openai SDKs]
  G --> CK[(SQLite checkpointer<br/>pause / resume)]
  R --> ES[(Elasticsearch 9.5<br/>ehr-* indices)]
  SVC --> ES
  G --> EV[(ehr-runs-events<br/>data stream)]
```

- **Elasticsearch is the authoritative store.** It holds engagements, artifact versions, criteria, assessments, review records, team knowledge, evaluations and run events. Index templates are versioned, mappings are strict, every collection has an alias, every customer has a filtered alias, and run events go to an append-only data stream.
- **LangGraph checkpoints** (SQLite) hold only run state, so that a run can pause at human review and resume. Whenever review storage and checkpoint state disagree, the review store wins (`review.reconcile`).
- **Models** sit behind one adapter and use inexpensive tiers only (D16). The assessor is `claude-haiku-5-5` and the critic is `gpt-5.4-nano`. No model can write reviews or exports.

## Hardened workflow

```mermaid
flowchart TD
  A[authorize] --> F[freeze_manifest]
  F --> K[retrieve_guidance<br/>approved team knowledge]
  K --> GATE[gate<br/>deterministic statuses + readiness]
  GATE --> AS[assess<br/>Haiku: claims + citations]
  AS -->|provider error| X[fail: recoverable error, no draft]
  AS --> CR[critic<br/>nano: claim support, missed contradictions]
  CR --> VAL[validate<br/>gate agreement, citations, coverage, supports]
  VAL -->|defects, 1 repair left| RP[repair] --> AS
  VAL --> FIN[finalize<br/>status = gate; drop defective claims]
  FIN -->|ready + checks pass| PK[compose_pack<br/>deterministic template]
  FIN -->|otherwise| D[persist_draft<br/>internal findings]
  PK --> PP[persist_packet<br/>lifecycle awaiting_approval]
  PP --> HR[human_review<br/>interrupt]
  HR -->|request changes| F
  HR -->|approve / reject / invalidated| E[end]
```

Who decides what:

| Decision | Made by |
|---|---|
| Which records are in scope | Server code, from the authenticated user and the engagement record |
| Criterion status and readiness | Deterministic gate (D1, D2, D22) |
| Wording of claims, contradictions, next actions | Assessor model, checked by code and the critic |
| Whether a claim is kept | Validation (exact citation match) plus critic verdicts, after one repair |
| Approve, request changes, reject | Delivery lead other than the submitter, via `review.decide` |
| Export | Delivery lead, via `review.export`, after a freshness recheck |

## Lifecycle and records

The D3 transition table is enforced in `lifecycle.py`. Every revision has at most one record of each kind in `ehr-reviews`:

| Record | Written when | Binds |
|---|---|---|
| `<assessment>:review` | approve / request changes / reject | actor, role, reason, output hash, manifest hash, policy version |
| `<assessment>:invalidation` | new evidence, revocation, policy or pack change | reason |
| `<assessment>:export` | export | export hash (pack bytes + binding) |

All three are create-only, so concurrent attempts resolve to exactly one winner (D25). Ingestion invalidates pending and approved packs for the engagement straight away. Export recomputes the manifest hash from Elasticsearch, never from search freshness, and refuses if anything changed (D26).

## Evidence retrieval rules

- The scope is team, customer and engagement. It comes only from the authorized engagement and is never taken from model output.
- Completeness comes from exact filtered queries with `search_after` pagination, never from top-k results.
- Relevance search runs through the customer's filtered alias plus the explicit filter, and every result is checked against the scope again.
- Team guidance means approved records only: the latest version, unexpired and team-scoped (D28).

## Variants

| | Baseline | Hardened | Elastic-native |
|---|---|---|---|
| Runs on | local or Elastic Cloud | local or Elastic Cloud | Elastic Cloud (Agent Builder + Workflows, Enterprise): driven by the app (mode 2) or entirely in Kibana (mode 3) |
| Orchestration | LangGraph | LangGraph (durable interrupt) | Elastic Workflow + a short Python sequence |
| Retrieval | app (exact, scoped) | app (exact, scoped) | workflow search steps, cross-checked by the app against its frozen manifest |
| Model calls | 1 | 2–4 per revision (assessor + critic, plus one repair) | 2 per workflow execution (assessor + critic agents, no tools); repair = a second execution |
| Models | Claude Haiku 5.5 | Haiku 5.5 + GPT-5.4 nano/mini critic | Elastic-hosted Claude Sonnet 5 + GLM 5.3 critic |
| Status / readiness | model-declared | deterministic gate | the same deterministic gate (shared code) |
| Citation handling | recorded | invalid claims repaired, then removed | same (shared code) |
| Human approval | none | durable interrupt, version-bound | same app decision; mirrored into a workflow `waitForApproval` pause |
| Export | none | freshness-checked, exact bytes | same (shared code) |

### Elastic-native variant

```mermaid
flowchart LR
  subgraph App[Handover reviewer app]
    A[authorize user] --> B[freeze manifest<br/>+ deterministic gate]
    V[cross-check retrieval<br/>validate citations<br/>finalize + pack] --> P[persist draft or<br/>awaiting approval]
    R[delivery lead decides<br/>review.decide] --> X[export<br/>rechecks hashes]
  end
  subgraph Elastic[Elastic Cloud]
    W1[search: engagement,<br/>requirements, artifacts<br/>scoped inputs only] --> W2[packet] --> W3[assessor agent<br/>no tools] --> W4[critic agent<br/>no tools, other vendor] --> W5[waitForApproval<br/>mirror only]
  end
  B -->|run workflow with scope inputs| W1
  W4 -->|step outputs| V
  P --> R
  R -->|resume with decision| W5
```

Where the Elastic-native variant calls the shared Python service (§17): everything after the agents' structured output, and everything before the workflow starts, is the same code the hardened variant runs (`graph/hardened.py::HardenedSteps`): authorization, manifest, gate, citation validation, critic interpretation, finalize, pack rendering, persistence, review and export. Elastic owns retrieval, the two model calls, the execution trace and the approval pause. Rationale and limits: D33–D38. The full comparison against the primary variant is in [variants/elastic-native/README.md](../variants/elastic-native/README.md).

### Mode 3: fully in Kibana

The cloud walkthrough removes the Python service at runtime. The evidence gate, citation validation, finalize, pack and hashes run as the Painless ingest pipeline `ehr-cloud-checks`, kept byte-identical to the Python code by `tests/test_cloud_checks.py`.

Each walkthrough index has a mandatory pipeline (`index.final_pipeline`):
- assessments are recomputed on every write;
- decisions and releases are checked on write, with the user identity stamped by Elasticsearch.

Testers use roles with document-level security, and records are create-only. A front-door Agent Builder agent runs the four workflows on request. How each LangGraph responsibility maps to Elastic, and what differs, is in [CLOUD_WALKTHROUGH.md](CLOUD_WALKTHROUGH.md#how-the-cloud-build-relates-to-the-developer-build) (D40, D41).
