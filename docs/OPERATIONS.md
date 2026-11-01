# Operations

How to run, check, reset and move the handover reviewer. Every command operates on synthetic demo data.

## Profiles

| Profile | Elasticsearch | Configure in | Credentials |
|---|---|---|---|
| `local` (default) | Docker Compose, Elasticsearch + Kibana 9.5.5 on `127.0.0.1` | `.env.local` (generated) | `elastic` superuser used once to mint two API keys |
| `cloud` | Elastic Cloud deployment | `.env` | Two API keys you create from the role descriptors |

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

**Status: not yet run against Elastic Cloud.** Cloud credentials have not been supplied.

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
| Evaluations (real model calls) | `./dev.sh eval baseline` / `hardened` / `both`; `CRITIC=gpt-5.4-mini` for the stronger critic |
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

## Upgrades

Versions are pinned in `uv.lock` (Python) and `docker-compose.yml` (Elastic Stack 9.5.5). To upgrade:
1. Change the pin.
2. Run `./dev.sh check && ./dev.sh test all`.
3. Re-run `./dev.sh eval both`.
4. Record the change in `docs/DECISIONS.md`.

Mapping changes are additive (`ehr setup-indices` applies new fields to existing indices). Breaking changes need a new schema version (`ehr-<collection>-v2`) and an alias switch.

## Backup and restore

The local demo relies on Docker volumes (`ehr_esdata`, `ehr_kibanadata`). For anything beyond the demo, register a snapshot repository and use Elasticsearch snapshot lifecycle management. Elastic Cloud snapshots `ehr-*` automatically. The `reports/` directory and `data/exports/` are plain files; back them up together with the repository.
