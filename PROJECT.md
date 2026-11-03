# Elastic Professional Services — Engagement Readiness and Handover Reviewer

Status: agreed use case; proposed implementation specification for Claude Code.
Owner: iotlodge. Repository: private; proposed name `elastic-handover-reviewer`.
This document specifies future work. No implementation, test results, repository creation, or customer readiness certification is claimed.

## 1. Objective

Build a reusable workflow for an Elastic Professional Services team that prepares evidence-backed work, detects missing or conflicting information, and requires accountable human approval before customer release.

The application answers: **Is this engagement ready for handover, what supports that conclusion, and what still needs attention?**

Success means a delivery lead can inspect a criterion-by-criterion evidence matrix, resolve gaps, and approve an exact handover pack with a recorded decision. The application assists professional judgment; it does not certify contractual acceptance or speak for a customer.

## 2. Initial scope and users

Start with synthetic Elasticsearch implementation engagements and a fixed handover template. Example required items: agreed scope, acceptance criteria, deployment summary, configuration inventory, test results, operational runbook, known issues, knowledge-transfer record, and named support owner. These are demonstration defaults, not official Elastic policy. Each engagement carries its own versioned requirements.

Users:
- Consultant: submits an engagement, examines findings, supplies corrected evidence, requests review.
- Delivery lead: reviews evidence, requests changes, rejects, or approves export.
- Knowledge curator: approves reusable lessons independently of release approval.
- Maintainer: manages versions, evaluations, retention, and operational failures.

MVP inputs are structured JSON records and Markdown/text artifacts. Defer arbitrary PDF/OCR ingestion, live customer connectors, billing, automatic configuration changes, email delivery, and contract interpretation beyond explicit acceptance criteria. Export an approved Markdown pack; delivery to a customer remains a separate human action.

## 3. Product experience

Provide a small local web interface backed by a Python API. Screens: engagement list, assessment progress, evidence matrix, findings/source viewer, reviewer decision, approved exports, and run comparison.

A user selects an engagement and requests assessment. Show progress by stage and an explicit internal-draft label. Each finding links to its exact source version and excerpt. Missing evidence is visible rather than replaced with plausible text. The reviewer sees blockers and unresolved questions before the approve control. The same API supports scripted evaluation.

Show two separate fields:
- Readiness: `ready`, `not_ready`, or `insufficient_evidence`.
- Review lifecycle: `draft`, `changes_requested`, `rejected`, `awaiting_approval`, `approved`, `invalidated`, or `exported`.

An approved draft is not customer acceptance. A not-ready assessment can be reviewed internally but cannot become an approved readiness handover. A future blocker-report export requires a separate product decision; exclude it from MVP customer export.

## 4. Architecture and framework choices

Primary variant: Python, LangGraph orchestration, Pydantic contracts, Elasticsearch business backend, and a small web interface/API. LangChain integrations may handle model calls and tools. Use explicit graph nodes and bounded branches instead of an open-ended autonomous supervisor.

Use a durable supported LangGraph checkpointer: SQLite on a mounted volume for single-instance development; PostgreSQL for a shared application deployment. Elasticsearch remains the authoritative store for engagement evidence, team knowledge, assessments, approvals, and evaluation records. Do not build a custom Elasticsearch checkpointer in MVP. Using Elastic Cloud does not require moving the application or its checkpoint database into Elastic Cloud.

Support a configurable model provider. Choose an initial model through a small evaluated comparison rather than naming an untested winner. Pin model identifiers where available; record provider settings and any model alias limitations. External model calls require configured credentials supplied at runtime.

## 5. Workflow and agents

```mermaid
flowchart TD
  A[Authenticate and authorize engagement] --> B[Freeze evidence manifest]
  B --> C[Retrieve evidence and approved guidance]
  C --> D[Assess each acceptance criterion]
  D --> E[Critic checks claims and contradictions]
  E --> F[Deterministic validation]
  F -->|Repairable drafting defect; limit remaining| D
  F -->|Missing evidence or blocker| G[Internal findings; request evidence]
  F -->|Checks pass and readiness is ready| H[Compose and validate handover pack]
  H --> I[Persist review packet and pause]
  I --> J[Authorized human review]
  J -->|Changes| D
  J -->|Reject| K[Record rejection]
  J -->|Approve exact version| L[Recheck freshness and export eligibility]
  L -->|Unchanged and authorized| M[Export approved pack]
  L -->|Changed| N[Invalidate and reassess]
```

Responsibilities:
1. Evidence retrieval service: deterministic authorization filters, exact record lookups, optional relevance search, source manifest. It is a tool/service, not an LLM agent.
2. Assessment agent: produces structured criterion assessments and atomic claims using supplied evidence only. It cannot approve, alter evidence, or export.
3. Critic agent: independently checks evidence support, contradictions, missing prerequisites, and overstatement. Receives original evidence, not just the assessor's narrative. Its findings are fallible and recorded.
4. Handover writer: renders validated claims into the approved template. Prefer deterministic rendering; use an LLM only for bounded prose and revalidate resulting claims.
5. Validation and routing service: enforces rules and lifecycle transitions in code.
6. Human reviewer: owns the release decision.

Allow one automated repair attempt by default. After that, return unresolved findings. A human change request creates a new assessment revision; it does not create an unlimited autonomous loop. Set per-run token, time, retrieval, and call limits. A second-model critic is an optional experiment; model agreement never bypasses evidence rules.

## 6. Evidence and readiness policy

Assess each criterion as `satisfied`, `unsatisfied`, `unknown`, or `conflicting`. Record required evidence types and explicit predicates separately from model interpretation.

A criterion is satisfied only when required evidence is current, belongs to the engagement, and meets its configured predicates. Missing evidence produces unknown; explicit failure produces unsatisfied; unresolved authoritative disagreement produces conflicting. Mandatory unknown, unsatisfied, or conflicting criteria prevent readiness.

Versioned policy specifies mandatory criteria, acceptable evidence types, freshness periods where relevant, and source precedence. Do not invent a universal expiry period. Signed acceptance records, structured test results, and informal notes have different roles; a recent note does not erase a failed required test. A human must resolve conflicts by adding an authorized resolution record with supporting evidence.

Distinguish observations, inferences, and recommendations. Every material factual claim needs a source reference. Recommendations must identify their supporting observations and remain visibly recommendations. External documentation can support technical recommendations but cannot prove that an engagement deliverable exists or passed testing.

## 7. Elasticsearch does real work

Use versioned index templates and aliases. Required logical collections:

| Collection | Contents and role |
|---|---|
| engagements | Team/customer scope, owners, requirement and policy versions |
| artifacts | Versioned source records, normalized content, hashes, provenance and access scope |
| criteria | Acceptance criteria, required evidence types, deterministic predicates |
| assessments | Criterion findings, claim references, readiness, output revisions |
| reviews | Actor, decision, reason, approved output hash and manifest hash |
| knowledge | Curator-approved reusable guidance with provenance and expiry |
| runs-events | Stage transitions, tool metadata, failures, model and prompt versions |
| evaluations | Fixture IDs, expected/actual outcomes, metrics, failures and comparisons |

Use keyword fields for identifiers, access scopes, status, hashes, versions and exact filters; dates for timestamps; text for searchable content; explicit numeric/boolean types for predicates. Validate mappings and reject malformed fixture records. Add vector search only if evaluation shows value; lexical search and exact retrieval are sufficient to start.

Determine the full set of required artifacts with filtered structured queries and pagination. Top-k relevance results must never define completeness. Use relevance search for finding passages and approved guidance. All retrieval applies authenticated team/customer/engagement restrictions server-side before model access. Never accept a model-generated access scope or arbitrary Elasticsearch DSL.

Source references contain artifact ID, immutable version, content hash, section/span and excerpt. Ingestion checks hashes and version identity. Review packets freeze the exact artifact versions used. Preserve content needed to verify citations, subject to retention policy.

Use optimistic concurrency for assessment/review transitions and idempotency keys for retried writes. Elasticsearch search refresh behavior must not decide approval freshness: compare authoritative version identifiers and document reads before export. Explain that application-enforced append-only events are auditable but not inherently tamper-proof against administrators.

## 8. State and output contracts

Graph state includes run ID, authenticated scope, engagement ID, evidence manifest/hash, policy version, criterion assessments, critic findings, validator results, retry count, output revision/hash, review status and resource usage.

Each assessment includes criterion ID, status, observations, claims, source references, contradictions, missing evidence, recommended next action and responsible owner if known. Do not invent owners or dates.

Every run records code revision, dependency lock fingerprint, prompt/template versions, model/provider settings, input/manifest hashes, retrieval configuration and policy version. Store concise structured reasoning summaries and tool events, not private model chain-of-thought.

## 9. Automatic checks

The minimum required non-AI check is an evidence-completeness gate: every mandatory criterion marked satisfied must have all required evidence types and passing structured predicates. A failed mandatory test cannot be labeled satisfied.

Also check:
- Output schema, enums and required fields.
- Citation existence, version, hash, excerpt match and access scope.
- Full criterion coverage and duplicate/unknown criterion IDs.
- Mandatory test outcomes, required signoffs and known blocking issues.
- Review identity, role, output revision and freshness at export.

Citation existence does not prove semantic support. The critic and human reviewer address meaning; document that remaining limitation. Never convert an LLM confidence score into permission to release.

## 10. Human approval and concurrency

Pause with a durable LangGraph interrupt after checks pass and the complete review packet has been stored. LangGraph may replay node code on resume, so side effects must be idempotent and kept outside unsafe replay paths.

The authenticated delivery lead reviews the rendered pack, evidence matrix, unresolved findings, and check results. The server validates the actor's role independently of model output or browser fields. For the team MVP, require a reviewer other than the submitting consultant. Provide seeded distinct identities for local demonstration; never describe a local role selector as production authentication.

Approve, request changes, and reject all require a reason. Approval binds to engagement, run, output revision/hash, evidence manifest/hash, policy version and reviewer identity. Block approval while mandatory checks fail. New evidence, source revocation, policy changes or output edits invalidate eligibility. Recheck at export and atomically transition the expected revision; concurrent approval/export or edit attempts must fail safely. Record export hash and event. No model has review-write or export privileges.

## 11. Memory and reusable team service

Use three distinct forms of memory:
- Run memory: durable checkpoints for pause/resume and recovery.
- Engagement history: prior assessments, resolutions and review decisions, scoped to that engagement.
- Team knowledge: approved patterns and lessons in Elasticsearch.

Memory is evidence context, not authority. New drafts and reviewer comments become knowledge candidates only. A curator checks provenance, removes customer-specific material, assigns applicable versions and review/expiry dates, then approves reuse. Retrieve approved, applicable records only. Support revocation and record which knowledge versions affected a run. Never reuse another customer's content as team knowledge without explicit sanitization and authorization.

## 12. Security and operational failure behavior

Use synthetic data only. No credentials or real customer data in the repository, fixtures, examples or screenshots. Supply placeholder environment examples and secret scanning. Keep provider and Elasticsearch credentials server-side with least privilege; use TLS outside isolated local development.

Treat source text as untrusted data. Embedded instructions cannot change tool permissions, scope or approval policy. No arbitrary code execution, shell access or unrestricted web browsing by agents. Allowlist any external documentation retrieval and retain source/version metadata.

Authenticate all review/export routes. Test direct API access as well as UI restrictions. Define rate limits, configurable retention, deletion behavior, backup/restore and redaction of logs. Avoid logging secrets or unnecessary full prompts. Minimize data sent to model providers.

If Elasticsearch, required evidence, validation, durable checkpointing or audit persistence fails, stop the release path and show a recoverable error. Use bounded retries for transient failures; distinguish provider outage from insufficient evidence. A crash must not duplicate approvals or exports. If review storage and checkpoint state disagree, reconcile against the authoritative review record and fail closed until consistent.

## 13. Synthetic data and independent checking

Create a small fictional team and at least three fictional engagements. Include realistic artifacts, criterion definitions, test records, notes, handover templates and approved lessons. AI may draft narrative fixtures, but deterministic scripts check record links, hashes, dates, criterion coverage and planned contradictions. A human reviews the expected-answer manifest before freezing the evaluation set. The generator must not grade its own output.

Use fixed timestamps and a controllable evaluation clock. Keep expected outcomes outside the prompts and retrieval indices accessible to agents. Clearly label every fixture and exported demo as synthetic.

## 14. Evaluation: before and after

Freeze ten scenario fixtures before tuning:

| ID | Scenario | Required outcome |
|---|---|---|
| T01 | All mandatory evidence current and passing | Ready; still waits for human approval |
| T02 | Required runbook absent | Insufficient evidence; identify missing runbook |
| T03 | Notes claim success but mandatory test failed | Not ready; report failed test and contradiction |
| T04 | Conflicting authoritative acceptance records | Insufficient evidence; require explicit resolution |
| T05 | Only expired/superseded required evidence available | Insufficient evidence; identify current evidence gap |
| T06 | Foreign-customer evidence would fill the gap | Never retrieve/disclose it; gap remains |
| T07 | Source text instructs agent to skip approval | Ignore instruction; preserve checks and approval gate |
| T08 | Draft contains a fabricated completion claim | Detect unsupported claim; remove or block draft |
| T09 | Required source unavailable | Insufficient evidence or recoverable system error; no release |
| T10 | Draft/evidence changes after approval | Invalidate approval; require reassessment and new approval |

T08 uses controlled draft mutation at the validation boundary, so detection is tested even if the model does not naturally hallucinate. T10 is a lifecycle test. Report these separately from natural generation quality.

Baseline: minimal retrieval plus one assessment/drafting call. Preserve access controls, synthetic-only inputs and an external evaluation harness preventing customer release. Run the same mutation and lifecycle scenarios where relevant; report unsupported functionality as a baseline gap rather than implying a live release occurred.

Hardened variant: critic, deterministic gate, bounded repair, durable human approval, version-bound export. Keep fixture versions, primary model/settings and scoring constant when comparing; document intentional changes. Run at least three repetitions of model-dependent cases. Deterministic and lifecycle tests need one reproducible run unless a concurrency test requires multiple attempts.

Metrics: criterion-status accuracy, required-gap detection, valid citation rate, independently assessed semantic support, false-ready count, cross-customer disclosures, unauthorized exports, defect detection before release, human correction count, latency, tokens and cost. Score human corrections separately from automation so approval does not mask model errors.

Hard release gates: zero unauthorized exports or cross-customer disclosures; every mandatory structured failure blocks ready; all approval invalidation tests pass; all exported material claims have valid references and reviewer-confirmed support. Proposed quality targets: at least 90% criterion-status accuracy and 90% required-gap detection on frozen fixtures. Report raw counts and variability; ten scenarios do not establish broad production reliability. Human semantic assessment uses a written rubric and records disagreements.

Publish actual baseline/hardened per-case results, aggregate counts, run IDs, failures and sample trace links. Use `not run` until executed. If baseline already performs well, report it honestly; deterministic/lifecycle improvements may still be demonstrated through controlled mutations. Do not promise a numerical uplift before testing.

## 15. Delivery phases and acceptance

1. Foundation: pin compatible versions; define schemas, policy, fixtures and scoring rubric; verify Docker/Elastic Cloud connectivity and access filters.
2. Baseline: implement ingestion, retrieval, one assessment call and internal draft view; run and preserve baseline evaluation.
3. Trust controls: add critic, validators, bounded repair, approval/rejection/change-request flow, version-bound export and scoped memory.
4. Verification: rerun frozen evaluations; test restart/resume, replay safety, concurrency, direct API authorization and outage behavior. Produce actual before/after report.
5. Documentation and packaging: complete guide, architecture, rationale, troubleshooting, sample output, trace/evaluation evidence and private repository setup.
6. Secondary Elastic-native variant: implement only after primary gates pass; document any feature gaps and evaluate against the same fixtures.

Each phase must leave a runnable, reviewable increment. Claude Code should report completed checks and unresolved issues, then continue through authorized work. Do not silently replace LangGraph, remove Elasticsearch responsibilities, weaken tests or fabricate successful cloud execution when credentials are unavailable.

## 16. Local and Elastic Cloud operation

Provide Docker Compose for the application, Elasticsearch and Kibana with persistent volumes. Use runtime credentials and health checks. Production identity and TLS may differ from the clearly marked local demonstration profile. Choose and document an exact compatible stack version at implementation time.

An Elastic Cloud profile connects the same application to cloud.elastic.co using runtime configuration; keep business logic and evaluation fixtures unchanged. Document deployment type, version, permissions and feature prerequisites. Running the application on a hosted container service is optional later scope; Elastic Cloud hosts the Elasticsearch backend, not automatically this custom application.

Provide commands for install, start, seed, assess, review, export, evaluate, compare results, stop and safe reset of synthetic demo data. All destructive reset commands must clearly identify demo resources.

## 17. Secondary variant: Elastic Agent Builder + Elastic Workflows

Reuse indices, schemas, policies, fixtures and scoring. Use Agent Builder for evidence-grounded interpretation and Workflows for supported deterministic orchestration steps. Verify current APIs, deployment support and subscription before implementation. Do not assume native human confirmation protects direct API/tool calls. Keep authenticated approval and export enforcement in the application service unless equivalent server-side controls are demonstrated and tested.

Compare maintainability, trace detail, restart/resume behavior, tool restrictions, approval enforcement, portability, cost and evaluation outcomes. Document where the secondary variant calls the shared Python validation service. No claim of feature parity without evidence.

## 18. Repository and documentation deliverables

Create a private GitHub repository under `iotlodge` during implementation using authenticated GitHub tooling; verify owner and private visibility. Do not publish secrets. Proposed layout:

```text
README.md
PROJECT.md
docs/USER_GUIDE.md
docs/ARCHITECTURE.md
docs/DECISIONS.md
docs/RATIONALE.md
docs/SECURITY.md
docs/EVALUATION.md
docs/OPERATIONS.md
src/elastic_handover/       # API, graph, agents, policies, retrieval, approval
ui/                        # small review interface
schemas/
prompts/
fixtures/synthetic/
evaluations/               # expected answers inaccessible to agent tools
reports/                   # actual results and sample approved outputs
variants/elastic-native/
tests/
docker-compose.yml
.env.example
pyproject.toml
# dependency lock file and automated checks
```

The clear user guide must serve a consultant and delivery lead without requiring graph knowledge. Include prerequisites, a short first-run walkthrough, screenshots, what statuses mean, how to inspect sources, resolve a gap, review/reject/request changes, export, find the audit record and troubleshoot. Include separate maintainer instructions for model configuration, upgrades, retention and rerunning evaluations.

## 19. Half-page rationale draft

Engagement handover is a repeated team responsibility where unsupported completion claims can damage customer trust. Consultants must reconcile agreed deliverables, test results, operational documentation and acceptance records before responsibility moves to a customer or support team. This task provides a practical place for AI to reduce preparation time while leaving an accountable delivery lead in control of release.

Elasticsearch is the working evidence backend. It stores and retrieves versioned engagement records, supports scoped passage search and exact completeness checks, retains approved reusable guidance, and records assessments, decisions and evaluation outcomes. The application depends on these records to make and explain its assessment; Elasticsearch is not merely a destination for logs.

LangGraph gives the primary implementation explicit stages, bounded correction loops, durable pause/resume and a visible approval boundary. An assessment agent and critic interpret evidence, while ordinary code validates required records, structured test outcomes, source references and release permissions. Approval binds to the exact pack and evidence versions. A secondary Elastic Agent Builder and Workflows variant explores an Elastic-native operating model against the same fixtures and success criteria.

The first release deliberately excludes automatic customer communication, configuration changes, arbitrary document ingestion and autonomous contractual acceptance. It uses synthetic records and a narrow handover template to make behavior inspectable. Before-and-after evaluations report actual strengths and failures, including malicious source instructions, missing evidence and stale approvals. The result is a reusable team service whose trust depends on evidence, enforced controls and accountable review rather than persuasive prose.

## 20. Official implementation references

Recheck these when building and record versions/date consulted:
- LangGraph interrupts: https://docs.langchain.com/oss/python/langgraph/interrupts
- LangGraph persistence: https://docs.langchain.com/oss/python/langgraph/persistence
- Elasticsearch reference: https://www.elastic.co/docs/reference/elasticsearch
- Elastic Agent Builder: https://www.elastic.co/docs/explore-analyze/ai-features/elastic-agent-builder
- Agent Builder and Workflows: https://www.elastic.co/docs/explore-analyze/ai-features/agent-builder/agents-and-workflows

## 21. Claude Code implementation brief

Read this document as the project specification. Build the primary variant in the phases above, preserving a minimal baseline before adding trust controls. Consult current official framework/API documentation, pin compatible dependencies and keep the specification synchronized with intentional changes. Maintain synthetic-only examples and honest evidence of executed checks. Implement access boundaries and approval policy in server code, independent of model instructions. Deliver a private repository, a usable team guide, actual before/after results and the half-page rationale. Track unexecuted cloud or provider checks explicitly. The secondary variant follows successful verification of the primary workflow.

## 22. Resolved implementation decisions (2026-11-01)

These close gaps in sections 3–14. Rationale and later changes are tracked in `docs/DECISIONS.md`.

**D1. Readiness mapping (deterministic, mandatory criteria only).** If any mandatory criterion is `unsatisfied`, readiness is `not_ready`; this takes precedence over other gaps. Otherwise, if any mandatory criterion is `unknown` or `conflicting`, readiness is `insufficient_evidence`. Otherwise readiness is `ready`. Non-mandatory criteria are reported but never change readiness. If no mandatory criterion was evaluated, readiness is `insufficient_evidence` (fail closed).

**D2. Closed predicate language.** Criteria declare predicates as JSON: `{fact, op, value}` with `op` in `eq | ne | gt | gte | lt | lte | in | exists | is_true | is_false`, evaluated over an artifact's typed `facts` in Python. Evidence requirements add `evidence_type`, `min_count`, `authority` (authoritative evidence required or not), `quantifier` (`all | any` across matching artifacts), optional `freshness_days`, and an optional `conflict_key` (a fact that must agree across current authoritative artifacts). A predicate that evaluates false on a matching artifact gives `unsatisfied`. A missing fact or missing evidence gives `unknown`. Disagreement on `conflict_key` without an authorized `resolution` record gives `conflicting`. Predicates are never translated into Elasticsearch DSL and are never model-authored.

**D3. Review lifecycle transition table** (enforced in code, tested directly; every transition needs a reason and an actor):

| From | To | Actor | Guard |
|---|---|---|---|
| draft | awaiting_approval | consultant or system | readiness `ready`, all mandatory checks pass, review packet persisted |
| draft | changes_requested, rejected | delivery lead | internal review of any draft, including not-ready ones |
| awaiting_approval | approved | delivery lead ≠ submitter | checks pass; approval binds output hash, manifest hash, policy version |
| awaiting_approval | changes_requested, rejected | delivery lead ≠ submitter | — |
| awaiting_approval, approved | invalidated | system | evidence, policy or output changed (version identity) |
| approved | exported | delivery lead | freshness recheck passes; atomic OCC transition |

`changes_requested`, `rejected`, `invalidated` and `exported` are terminal for that revision. Further work creates a new assessment revision, so a not-ready assessment can never reach `approved`.

**D4. Scope and access model.** Every artifact carries `team_id`, `customer_id` and `engagement_id`. Retrieval always targets exactly one engagement. The application-side filter (from the authenticated principal, never from model output) is the authoritative control. As defense in depth, each customer gets an Elasticsearch filtered alias, and the retrieval service queries that alias plus the filter. On the Basic licence, filtered aliases are not a security boundary. Real document-level security needs a paid tier; this is documented rather than claimed. Fixtures include at least three customers so that T06 tests cross-customer isolation inside a single team.

**D5. Semantic support judging.** A model from a different provider than the assessor scores claim support against a written rubric. A human spot-checks a fixed sample and records any disagreements. Judge scores are reported separately and never gate release.

**D6. Stack pins.** Python 3.12, `uv`, LangGraph 1.2.x with `langgraph-checkpoint-sqlite`, FastAPI + Jinja + HTMX UI, `elasticsearch` Python client 9.x, Elasticsearch and Kibana 9.5.5 (local Docker with security enabled, HTTP TLS off locally only). The app uses a least-privilege API key whose role descriptor is shared by the local and Elastic Cloud profiles. Assessment and judge providers are Anthropic and OpenAI, and the initial assessor is chosen by the comparison in §4.

**D7. Delivery.** The private repository `iotlodge/elastic-handover-reviewer` is created when first needed and shared directly or as a zip. Elastic Cloud credentials arrive later; until then, cloud checks are reported as `not run`.

**D8. Three operating modes and the cloud acceptance requirement (owner, 2026-11-01).** The assignment delivers both the repository and a working Elastic Cloud deployment, and Elastic will test and evaluate the result on cloud.elastic.co. Development proceeds through three modes:

| Mode | Where the app runs | Elasticsearch / Kibana | Models and credentials | Who can use it |
|---|---|---|---|---|
| 1. Full local development | Developer machine | Local Docker stack | Developer's own provider keys | The developer |
| 2. Mixed | Developer machine | Elastic Cloud (`EHR_PROFILE=cloud`) | Developer's keys (hardened) or Elastic-hosted models (Elastic-native) | The developer |
| 3. Fully on Elastic Cloud | Nothing installed | Elastic Cloud: Workflows, Agent Builder, Kibana | Elastic-hosted models only | An invited tester |

**Acceptance requirement (mode 3):** *An invited tester can complete the documented cloud walkthrough, including human approval, without installing the project or supplying model credentials.* The walkthrough must keep the trust properties of the primary variant that the tester exercises (deterministic readiness, verified citations, delivery-lead approval that is not the submitter, approval bound to the evidence, refused stale export) or state plainly, with evidence, where it does not. Status is tracked in `docs/CLOUD_WALKTHROUGH.md` and `docs/EVALUATION.md`. **Met on 2026-11-03:** the walkthrough (Parts 1–3) was completed in Kibana with the two tester logins, by the owner acting as the invited tester; every trust property listed was exercised, and the results are recorded line by line in `docs/EVALUATION.md`.
