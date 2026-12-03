#!/usr/bin/env bash
# Restore the digest set that was in service before the last deploy.
#
# Rollback is a deploy with an older digest set, nothing more: same compose
# files, same health wait, same smoke test. It changes no volume, runs no
# migration and deletes no data - a schema change that cannot be undone by
# swapping images is a database problem, handled by packages/db/migrations/, not here.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
TARGET=""
TO_FILE=""
OUT_DIR=""
STATE_DIR="${DOCAGENT_STATE_DIR:-/var/lib/docagent/deploy}"
STACK_ENV_FILE="${DOCAGENT_ENV_FILE:-/etc/docagent/stack.env}"
HEALTH_TIMEOUT=300
ASSUME_YES=false
JSON_OUTPUT=false
LIST_ONLY=false
SKIP_SMOKE=false

usage() {
  cat <<'TXT'
rollback-stack.sh - restore the previous image digest set

Usage:
  scripts/rollback-stack.sh --target <env> --yes [options]
  scripts/rollback-stack.sh --list [--json]
  scripts/rollback-stack.sh --help

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --yes                  Actually apply. Without BOTH --yes and --target the script
                         prints the plan and exits non-zero.
  --target ENV           Deployment target name, recorded in the history (e.g. production).
  --to FILE              Roll back to this images.env instead of previous-images.env.
                         Use a file from the history directory to go back further.
  --list                 List the recorded digest sets available to roll back to. Read-only.
  --state-dir DIR        Deploy state directory (default: $DOCAGENT_STATE_DIR or
                         /var/lib/docagent/deploy).
  --env-file FILE        Operator stack env file (default: $DOCAGENT_ENV_FILE or
                         /etc/docagent/stack.env). Never read or printed here.
  --health-timeout SECS  How long to wait for every container to become healthy (default: 300).
  --skip-smoke           Skip scripts/smoke-test.sh. Strongly discouraged: an unverified
                         rollback is not a rollback.
  --out-dir DIR          Also write the run record and the smoke result into DIR.

Exit codes
  0  rolled back and smoke-tested
  1  a gate failed (no set to roll back to, container never healthy, smoke test red)
  2  misuse or a missing prerequisite (no --yes, no compose file)
  3  the environment is unavailable (docker, docker compose or python3 missing)

If the rollback itself fails, the stack is left as it is and the failure is
recorded: a second automatic attempt would only add uncertainty. Escalate using
docs/runbooks/.
TXT
}

log() { printf '%s\n' "$*" >&2; }
die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }
die_gate() { log "FAIL: $*"; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs a name"; TARGET="$2"; shift 2 ;;
    --to) [[ $# -ge 2 ]] || die_misuse "--to needs a file"; TO_FILE="$2"; shift 2 ;;
    --list) LIST_ONLY=true; shift ;;
    --state-dir) [[ $# -ge 2 ]] || die_misuse "--state-dir needs a directory"; STATE_DIR="$2"; shift 2 ;;
    --env-file) [[ $# -ge 2 ]] || die_misuse "--env-file needs a file"; STACK_ENV_FILE="$2"; shift 2 ;;
    --health-timeout) [[ $# -ge 2 ]] || die_misuse "--health-timeout needs seconds"; HEALTH_TIMEOUT="$2"; shift 2 ;;
    --skip-smoke) SKIP_SMOKE=true; shift ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

command -v python3 >/dev/null 2>&1 || die_env "python3 is required"

IMAGES_ENV="${STATE_DIR}/images.env"
PREVIOUS_ENV="${STATE_DIR}/previous-images.env"
FAILED_ENV="${STATE_DIR}/failed-images.env"
HISTORY_DIR="${STATE_DIR}/history"

# --- read-only listing ------------------------------------------------------
if [[ "$LIST_ONLY" == true ]]; then
  [[ -d "$STATE_DIR" ]] || die_env "no state directory at ${STATE_DIR}"
  if [[ "$JSON_OUTPUT" == true ]]; then
    python3 - "$SCRIPT_NAME" "$STATE_DIR" <<'PY'
import glob, json, os, sys

name, state_dir = sys.argv[1:3]
candidates = []
for path in (os.path.join(state_dir, "images.env"), os.path.join(state_dir, "previous-images.env")):
    if os.path.exists(path):
        candidates.append({"file": path, "role": os.path.basename(path)})
for path in sorted(glob.glob(os.path.join(state_dir, "history", "*.json")), reverse=True):
    candidates.append({"file": path, "role": "history"})
print(json.dumps({"script": name, "status": "ok", "candidates": candidates}, indent=2))
PY
  else
    for candidate in "$IMAGES_ENV" "$PREVIOUS_ENV"; do
      [[ -f "$candidate" ]] && printf '%s\n' "$candidate"
    done
    find "$HISTORY_DIR" -maxdepth 1 -name '*.json' 2>/dev/null | sort -r | head -n 20
  fi
  exit 0
fi

# --- prerequisites ----------------------------------------------------------
command -v docker >/dev/null 2>&1 || die_env "docker is required"
docker compose version >/dev/null 2>&1 || die_env "docker compose v2 is required"

COMPOSE_BASE="infra/compose/compose.yaml"
COMPOSE_PROD="infra/compose/compose.prod.yaml"
[[ -f "$COMPOSE_BASE" ]] || die_misuse "${COMPOSE_BASE} is missing"
[[ -f "$COMPOSE_PROD" ]] || die_misuse "${COMPOSE_PROD} is missing"
[[ -f "$STACK_ENV_FILE" ]] || die_misuse "stack env file not found: ${STACK_ENV_FILE}"
[[ "$HEALTH_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--health-timeout must be an integer"

SOURCE_ENV="${TO_FILE:-$PREVIOUS_ENV}"
if [[ ! -f "$SOURCE_ENV" ]]; then
  die_gate "nothing to roll back to: ${SOURCE_ENV} does not exist. A first deploy has no predecessor - fix forward, or restore from backup (infra/backup/)."
fi
if ! grep -q '^IMAGE_' "$SOURCE_ENV"; then
  die_gate "${SOURCE_ENV} contains no IMAGE_ entry - refusing to apply an empty digest set"
fi

# --- the plan ---------------------------------------------------------------
smoke_note="scripts/smoke-test.sh"
[[ "$SKIP_SMOKE" == true ]] && smoke_note="SKIPPED (--skip-smoke)"

log ""
log "${SCRIPT_NAME} plan"
log "  target           ${TARGET:-<none>}"
log "  rolling back to  ${SOURCE_ENV}"
log "  compose          ${COMPOSE_BASE} + ${COMPOSE_PROD}"
log "  state dir        ${STATE_DIR}"
log "  health timeout   ${HEALTH_TIMEOUT}s"
log "  smoke test       ${smoke_note}"
log "  images to run:"
while IFS= read -r line; do
  [[ "$line" == IMAGE_* ]] && log "    ${line}"
done < "$SOURCE_ENV"
if [[ -f "$IMAGES_ENV" ]]; then
  log "  images being replaced:"
  while IFS= read -r line; do
    [[ "$line" == IMAGE_* ]] && log "    ${line}"
  done < "$IMAGES_ENV"
fi
log ""

if [[ "$ASSUME_YES" != true || -z "$TARGET" ]]; then
  log "refusing to apply: both --yes and --target are required."
  log "the plan above is what would happen. nothing was changed."
  exit 2
fi

mkdir -p "$STATE_DIR" "$HISTORY_DIR"
chmod 750 "$STATE_DIR" "$HISTORY_DIR" 2>/dev/null || true

# Keep the set that failed: it is the evidence for the post-mortem.
if [[ -f "$IMAGES_ENV" ]]; then
  cp -p -- "$IMAGES_ENV" "$FAILED_ENV"
  log "kept the failing digest set at ${FAILED_ENV}"
fi

cp -- "$SOURCE_ENV" "$IMAGES_ENV"
chmod 640 "$IMAGES_ENV" 2>/dev/null || true

COMPOSE=(docker compose
  --project-name docagent
  --env-file "$STACK_ENV_FILE"
  --env-file "$IMAGES_ENV"
  --file "$COMPOSE_BASE"
  --file "$COMPOSE_PROD")

STATUS="failed"
FAILED_STAGE=""

write_history() {
  local stamp git_sha record
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  git_sha="$(sed -n 's/^DOCAGENT_GIT_SHA=//p' "$IMAGES_ENV" | head -n 1)"
  record="${HISTORY_DIR}/${stamp}-${git_sha:-unknown}-rollback.json"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$TARGET" "$STATUS" "$FAILED_STAGE" \
    "$IMAGES_ENV" "$FAILED_ENV" "$SOURCE_ENV" > "$record" <<'PY'
import datetime, json, os, sys

name, version, target, status, stage, images_env, failed_env, source_env = sys.argv[1:9]


def read_refs(path):
    refs = {}
    if not os.path.exists(path):
        return refs
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line.startswith("IMAGE_") and "=" in line:
                key, _, value = line.partition("=")
                refs[key[len("IMAGE_"):].lower().replace("_", "-")] = value
    return refs


def read_scalar(path, key):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.startswith(key + "="):
                return line.strip().split("=", 1)[1]
    return None


print(json.dumps({
    "schema": "docagent.deploy-record/v1",
    "script": name,
    "version": version,
    "action": "rollback",
    "target": target,
    "status": status,
    "failed_stage": stage or None,
    "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "rolled_back_from_file": source_env,
    "git_sha": read_scalar(images_env, "DOCAGENT_GIT_SHA"),
    "build_run_id": read_scalar(images_env, "DOCAGENT_BUILD_RUN_ID"),
    "refs": read_refs(images_env),
    "previous_refs": read_refs(failed_env),
}, indent=2))
PY
  chmod 640 "$record" 2>/dev/null || true
  log "history record: ${record}"
  if [[ -n "$OUT_DIR" ]]; then
    mkdir -p "$OUT_DIR"
    cp -- "$record" "${OUT_DIR}/$(basename "$record")"
  fi
  [[ "$JSON_OUTPUT" == true ]] && cat "$record"
  return 0
}

fail_stage() {
  FAILED_STAGE="$1"
  STATUS="failed"
  write_history
  log "the rollback itself failed. The stack is left as it is now; do not retry blindly."
  log "escalate using docs/runbooks/ and the record above."
  die_gate "$2"
}

log "pulling the previous images by digest"
if ! "${COMPOSE[@]}" pull --quiet; then
  fail_stage pull "could not pull the previous image set - is it still present in GHCR?"
fi

log "applying the previous digest set"
if ! "${COMPOSE[@]}" up --detach; then
  fail_stage up "docker compose up failed during rollback"
fi

log "waiting up to ${HEALTH_TIMEOUT}s for every container to become healthy"
DEADLINE=$(( $(date +%s) + HEALTH_TIMEOUT ))
STABLE=0
while :; do
  PENDING=()
  while IFS=$'\t' read -r cname chealth cstate crestart; do
    [[ -z "$cname" ]] && continue
    if [[ "$crestart" == "true" ]]; then
      PENDING+=("${cname}:restarting")
    elif [[ -n "$chealth" && "$chealth" != "healthy" ]]; then
      PENDING+=("${cname}:${chealth}")
    elif [[ "$cstate" != "running" ]]; then
      PENDING+=("${cname}:${cstate}")
    fi
  done < <(
    docker ps --all --filter 'label=com.docker.compose.project=docagent' --format '{{.ID}}' \
      | while IFS= read -r cid; do
          docker inspect --format '{{.Name}}{{"\t"}}{{if .State.Health}}{{.State.Health.Status}}{{end}}{{"\t"}}{{.State.Status}}{{"\t"}}{{.State.Restarting}}' "$cid"
        done
  )

  if [[ ${#PENDING[@]} -eq 0 ]]; then
    STABLE=$((STABLE + 1))
    if [[ "$STABLE" -ge 3 ]]; then
      log "every container is healthy"
      break
    fi
  else
    STABLE=0
    log "  still waiting: ${PENDING[*]}"
  fi

  if [[ "$(date +%s)" -ge "$DEADLINE" ]]; then
    fail_stage health "containers never became healthy within ${HEALTH_TIMEOUT}s: ${PENDING[*]:-unknown}"
  fi
  sleep 5
done

if [[ "$SKIP_SMOKE" == true ]]; then
  log "WARNING: smoke test skipped - this rollback is unverified"
else
  SMOKE_ARGS=()
  [[ -n "$OUT_DIR" ]] && SMOKE_ARGS+=(--out-dir "$OUT_DIR")
  if ! scripts/smoke-test.sh "${SMOKE_ARGS[@]+"${SMOKE_ARGS[@]}"}"; then
    fail_stage smoke "the previous digest set is up but the smoke test still fails - the fault is not in the new images"
  fi
fi

STATUS="rolled_back"
write_history
log "${SCRIPT_NAME}: rolled back ${TARGET} to the set from ${SOURCE_ENV}"
exit 0
