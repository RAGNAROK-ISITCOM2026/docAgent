#!/usr/bin/env bash
# Why is a run stuck? Walk the agent chain on the deployed host and name the broken link.
#
# A run that sits on `accepted` with no steps and no tool calls has stopped at exactly one of
# five places, and they are indistinguishable from the browser:
#
#   1. POST /jobs wrote the run row but the publish never reached the broker;
#   2. the message reached the exchange but no queue was bound, so it was discarded silently;
#   3. the queue holds it but worker-agent is not consuming (not running, or refusing to start);
#   4. the worker consumed it and the api refused its /internal/v1 calls (peer or service id);
#   5. the run executed and halted at the review gate, which is a RESULT and not a fault.
#
# This script decides which. READ-ONLY: it declares nothing, publishes nothing, restarts nothing
# and changes no state. It prints counts, states and reason codes -- never a payload, a subject,
# a report line or a credential, because the whole point of the surfaces it inspects is that
# they do not carry those either.
#
# Run it ON THE HOST that holds the stack, from the repository root:
#   bash scripts/run-pipeline-probe.sh
#   bash scripts/run-pipeline-probe.sh --run-id run-0f1e...   # narrow to one run
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
COMPOSE_PROJECT="${COMPOSE_PROJECT:-docagent}"
VHOST="${RABBITMQ_DEFAULT_VHOST:-docagent}"
RUN_ID=""
LOG_LINES=400

# jobs/routing.py:ROUTES — the agent run's own route. Transcribed, not invented here.
AGENT_EXCHANGE="docagent.agent.v1"
AGENT_QUEUE="agent.run"

FINDINGS=0

usage() {
  cat <<USAGE
${SCRIPT_NAME} - locate where an agent run stopped, on the deployed host

  ${SCRIPT_NAME} [--run-id ID] [--project NAME] [--log-lines N]

  --run-id ID      Also report that run's row and its last journal events.
  --project NAME   Compose project label (default: ${COMPOSE_PROJECT}).
  --log-lines N    Worker log lines to scan (default: ${LOG_LINES}).

Exit: 0 nothing wrong found, 1 at least one broken link, 2 misuse or Docker unreachable.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --run-id) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; RUN_ID="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; COMPOSE_PROJECT="$2"; shift 2 ;;
    --log-lines) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; LOG_LINES="$2"; shift 2 ;;
    *) echo "${SCRIPT_NAME}: unknown argument '$1'" >&2; usage >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null 2>&1 || { echo "${SCRIPT_NAME}: docker not found" >&2; exit 2; }
docker info >/dev/null 2>&1 || { echo "${SCRIPT_NAME}: docker is unreachable" >&2; exit 2; }

ok()   { printf '  ok    %s\n' "$*"; }
bad()  { printf '  FAIL  %s\n' "$*"; FINDINGS=$((FINDINGS + 1)); }
note() { printf '  note  %s\n' "$*"; }
head_() { printf '\n--- %s\n' "$*"; }

# The container for one compose service, or empty. Matched by label, like smoke-test.sh, so a
# renamed container or a non-default project name is still found.
container_of() {
  docker ps --all \
    --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --filter "label=com.docker.compose.service=$1" \
    --format '{{.Names}}' | head -n 1
}

state_of() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || echo unknown; }
health_of() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1" 2>/dev/null || echo none; }
exitcode_of() { docker inspect -f '{{.State.ExitCode}}' "$1" 2>/dev/null || echo "?"; }

# --- 0. the units that have to exist at all -----------------------------------------------------

head_ "units"
API_C="$(container_of api)"
WORKER_C="$(container_of worker-agent)"
MQ_C="$(container_of rabbitmq)"
# Deliberately NOT a name match across the whole daemon: a workstation commonly runs another
# project's broker, and probing that one would report a healthy queue that this stack never uses.
# The compose project label is the only thing that proves the container belongs to this stack.

for pair in "api:$API_C" "worker-agent:$WORKER_C" "rabbitmq:$MQ_C"; do
  svc="${pair%%:*}"; name="${pair#*:}"
  if [[ -z "$name" ]]; then
    bad "${svc}: no container in project '${COMPOSE_PROJECT}'"
    continue
  fi
  st="$(state_of "$name")"; hl="$(health_of "$name")"
  if [[ "$st" == "running" && ( "$hl" == "healthy" || "$hl" == "none" ) ]]; then
    ok "${svc} (${name}) ${st}${hl:+/$hl}"
  else
    bad "${svc} (${name}) ${st}${hl:+/$hl} exit=$(exitcode_of "$name")"
  fi
done

# --- 1. did the worker refuse to start? ---------------------------------------------------------
#
# The worker exits 78 (EX_CONFIG) and NAMES the variable or the reason. That line is the single
# most useful thing on this host when runs are not moving, and it scrolls away in minutes.

if [[ -n "$WORKER_C" ]]; then
  head_ "worker-agent startup"
  logs="$(docker logs --tail "$LOG_LINES" "$WORKER_C" 2>&1 || true)"

  refusals="$(printf '%s\n' "$logs" | grep -oE '"(reason_code|error_code|code)": *"[a-z_]+"' | sort -u || true)"
  if [[ -n "$refusals" ]]; then
    note "codes seen in the last ${LOG_LINES} lines:"
    printf '%s\n' "$refusals" | sed 's/^/          /'
  fi

  if printf '%s\n' "$logs" | grep -q '"event": *"worker.started"'; then
    ok "worker.started — the consume loop was entered"
  else
    bad "no worker.started line: the worker never began consuming"
    printf '%s\n' "$logs" | grep -iE 'refus|missing|not_installed|unavailable|Traceback' \
      | tail -n 5 | sed 's/^/          /' || true
  fi

  if printf '%s\n' "$logs" | grep -q '"llm_bound": *false'; then
    note "llm_bound=false: runs execute deterministically with no LLM call (not a fault)"
  fi
  # Every internal call this worker makes is refused when the api does not admit its peer or its
  # service id. It surfaces as an authorization error, which is TERMINAL: the delivery is
  # dead-lettered rather than retried, so the run never settles and nothing says why.
  if printf '%s\n' "$logs" | grep -q 'internal api refused this worker'; then
    bad "the api REFUSED this worker on /internal/v1 (peer CIDR or service id)"
  fi
  if printf '%s\n' "$logs" | grep -q '"event": *"internal_api.unreachable"'; then
    bad "the worker could not reach the api (INTERNAL_API_URL / network)"
  fi
fi

# --- 2. the broker: is the queue there, bound, and consumed? ------------------------------------
#
# The api declares this topology before readiness, so a missing queue means the api never got
# that far. A queue with messages and zero consumers is the signature of a stopped worker; a
# queue with consumers and zero messages means the work was taken and the fault is downstream.

if [[ -n "$MQ_C" ]]; then
  head_ "broker ${AGENT_EXCHANGE} -> ${AGENT_QUEUE} (vhost ${VHOST})"
  if q="$(docker exec "$MQ_C" rabbitmqctl -q --formatter plain list_queues -p "$VHOST" \
            name messages consumers 2>/dev/null)"; then
    row="$(printf '%s\n' "$q" | awk -v n="$AGENT_QUEUE" '$1 == n {print; found=1} END {if (!found) print ""}')"
    if [[ -z "$row" ]]; then
      bad "queue '${AGENT_QUEUE}' does not exist: a published run is discarded by the exchange"
      note "the api declares it at startup (composition.ensure_topology); check the api logs"
    else
      msgs="$(printf '%s' "$row" | awk '{print $2}')"
      cons="$(printf '%s' "$row" | awk '{print $3}')"
      ok "queue present: ${msgs} message(s), ${cons} consumer(s)"
      if [[ "${cons:-0}" -eq 0 ]]; then
        bad "no consumer on '${AGENT_QUEUE}': nothing will ever take a run off it"
      fi
      if [[ "${msgs:-0}" -gt 0 && "${cons:-0}" -gt 0 ]]; then
        note "messages are queued WITH a consumer: the worker is busy, slow, or nacking"
      fi
    fi
    if ! docker exec "$MQ_C" rabbitmqctl -q --formatter plain list_bindings -p "$VHOST" \
           source_name destination_name routing_key 2>/dev/null \
         | awk -v e="$AGENT_EXCHANGE" -v k="$AGENT_QUEUE" '$1 == e && $3 == k {found=1} END {exit !found}'; then
      bad "no binding ${AGENT_EXCHANGE} --${AGENT_QUEUE}--> ${AGENT_QUEUE}: publishes are dropped silently"
    else
      ok "binding present"
    fi
  else
    note "rabbitmqctl unavailable in ${MQ_C}; skipped the queue checks"
  fi
fi

# --- 3. the api's two trust gates ---------------------------------------------------------------
#
# Names and CIDRs only. Both default to CLOSED, and a closed internal surface refuses every
# worker callback with `internal_disabled` -- which looks exactly like a worker that never ran.

if [[ -n "$API_C" ]]; then
  head_ "api /internal/v1 gates"
  peers="$(docker exec "$API_C" printenv API_INTERNAL_PEER_CIDRS 2>/dev/null || true)"
  agents="$(docker exec "$API_C" printenv API_INTERNAL_AGENT_SERVICE_IDS 2>/dev/null || true)"
  [[ -n "$peers" ]]  && ok "API_INTERNAL_PEER_CIDRS=${peers}" \
                     || bad "API_INTERNAL_PEER_CIDRS is empty: the internal surface is OFF"
  [[ -n "$agents" ]] && ok "API_INTERNAL_AGENT_SERVICE_IDS=${agents}" \
                     || bad "API_INTERNAL_AGENT_SERVICE_IDS is empty: every agent callback is 403"

  if [[ -n "$WORKER_C" && -n "$peers" ]]; then
    wip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$WORKER_C" 2>/dev/null || true)"
    note "worker addresses: ${wip:-unknown} (one must fall inside the CIDRs above)"
    sid="$(docker exec "$WORKER_C" printenv INTERNAL_API_SERVICE_ID 2>/dev/null || true)"
    note "worker INTERNAL_API_SERVICE_ID=${sid:-<unset, defaults to worker-agent>}"
  fi
fi

# --- 4. the run itself --------------------------------------------------------------------------
#
# `awaiting_review` is not a fault: the review gate is the one step no plan may remove, so a run
# that stops there has WORKED and is waiting for a person.

if [[ -n "$RUN_ID" ]]; then
  head_ "run ${RUN_ID}"
  PG_C="$(container_of postgres)"
  if [[ -z "$PG_C" ]]; then
    note "no postgres container in this project; skipped"
  else
    db="$(docker exec "$PG_C" printenv POSTGRES_DB 2>/dev/null || echo docagent)"
    usr="$(docker exec "$PG_C" printenv POSTGRES_USER 2>/dev/null || echo docagent)"
    docker exec "$PG_C" psql -At -U "$usr" -d "$db" -c \
      "select 'state=' || state || ' review_required=' || review_required
            || ' tool_calls_used=' || tool_calls_used || ' error_code=' || coalesce(error_code,'-')
         from runs where run_id = '${RUN_ID//\'/}'" 2>/dev/null | sed 's/^/  /' \
      || note "could not read the runs row"
    docker exec "$PG_C" psql -At -U "$usr" -d "$db" -c \
      "select sequence || ' ' || event_type || ' ' || coalesce(step_code,'-')
         from run_events where run_id = '${RUN_ID//\'/}' order by sequence desc limit 10" 2>/dev/null \
      | sed 's/^/  event /' || note "could not read run_events"
  fi
fi

head_ "verdict"
if [[ "$FINDINGS" -eq 0 ]]; then
  echo "  no broken link found. A run still on 'accepted' with a healthy worker and an empty"
  echo "  queue has been consumed: read the worker log for its graph.run_started line."
  exit 0
fi
echo "  ${FINDINGS} broken link(s) above, nearest the top first."
exit 1
