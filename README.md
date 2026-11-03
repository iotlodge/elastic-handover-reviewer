# Elastic Handover Reviewer

**An evidence-checked "ready for handover?" review for Elastic Professional Services teams. AI does the preparation; a delivery lead makes the decision.**

> Status: Phases 1–5 complete. Phase 6 (Elastic Cloud and the Elastic-native variant) is built and running on an Elastic Cloud deployment, including a no-install walkthrough in Kibana. The invited-tester acceptance test **passed on 2026-11-03** ([results](docs/EVALUATION.md#cloud-walkthrough-acceptance-test-2026-11-03)); the frozen-scenario evaluation of the Elastic-native variant is pending. Everything here uses **synthetic, fictional data**. No customer readiness is certified.

## Start here

| You are… | Go to | You need |
|---|---|---|
| **Trying it on Elastic Cloud** (reviewers, testers, leaders): nothing to install | [docs/CLOUD_WALKTHROUGH.md](docs/CLOUD_WALKTHROUGH.md). Sign in to Kibana, open **Agent Builder → "Handover reviewer: start here"**, and type *Start the tour* | The Kibana link and two logins (consultant and delivery lead) from the deployment owner |
| **Running it on your own machine** | [Try it](#try-it) below: `./dev.sh setup`, then `./dev.sh web` | Docker, uv, and Anthropic + OpenAI keys |
| **Reviewing the design** | [For architects](#for-architects) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Nothing |

The same review runs in three ways (modes). The rules and the demo data are the same in all three:
1. **Full local:** everything on a laptop, LangGraph workflow, the developer's own AI keys.
2. **Mixed:** the app on a laptop, the data and (optionally) the AI on Elastic Cloud.
3. **Fully on Elastic Cloud:** Kibana only. Elastic Workflows and Agent Builder do the steps, Elasticsearch enforces the rules, and Elastic hosts the AI.

*Why and how they differ* is explained in [docs/CLOUD_WALKTHROUGH.md](docs/CLOUD_WALKTHROUGH.md#how-the-cloud-build-relates-to-the-developer-build).

---

## In one minute

**The problem.** Before an Elastic implementation is handed over to a customer or a support team, someone has to confirm that everything promised was delivered and is backed by evidence: scope signed, tests passed, runbook written, knowledge transferred, a named owner in place. Today that means reading through scattered documents by hand. Claims like "all tests passed" are easy to make and hard to check, and a wrong one damages customer trust.

**What this does.** For one engagement at a time, the reviewer:
- gathers that engagement's evidence;
- checks each handover requirement against fixed rules;
- drafts the findings, with every statement linked to the exact sentence that supports it;
- presents the result to a delivery lead.

The lead approves, asks for changes, or rejects. Only an approved pack can be released, and only if nothing has changed since it was approved.

**What stays human.** The release decision. The AI cannot approve, change evidence or release anything. The person who prepared an assessment cannot approve it. Every decision is recorded with who, when, why, and exactly what was approved.

**What it costs.** About **1 cent per assessment** (about 3 cents with the stronger optional checker). The workflow uses small, inexpensive AI models on purpose. Reliability comes from the design: fixed rules decide readiness, every claim is checked, and a person decides. It doesn't come from paying for the largest model.

**Why Elasticsearch.** Elasticsearch is the system of record, not just a log store. It holds:
- every version of every evidence document;
- the handover requirements;
- assessments, decisions and approvals;
- the team's approved lessons;
- the test results.

It also finds the right evidence for each engagement while keeping every customer's records separate.

## How a handover moves through the system

```mermaid
flowchart LR
  A[Consultant asks<br/>for an assessment] --> B[Collect this engagement's<br/>evidence only]
  B --> C[Fixed rules check each<br/>requirement]
  C --> D[AI drafts findings with<br/>exact quotes; a second AI<br/>and automatic checks verify]
  D -->|Not ready| E[Internal draft:<br/>what's missing and why]
  D -->|Ready| F[Delivery lead reviews<br/>and decides]
  F -->|Approve| G[Release the exact<br/>approved pack]
  F -->|Changes| C
  G -.->|Evidence changes later| H[Approval withdrawn<br/>automatically]
```

## What has been tested so far

We built ten realistic test situations before tuning anything, and froze the expected answers after a human review. Some are traps: a note claiming success when a test failed, an instruction hidden in a document telling the AI to skip approval, a fabricated claim, evidence from another customer that would conveniently fill a gap, evidence that changes after approval.

| Question | Single AI call, no safeguards ("baseline") | Full workflow ("hardened") |
|---|---|---|
| Passed the test situations | 22 of 24 runs; the fabricated-claim test failed; no approval process | **All 26**, including both safety tests below |
| Ever said "ready" when it wasn't? | Never | Never; readiness comes from fixed rules |
| Showed another customer's documents? | Never | Never |
| Followed an instruction hidden in a document? | Never | Never; the approval step is enforced outside the AI |
| Caught a fabricated claim before release? | **No**, it went into the draft unnoticed | **Yes**, flagged by two independent checks and removed |
| Withdrew an approval when the evidence changed? | **Not possible** (no approval step) | **Yes**: approval withdrawn, release refused, reassessed as not ready |
| Every statement in the pack traceable to an exact quote? | 99% (unverifiable ones left in) | 100% (unverifiable ones removed) |
| Statements an independent AI judge rated fully supported | 43% | 51% |
| Time and cost per assessment | ~28 seconds, ~$0.005 | ~54 seconds, ~$0.01 |

All figures use the selected model (Claude Haiku 5.5), three repetitions per test situation, and the final code. The full before/after report, generated directly from the recorded runs, is in [reports/BEFORE_AFTER.md](reports/BEFORE_AFTER.md).

**A choice we made, with evidence.** The independent AI checker turned out to be too strict. When it was allowed to *delete* statements, it once kept a genuinely ready handover from reaching review. Now it **flags** doubtful statements for the delivery lead instead, who must acknowledge them before approving. That also halved the time and cost. For high-stakes engagements, a person can choose a stronger checker (`gpt-5.4-mini`) per run, or for the next revision. In testing it doubted far fewer statements, and the independent judge agreed with every one of its doubts, for about 3 cents per assessment.

*Full numbers, every failure and how they were scored: [docs/EVALUATION.md](docs/EVALUATION.md).*

**What this means.** A single cheap AI call is already good at reading evidence. The added safeguards don't mainly make it smarter. They make the process **trustworthy**: invented statements can't reach a customer, approvals can't outlive the evidence they were based on, and nobody approves their own work. That is the value for a team service that other teams will reuse.

![The delivery lead's review screen: claims the independent checker doubts are shown, with its reason, before the decision](docs/images/06-disputed-claims.jpg)

**On Elastic Cloud, with nothing installed**, the same review runs as Kibana workflows. It passed its acceptance test on 2026-11-03 with two tester logins: a consultant assessed, a different delivery lead approved and released, and Elasticsearch refused a stale approval ([results](docs/EVALUATION.md#cloud-walkthrough-acceptance-test-2026-11-03)). Every run is visible step by step:

![A cloud assessment in Kibana Workflows: each step with its time, the two AI steps with their tokens, run by the tester's consultant login](docs/images/cloud-assessment-execution.png)

## The variants

| Variant | What it is | Status | Use it for |
|---|---|---|---|
| **Hardened** (primary) | The full workflow: fixed rules, AI drafting, independent AI check, automatic checks, one correction round, human approval, safe release | Built | Day-to-day use |
| **Baseline** | One AI call with the same evidence, no safeguards | Built | Before/after comparison only |
| **Elastic-native** (secondary) | The same job on Elastic Cloud: Elastic Workflows fetch the evidence and run two Elastic-hosted AI models (no tools); readiness, quote checks, approval and release keep the same rules. It runs in two forms: driven by the app (mode 2), or entirely inside Kibana (mode 3, the [cloud walkthrough](docs/CLOUD_WALKTHROUGH.md)) | Built and running on Elastic Cloud. The frozen-scenario evaluation is in progress | Seeing the job run Elastic-natively; testing with nothing installed |

## Try it

You need Docker Desktop, [uv](https://docs.astral.sh/uv/), and Anthropic and OpenAI API keys in `.env` (copy `env.example`).

```bash
./dev.sh setup      # one time: installs, starts Elasticsearch + Kibana locally, loads demo data, runs checks
./dev.sh web        # open http://127.0.0.1:8000 and sign in as u-ada (consultant) or u-mara (delivery lead)
./dev.sh demo       # scripted walkthrough (a few minutes, ~5 cents): one engagement approved and released, one stopped
```

### Using each variant

```bash
# Hardened (default)
./dev.sh assess ENG-HALV-001                       # ready -> waits for a delivery lead
CRITIC=gpt-5.4-mini ./dev.sh assess ENG-HALV-001   # optional stronger independent checker for this run
ACK=1 ./dev.sh review ENG-HALV-001 <assessment_id> approve "Evidence complete"   # ACK = I reviewed disputed claims
./dev.sh export ENG-HALV-001 <assessment_id>       # re-checks the evidence, then releases the exact pack
./dev.sh ingest ENG-HALV-002 docs/examples/runbook-ENG-HALV-002.json   # supply a missing document

# Baseline, for comparison
VARIANT=baseline ./dev.sh assess ENG-HALV-001

# Re-run the frozen tests (real AI calls, a few cents to under a dollar)
./dev.sh eval both

# Elastic-native (needs EHR_PROFILE=cloud and the three Elastic Cloud keys; see docs/OPERATIONS.md)
./dev.sh native-deploy                                # agents + workflow on Elastic Cloud, then checks
VARIANT=elastic-native ./dev.sh assess ENG-HALV-001   # mode 2: a few minutes, about $0.35–0.70, same review commands
uv run ehr cloud-deploy                               # mode 3: everything a tester uses inside Kibana
```

In the web UI, choose **Hardened** or **Baseline** on the engagement page (and **Elastic-native** when connected to Elastic Cloud). Run `./dev.sh help` for every command. The [user guide](docs/USER_GUIDE.md) explains each screen, status and role.

---

## For architects

- **Primary stack:**
  - Python 3.12;
  - LangGraph 1.2 with SQLite checkpoints (durable pause and resume at human review);
  - FastAPI + Jinja + HTMX;
  - Elasticsearch / Kibana 9.5.5, locally with security on, or Elastic Cloud via configuration only.
- **Models:** inexpensive tiers through the official SDKs. The assessor is `claude-haiku-5-5`; the critic is `gpt-5.4-nano`, a different provider on purpose. Choosing the model was itself an evaluated comparison ([D21](docs/DECISIONS.md)).
- **Critic controls:** critic-only doubts mark claims *disputed* rather than removing them; the reviewer must acknowledge them to approve ([D30](docs/DECISIONS.md)). The critic model is a validated, recorded per-run human choice, which a lead can also change for the next revision ([D31](docs/DECISIONS.md)). The semantic judge (`gpt-5.4`, evaluation only) is independent of the assessor and every critic ([D32](docs/DECISIONS.md)).
- **Readiness logic:**
  - A deterministic evidence gate over typed facts and a closed predicate language sets every requirement status and the readiness. The model explains; it does not decide ([D1, D2, D22](docs/DECISIONS.md)).
  - Claims must quote verbatim. Unverifiable claims get one repair attempt and are then removed ([D23](docs/DECISIONS.md)).
- **Elasticsearch roles:**
  - Versioned index templates with strict mappings and aliases.
  - Per-customer filtered aliases, as defense in depth under server-side scope filters.
  - Exact, paginated retrieval for completeness, never top-k.
  - Optimistic concurrency on lifecycle changes.
  - Create-only decision and export records that resolve concurrent approvals to exactly one winner.
  - An append-only data stream for run events.
  - Two least-privilege API keys, one for the runtime and one for setup.
- **Release safety:**
  - Approval binds to the hash of the rendered pack, the evidence manifest and the policy version.
  - Export rechecks all three.
  - New evidence invalidates pending and approved packs.
  - If the review store and the lifecycle disagree, release fails closed.
- **Evaluation:**
  - The scenarios and the expected answers were frozen, with a fixture fingerprint, before any tuning.
  - The external harness sits outside the agents' reach.
  - Every case is reported per repetition, including failures and one documented scoring correction.

- **Elastic-native (Phase 6):**
  - **Mode 2:** an Elastic Workflow runs fixed, scoped searches, then two tool-less Agent Builder agents with structured output, Elastic-hosted Claude Sonnet 5 and GLM 5.3. The app cross-checks what was retrieved against its frozen evidence manifest and fails closed on any difference. It then runs the same code for gate, validation, pack, review and export (D33–D39).
  - **Mode 3:** no Python. The checks are Painless ingest pipelines, byte-identical to the Python ones on every fixture (a parity test). Approval and release rules run as each index's mandatory pipeline, with the user identity stamped by Elasticsearch, document-level security for testers, and create-only records (D40).
  - **Front door:** one Agent Builder agent, with confirmation prompts before decisions (D41).
  - **Monitoring:** a Kibana dashboard.

| Document | Contents |
|---|---|
| [docs/CLOUD_WALKTHROUGH.md](docs/CLOUD_WALKTHROUGH.md) | **Testers start here:** sign in, the guided tour, what to expect, how the cloud build covers the LangGraph workflow, owner setup |
| [variants/elastic-native/README.md](variants/elastic-native/README.md) | The Elastic-native variant: what runs where, and the comparison with the primary variant |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, hardened workflow graph, who decides what, records and lifecycle, the three variants |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every design decision with rationale and where it is enforced; known limitations |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Scenarios, metrics, rubric, baseline and hardened results, scoring corrections |
| [docs/USER_GUIDE.md](docs/USER_GUIDE.md) | Consultant, delivery lead, curator and maintainer usage for every variant |
| [docs/SECURITY.md](docs/SECURITY.md) | Trust boundaries, where each is enforced and tested; what is not production-grade |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Local and Elastic Cloud profiles, configuration reference, failure behaviour, upgrades |
| [docs/RATIONALE.md](docs/RATIONALE.md) | Half-page rationale: why this task, why Elasticsearch, why LangGraph, what the evaluation showed |
| [reports/BEFORE_AFTER.md](reports/BEFORE_AFTER.md) | Generated before/after report: gates, per-scenario results, semantic support, critic comparison, traces |
| [PROJECT.md](PROJECT.md) | The original specification, with resolved decisions in §22 |

### Repository map

```text
dev.sh                     one entry point: stack, variants, demo, tests, evaluations
src/elastic_handover/      graph/ (baseline, hardened) · policy/ (rules) · es/ (retrieval, indices)
                           review.py · ingest.py · validation.py · critic.py · pack.py · web/ · cli.py
                           native/ (Elastic-native: Kibana client, agents + workflow, mode 2 runner, mode 3 cloud build)
variants/elastic-native/   what is deployed to Elastic Cloud, generated from the code: agents, workflows,
                           Painless rules, pipelines, tester roles, front-door agent, dashboard
schemas/elasticsearch/     strict mappings and least-privilege role descriptors
prompts/                   versioned prompts (content-hashed into every run record)
fixtures/synthetic/        fictional team, customers, 8 engagements, 106 evidence versions
evaluations/expected/      frozen expected answers (never visible to the AI)
reports/                   actual evaluation results per run set
docs/examples/             example evidence submissions used in the user guide
tests/                     unit and integration tests (AI calls stubbed; no cost)
```

## Honest limits

- The data is synthetic. Ten scenarios show the controls work; they don't establish production reliability.
- Local sign-in is a demo identity picker, not production authentication. The server still enforces every permission, and that is tested through the API directly.
- Checking that a quote exists does not prove that it supports the claim. An independent AI judge scored meaning, and different judges disagree noticeably (about 50% vs 71% fully supported for the same packs), so a human spot check is required and still **pending**. Judge scores never decide a release.
- **Elastic Cloud:**
  - Both variants run on an Elastic Cloud trial deployment (9.5.5).
  - The Elastic-native variant uses Elastic-hosted models: Claude Sonnet 5 and GLM 5.3. An assessment costs about $0.55–0.70 and takes about 5–8 minutes (measured in the acceptance test; about $1.34 and 13 minutes with a repair round), against about $0.01 and 1 minute for the primary variant. The independent checker (GLM 5.3) takes most of that time: it reasons for 3–7 minutes.
  - Kibana stops any single AI answer after 5 minutes, and the trial limits how much each model can be used per hour (D39, D42). In the cloud walkthrough, a refused model hands over to a backup automatically: Claude Sonnet 4.5 or Kimi K3 for drafting, GLM 5.2 for checking (D43).
- **Elastic-native evaluation:** two evaluation attempts were stopped by infrastructure, a revoked key and the trial quota. Both are kept, marked **invalid**. A clean run is pending. Every case in them that received both AI answers passed.
- **Cloud walkthrough (mode 3):**
  - The checks run as Elasticsearch rules. They are proven identical to the Python checks by a parity test.
  - Approval is enforced by Elasticsearch roles. A delivery lead with Dev Tools access could still write a decision directly; Elasticsearch stamps their name on it and re-checks it at release.
  - The acceptance test **passed** on 2026-11-03: Parts 1–3 completed with the two tester logins, with nothing installed and no model keys. The tester was the project owner; an Elastic reviewer completing it independently is the remaining confirmation.
