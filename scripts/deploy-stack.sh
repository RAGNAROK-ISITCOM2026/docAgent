#!/usr/bin/env bash
# Deploy the DocAgent stack from an exact image digest set.
#
# Order matters: the digest set currently in service is recorded BEFORE
# anything is pulled, so scripts/rollback-stack.sh always has a target even if
# this script dies mid-flight.
#
#   validate digests -> record previous -> write new -> pull -> up -> wait
#   healthy -> smoke test -> append history
#
# It never deletes a volume, never prunes an image and never removes a
# container outside this project's compose definition.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
TARGET=""
DIGESTS_FILE=""
OUT_DIR=""
STATE_DIR="${DOCAGENT_STATE_DIR:-/var/lib/docagent/deploy}"
STACK_ENV_FILE="${DOCAGENT_ENV_FILE:-/etc/docagent/stack.env}"
EDGE_PROXY="${EDGE_PROXY:-caddy}"
HEALTH_TIMEOUT=300
ASSUME_YES=false
JSON_OUTPUT=false
SHOW_CURRENT=false
REMOVE_ORPHANS=false
SKIP_SMOKE=false

ZERO_DIGEST="sha256:0000000000000000000000000000000000000000000000000000000000000000"

usage() {
  cat <<'TXT'
deploy-stack.sh - deploy the DocAgent stack from an exact image digest set

Usage:
  scripts/deploy-stack.sh --target <env> --digests <file> --yes [options]
  scripts/deploy-stack.sh --show-current [--json]
  scripts/deploy-stack.sh --help

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --yes                  Actually apply. Without BOTH --yes and --target the script
                         prints the plan and exits non-zero.
  --target ENV           Deployment target name, recorded in the history (e.g. production).
  --digests FILE         image-digests.json produced by the build stage.
  --show-current         Print the digest set currently in service and exit. Read-only.
  --state-dir DIR        Deploy state directory (default: $DOCAGENT_STATE_DIR or
                         /var/lib/docagent/deploy).
  --env-file FILE        Operator stack env file, values from the secret store
                         (default: $DOCAGENT_ENV_FILE or /etc/docagent/stack.env). Its
                         contents are handed to docker compose and never read or printed
                         by this script.
  --edge-proxy NAME      caddy (default) or nginx - selects which edge-auth digest is
                         deployed. Defaults to $EDGE_PROXY.
  --health-timeout SECS  How long to wait for every container to become healthy (default: 300).
  --remove-orphans       Pass --remove-orphans to docker compose up. Off by default: it
                         would remove containers belonging to a profile not passed here.
  --skip-smoke           Skip scripts/smoke-test.sh. For a maintenance window only;
                         CI never passes it.
  --out-dir DIR          Also write the run record and the smoke result into DIR.

State written under --state-dir
  images.env                IMAGE_<UNIT>=<image>@sha256:<digest> for the set in service
  previous-images.env       the set that was in service before this run
  history/<ts>-<sha>.json   one append-only record per deploy or rollback

Exit codes
  0  deployed and smoke-tested
  1  a gate failed (bad digest set, container never became healthy, smoke test red)
  2  misuse or a missing prerequisite (no --yes, no digest file, no compose file)
  3  the environment is unavailable (docker, docker compose or python3 missing)

On failure this script does NOT roll back by itself: the caller decides.
.github/workflows/deploy.yml runs scripts/rollback-stack.sh automatically.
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
    --digests) [[ $# -ge 2 ]] || die_misuse "--digests needs a file"; DIGESTS_FILE="$2"; shift 2 ;;
    --show-current) SHOW_CURRENT=true; shift ;;
    --state-dir) [[ $# -ge 2 ]] || die_misuse "--state-dir needs a directory"; STATE_DIR="$2"; shift 2 ;;
    --env-file) [[ $# -ge 2 ]] || die_misuse "--env-file needs a file"; STACK_ENV_FILE="$2"; shift 2 ;;
    --edge-proxy) [[ $# -ge 2 ]] || die_misuse "--edge-proxy needs caddy or nginx"; EDGE_PROXY="$2"; shift 2 ;;
    --health-timeout) [[ $# -ge 2 ]] || die_misuse "--health-timeout needs seconds"; HEALTH_TIMEOUT="$2"; shift 2 ;;
    --remove-orphans) REMOVE_ORPHANS=true; shift ;;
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
HISTORY_DIR="${STATE_DIR}/history"

# --- read-only mode ---------------------------------------------------------
if [[ "$SHOW_CURRENT" == true ]]; then
  if [[ ! -f "$IMAGES_ENV" ]]; then
    log "error: no digest set recorded at ${IMAGES_ENV} - has a deploy ever run?"
    [[ "$JSON_OUTPUT" == true ]] && printf '{"script":"%s","status":"unavailable","refs":{}}\n' "$SCRIPT_NAME"
    exit 3
  fi
  python3 - "$SCRIPT_NAME" "$IMAGES_ENV" "$JSON_OUTPUT" <<'PY'
import json, sys

name, path, as_json = sys.argv[1:4]
refs = {}
with open(path, encoding="utf-8") as handle:
    for line in handle:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.startswith("IMAGE_"):
            refs[key[len("IMAGE_"):].lower().replace("_", "-")] = value

if as_json == "true":
    print(json.dumps({"script": name, "status": "ok", "refs": refs}, indent=2))
else:
    for unit, ref in sorted(refs.items()):
        print(f"{unit}\t{ref}")
PY
  exit 0
fi

# --- prerequisites ----------------------------------------------------------
command -v docker >/dev/null 2>&1 || die_env "docker is required"
docker compose version >/dev/null 2>&1 || die_env "docker compose v2 is required"

COMPOSE_BASE="infra/compose/compose.yaml"
COMPOSE_PROD="infra/compose/compose.prod.yaml"
[[ -f "$COMPOSE_BASE" ]] || die_misuse "${COMPOSE_BASE} is missing"
[[ -f "$COMPOSE_PROD" ]] || die_misuse "${COMPOSE_PROD} is missing"
[[ -f "$STACK_ENV_FILE" ]] || die_misuse "stack env file not found: ${STACK_ENV_FILE} (names live in infra/env/*.env.example; values come from the secret store)"
[[ -n "$DIGESTS_FILE" ]] || die_misuse "--digests is required"
[[ -f "$DIGESTS_FILE" ]] || die_misuse "digest set not found: ${DIGESTS_FILE}"
[[ "$HEALTH_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--health-timeout must be an integer"
case "$EDGE_PROXY" in
  caddy|nginx) : ;;
  *) die_misuse "--edge-proxy must be caddy or nginx, got '${EDGE_PROXY}'" ;;
esac

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

# --- validate and expand the digest set -------------------------------------
# Refuses a placeholder digest, a malformed digest and a partial set: deploying
# five of six units is not a deploy.
VALIDATE_PY="${SCRATCH}/validate_digests.py"
PLAN_FILE="${SCRATCH}/images.env"
cat > "$VALIDATE_PY" <<'PY'
"""Turn an image-digests.json into IMAGE_<UNIT>= lines, or refuse it."""
import json
import re
import sys

digests_path, edge_proxy, zero_digest = sys.argv[1:4]

UNITS = ["web", "api", "worker-ocr", "worker-agent"]
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

with open(digests_path, encoding="utf-8") as handle:
    doc = json.load(handle)

if doc.get("schema") != "docagent.image-digests/v1":
    sys.exit(f"unexpected schema: {doc.get('schema')!r}")

images = doc.get("images") or {}
wanted = {unit: unit for unit in UNITS}
# edge-auth ships two implementations of the same contract; EDGE_PROXY picks one.
wanted["edge-auth"] = f"edge-auth-{edge_proxy}"

problems = []
lines = []
for unit, key in wanted.items():
    entry = images.get(key)
    if not entry:
        problems.append(f"{key}: absent from the digest set")
        continue
    digest = entry.get("digest", "")
    image = entry.get("image", "")
    if not DIGEST_RE.match(digest):
        problems.append(f"{key}: digest is malformed")
        continue
    if digest == zero_digest:
        problems.append(f"{key}: placeholder digest - resolve the pin, do not deploy it")
        continue
    if not image.startswith("ghcr.io/"):
        problems.append(f"{key}: image {image!r} is not a GHCR reference")
        continue
    var = "IMAGE_" + unit.upper().replace("-", "_")
    lines.append(f"{var}={image}@{digest}")

if problems:
    sys.exit("; ".join(problems))

lines.append(f"DOCAGENT_GIT_SHA={doc.get('git_sha', 'unknown')}")
lines.append(f"DOCAGENT_BUILD_RUN_ID={doc.get('run_id', 'unknown')}")
print("\n".join(sorted(lines)))
PY

if ! python3 "$VALIDATE_PY" "$DIGESTS_FILE" "$EDGE_PROXY" "$ZERO_DIGEST" > "$PLAN_FILE"; then
  die_gate "digest set ${DIGESTS_FILE} is not usable - nothing was changed"
fi

# --- the plan ---------------------------------------------------------------
smoke_note="scripts/smoke-test.sh"
[[ "$SKIP_SMOKE" == true ]] && smoke_note="SKIPPED (--skip-smoke)"

log ""
log "${SCRIPT_NAME} plan"
log "  target           ${TARGET:-<none>}"
log "  compose          ${COMPOSE_BASE} + ${COMPOSE_PROD}"
log "  stack env file   ${STACK_ENV_FILE} (contents never read or printed here)"
log "  state dir        ${STATE_DIR}"
log "  edge proxy       ${EDGE_PROXY}"
log "  health timeout   ${HEALTH_TIMEOUT}s"
log "  smoke test       ${smoke_note}"
log "  images to run:"
while IFS= read -r line; do
  [[ "$line" == IMAGE_* ]] && log "    ${line}"
done < "$PLAN_FILE"
log ""

if [[ "$ASSUME_YES" != true || -z "$TARGET" ]]; then
  log "refusing to apply: both --yes and --target are required."
  log "the plan above is what would happen. nothing was changed."
  exit 2
fi

# --- record the set in service before touching anything ---------------------
mkdir -p "$STATE_DIR" "$HISTORY_DIR"
chmod 750 "$STATE_DIR" "$HISTORY_DIR" 2>/dev/null || true

ROLLBACK_AVAILABLE=true
if [[ -f "$IMAGES_ENV" ]]; then
  cp -p -- "$IMAGES_ENV" "$PREVIOUS_ENV"
  log "recorded the previous digest set at ${PREVIOUS_ENV}"
else
  ROLLBACK_AVAILABLE=false
  log "WARNING: no digest set was in service, so this is a first deploy."
  log "WARNING: scripts/rollback-stack.sh will have nothing to roll back to."
fi

cp -- "$PLAN_FILE" "$IMAGES_ENV"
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
  record="${HISTORY_DIR}/${stamp}-${git_sha:-unknown}.json"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$TARGET" "$STATUS" "$FAILED_STAGE" \
    "$ROLLBACK_AVAILABLE" "$IMAGES_ENV" "$PREVIOUS_ENV" > "$record" <<'PY'
import datetime, json, os, sys

name, version, target, status, stage, rollback_available, images_env, previous_env = sys.argv[1:9]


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
    "action": "deploy",
    "target": target,
    "status": status,
    "failed_stage": stage or None,
    "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "git_sha": read_scalar(images_env, "DOCAGENT_GIT_SHA"),
    "build_run_id": read_scalar(images_env, "DOCAGENT_BUILD_RUN_ID"),
    "rollback_available": rollback_available == "true",
    "refs": read_refs(images_env),
    "previous_refs": read_refs(previous_env),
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
  die_gate "$2"
}

# --- pull by digest ---------------------------------------------------------
log "pulling images by digest"
if ! "${COMPOSE[@]}" pull --quiet; then
  fail_stage pull "could not pull every image by digest"
fi

# --- apply ------------------------------------------------------------------
UP_ARGS=(up --detach)
[[ "$REMOVE_ORPHANS" == true ]] && UP_ARGS+=(--remove-orphans)
log "applying: docker compose ${UP_ARGS[*]}"
if ! "${COMPOSE[@]}" "${UP_ARGS[@]}"; then
  fail_stage up "docker compose up failed"
fi

# --- wait for healthy -------------------------------------------------------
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
    # Three consecutive clean polls: a container that flaps does not count.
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

# --- smoke test -------------------------------------------------------------
if [[ "$SKIP_SMOKE" == true ]]; then
  log "WARNING: smoke test skipped on explicit request - this deploy is unverified"
else
  SMOKE_ARGS=()
  [[ -n "$OUT_DIR" ]] && SMOKE_ARGS+=(--out-dir "$OUT_DIR")
  if ! scripts/smoke-test.sh "${SMOKE_ARGS[@]+"${SMOKE_ARGS[@]}"}"; then
    fail_stage smoke "smoke test failed - the stack is up but not serving correctly"
  fi
fi

STATUS="deployed"
write_history
log "${SCRIPT_NAME}: deployed to ${TARGET}"
exit 0
