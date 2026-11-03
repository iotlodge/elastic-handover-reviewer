# User guide

This guide is for the people who use the handover reviewer: **consultants** who prepare a handover, **delivery leads** who decide whether it can be released, and **knowledge curators** who keep the team's shared guidance clean. A short section at the end covers maintainers. You don't need to know how the workflow is built to use it.

> Everything in this repository is synthetic: fictional customers, engagements and people. An approved pack is an internal decision. It is not customer acceptance, and the tool never sends anything to a customer.

## 1. What the tool does for you

You choose an engagement and ask for an assessment. The tool then:

1. collects every current piece of evidence recorded for that engagement, and only that engagement;
2. checks each handover requirement against that evidence using fixed rules;
3. has an AI assistant draft plain-language findings, with every statement linked to the exact sentence it relies on;
4. has a second, independent AI reviewer and a set of automatic checks verify those findings;
5. shows a delivery lead what is supported, what is missing and what conflicts, and **waits for that person's decision**.

Nothing is released unless a delivery lead approves it, and nothing changes once it is approved. If the evidence changes after approval, the approval is withdrawn automatically.

## 2. Three ways to run an assessment ("variants")

| | **Hardened** (use this) | **Elastic-native** (on Elastic Cloud) | **Baseline** (comparison only) |
|---|---|---|---|
| Purpose | The real workflow | The same workflow run by Elastic's own Workflows and Agent Builder | Shows what a single AI call would do without safeguards |
| Who decides readiness | Fixed evidence rules | The same fixed evidence rules | The AI's own judgment |
| Statements checked | Yes: automatic quote checks (failures removed), plus an independent AI checker whose doubts are shown to you as *disputed* | Yes, the same checks | No, only recorded |
| Human approval and export | Yes | Yes, the same screens and rules | No |
| AI models | Small paid models (Claude Haiku, GPT-5.4 nano/mini) | Models hosted by Elastic (Claude Sonnet 5 drafts, GLM 5.3 checks) | Claude Haiku |
| Typical time and cost per assessment | about 1 minute, about 1 cent (about 3 cents with the stronger checker) | about 5–8 minutes, about 55–70 cents in the cloud walkthrough (longer with a repair round or a backup model) | under 30 seconds, about half a cent |

**Trying it without installing anything?** Use the [cloud walkthrough](CLOUD_WALKTHROUGH.md): it runs entirely in Kibana, with a chat assistant as the front door.

For you, Hardened and Elastic-native look and behave the same: the same statuses, the same review screen, the same approval rules. Elastic-native appears on the engagement page only when the application is connected to Elastic Cloud. In Kibana it additionally shows each run as a workflow execution. That execution has its own "approve" pause, which only **mirrors** your decision in this application: approving it in Kibana releases nothing.

## 3. First run (about 5 minutes)

Prerequisites: Docker Desktop, [uv](https://docs.astral.sh/uv/), and API keys for Anthropic and OpenAI in `.env` (copy `env.example`).

```bash
./dev.sh setup      # installs, starts Elasticsearch + Kibana, loads the demo data, runs checks
./dev.sh web        # open http://127.0.0.1:8000
./dev.sh demo       # optional: scripted walkthrough of a ready and a failing engagement (about 5 cents)
```

Sign in by choosing a demo identity. On the local demo this is just a picker, not real authentication, but the server still enforces every permission.

| Identity | Role | Use it to… |
|---|---|---|
| `u-ada`, `u-rui` | Consultant | run assessments, add evidence |
| `u-mara` | Delivery lead | review, approve, request changes, reject, export |
| `u-tomas` | Consultant and delivery lead | see that nobody can approve their own submission |
| `u-ines` | Knowledge curator | approve or revoke reusable team guidance |
| `u-kai` | Another team | see that other teams' engagements stay invisible |

![Sign-in with a demo identity](images/01-sign-in.jpg)

![Engagement list with latest readiness and review stage](images/02-engagements.jpg)

## 4. What the statuses mean

**Readiness**, one per assessment:

| Readiness | Meaning | What you do |
|---|---|---|
| `ready` | Every mandatory requirement is met by current evidence | A delivery lead reviews and decides |
| `not_ready` | At least one mandatory requirement explicitly fails (for example a failed test or an open blocker) | Fix the underlying problem, add the new evidence, reassess |
| `insufficient_evidence` | Something mandatory is missing, out of date, withdrawn, unreachable, or contradicted by another official record | Supply or correct the evidence, reassess |

**Requirement status**, one per row of the evidence matrix: `satisfied`, `unsatisfied` (explicit failure), `unknown` (missing, stale, superseded or unavailable), `conflicting` (two official records disagree).

**Review stage** of an assessment:

| Stage | Meaning |
|---|---|
| `draft` | Internal working result. Not-ready assessments always stay here. |
| `awaiting_approval` | Ready and all checks passed; waiting for a delivery lead |
| `approved` | A delivery lead approved this exact pack |
| `exported` | The approved pack was released for handover (still an internal file) |
| `changes_requested` | The lead asked for changes; a new revision is created automatically |
| `rejected` | The lead rejected it |
| `invalidated` | The evidence changed after the pack was prepared or approved; reassess |

## 5. Consultant: run an assessment and fix gaps

1. **Run it.** Open an engagement, keep **Hardened** selected, and click **Run assessment**. Progress appears step by step and usually takes 30 to 90 seconds. From the command line: `./dev.sh assess ENG-HALV-001`.

   ![Run form with variant and critic choice](images/09-run-assessment-critic-choice.jpg)

2. **Read the evidence matrix.** Each row is one requirement:
   - its status;
   - what the AI assistant said, with a ⚠ where that differs from the rules;
   - the evidence the rules relied on;
   - anything missing.
   **Choosing the independent checker (optional).** Every hardened run is double-checked by a second AI from a different company. The default, `gpt-5.4-nano`, is the cheapest. For a high-stakes engagement you can pick `gpt-5.4-mini`, which is more accurate and costs about 4× more for that check (still a few cents). Choose it in the **Independent critic** box, or run `CRITIC=gpt-5.4-mini ./dev.sh assess <ENG>`, or call `POST /api/engagements/{id}/assessments?critic=gpt-5.4-mini`. Only approved models are accepted, and the choice is recorded with the run.
3. **Inspect a source.** Each statement links to the exact version of the document it cites, with the cited sentence highlighted. A statement whose quote couldn't be found word-for-word is removed and listed under *Unresolved findings*.

   ![A not-ready draft: the failed test, the contradicting note, and a disputed claim](images/07-not-ready-contradiction.jpg)

   ![Source viewer with the cited sentence highlighted](images/08-source-viewer.jpg)

4. **Fix a gap.** Add the missing or corrected evidence as a new version. Old versions are never overwritten. For example, ENG-HALV-002 has no runbook:

   ```bash
   ./dev.sh ingest ENG-HALV-002 docs/examples/runbook-ENG-HALV-002.json
   ./dev.sh assess ENG-HALV-002       # readiness moves from insufficient_evidence to ready
   ```

   Or use the API: `POST /api/engagements/{id}/artifacts` with the same JSON. The server assigns the version number, the fingerprint (hash) and the author itself. Adding evidence automatically withdraws any pending or approved pack for that engagement.
5. **Conflicting official records** (for example a sponsor accepted but the QA lead rejected) can only be settled by the engagement's delivery lead. The lead records a resolution that points to supporting evidence, which must already be on file:

   ```bash
   ./dev.sh ingest ENG-BRWT-002 docs/examples/mail-ENG-BRWT-002.json u-tomas
   ./dev.sh ingest ENG-BRWT-002 docs/examples/resolution-ENG-BRWT-002.json u-tomas
   ```

## 6. Delivery lead: review, decide, export

Open an assessment that is `awaiting_approval`. The page shows, in this order:
- the automatic checks;
- the unresolved findings;
- the evidence matrix;
- the exact pack text you would be approving;
- only then, the decision form.

![Review summary: injected instruction ignored, provenance](images/03-review-summary-injection-ignored.jpg)

![Automatic checks and evidence matrix](images/04-checks-and-evidence-matrix.jpg)

![Disputed claims shown before the decision, with the acknowledgement box](images/06-disputed-claims.jpg)

![Exact pack text and the decision form](images/05-pack-and-decision.jpg)


- **Disputed claims.** If the independent checker doubted a statement whose quote is verified, the statement stays in the pack, is marked **disputed**, and is listed with the checker's reason above the decision form. Testing showed this checker is often too strict, so you decide. Approving a pack with disputed claims requires ticking "I reviewed the disputed claims" (`ACK=1` on the command line, `"acknowledge_disputes": true` in the API). The number you acknowledged is recorded with your approval.
- **Approve this exact pack**: available only when readiness is `ready`, all checks pass, and you didn't submit it yourself. A reason is required. Your approval is tied to this pack and this evidence snapshot.
- **Request changes**: your reason is passed to a new revision, which runs automatically and comes back for review. You can also ask for that revision to be re-checked with a stronger checker: pick it in the form, or use `NEXT_CRITIC=gpt-5.4-mini ./dev.sh review … request_changes "…"`.
- **Reject**: closes this revision.
- **Export**: after approval, the tool re-checks that nothing has changed and then releases the exact approved text. If anything changed, it withdraws the approval instead.

From the command line:

```bash
ACK=1 ./dev.sh review ENG-HALV-001 <assessment_id> approve "Evidence complete; support owner named."
./dev.sh export ENG-HALV-001 <assessment_id>
```

Not-ready drafts can also get *request changes* or *reject*, which records internal feedback. They can never be approved.

**Where the audit trail is:** every page lists its decision records, with who, when, why, and what exactly was approved. Approved exports are listed under **Approved exports**, and the files are in `data/exports/`. In Kibana (http://localhost:5601, user `elastic`, password `ELASTIC_PASSWORD` in `.env.local`), open **Discover** and choose a data view: *run events (audit trail)* for every step of every run, or *decisions and exports* for every decision. `./dev.sh setup` creates the data views; you can recreate them with `uv run ehr kibana-setup`. To see one run, filter on `run_id`. The before/after report links straight to sample runs.

## 7. Knowledge curator: reusable team guidance

Reviewer comments become **candidates**, which are never shown to the AI. Under **Team knowledge** you can:
- **approve** a cleaned-up version, with tags and review and expiry dates. Text naming a customer or an engagement is rejected.
- **revoke** guidance that is no longer right.

Assessments use only approved, unexpired guidance from your own team, and each assessment records which guidance it used.

## 8. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| "Recoverable system error, no draft produced" | AI provider unavailable or returned an unusable answer | Retry later. This is not a finding about the engagement. |
| Approve button missing | Not ready, checks failed, you submitted it, or someone already decided | Read the warning above the form |
| "claim(s) are disputed … confirm acknowledge_disputes" | The pack contains disputed claims you haven't acknowledged | Read them, then tick the box (`ACK=1`) |
| "critic … is not allowed" | The requested checker isn't on the approved list | Use `gpt-5.4-nano` or `gpt-5.4-mini`, or ask a maintainer |
| "Approval refused and assessment invalidated" | Evidence changed while it was waiting | Reassess |
| Engagement not visible | Not assigned to your team or customer | Expected behaviour |
| `./dev.sh status` shows health errors | Docker stopped or still starting | `./dev.sh up`, wait about 30 seconds |
| "Review store and lifecycle disagree" | An interrupted write was detected | Release actions stay blocked; contact a maintainer |

## 9. Maintainers

- **Models.** These are set in `.env`: `EHR_ASSESSOR_MODEL` (default `claude-haiku-5-5`), `EHR_CRITIC_MODEL` (default `gpt-5.4-nano`, which must be the other provider), `EHR_CRITIC_MODELS_ALLOWED` (the models people may choose per run; default nano and mini), and `EHR_CRITIC_POLICY` (`flag`, the default, keeps doubted claims as disputed; `remove` drops them). The choices are in `src/elastic_handover/llm.py::MODELS`. Change a model only together with a re-run evaluation (`./dev.sh eval both`) and a new entry in `docs/DECISIONS.md`.
- **Evaluations.**
  - Commands: `./dev.sh eval baseline|hardened|both|elastic-native [reps]` (elastic-native needs the cloud profile).
  - Results go to `reports/<variant>/<run_set>/summary.md` and the `ehr-evaluations` index.
  - The expected answers are frozen. If the demo data changes, the harness refuses to run until the expectations are reviewed and frozen again.
- **Elastic Cloud.**
  - In `.env`, set `EHR_PROFILE=cloud`, `EHR_ES_CLOUD_ID` (or an `https://` endpoint), `EHR_ES_API_KEY` and `EHR_ES_SETUP_API_KEY`.
  - Create the two API keys in Kibana from `schemas/elasticsearch/app-role.json` and `setup-role.json`.
  - Then run `uv run ehr setup-indices`, `uv run ehr seed` and `./dev.sh status`. The business logic and the demo data are unchanged.
  - Remove `EHR_PROFILE=cloud` from `.env` to work on the local stack again.
- **Reset and retention.** `./dev.sh reset` reloads only the synthetic demo indices. `./dev.sh destroy` removes the local containers and their data.
- **Upgrades.** Versions are pinned in `uv.lock` and `docker-compose.yml`. After any upgrade, run `./dev.sh check` and `./dev.sh test all`.
- **Elastic-native variant.**
  - Needs the cloud profile plus a third key, `EHR_KIBANA_API_KEY`, created from `schemas/elasticsearch/native-role.json`.
  - `./dev.sh native-deploy` creates or updates the two agents and the workflow, then checks models, tools and key privileges. Re-run it after changing `EHR_NATIVE_ASSESSOR_MODEL` / `EHR_NATIVE_CRITIC_MODEL` (Elastic-hosted, different vendors); runs refuse to start against an out-of-date workflow.
  - What is deployed is committed under `variants/elastic-native/` and generated from the same prompts and output formats as the hardened variant (`uv run ehr native-render`).
  - Kibana keeps every workflow execution, including the evidence packet sent to the agents, under Kibana's own retention; `./dev.sh reset` does not remove it.
  - Details and the comparison with the hardened variant: [variants/elastic-native/README.md](../variants/elastic-native/README.md).
