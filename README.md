# Elastic Handover Reviewer

**An evidence-checked "ready for handover?" review for Elastic Professional Services teams. AI does the preparation; a delivery lead makes the decision.**

> Status: Phases 1–5 complete (foundation, baseline, trust controls, verification, documentation). The secondary Elastic-native variant (Phase 6) and the Elastic Cloud run follow once a trial deployment is available. Everything here uses **synthetic, fictional data**. No customer readiness is certified.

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

## The variants

| Variant | What it is | Status | Use it for |
|---|---|---|---|
| **Hardened** (primary) | The full workflow: fixed rules, AI drafting, independent AI check, automatic checks, one correction round, human approval, safe release | Built | Day-to-day use |
| **Baseline** | One AI call with the same evidence, no safeguards | Built | Before/after comparison only |
| **Elastic-native** (secondary) | The same job built on Elastic Agent Builder and Workflows, reusing the same data and tests | Planned (Phase 6, on an Elastic Cloud trial) | Comparing an Elastic-native operating model |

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

# Elastic-native: planned
VARIANT=elastic-native ./dev.sh assess ENG-HALV-001   # reports "not built yet"
```

In the web UI, choose **Hardened** or **Baseline** on the engagement page. Run `./dev.sh help` for every command. The [user guide](docs/USER_GUIDE.md) explains each screen, status and role.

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

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, hardened workflow graph, who decides what, records and lifecycle |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every design decision with rationale and where it is enforced; known limitations |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Scenarios, metrics, rubric, baseline and hardened results, scoring corrections |
| [docs/USER_GUIDE.md](docs/USER_GUIDE.md) | Consultant, delivery lead, curator and maintainer usage for both variants |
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
- Elastic Cloud operation is configured and documented but **not yet run**, because cloud credentials haven't been supplied. The Elastic-native variant is not built yet.
