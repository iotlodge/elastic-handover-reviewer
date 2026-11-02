# Operations

How to run, check, reset and move the handover reviewer. Every command operates on synthetic demo data.

## Profiles

| Profile | Elasticsearch | Configure in | Credentials |
|---|---|---|---|
| `local` (default) | Docker Compose, Elasticsearch + Kibana 9.5.5 on `127.0.0.1` | `.env.local` (generated) | `elastic` superuser used once to mint two API keys |
| `cloud` | Elastic Cloud deployment | `.env` | Two API keys you create from the role descriptors (a third for the Elastic-native variant) |

Business logic, fixtures, evaluation and the UI are identical in both profiles. Only the connection settings differ.

### Elastic Cloud setup

1. Create a deployment on cloud.elastic.co with Elasticsearch 9.5 or later, and note its **Cloud ID**.
2. In Kibana → Stack Management → API keys, create two keys, using the role descriptors as the key's privileges:
   - **Runtime:** the contents of `schemas/elasticsearch/app-role.json`, without the `_comment` field.
   - **Setup:** the contents of `schemas/elasticsearch/setup-role.json`, without the `_comment` field.
3. In `.env`, set:

   ```
   EHR_PROFILE=cloud
   EHR_ES_CLOUD_ID=<cloud id>
   EHR_ES_API_KEY=<runtime key, encoded form>
   EHR_ES_SETUP_API_KEY=<setup key, encoded form>
   ```

4. Run:

   ```
   uv run ehr setup-indices      # templates, indices, aliases, data stream
   uv run ehr seed               # synthetic fixtures (validated first)
   ./dev.sh status               # verifies the runtime key cannot delete or manage indices
   ```

5. Kibana data views: `ehr kibana-setup` is local-only. On Cloud, create data views for `ehr-runs-events` (time field `@timestamp`), `ehr-reviews` (`decided_at`), `ehr-assessments` (`created_at`), `ehr-evaluations` (`recorded_at`) and `ehr-artifacts` (`recorded_at`).

**Status: run on 2026-11-01** against an Elastic Cloud Hosted trial deployment (Elasticsearch and Kibana 9.5.5, Enterprise trial licence, health green). `ehr es-check` confirmed the runtime key's least privilege; `setup-indices` and `seed` loaded the fixtures; all 56 Elasticsearch integration tests passed against the deployment (models stubbed, no cost).

### Elastic-native variant (Agent Builder + Workflows)

Needs the cloud profile above, an Enterprise subscription (trial is fine) and Kibana 9.4 or later (Workflows on by default).

1. In Kibana → Stack Management → API keys, create a third key from `schemas/elasticsearch/native-role.json` (without `_comment`) and set `EHR_KIBANA_API_KEY=<encoded key>` in `.env`. The Kibana URL is derived from the Cloud ID; set `EHR_CLOUD_KIBANA_URL` to override.
2. Deploy and check:

   ```
   ./dev.sh native-deploy     # creates/updates 2 agents + 1 workflow, then runs native-check
   ```

   `native-check` fails unless both models are provisioned on the deployment, both agents have no tools, the deployed workflow matches this code revision, and the key cannot write evidence, read reviews or administer the cluster.
3. Use it: `VARIANT=elastic-native ./dev.sh assess ENG-HALV-001`, or choose **Elastic-native** on an engagement page (the option appears only on the cloud profile with the key set). Review and export are the same commands as the hardened variant.
4. Inspect a run in Kibana → Workflows → `ehr-native-assess` → Executions: every step's input and output, token usage per agent step, and the approval pause. The execution IDs are in the assessment record (`payload.native.executions`) and in the run events.

Models are Elastic-hosted (`EHR_NATIVE_ASSESSOR_MODEL`, `EHR_NATIVE_CRITIC_MODEL`, keys of `llm.MODELS`; they must be different vendors). Changing them changes the workflow, so run `./dev.sh native-deploy` afterwards; runs refuse to start against an out-of-date workflow.

## Daily commands

| Task | Command |
|---|---|
| First run | `./dev.sh setup` |
| Start / stop | `./dev.sh up` / `./dev.sh down` |
| Health and identity | `./dev.sh status` |
| UI + API | `./dev.sh web` (port 8000, docs at `/api/docs`) |
| Logs | `./dev.sh logs es01` (or `kibana`) |
| Checks (no cost) | `./dev.sh check` |
| Integration tests (stack required, no model cost) | `./dev.sh test es` |
| Evaluations (real model calls) | `./dev.sh eval baseline` / `hardened` / `both`; `CRITIC=gpt-5.4-mini` for the stronger critic; `./dev.sh eval elastic-native` on Elastic Cloud (about $0.34 per assessment; one case at a time because of trial quotas) |
| Cloud walkthrough (mode 3) | `uv run ehr cloud-deploy` (pipelines, indices, workflows, front-door agent, data views, dashboard; idempotent) / `uv run ehr cloud-render` / `uv run ehr cloud-reset --yes-delete-walkthrough-records` (walkthrough records only). Testers and roles: [CLOUD_WALKTHROUGH.md](CLOUD_WALKTHROUGH.md) |
| Elastic-native assets | `./dev.sh native-deploy` (idempotent) / `./dev.sh native-check`; `uv run ehr native-render` rewrites `variants/elastic-native/` |
| Semantic judging | `uv run ehr judge hardened <run_set> --model gpt-5.4` |
| Before/after report | `uv run ehr report --baseline <rs> --hardened <rs> [--compare <rs> ...]` |
| Reset demo data | `./dev.sh reset` (asks for confirmation; deletes only `ehr-*` indices marked `synthetic_demo`) |
| Remove everything local | `./dev.sh destroy` (asks for confirmation; removes containers and volumes) |

## Running a second local stack

Ports and the Compose project name can be overridden, so a clean checkout can run beside an existing stack. This is how the fresh-clone setup was verified:

```bash
EHR_COMPOSE_PROJECT=ehrfresh EHR_ES_PORT=9201 EHR_KIBANA_PORT=5602 \
EHR_LOCAL_ES_URL=http://localhost:9201 EHR_KIBANA_URL=http://localhost:5602 ./dev.sh setup
```

## Configuration reference

| Variable | Default | Meaning |
|---|---|---|
| `EHR_PROFILE` | `local` | `local` or `cloud` |
| `EHR_ES_CLOUD_ID` / `EHR_ES_URL` | – | Cloud connection (an `https://` URL is required when no Cloud ID is given) |
| `EHR_ES_API_KEY` / `EHR_ES_SETUP_API_KEY` | – | Cloud runtime and setup keys |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | – | Model providers (server-side only) |
| `EHR_ASSESSOR_MODEL` | `claude-haiku-5-5` | Assessor (D21) |
| `EHR_CRITIC_MODEL` | `gpt-5.4-nano` | Default critic (D24) |
| `EHR_CRITIC_MODELS_ALLOWED` | `["gpt-5.4-nano","gpt-5.4-mini"]` | Critics a person may choose per run (D31) |
| `EHR_CRITIC_POLICY` | `flag` | `flag` marks critic-doubted claims disputed; `remove` drops them (D30) |
| `EHR_CLOCK` | `2026-06-30T12:00:00Z` | Evaluation clock used for freshness checks on the synthetic fixtures |
| `EHR_SESSION_SECRET` | random per process | Signs demo sessions; set it to keep sessions across restarts |
| `EHR_ES_PORT` / `EHR_KIBANA_PORT` / `EHR_COMPOSE_PROJECT` | `9200` / `5601` / `ehr` | Local stack ports and Compose project (dev.sh) |
| `EHR_KIBANA_API_KEY` / `EHR_CLOUD_KIBANA_URL` | – / derived from the Cloud ID | Elastic-native variant: Kibana key (`ehr_native` role) and optional URL override |
| `EHR_NATIVE_ASSESSOR_MODEL` / `EHR_NATIVE_CRITIC_MODEL` | `claude-sonnet-5@elastic` / `glm-5.3@elastic` | Elastic-hosted models for the Elastic-native variant (D33, D39); different vendors |
| `EHR_LOCAL_ES_URL` / `EHR_KIBANA_URL` | `http://localhost:9200` / `http://localhost:5601` | Where the app finds the local stack |

## Failure behaviour

| Failure | What happens | Recovery |
|---|---|---|
| Elasticsearch unreachable | API returns 503 "no changes were made"; runs stop before writing | `./dev.sh up`, then retry |
| Model provider outage or unusable output | One bounded retry for unusable output, then a recoverable error and no draft. This is never treated as an evidence finding | Retry later |
| Audit store write fails while promoting a pack | The pack stays a draft, so the release path stops | Retry the run |
| Crash mid-run | The SQLite checkpoint (`data/checkpoints.sqlite`) resumes the thread. Writes are idempotent | Re-invoke, or resume from the UI or CLI |
| Review record and lifecycle disagree | `reconcile` re-applies an interrupted decision. Any other mismatch blocks every release action | A maintainer inspects `ehr-reviews` for the assessment |
| Evidence changes after approval | The approval is invalidated and export refused | Reassess and approve again |
| Elastic-native: Kibana unreachable or workflow step fails | Recoverable error, no draft; the execution is cancelled or released | Retry; inspect the execution in Kibana |
| Elastic-native: retrieved evidence differs from the frozen manifest | `evidence_drift`, no draft (fail closed) | Retry; if it persists, check the scope alias and `ehr native-check` |
| Elastic-native: "trial limit for this model … wait N minutes" (HTTP 429) | `model_quota`, no draft; the evaluation waits and retries | Wait the time shown; avoid parallel assessments on a trial. Mode 3 (`ehr-cloud-assess`) switches to backup models automatically (D43) and fails only when every backup is refused too; the result names the models used |
| Elastic-native: an AI step stopped after 5 minutes | Kibana's fixed limit for one AI answer; recoverable error | Retry; the default assessor (Sonnet 5) finishes in about 1.5 minutes (D39) |
| Elastic-native: deployed workflow out of date | `assets_not_deployed`, the run does not start | `./dev.sh native-deploy` |

## Upgrades

Versions are pinned in `uv.lock` (Python) and `docker-compose.yml` (Elastic Stack 9.5.5). To upgrade:
1. Change the pin.
2. Run `./dev.sh check && ./dev.sh test all`.
3. Re-run `./dev.sh eval both`.
4. Record the change in `docs/DECISIONS.md`.

Mapping changes are additive (`ehr setup-indices` applies new fields to existing indices). Breaking changes need a new schema version (`ehr-<collection>-v2`) and an alias switch.

## Backup and restore

The local demo relies on Docker volumes (`ehr_esdata`, `ehr_kibanadata`). For anything beyond the demo, register a snapshot repository and use Elasticsearch snapshot lifecycle management. Elastic Cloud snapshots `ehr-*` automatically. The `reports/` directory and `data/exports/` are plain files; back them up together with the repository.
