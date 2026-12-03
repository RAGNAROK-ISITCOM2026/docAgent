#!/usr/bin/env bash
# Stop the DocAgent compose stack.
#
# DEFAULT BEHAVIOUR IS NON-DESTRUCTIVE: containers and networks go, every named volume stays.
# Volumes are removed only with --purge, which additionally requires --yes and a named
# --target, prints exactly which named volumes would go, and refuses --target production
# outright - there is deliberately no override flag for that.
#
# Removal always goes through `docker compose down --volumes`, never `docker volume rm`, so this
# script cannot delete a volume that does not belong to this compose project.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
DRY_RUN=false
ASSUME_YES=false
PURGE=false
TARGET=""
RENDER="dev"
PROFILE_SET=""
PROJECT="docagent"
STOP_TIMEOUT=30
REMOVE_ORPHANS=false

COMPOSE_DIR="infra/compose"

KNOWN_PROFILES=(qdrant github-docs obs-external seed)
# Target names that this script refuses to purge, in any spelling.
PROTECTED_TARGETS=(production prod live prd)

usage() {
  cat <<'TXT'
stack-down.sh - stop the DocAgent stack; volumes are preserved unless --purge is passed

Usage:
  scripts/stack-down.sh [--render dev|prod] [--profile SET]
  scripts/stack-down.sh --purge --yes --target <name> [options]
  scripts/stack-down.sh --help

Default (no --purge)
  docker compose down. Containers and the project networks are removed. Every named volume is
  kept: pg-data is the source of truth, and versity-data holds documents.

--purge  DESTROYS TENANT DATA
  Removes the project's named volumes via `docker compose down --volumes`. It requires BOTH
  --yes AND --target <name>; without both it prints the plan and exits 2. --target production
  (also prod, live, prd) is refused outright: there is no override flag, because a production
  purge is a restore-from-backup event, not a script argument.

  Purging is NOT an erasure proof. It records nothing, and backups still hold the data: the
  erasure register must be replayed against any backup before it returns to service
  (infra/backup/README.md). Never report "erased" on the strength of this script.

Options
  --help              Show this help and exit 0. Touches nothing.
  --json              Emit a machine-readable result on stdout (progress goes to stderr).
  --dry-run           Print the plan, including the exact volume list, and change nothing.
  --purge             Also remove this project's named volumes. See above.
  --yes               Confirm a --purge. Meaningless without it.
  --target NAME       Names the environment being purged. Required by --purge.
  --render NAME       dev (default) or prod - selects the same compose file set stack-up.sh
                      used, so `down` sees the same services.
  --profile SET       Comma-separated compose profiles the stack was started with. A profile
                      you omit here leaves its containers running.
  --project NAME      Compose project name (default: docagent).
  --timeout SECS      Stop grace period per container (default: 30).
  --remove-orphans    Pass --remove-orphans. Off by default: it removes containers belonging
                      to a profile you did not pass, which is easy to do by accident.
  --repo-root DIR     Repository root (default: the parent of scripts/).

Exit codes
  0  the stack is stopped (or was already stopped), and --purge did exactly what it printed
  1  docker compose down failed
  2  misuse: --purge without --yes or --target, a protected target, an unknown profile,
     or a missing compose file
  3  the environment is unavailable (the docker daemon does not answer)
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}: ${detail}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}: ${detail}"
      ;;
    warn) log "  WARN  ${id}: ${detail}" ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

emit_json() {
  local status="pass" ids statuses details
  [[ "$FAILURES" -gt 0 ]] && status="fail"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" <<'PY'
import json, os, sys

name, version, status, failures = sys.argv[1:5]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "checks": [
        {"id": i, "status": ("skip" if s == "warn" else s), "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

finish() {
  local code="$1"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  exit "$code"
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --dry-run) DRY_RUN=true; shift ;;
    --purge) PURGE=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs a name"; TARGET="$2"; shift 2 ;;
    --render) [[ $# -ge 2 ]] || die_misuse "--render needs dev or prod"; RENDER="$2"; shift 2 ;;
    --profile)
      [[ $# -ge 2 ]] || die_misuse "--profile needs a comma-separated set"
      PROFILE_SET="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"; PROJECT="$2"; shift 2 ;;
    --timeout) [[ $# -ge 2 ]] || die_misuse "--timeout needs seconds"; STOP_TIMEOUT="$2"; shift 2 ;;
    --remove-orphans) REMOVE_ORPHANS=true; shift ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

case "$RENDER" in
  dev|prod) : ;;
  *) die_misuse "--render must be dev or prod, got '${RENDER}'" ;;
esac
[[ "$STOP_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--timeout must be an integer"

PROFILES=()
if [[ -n "$PROFILE_SET" ]]; then
  IFS=',' read -r -a PROFILES <<< "$PROFILE_SET"
fi
for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  [[ -n "$p" ]] || die_misuse "--profile contains an empty name"
  known=false
  for k in "${KNOWN_PROFILES[@]}"; do [[ "$p" == "$k" ]] && known=true; done
  [[ "$known" == true ]] || die_misuse "unknown profile '${p}' (known: ${KNOWN_PROFILES[*]})"
done

command -v python3 >/dev/null 2>&1 || die_env "python3 is required"
command -v docker >/dev/null 2>&1 || die_misuse "docker is not installed"
docker compose version >/dev/null 2>&1 || die_misuse "the docker compose v2 plugin is not installed"

# --- the same file set stack-up.sh renders ---------------------------------
COMPOSE_FILES=("${COMPOSE_DIR}/compose.yaml" "${COMPOSE_DIR}/compose.observability.yaml")
COMPOSE_FILES+=("${COMPOSE_DIR}/compose.${RENDER}.yaml")
for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  case "$p" in
    qdrant) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.qdrant.yaml") ;;
    github-docs) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.github-docs.yaml") ;;
    obs-external) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.obs-external.yaml") ;;
    seed) : ;;
  esac
done

MISSING_FILES=()
for f in "${COMPOSE_FILES[@]}"; do
  [[ -f "$f" ]] || MISSING_FILES+=("$f")
done
if [[ ${#MISSING_FILES[@]} -gt 0 ]]; then
  record "render:files" fail "missing compose file(s): ${MISSING_FILES[*]}"
  finish 2
fi
record "render:files" pass "${COMPOSE_FILES[*]}"

# A missing per-unit env file does not block a stop: being unable to shut a stack down is worse
# than an incomplete render. compose may still refuse, and then its own error is the answer.
mapfile -t ENV_REFS < <(
  grep -hE '^[[:space:]]*env_file:' "${COMPOSE_FILES[@]}" 2>/dev/null \
    | grep -oE '[A-Za-z0-9._/-]+\.env' | sort -u
)
MISSING_ENV=()
for ref in "${ENV_REFS[@]+"${ENV_REFS[@]}"}"; do
  resolved="${COMPOSE_DIR}/${ref}"
  resolved="$(printf '%s' "$resolved" | sed 's#/[^/]*/\.\./#/#g')"
  [[ -f "$resolved" ]] || MISSING_ENV+=("$resolved")
done
if [[ ${#MISSING_ENV[@]} -gt 0 ]]; then
  record "render:env-files" warn "absent: ${MISSING_ENV[*]} - compose may refuse this render"
else
  record "render:env-files" pass "${#ENV_REFS[@]} env file(s) present"
fi

PROFILE_ARGS=()
for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  PROFILE_ARGS+=(--profile "$p")
done
FILE_ARGS=()
for f in "${COMPOSE_FILES[@]}"; do
  FILE_ARGS+=(--file "$f")
done

COMPOSE=(docker compose --project-name "$PROJECT"
  "${FILE_ARGS[@]}"
  "${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"}")

# --- the named volumes in this render --------------------------------------
# Read from the compose files, not from the daemon: the plan must be printable before anything
# is touched, and `name:` under a top-level volume is where the real volume name is declared.
# Only the TOP-LEVEL volumes: block counts. The networks block declares `name: docagent-...`
# at the same indent, and listing a network as a volume about to be destroyed would be a lie.
declared_volumes() {
  local file
  for file in "$@"; do
    awk -v proj="$PROJECT" '
      /^volumes:[[:space:]]*$/ { inblock = 1; key = ""; named = 0; next }
      /^[^[:space:]#]/ {
        if (inblock && key != "" && !named) print proj "_" key
        inblock = 0; key = ""; named = 0
      }
      !inblock { next }
      /^[[:space:]]*#/ { next }
      /^[[:space:]]+[A-Za-z0-9._-]+:[[:space:]]*$/ {
        if (key != "" && !named) print proj "_" key
        key = $1; sub(/:$/, "", key); named = 0; next
      }
      $1 == "name:" { print $2; named = 1; next }
      END { if (inblock && key != "" && !named) print proj "_" key }
    ' "$file"
  done
}

mapfile -t DECLARED_VOLUMES < <(declared_volumes "${COMPOSE_FILES[@]}" | sort -u)

EXISTING_VOLUMES=()
if docker info >/dev/null 2>&1; then
  mapfile -t ALL_VOLUMES < <(docker volume ls --format '{{.Name}}' 2>/dev/null | sort -u)
  for want in "${DECLARED_VOLUMES[@]+"${DECLARED_VOLUMES[@]}"}"; do
    for have in "${ALL_VOLUMES[@]+"${ALL_VOLUMES[@]}"}"; do
      [[ "$want" == "$have" ]] && EXISTING_VOLUMES+=("$want")
    done
  done
fi

# --- purge guards -----------------------------------------------------------
if [[ "$PURGE" == true ]]; then
  for protected in "${PROTECTED_TARGETS[@]}"; do
    if [[ "${TARGET,,}" == "$protected" ]]; then
      log ""
      log "REFUSED: --purge --target ${TARGET} destroys production tenant data."
      log "there is no override flag. a production data loss is a restore-from-backup event:"
      log "see infra/backup/README.md, and replay the erasure register before the data returns"
      log "to service."
      record "purge:guard" fail "refused protected target '${TARGET}'"
      finish 2
    fi
  done
fi

DOWN_ARGS=(down --timeout "$STOP_TIMEOUT")
[[ "$REMOVE_ORPHANS" == true ]] && DOWN_ARGS+=(--remove-orphans)
[[ "$PURGE" == true ]] && DOWN_ARGS+=(--volumes)

log ""
log "${SCRIPT_NAME} plan"
log "  project          ${PROJECT}"
log "  render           ${RENDER}"
log "  profiles         ${PROFILE_SET:-<none>}"
log "  command          docker compose ${DOWN_ARGS[*]}"
log "  stop timeout     ${STOP_TIMEOUT}s"
if [[ "$PURGE" == true ]]; then
  log "  volumes          REMOVED (--purge), target '${TARGET:-<none>}'"
  log ""
  log "  named volumes declared by this render (what --purge would remove):"
  if [[ ${#DECLARED_VOLUMES[@]} -eq 0 ]]; then
    log "    <none found in ${COMPOSE_FILES[*]}>"
  fi
  for v in "${DECLARED_VOLUMES[@]+"${DECLARED_VOLUMES[@]}"}"; do
    present="not present on this host"
    for e in "${EXISTING_VOLUMES[@]+"${EXISTING_VOLUMES[@]}"}"; do
      [[ "$v" == "$e" ]] && present="PRESENT - would be destroyed"
    done
    log "    ${v}  (${present})"
  done
  log ""
  log "  what these hold, and the retention row each one answers to:"
  log "    infra/compose/volumes.md section 5"
  log "  purging is not an erasure proof: it records nothing, and backups still hold the data."
else
  log "  volumes          PRESERVED (pass --purge to remove them)"
fi
log ""

if [[ "$PURGE" == true && ( "$ASSUME_YES" != true || -z "$TARGET" ) ]]; then
  log "refusing to purge: both --yes and --target <name> are required."
  log "the plan above is what would happen. nothing was changed."
  record "purge:guard" fail "--purge needs --yes and --target"
  finish 2
fi

if [[ "$DRY_RUN" == true ]]; then
  log "${SCRIPT_NAME}: --dry-run, nothing was stopped or removed."
  [[ "$FAILURES" -gt 0 ]] && finish 1
  finish 0
fi

docker info >/dev/null 2>&1 || die_env "the docker daemon does not answer (is it running?)"

if ! "${COMPOSE[@]}" "${DOWN_ARGS[@]}" >&2; then
  record "down" fail "docker compose down failed; inspect with 'docker compose ps --all'"
  finish 1
fi

if [[ "$PURGE" == true ]]; then
  # Report what actually survived: `down --volumes` only removes volumes compose manages, and
  # an external or still-referenced volume stays. Saying "purged" without checking would be a
  # claim this script cannot back up.
  mapfile -t ALL_VOLUMES < <(docker volume ls --format '{{.Name}}' 2>/dev/null | sort -u)
  SURVIVORS=()
  for want in "${DECLARED_VOLUMES[@]+"${DECLARED_VOLUMES[@]}"}"; do
    for have in "${ALL_VOLUMES[@]+"${ALL_VOLUMES[@]}"}"; do
      [[ "$want" == "$have" ]] && SURVIVORS+=("$want")
    done
  done
  if [[ ${#SURVIVORS[@]} -gt 0 ]]; then
    record "purge" fail "still present after down --volumes: ${SURVIVORS[*]}"
    log "do not report this data as erased."
    finish 1
  fi
  record "purge" pass "every declared volume of project ${PROJECT} is gone (target ${TARGET})"
else
  record "down" pass "stopped; ${#DECLARED_VOLUMES[@]} named volume(s) preserved"
fi

log ""
log "${SCRIPT_NAME}: ${PROJECT} (${RENDER}) stopped."
[[ "$FAILURES" -gt 0 ]] && finish 1
finish 0
