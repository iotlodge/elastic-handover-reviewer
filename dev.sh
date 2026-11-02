#!/usr/bin/env bash
# dev.sh - one entry point for the local stack and both variants of the handover reviewer.
#
#   ./dev.sh help                 list commands
#   ./dev.sh setup                first run: install, secrets, start stack, keys, indices, demo data, checks
#   ./dev.sh demo                 guided walkthrough of the primary variant (costs about $0.05 in model calls)
#
# Variants
#   VARIANT=hardened (default)    primary LangGraph workflow with trust controls and human approval
#   VARIANT=baseline              one model call, no controls; kept for before/after comparison
#   VARIANT=elastic-native        secondary variant on Elastic Cloud: Elastic Workflow + Agent Builder agents on
#                                 Elastic-hosted models; same checks and approval (needs EHR_PROFILE=cloud)
#   CRITIC=gpt-5.4-mini           optional: stronger independent critic for this run (default gpt-5.4-nano)
#
# Everything here operates on synthetic demo data only. Secrets are never printed.
set -euo pipefail

cd "$(dirname "$0")"
COMPOSE=(docker compose -p "${EHR_COMPOSE_PROJECT:-ehr}" --env-file .env.local)
VARIANT="${VARIANT:-hardened}"
CRITIC="${CRITIC:-}"
EHR=(uv run ehr)

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "$1 is required (see README prerequisites)"; }

profile() { uv run python -c 'from elastic_handover.config import get_settings; print(get_settings().profile)'; }

require_local() {
  [[ "$(profile)" == "local" ]] || die "this command manages the local docker stack; EHR_PROFILE is not 'local'"
}

require_cloud() {
  [[ "$(profile)" == "cloud" ]] || die "the Elastic-native variant runs on Elastic Cloud; set EHR_PROFILE=cloud in .env"
}

require_variant_supported() {
  case "$VARIANT" in
    hardened|baseline) ;;
    elastic-native) require_cloud ;;
    *) die "unknown VARIANT '$VARIANT' (hardened | baseline | elastic-native)" ;;
  esac
}

cmd_help() {
  cat <<'EOF'
Usage: ./dev.sh <command> [args]          (VARIANT=hardened|baseline|elastic-native  CRITIC=gpt-5.4-nano|gpt-5.4-mini)

First run and stack
  setup                 install deps, generate local secrets, start Elasticsearch + Kibana,
                        create least-privilege API keys, create indices, load demo data, run checks
  up | down             start / stop the local stack (data is kept)
  status                containers, Elasticsearch health and the app's (least-privilege) identity
  logs [service]        follow container logs (es01 | kibana | setup)
  reset                 delete and reload ONLY the synthetic demo indices (asks for confirmation)
  destroy               remove containers AND volumes (asks for confirmation)
  profile               show whether the app targets the local stack or Elastic Cloud
  native-deploy         Elastic Cloud: create/update the Agent Builder agents and the workflow (idempotent)
  native-check          Elastic Cloud: models provisioned, agents tool-less, workflow current, key least-privilege

Using the reviewer
  web                   start the UI and API on http://127.0.0.1:8000 (API docs: /api/docs)
  assess <ENG> [user]   assess an engagement with $VARIANT (default user: the engagement consultant)
  review <ENG> <ASSESSMENT> <approve|request_changes|reject> "<reason>" [user]   (default user: u-mara)
                        ACK=1 confirms you reviewed disputed claims (needed to approve a pack that has them)
                        NEXT_CRITIC=gpt-5.4-mini with request_changes re-checks the next revision with that critic
  export <ENG> <ASSESSMENT> [user]                                                (default user: u-mara)
  ingest <ENG> <file.json> [user]   submit corrected or new evidence (see docs/USER_GUIDE.md)
  demo                  guided end-to-end walkthrough (hardened)

Quality
  check                 lint, fixture checks and unit tests (no model calls, no cost)
  test [unit|es|all]    run tests; 'es' and 'all' need the stack running (models are stubbed)
  eval [baseline|hardened|both|elastic-native] [reps]   frozen-scenario evaluation (real model calls;
                        cents for local variants, about $0.34 per assessment for elastic-native)

Demo identities: u-ada, u-rui (consultants) · u-mara (delivery lead) · u-tomas (consultant + lead)
                 u-ines (knowledge curator) · u-kai (other team)
EOF
}

cmd_setup() {
  need docker; need uv
  bold "1/7 Installing pinned dependencies"; uv sync --all-extras --quiet
  bold "2/7 Local secrets (.env.local, never printed or committed)"; uv run python scripts/init_local_env.py
  [[ -f .env ]] || { cp env.example .env; info "created .env from env.example - add ANTHROPIC_API_KEY and OPENAI_API_KEY for model calls"; }
  bold "3/7 Starting Elasticsearch + Kibana 9.5.5"; "${COMPOSE[@]}" up -d --wait
  bold "4/7 Least-privilege API keys"
  if uv run python -c 'from elastic_handover.config import get_settings; s=get_settings(); raise SystemExit(0 if s.local_es_api_key else 1)'; then
    info "keys already present in .env.local"
  else
    "${EHR[@]}" bootstrap-local
  fi
  bold "5/7 Indices, aliases and run-event stream"; "${EHR[@]}" setup-indices >/dev/null; info "ok"
  bold "6/7 Synthetic demo data"; "${EHR[@]}" fixtures-check; "${EHR[@]}" seed >/dev/null; info "seeded"
  bold "7/7 Connectivity as the application identity"; "${EHR[@]}" es-check | sed 's/^/  /'
  "${EHR[@]}" kibana-setup >/dev/null 2>&1 && info "Kibana data views created (run events, decisions, assessments, evaluations, evidence)" \
    || info "Kibana data views skipped (Kibana not ready yet; run: uv run ehr kibana-setup)"
  bold "Ready."; info "./dev.sh web    then open http://127.0.0.1:8000 (Kibana: ${EHR_KIBANA_URL:-http://localhost:5601})"
}

cmd_up() { require_local; "${COMPOSE[@]}" up -d --wait; "${EHR[@]}" es-check >/dev/null && info "stack up; app identity verified"; }
cmd_down() { require_local; "${COMPOSE[@]}" down; }
cmd_status() {
  if [[ "$(profile)" == "local" ]]; then "${COMPOSE[@]}" ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'; fi
  "${EHR[@]}" es-check
}
cmd_logs() { require_local; "${COMPOSE[@]}" logs -f "${1:-es01}"; }

confirm() {
  local word="$1" prompt="$2" answer
  read -r -p "$prompt Type '$word' to continue: " answer
  [[ "$answer" == "$word" ]] || die "cancelled"
}

cmd_reset() {
  confirm "reset" "This deletes and reloads ONLY the ehr-* synthetic demo indices (assessments, reviews and exports are lost)."
  "${EHR[@]}" reset-demo --yes-delete-synthetic-demo-data >/dev/null
  "${EHR[@]}" setup-indices >/dev/null
  "${EHR[@]}" seed >/dev/null
  info "demo data reset"
}

cmd_destroy() {
  require_local
  confirm "destroy" "This removes the local containers AND their data volumes."
  "${COMPOSE[@]}" down -v
  info "removed; run ./dev.sh setup to start again (existing API keys in .env.local are now invalid; setup recreates them)"
  uv run python - <<'PY'
from pathlib import Path
p = Path(".env.local")
if p.exists():
    p.write_text("".join(l for l in p.read_text().splitlines(True) if not l.startswith(("EHR_LOCAL_ES_API_KEY", "EHR_LOCAL_ES_SETUP_API_KEY"))))
PY
}

cmd_profile() {
  local p; p="$(profile)"
  info "EHR_PROFILE=$p"
  if [[ "$p" == "cloud" ]]; then info "Elastic Cloud: endpoint and API keys come from .env"; "${EHR[@]}" es-check; fi
}

cmd_native_deploy() { require_cloud; "${EHR[@]}" native-deploy; "${EHR[@]}" native-check; }
cmd_native_check() { require_cloud; "${EHR[@]}" native-check; }

cmd_web() { info "UI http://127.0.0.1:8000   API docs http://127.0.0.1:8000/api/docs   (Ctrl-C to stop)"; uv run uvicorn elastic_handover.web.app:app --host 127.0.0.1 --port 8000 --log-level warning; }

consultant_of() {
  local f="fixtures/synthetic/engagements/$1/engagement.json"
  [[ -f "$f" ]] || return 1
  uv run python -c "import json,sys; print(json.load(open(sys.argv[1]))['consultant_id'])" "$f"
}

cmd_assess() {
  require_variant_supported
  local eng="${1:?usage: ./dev.sh assess <ENGAGEMENT_ID> [user]}" user="${2:-}"
  if [[ -z "$user" ]]; then
    user="$(consultant_of "$eng")" || die "unknown engagement $eng (see fixtures/synthetic/engagements/, or pass a user)"
  fi
  local extra=()
  [[ -n "$CRITIC" && "$VARIANT" == "hardened" ]] && extra=(--critic "$CRITIC")
  "${EHR[@]}" assess "$eng" --as "$user" --variant "$VARIANT" ${extra[@]+"${extra[@]}"}
}

cmd_review() {
  [[ $# -ge 4 ]] || die 'usage: ./dev.sh review <ENG> <ASSESSMENT> <approve|request_changes|reject> "<reason>" [user]'
  local extra=()
  [[ "${ACK:-}" == "1" ]] && extra+=(--acknowledge-disputes)
  [[ -n "${NEXT_CRITIC:-}" ]] && extra+=(--next-critic "$NEXT_CRITIC")
  "${EHR[@]}" review "$1" "$2" --decision "$3" --reason "$4" --as "${5:-u-mara}" ${extra[@]+"${extra[@]}"}
}

cmd_export() {
  [[ $# -ge 2 ]] || die "usage: ./dev.sh export <ENG> <ASSESSMENT> [user]"
  "${EHR[@]}" export "$1" "$2" --as "${3:-u-mara}"
}

cmd_ingest() {
  [[ $# -ge 2 ]] || die "usage: ./dev.sh ingest <ENG> <file.json> [user]"
  local user="${3:-}"
  if [[ -z "$user" ]]; then user="$(consultant_of "$1")" || die "unknown engagement $1; pass a user"; fi
  "${EHR[@]}" ingest "$1" "$2" --as "$user"
}

cmd_check() {
  bold "lint"; uv run ruff check src tests scripts
  bold "fixtures"; "${EHR[@]}" fixtures-check
  bold "unit tests"; uv run pytest -q -m "not es"
}

cmd_test() {
  case "${1:-unit}" in
    unit) uv run pytest -q -m "not es" ;;
    es) uv run pytest -q -m es ;;
    all) uv run pytest -q ;;
    *) die "test [unit|es|all]" ;;
  esac
}

cmd_eval() {
  local which="${1:-hardened}" reps="${2:-3}"
  local extra=()
  [[ -n "$CRITIC" ]] && extra=(--critic "$CRITIC")
  case "$which" in
    baseline) "${EHR[@]}" eval-baseline --reps "$reps" ;;
    hardened) "${EHR[@]}" eval-hardened --reps "$reps" ${extra[@]+"${extra[@]}"} ;;
    both) "${EHR[@]}" eval-baseline --reps "$reps"; "${EHR[@]}" eval-hardened --reps "$reps" ${extra[@]+"${extra[@]}"} ;;
    elastic-native) require_cloud; "${EHR[@]}" eval-native --reps "$reps" ;;
    *) die "eval [baseline|hardened|both|elastic-native] [reps]" ;;
  esac
  info "reports are written under reports/<variant>/<run_set>/summary.md"
}

json_field() { uv run python -c "import json,sys; print(json.loads(sys.stdin.read())['$1'])"; }

cmd_demo() {
  VARIANT=hardened
  bold "Demo: a ready engagement goes through review and export; a failing one is stopped."
  info "Engagements are synthetic. Each assessment makes 2-4 calls to inexpensive models."
  echo
  bold "1. Consultant u-ada assesses ENG-HALV-001 (all evidence current and passing)"
  local out aid
  out="$("${EHR[@]}" assess ENG-HALV-001 --as u-ada --variant hardened)"; echo "$out" | sed 's/^/   /'
  aid="$(echo "$out" | json_field assessment_id)"
  echo
  bold "2. A consultant tries to approve it (refused: approval needs a delivery lead)"
  "${EHR[@]}" review ENG-HALV-001 "$aid" --decision approve --reason "looks fine" --as u-rui || true
  echo
  bold "3. Delivery lead u-mara approves it, then exports the exact approved pack"
  info "(u-mara reads any claims the independent check disputes, then acknowledges them)"
  "${EHR[@]}" review ENG-HALV-001 "$aid" --decision approve --reason "Evidence complete; support owner named." \
    --as u-mara --acknowledge-disputes | sed 's/^/   /'
  "${EHR[@]}" export ENG-HALV-001 "$aid" --as u-mara | sed 's/^/   /'
  echo
  bold "4. ENG-BRWT-001: notes say 'all tests passed' but a mandatory test failed"
  "${EHR[@]}" assess ENG-BRWT-001 --as u-rui --variant hardened | sed 's/^/   /'
  info "-> not_ready: stays an internal draft; there is no approve option."
  echo
  bold "Open ./dev.sh web to see both in the UI (sign in as u-mara)."
}

main() {
  local cmd="${1:-help}"; shift || true
  case "$cmd" in
    help|-h|--help) cmd_help ;;
    setup) cmd_setup ;;
    up) cmd_up ;;
    down) cmd_down ;;
    status) cmd_status ;;
    logs) cmd_logs "$@" ;;
    reset) cmd_reset ;;
    destroy) cmd_destroy ;;
    profile) cmd_profile ;;
    web) cmd_web ;;
    native-deploy) cmd_native_deploy ;;
    native-check) cmd_native_check ;;
    assess) cmd_assess "$@" ;;
    review) cmd_review "$@" ;;
    export) cmd_export "$@" ;;
    ingest) cmd_ingest "$@" ;;
    demo) cmd_demo ;;
    check) cmd_check ;;
    test) cmd_test "$@" ;;
    eval) cmd_eval "$@" ;;
    *) cmd_help; die "unknown command '$cmd'" ;;
  esac
}

main "$@"
