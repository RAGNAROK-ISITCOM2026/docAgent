#!/usr/bin/env bash
# Bring the DocAgent compose stack up with a chosen profile set, wait for every container to be
# healthy, and report health per unit.
#
# compose.observability.yaml is in EVERY render, production included: the Alloy collector is
# on-VPS always, and compose.prod.yaml only overrides alloy's image - omitting the observability
# file would leave a half-defined service in the render.
#
# It creates and starts containers. It never removes a volume, never prunes, never builds in a
# production render, and never prints the rendered config (that output carries env values).
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
DRY_RUN=false
ASSUME_YES=false
RENDER="dev"
PROFILE_SET=""
PROJECT="docagent"
HEALTH_TIMEOUT=300
BUILD_MODE="auto"
EXTRA_ENV_FILES=()
DIGESTS_FILE="infra/env/images.digests.env"

COMPOSE_DIR="infra/compose"
BUDGET_FILE="infra/capacity/budget.md"

# Compose profiles that exist in this repo, and the overlay file each one needs merged in.
# `seed` lives inside compose.dev.yaml, so it needs no extra file.
KNOWN_PROFILES=(qdrant github-docs obs-external seed)
# budget.md section 3: either of these breaks the >= 1 GB free-RAM floor on an 8 GB host.
FLOOR_BREAKING_PROFILES=(qdrant github-docs)
# One-shot containers: restart "no", success is exit code 0, and they have no healthcheck.
ONESHOT_SERVICES=(migrations seed obs-external-preflight)

usage() {
  cat <<'TXT'
stack-up.sh - bring the DocAgent stack up and wait for healthy

Usage:
  scripts/stack-up.sh [--profile SET] [--render dev|prod] [options]
  scripts/stack-up.sh --render prod --yes [options]
  scripts/stack-up.sh --help

Render
  dev   (default)  compose.yaml + compose.observability.yaml + compose.dev.yaml
  prod             compose.yaml + compose.observability.yaml + compose.prod.yaml
                   Requires --yes: a prod render publishes 80/443 on this host. It also
                   requires an image-digest env file (--digests, default
                   infra/env/images.digests.env) because every prod image is pinned by digest.
                   A real production deploy goes through scripts/deploy-stack.sh, which records
                   the digest set and gives scripts/rollback-stack.sh something to roll back to.

Options
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --dry-run              Print the plan and the preflight results, start nothing.
  --yes                  Required for --render prod.
  --profile SET          Comma-separated compose profiles. Known: qdrant, github-docs,
                         obs-external, seed. Each pulls in its overlay file automatically.
  --render NAME          dev (default) or prod.
  --project NAME         Compose project name (default: docagent, as declared in compose.yaml).
  --digests FILE         Image-digest env file for --render prod
                         (default: infra/env/images.digests.env).
  --env-file FILE        Additional --env-file passed to docker compose. Repeatable. Its
                         contents are handed to compose and never read or printed here.
  --build / --no-build   Build images before starting. Default: build on dev, never on prod
                         (a production render must run exactly the digests it was given).
  --health-timeout SECS  How long to wait for every container to be healthy (default: 300).
  --repo-root DIR        Repository root (default: the parent of scripts/).

Preflight, in order - it refuses to start if any of these fails
  1. docker and the compose v2 plugin are present (exit 2) and the daemon answers (exit 3).
  2. every compose file in the render exists (exit 2).
  3. every infra/env/<unit>.env referenced by an env_file: in the render exists (exit 2,
     naming each missing file). Seed them with scripts/bootstrap-local.sh, then fill the
     values by hand from the secret store.
  4. the render is valid: `docker compose config` must succeed. Its output is written to a
     mode-600 scratch file, consumed, and deleted - it carries the values of your env files
     and is never printed.
     Note: TINYAUTH_IMAGE and VERSITYGW_IMAGE have no default on purpose - they fail loudly
     rather than guessing a version. They are interpolation variables, so a service env_file
     does not supply them: pass them with --env-file or in the shell, with the references
     from infra/docker/pins.lock section 2. This script never synthesises an image reference.
  5. free-RAM floor: the floor is read from infra/capacity/budget.md, and the per-unit
     mem_limit values are summed from the render. Falling short is a WARNING, not a refusal:
     the limits are ceilings, not reservations. Enabling qdrant or github-docs warns loudly,
     because budget.md section 3 marks both as breaking the floor.

Exit codes
  0  every container in the render is healthy (one-shots exited 0)
  1  a gate failed: invalid render, `up` failed, or a container never became healthy
  2  misuse, or a missing prerequisite (tool, compose file, env file, digest file)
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
    --yes) ASSUME_YES=true; shift ;;
    --profile)
      [[ $# -ge 2 ]] || die_misuse "--profile needs a comma-separated set"
      PROFILE_SET="$2"; shift 2 ;;
    --render) [[ $# -ge 2 ]] || die_misuse "--render needs dev or prod"; RENDER="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"; PROJECT="$2"; shift 2 ;;
    --digests) [[ $# -ge 2 ]] || die_misuse "--digests needs a file"; DIGESTS_FILE="$2"; shift 2 ;;
    --env-file)
      [[ $# -ge 2 ]] || die_misuse "--env-file needs a file"
      EXTRA_ENV_FILES+=("$2"); shift 2 ;;
    --build) BUILD_MODE="yes"; shift ;;
    --no-build) BUILD_MODE="no"; shift ;;
    --health-timeout)
      [[ $# -ge 2 ]] || die_misuse "--health-timeout needs seconds"
      HEALTH_TIMEOUT="$2"; shift 2 ;;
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
[[ "$HEALTH_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--health-timeout must be an integer"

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

if [[ "$RENDER" == "prod" && "$ASSUME_YES" != true && "$DRY_RUN" != true ]]; then
  log "refusing: --render prod publishes 80/443 on this host and needs --yes."
  log "for a real deploy use scripts/deploy-stack.sh, which records the digest set."
  exit 2
fi

command -v python3 >/dev/null 2>&1 || die_env "python3 is required"
command -v docker >/dev/null 2>&1 || die_misuse "docker is not installed"
docker compose version >/dev/null 2>&1 || die_misuse "the docker compose v2 plugin is not installed"

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

# --- the render -------------------------------------------------------------
COMPOSE_FILES=("${COMPOSE_DIR}/compose.yaml" "${COMPOSE_DIR}/compose.observability.yaml")
COMPOSE_FILES+=("${COMPOSE_DIR}/compose.${RENDER}.yaml")
for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  case "$p" in
    qdrant) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.qdrant.yaml") ;;
    github-docs) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.github-docs.yaml") ;;
    obs-external) COMPOSE_FILES+=("${COMPOSE_DIR}/compose.obs-external.yaml") ;;
    seed) : ;; # declared inside compose.dev.yaml
  esac
done

MISSING_FILES=()
for f in "${COMPOSE_FILES[@]}"; do
  [[ -f "$f" ]] || MISSING_FILES+=("$f")
done
if [[ ${#MISSING_FILES[@]} -gt 0 ]]; then
  record "render:files" fail "missing compose file(s): ${MISSING_FILES[*]}"
  log ""
  log "${SCRIPT_NAME}: nothing was started."
  finish 2
fi
record "render:files" pass "${COMPOSE_FILES[*]}"

ENV_FILE_ARGS=()
if [[ "$RENDER" == "prod" ]]; then
  if [[ -f "$DIGESTS_FILE" ]]; then
    record "render:digests" pass "${DIGESTS_FILE}"
    ENV_FILE_ARGS+=(--env-file "$DIGESTS_FILE")
  else
    record "render:digests" fail \
      "${DIGESTS_FILE} absent; a prod render pins every image by digest and will not guess a tag"
    log ""
    log "${SCRIPT_NAME}: nothing was started."
    finish 2
  fi
fi
for f in "${EXTRA_ENV_FILES[@]+"${EXTRA_ENV_FILES[@]}"}"; do
  [[ -f "$f" ]] || { record "render:env-file" fail "--env-file ${f} does not exist"; finish 2; }
  ENV_FILE_ARGS+=(--env-file "$f")
done

PROFILE_ARGS=()
for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  PROFILE_ARGS+=(--profile "$p")
done

FILE_ARGS=()
for f in "${COMPOSE_FILES[@]}"; do
  FILE_ARGS+=(--file "$f")
done

COMPOSE=(docker compose --project-name "$PROJECT"
  "${ENV_FILE_ARGS[@]+"${ENV_FILE_ARGS[@]}"}"
  "${FILE_ARGS[@]}"
  "${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"}")

# --- preflight: the per-unit env files the render needs ---------------------
# Read off the env_file: lines of the selected files, so this cannot drift from compose. Every
# env_file: in this repo is a single-line inline list; a multi-line list would need extending.
mapfile -t ENV_REFS < <(
  grep -hE '^[[:space:]]*env_file:' "${COMPOSE_FILES[@]}" 2>/dev/null \
    | grep -oE '[A-Za-z0-9._/-]+\.env' | sort -u
)
MISSING_ENV=()
for ref in "${ENV_REFS[@]+"${ENV_REFS[@]}"}"; do
  # env_file: paths are relative to the project directory, i.e. infra/compose/.
  resolved="${COMPOSE_DIR}/${ref}"
  resolved="$(printf '%s' "$resolved" | sed 's#/[^/]*/\.\./#/#g')"
  [[ -f "$resolved" ]] || MISSING_ENV+=("$resolved")
done
if [[ ${#MISSING_ENV[@]} -gt 0 ]]; then
  record "preflight:env-files" fail "absent: ${MISSING_ENV[*]}"
  log ""
  log "fix: scripts/bootstrap-local.sh copies each infra/env/*.env.example to *.env (names"
  log "only), then fill the values by hand from the secret store. Nothing was started."
  finish 2
fi
record "preflight:env-files" pass "${#ENV_REFS[@]} env file(s) present"

for p in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  for breaker in "${FLOOR_BREAKING_PROFILES[@]}"; do
    if [[ "$p" == "$breaker" ]]; then
      record "preflight:profile-budget" warn \
        "profile '${p}' is marked floor-VIOLATING in ${BUDGET_FILE} section 3 - re-budget first"
    fi
  done
done

# --- preflight: the render is valid ----------------------------------------
# The rendered config carries the VALUES of the env files above, so it is written to a
# mode-600 scratch file, consumed, and deleted by the trap. It is never printed.
CONFIG_JSON="${SCRATCH}/config.json"
CONFIG_ERR="${SCRATCH}/config.err"
: > "$CONFIG_JSON"
chmod 600 "$CONFIG_JSON"
if "${COMPOSE[@]}" config --format json > "$CONFIG_JSON" 2> "$CONFIG_ERR"; then
  record "preflight:render-valid" pass "docker compose config parses and merges"
else
  if grep -qiE 'required variable|is not set|missing a value' "$CONFIG_ERR"; then
    record "preflight:render-valid" fail \
      "a required variable has no value; compose names it below"
    sed -n '1,10p' "$CONFIG_ERR" >&2
    log ""
    log "if it is TINYAUTH_IMAGE or VERSITYGW_IMAGE: those are interpolation variables, not"
    log "container environment, so infra/env/<unit>.env does not supply them. Take the pinned"
    log "reference from infra/docker/pins.lock section 2 and pass it with --env-file, e.g."
    log "  TINYAUTH_IMAGE=<ref from pins.lock>"
    log "anything else: the value comes from the secret store, by hand, into infra/env/."

    log ""
    log "${SCRIPT_NAME}: nothing was started."
    finish 2
  fi
  record "preflight:render-valid" fail "docker compose config rejected this render"
  sed -n '1,20p' "$CONFIG_ERR" >&2
  log ""
  log "${SCRIPT_NAME}: nothing was started."
  finish 1
fi

# --- preflight: the free-RAM floor -----------------------------------------
FLOOR_MB="$(sed -n 's/.*[Ff]loor:[^0-9]*\([0-9]\{3,\}\)[[:space:]]*MB.*/\1/p' "$BUDGET_FILE" \
  2>/dev/null | head -n 1)"
if [[ -z "$FLOOR_MB" ]]; then
  record "preflight:ram-floor" fail \
    "cannot read the free-RAM floor from ${BUDGET_FILE} - it is the only place that declares it"
  log ""
  log "${SCRIPT_NAME}: nothing was started."
  finish 2
fi

if [[ -r /proc/meminfo ]]; then
  MEM_TOTAL_MB=$(( $(awk '/^MemTotal:/{print $2}' /proc/meminfo) / 1024 ))
  MEM_AVAIL_MB=$(( $(awk '/^MemAvailable:/{print $2}' /proc/meminfo) / 1024 ))
  # One-shots are excluded from the steady-state sum: migrations completes before api starts,
  # and seed / the obs-external preflight are manual. Counting them would over-report the
  # commitment by a whole api-sized limit and warn about a floor that is not at risk. The
  # largest one-shot is reported separately: it does run while the stores are up.
  read -r COMMITTED_MB ONESHOT_MB < <(python3 - "$CONFIG_JSON" "${ONESHOT_SERVICES[*]}" <<'PY'
import json, sys

UNITS = {"b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def to_bytes(value):
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower()
    if text.endswith("b") and len(text) > 1 and not text[-2].isdigit():
        text = text[:-1]
    if text and text[-1] in UNITS:
        return int(float(text[:-1]) * UNITS[text[-1]])
    return int(float(text or 0))


with open(sys.argv[1], encoding="utf-8") as handle:
    doc = json.load(handle)
oneshots = set(sys.argv[2].split())

steady = 0
largest_oneshot = 0
for name, spec in (doc.get("services") or {}).items():
    limit = spec.get("mem_limit")
    if not limit:
        continue
    as_bytes = to_bytes(limit)
    if name in oneshots:
        largest_oneshot = max(largest_oneshot, as_bytes)
    else:
        steady += as_bytes
mib = 1024 * 1024
print(steady // mib, largest_oneshot // mib)
PY
)
  if [[ ! "${COMMITTED_MB:-}" =~ ^[0-9]+$ || ! "${ONESHOT_MB:-}" =~ ^[0-9]+$ ]]; then
    record "preflight:ram-floor" skip "could not sum mem_limit from the render; floor unverified"
    COMMITTED_MB=0
    ONESHOT_MB=0
  fi
  HEADROOM_MB=$(( MEM_TOTAL_MB - COMMITTED_MB ))
  detail="steady-state limits ${COMMITTED_MB}m of ${MEM_TOTAL_MB}m host,"
  detail="${detail} headroom ${HEADROOM_MB}m, floor ${FLOOR_MB}m,"
  detail="${detail} MemAvailable now ${MEM_AVAIL_MB}m, largest one-shot ${ONESHOT_MB}m"
  if [[ "$COMMITTED_MB" -eq 0 ]]; then
    : # already recorded as unverified above
  elif [[ "$HEADROOM_MB" -ge "$FLOOR_MB" ]]; then
    record "preflight:ram-floor" pass "$detail"
  else
    # A warning, not a refusal: mem_limit is a ceiling, not a reservation. But on this host the
    # arithmetic says the floor cannot hold if every unit reaches its limit.
    record "preflight:ram-floor" warn "${detail} - the floor cannot hold at full limits"
  fi
else
  record "preflight:ram-floor" skip "/proc/meminfo unreadable; cannot verify the floor here"
fi


# --- plan -------------------------------------------------------------------
UP_ARGS=(up --detach)
if [[ "$RENDER" == "prod" ]]; then
  # A prod render runs exactly the digests it was handed. Building here would substitute an
  # unrecorded image for a pinned one.
  UP_ARGS+=(--no-build)
  [[ "$BUILD_MODE" == "yes" ]] && die_misuse "--build is refused for --render prod"
elif [[ "$BUILD_MODE" != "no" ]]; then
  UP_ARGS+=(--build)
fi

log ""
log "${SCRIPT_NAME} plan"
log "  project          ${PROJECT}"
log "  render           ${RENDER}"
log "  profiles         ${PROFILE_SET:-<none>}"
log "  compose files    ${COMPOSE_FILES[*]}"
log "  command          docker compose ${UP_ARGS[*]}"
log "  health timeout   ${HEALTH_TIMEOUT}s"
log ""

if [[ "$DRY_RUN" == true ]]; then
  log "${SCRIPT_NAME}: --dry-run, nothing was started."
  [[ "$FAILURES" -gt 0 ]] && finish 1
  finish 0
fi

# The daemon is only needed from here on; a missing daemon is an unavailable environment, not a
# missing prerequisite.
docker info >/dev/null 2>&1 || die_env "the docker daemon does not answer (is it running?)"

# --- start ------------------------------------------------------------------
if ! "${COMPOSE[@]}" "${UP_ARGS[@]}" >&2; then
  record "up" fail "docker compose up failed; containers may be partially created"
  log ""
  log "inspect with: docker compose --project-name ${PROJECT} ps"
  finish 1
fi
record "up" pass "docker compose ${UP_ARGS[*]} returned 0"

# --- wait for healthy -------------------------------------------------------
mapfile -t EXPECTED_SERVICES < <("${COMPOSE[@]}" config --services 2>/dev/null | sort)

# docker inspect format, assembled in pieces so no line runs long: service name, health
# status (empty when the image declares no healthcheck), state, exit code, restarting flag.
INSPECT_FMT='{{index .Config.Labels "com.docker.compose.service"}}'
INSPECT_FMT+='{{"\t"}}{{if .State.Health}}{{.State.Health.Status}}{{end}}'
INSPECT_FMT+='{{"\t"}}{{.State.Status}}{{"\t"}}{{.State.ExitCode}}'
INSPECT_FMT+='{{"\t"}}{{.State.Restarting}}'

is_oneshot() {
  local svc="$1" one
  for one in "${ONESHOT_SERVICES[@]}"; do
    [[ "$svc" == "$one" ]] && return 0
  done
  return 1
}

log ""
log "waiting up to ${HEALTH_TIMEOUT}s for the render to be healthy"
DEADLINE=$(( $(date +%s) + HEALTH_TIMEOUT ))
STABLE=0
PENDING=()
declare -A SEEN_STATE=()

while :; do
  PENDING=()
  SEEN_STATE=()
  while IFS=$'\t' read -r svc health state exitcode restarting; do
    [[ -z "$svc" ]] && continue
    if [[ "$restarting" == "true" ]]; then
      SEEN_STATE["$svc"]="restarting"
      PENDING+=("${svc}:restarting")
    elif is_oneshot "$svc"; then
      if [[ "$state" == "exited" && "$exitcode" == "0" ]]; then
        SEEN_STATE["$svc"]="completed"
      elif [[ "$state" == "exited" ]]; then
        SEEN_STATE["$svc"]="exited-${exitcode}"
      else
        SEEN_STATE["$svc"]="$state"
        PENDING+=("${svc}:${state}")
      fi
    elif [[ -n "$health" && "$health" != "healthy" ]]; then
      SEEN_STATE["$svc"]="$health"
      PENDING+=("${svc}:${health}")
    elif [[ "$state" != "running" ]]; then
      SEEN_STATE["$svc"]="$state"
      PENDING+=("${svc}:${state}")
    else
      SEEN_STATE["$svc"]="${health:-running}"
    fi
  done < <(
    docker ps --all --filter "label=com.docker.compose.project=${PROJECT}" --format '{{.ID}}' \
      | while IFS= read -r cid; do
          docker inspect --format "$INSPECT_FMT" "$cid"
        done
  )

  for svc in "${EXPECTED_SERVICES[@]+"${EXPECTED_SERVICES[@]}"}"; do
    [[ -n "${SEEN_STATE[$svc]:-}" ]] || PENDING+=("${svc}:no-container")
  done

  if [[ ${#PENDING[@]} -eq 0 ]]; then
    STABLE=$((STABLE + 1))
    # Three consecutive clean polls: a container that flaps does not count as healthy.
    [[ "$STABLE" -ge 3 ]] && break
  else
    STABLE=0
    log "  still waiting: ${PENDING[*]}"
  fi

  if [[ "$(date +%s)" -ge "$DEADLINE" ]]; then
    break
  fi
  sleep 5
done

log ""
log "health per unit"
for svc in "${EXPECTED_SERVICES[@]+"${EXPECTED_SERVICES[@]}"}"; do
  state="${SEEN_STATE[$svc]:-no-container}"
  case "$state" in
    healthy|running|completed) record "unit:${svc}" pass "$state" ;;
    *) record "unit:${svc}" fail "$state" ;;
  esac
done

if [[ ${#PENDING[@]} -gt 0 ]]; then
  log ""
  log "${SCRIPT_NAME}: the render did not become healthy within ${HEALTH_TIMEOUT}s."
  log "the stack is left running so you can read its logs; scripts/stack-down.sh stops it"
  log "without touching a volume."
  finish 1
fi

log ""
log "${SCRIPT_NAME}: ${PROJECT} (${RENDER}) is healthy."
[[ "$FAILURES" -gt 0 ]] && finish 1
finish 0
