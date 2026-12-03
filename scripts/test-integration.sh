#!/usr/bin/env bash
# Run the integration suites against an ephemeral compose stack and tear that stack down on
# every exit path, including a failure or an interrupt. MUTATES: it creates and destroys a
# throwaway compose project and its volumes. Never targets an existing dev or prod project.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
CONFIRMED=false
TARGET=""
PYTHON_BIN=""
OUT_DIR=""
PROJECT=""
API_BASE_URL="${DOCAGENT_IT_API_BASE_URL:-}"
READY_TIMEOUT=180
SUITE_TIMEOUT=1800
KEEP_STACK=false
COMPOSE_FILES=()

# The ephemeral overlay must remap every published port: the dev and prod projects own host 80
# and 443, and an integration run that steals them is an outage, not a test.
DEFAULT_COMPOSE=("infra/compose/compose.yaml" "infra/compose/compose.it.yaml")
# Units whose env file compose interpolates. Presence only is ever checked; never the contents.
ENV_UNITS=(api data worker-agent worker-ocr)

usage() {
  cat <<'TXT'
test-integration.sh - run the integration suites against an ephemeral stack, then tear it down

Usage:
  scripts/test-integration.sh --yes --target local|ci [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --yes                  Confirm that an ephemeral stack may be created and destroyed.
  --target NAME          Named environment: local or ci. No default, and never a production
                         target: this script destroys volumes.
  --project NAME         Compose project name. Default: docagent-it-<pid>-<epoch>, so the run
                         can never collide with the dev or prod project named `docagent`.
  --compose-file FILE    Compose file, repeatable, in overlay order.
                         Default: infra/compose/compose.yaml + infra/compose/compose.it.yaml.
  --api-base-url URL     Base URL the suites drive. Default: $DOCAGENT_IT_API_BASE_URL.
  --python PATH          Interpreter. Default: <repo-root>/.venv/bin/python.
  --ready-timeout SECS   How long to wait for every service to report healthy (default: 180).
  --suite-timeout SECS   Wall-clock budget for the test run (default: 1800).
  --keep-stack           Keep the stack up ONLY if every test passed, for inspection.
                         It is ignored on any failure: a red run never leaves a stack running.
  --out-dir DIR          Keep junit artifacts in DIR. Default: a temporary directory.
  --repo-root DIR        Repository root (default: the parent of scripts/).

Order of work
  1. Read-only preflight. Nothing is started until every prerequisite is present, so a missing
     tool can never leave half a stack behind.
  2. Confirmation check (--yes plus --target). Without both, the plan is printed and nothing runs.
  3. `docker compose up` on the ephemeral project, then wait for health.
  4. pytest, one package per invocation, selecting the `integration` marker.
  5. Teardown, from an EXIT trap, then a proof check that no container of the project survives.

Teardown guarantee
  The EXIT trap runs `docker compose down --remove-orphans --volumes` for the ephemeral project
  and then verifies with `docker compose ps -q` that nothing is left. A surviving container is
  reported as a gate failure with its container id, because leaving a stack running is itself a
  defect - not a detail of the failure that caused it.

Exit codes
  0  the integration suites ran and passed, and the stack was torn down
  1  a gate failed (a test failed, zero tests were collected, or teardown left a container)
  2  misuse, or a prerequisite is missing (a tool, a compose overlay, an env file, a suite)
  3  the environment is unavailable (no stack, no service under test, nothing answered)

Precedence: 1 outranks 3, and 3 outranks 2 - no tool install would make an absent service
testable, so the absent service is the more useful message. This script never exits 0 because
it could not run.

Today, in this repository
  There is no API, no OCR worker and no store. Preflight reports exactly which component and
  which endpoint it could not reach and exits 3. That is the honest result; it is not a pass.

Privacy: it prints service names, container ids, status codes and counts. It never prints an
env value, a connection string, a document, a filename or a request body.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ=0
ENV_UNAVAILABLE=0

SCRATCH=""
STACK_STARTED=false
TESTS_PASSED=false
FINISHED=false
TOTAL_TESTS=0
JSON_PY="python3"

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}  ${detail}" ;;
    fail) FAILURES=$((FAILURES + 1)); log "  FAIL  ${id}: ${detail}" ;;
    prereq) PREREQ=$((PREREQ + 1)); log "  PREREQ MISSING  ${id}: ${detail}" ;;
    unavailable)
      ENV_UNAVAILABLE=$((ENV_UNAVAILABLE + 1))
      log "  UNAVAILABLE  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

decide_exit() {
  if [[ "$FAILURES" -gt 0 ]]; then printf '1'; return 0; fi
  if [[ "$ENV_UNAVAILABLE" -gt 0 ]]; then printf '3'; return 0; fi
  if [[ "$PREREQ" -gt 0 ]]; then printf '2'; return 0; fi
  printf '0'
}

compose() { docker compose -p "$PROJECT" "${COMPOSE_ARGS[@]}" "$@"; }

# Idempotent: STACK_STARTED is cleared at the end so the normal path and the EXIT trap can both
# call it without tearing down twice or double-recording the check.
teardown() {
  local residual
  [[ "$STACK_STARTED" != true ]] && return 0
  if [[ "$KEEP_STACK" == true && "$TESTS_PASSED" == true ]]; then
    log "${SCRIPT_NAME}: --keep-stack and every test passed: project ${PROJECT} left running"
    log "${SCRIPT_NAME}: remove it with: docker compose -p ${PROJECT} down --volumes"
    STACK_STARTED=false
    return 0
  fi
  STACK_STARTED=false
  log "${SCRIPT_NAME}: tearing down ephemeral project ${PROJECT}"
  if ! compose down --remove-orphans --volumes --timeout 30 >&2; then
    log "${SCRIPT_NAME}: compose down reported an error; checking for survivors"
  fi
  residual="$(compose ps --all -q 2>/dev/null | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
  if [[ -n "$residual" ]]; then
    record "teardown[${PROJECT}]" fail "container(s) survived teardown: ${residual}"
    return 0
  fi
  record "teardown[${PROJECT}]" pass "no container of ${PROJECT} survives"
}

# Safety net for every path that does not reach finish(): set -e, an interrupt, a signal.
cleanup() {
  local code="$?"
  teardown
  # Teardown can discover its own failure. Surface it rather than let a 0 or a 3 hide a stuck
  # stack: a run that leaves containers behind has failed, whatever the tests said.
  if [[ "$code" -ne 1 && "$FAILURES" -gt 0 ]]; then
    code=1
  fi
  if [[ "$FINISHED" != true && "$JSON_OUTPUT" == true ]]; then
    emit_json "$code"
  fi
  if [[ -n "$SCRATCH" && -d "$SCRATCH" ]]; then
    rm -rf "$SCRATCH"
  fi
  exit "$code"
}

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

emit_json() {
  local status="fail" ids statuses details
  [[ "$1" == "0" ]] && status="pass"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _PREREQ="$PREREQ" _UNAVAILABLE="$ENV_UNAVAILABLE" _TESTS="$TOTAL_TESTS"
  export _PROJECT="$PROJECT"
  "$JSON_PY" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$1" <<'PY'
import json, os, sys

name, version, status, failures, exit_code = sys.argv[1:6]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "exit_code": int(exit_code),
    "failures": int(failures),
    "prerequisites_missing": int(os.environ["_PREREQ"]),
    "environment_unavailable": int(os.environ["_UNAVAILABLE"]),
    "compose_project": os.environ.get("_PROJECT", ""),
    "totals": {"tests": int(os.environ["_TESTS"])},
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

# Normal exit path. Teardown runs BEFORE the verdict is computed, so a stack that refused to
# die is part of the published result instead of a surprise after the JSON was written.
finish() {
  local code
  FINISHED=true
  teardown
  code="$(decide_exit)"
  if [[ "$JSON_OUTPUT" == true ]]; then
    emit_json "$code"
  fi
  case "$code" in
    0) log "${SCRIPT_NAME}: integration suites passed (${TOTAL_TESTS} test(s))" ;;
    1) log "${SCRIPT_NAME}: ${FAILURES} gate(s) failed" ;;
    2) log "${SCRIPT_NAME}: ${PREREQ} prerequisite(s) missing - the gate did NOT run" ;;
    3) log "${SCRIPT_NAME}: the environment is unavailable - the gate did NOT run" ;;
    *) : ;;
  esac
  exit "$code"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --keep-stack) KEEP_STACK=true; shift ;;
    --target)
      [[ $# -ge 2 ]] || die_misuse "--target needs a name"
      TARGET="$2"; shift 2 ;;
    --project)
      [[ $# -ge 2 ]] || die_misuse "--project needs a name"
      PROJECT="$2"; shift 2 ;;
    --compose-file)
      [[ $# -ge 2 ]] || die_misuse "--compose-file needs a path"
      COMPOSE_FILES+=("$2"); shift 2 ;;
    --api-base-url)
      [[ $# -ge 2 ]] || die_misuse "--api-base-url needs a URL"
      API_BASE_URL="$2"; shift 2 ;;
    --python)
      [[ $# -ge 2 ]] || die_misuse "--python needs a path"
      PYTHON_BIN="$2"; shift 2 ;;
    --ready-timeout)
      [[ $# -ge 2 ]] || die_misuse "--ready-timeout needs seconds"
      READY_TIMEOUT="$2"; shift 2 ;;
    --suite-timeout)
      [[ $# -ge 2 ]] || die_misuse "--suite-timeout needs seconds"
      SUITE_TIMEOUT="$2"; shift 2 ;;
    --out-dir)
      [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"
      OUT_DIR="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ "$READY_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--ready-timeout must be a whole number"
[[ "$SUITE_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--suite-timeout must be a whole number"

if [[ -n "$TARGET" ]]; then
  case "$TARGET" in
    local|ci) : ;;
    *) die_misuse "--target must be local or ci; this gate destroys volumes and will not point \
at '${TARGET}'" ;;
  esac
fi

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

if [[ ${#COMPOSE_FILES[@]} -eq 0 ]]; then
  COMPOSE_FILES=("${DEFAULT_COMPOSE[@]}")
fi
if [[ -z "$PROJECT" ]]; then
  PROJECT="docagent-it-$$-$(date -u +%s)"
fi
if [[ "$PROJECT" == "docagent" ]]; then
  die_misuse "refusing to use the shared project name 'docagent': this gate destroys volumes"
fi

COMPOSE_ARGS=()
for file in "${COMPOSE_FILES[@]}"; do
  COMPOSE_ARGS+=(-f "$file")
done

log "${SCRIPT_NAME}: preflight (read-only; nothing is started yet)"

# ---------------------------------------------------------------- preflight: tools
for tool in docker timeout curl; do
  if command -v "$tool" >/dev/null 2>&1; then
    record "tool[${tool}]" pass "found on PATH"
  else
    record "tool[${tool}]" prereq "install ${tool}; it is required to run or bound this gate"
  fi
done

if command -v docker >/dev/null 2>&1; then
  if docker compose version >/dev/null 2>&1; then
    record "tool[docker-compose-plugin]" pass "docker compose responds"
  else
    record "tool[docker-compose-plugin]" prereq \
      "the docker compose plugin is absent; install docker-compose-plugin"
  fi
  if docker info >/dev/null 2>&1; then
    record "docker-daemon" pass "the daemon answers"
  else
    record "docker-daemon" unavailable \
      "the docker daemon does not answer; an ephemeral stack cannot be created"
  fi
fi

if [[ -z "$PYTHON_BIN" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
fi
if [[ -x "$PYTHON_BIN" ]] && "$PYTHON_BIN" -c 'import pytest' >/dev/null 2>&1; then
  record "tool[python+pytest]" pass "${PYTHON_BIN}"
  JSON_PY="$PYTHON_BIN"
else
  record "tool[python+pytest]" prereq \
    "${PYTHON_BIN} is missing or has no pytest; create it with: uv sync --all-extras. The \
system python3 is not a substitute (3.14, no pytest, no pydantic)"
fi

# ---------------------------------------------------------------- preflight: stack definition
for file in "${COMPOSE_FILES[@]}"; do
  if [[ -f "$file" ]]; then
    record "compose-file[${file}]" pass "present"
  elif [[ "$file" == "infra/compose/compose.it.yaml" ]]; then
    record "compose-file[${file}]" prereq \
      "no ephemeral overlay: the base stack publishes host ports 80 and 443, which the dev and \
prod projects own, so an integration run needs an overlay that remaps every published port and \
binds no host volume. Add it, or pass --compose-file"
  else
    record "compose-file[${file}]" prereq "missing; pass --compose-file or add the overlay"
  fi
done

missing_env=()
for unit in "${ENV_UNITS[@]}"; do
  [[ -f "infra/env/${unit}.env" ]] || missing_env+=("infra/env/${unit}.env")
done
if [[ ${#missing_env[@]} -eq 0 ]]; then
  record "env-files" pass "${#ENV_UNITS[@]} unit env file(s) present (contents never read)"
else
  record "env-files" prereq \
    "${#missing_env[@]} env file(s) absent, so compose interpolation would fail: \
${missing_env[*]}. Create them from infra/env/*.env.example via scripts/bootstrap-local.sh"
fi

# ---------------------------------------------------------------- preflight: service under test
# An integration test needs something to integrate with. Name the component and the endpoint so
# the message is actionable instead of a vague "environment not ready".
units_missing=()
[[ -f "services/api/pyproject.toml" ]] || units_missing+=("services/api (no distribution)")
[[ -f "services/worker-ocr/pyproject.toml" ]] || \
  units_missing+=("services/worker-ocr (no distribution)")
if [[ ${#units_missing[@]} -eq 0 ]]; then
  record "service-under-test" pass "the api and worker-ocr distributions exist"
else
  record "service-under-test" unavailable \
    "nothing to integrate against: ${units_missing[*]}. The run would have waited on GET \
/readyz (readiness) and GET /healthz (liveness) of service 'api' in project ${PROJECT}, and on \
postgres, redis, rabbitmq and versitygw becoming healthy"
fi

if [[ -n "$API_BASE_URL" ]]; then
  case "$API_BASE_URL" in
    https://*|http://127.0.0.1*|http://localhost*)
      record "api-base-url" pass "set (value withheld; loopback or TLS)" ;;
    *)
      record "api-base-url" prereq \
        "must be https, or http on loopback only; plain http to a remote host is refused" ;;
  esac
else
  record "api-base-url" skip \
    "no base URL given: readiness is probed inside the compose network instead. The \
integration overlay publishes no host port - only edge-auth may publish one - so there is no \
URL to guess. Pass --api-base-url only for an externally hosted target"
fi

# ---------------------------------------------------------------- preflight: the suites
mapfile -t PACKAGES < <(
  find . -maxdepth 3 -name pyproject.toml \
    -not -path './.*' -not -path '*/node_modules/*' -not -path '*/.venv/*' \
    -printf '%h\n' | sed 's|^\./||' | sort -u
)
mapfile -t SUITE_DIRS < <(
  find . -maxdepth 5 -type d -name integration \
    -not -path './.*' -not -path '*/node_modules/*' -not -path '*/.venv/*' | sort
)
if [[ ${#SUITE_DIRS[@]} -gt 0 ]]; then
  record "suite[integration]" pass "${#SUITE_DIRS[@]} directory(ies): ${SUITE_DIRS[*]}"
else
  record "suite[integration]" prereq \
    "no tests/integration directory and no 'integration' marker declared in any \
pyproject.toml; an integration gate with no suite cannot pass"
fi

PREFLIGHT_CODE="$(decide_exit)"
if [[ "$PREFLIGHT_CODE" != "0" ]]; then
  log "${SCRIPT_NAME}: preflight did not clear - no stack was created, nothing to tear down"
  finish
fi

# ---------------------------------------------------------------- confirmation
if [[ "$CONFIRMED" != true || -z "$TARGET" ]]; then
  log "${SCRIPT_NAME}: PLAN (nothing has been changed)"
  log "  project        ${PROJECT}  (created, then destroyed with its volumes)"
  log "  compose files  ${COMPOSE_FILES[*]}"
  log "  packages       ${PACKAGES[*]}"
  log "  marker         -m integration"
  log "  teardown       docker compose -p ${PROJECT} down --remove-orphans --volumes"
  die_misuse "pass --yes and --target local|ci to execute this plan"
fi

SCRATCH="$(mktemp -d)"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  ARTIFACT_DIR="$(cd "$OUT_DIR" && pwd)"
else
  ARTIFACT_DIR="$SCRATCH"
fi

# Armed before `up`, so an interrupt between up and the first test still tears the stack down.
trap 'cleanup' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------------------------------------------------------------- bring the stack up
log "${SCRIPT_NAME}: starting ephemeral project ${PROJECT} (target ${TARGET})"
STACK_STARTED=true
if ! compose up --detach --wait --wait-timeout "$READY_TIMEOUT" >&2; then
  mapfile -t unhealthy < <(compose ps --format '{{.Service}} {{.Health}}' 2>/dev/null | sort)
  record "stack-up[${PROJECT}]" unavailable \
    "services did not become healthy within ${READY_TIMEOUT}s: ${unhealthy[*]-unknown}"
  finish
fi
record "stack-up[${PROJECT}]" pass "every service reported healthy within ${READY_TIMEOUT}s"

# ---------------------------------------------------------------- readiness proof
# `--wait` trusts the container healthcheck; this proves the API itself answers readiness.
#
# Probed from INSIDE the compose network, never over a host port. The integration overlay
# publishes nothing: compose CONCATENATES `ports:`, so an overlay can never withdraw a
# published port, and the hardening baseline allows a published port on `edge-auth` alone.
# A host URL would therefore have to come from relaxing that rule, which is not a trade we
# make for test convenience. `--api-base-url` stays supported for an externally hosted
# target, and is used when given.
if [[ -n "$API_BASE_URL" ]]; then
  readiness_probe=(curl --fail --silent --show-error --max-time 15
                   --output /dev/null "${API_BASE_URL%/}/readyz")
  readiness_where="\$API_BASE_URL/readyz"
else
  readiness_probe=(docker compose -p "$PROJECT" "${COMPOSE_ARGS[@]}" exec -T api
                   python -c
                   'import urllib.request,sys; sys.exit(0 if urllib.request.urlopen("http://127.0.0.1:8000/readyz",timeout=10).status==200 else 1)')
  readiness_where="compose exec api -> http://127.0.0.1:8000/readyz"
fi

if "${readiness_probe[@]}"; then
  record "readiness[/readyz]" pass "the API reports ready (${readiness_where})"
else
  record "readiness[/readyz]" unavailable \
    "${readiness_where} did not return success; the suites have nothing to drive"
  finish
fi

# ---------------------------------------------------------------- the suites
# One package per invocation: services/shared and services/worker-agent each ship a
# tests/conftest.py, and a single root-level run lets one shadow the other.
export PYTEST_ADDOPTS=''
for pkg in "${PACKAGES[@]}"; do
  slug="${pkg//\//-}"
  junit="${ARTIFACT_DIR}/junit-integration-${slug}.xml"
  out="${ARTIFACT_DIR}/pytest-integration-${slug}.out"
  # `cmd || rc=$?`, never `if ! cmd; then rc=$?`: inside the then-branch of a negation $? is the
  # negated status, i.e. 0, which would report every failed suite as a clean run.
  rc=0
  (cd "$pkg" && timeout "$SUITE_TIMEOUT" "$PYTHON_BIN" -m pytest \
    -m integration --strict-markers --strict-config \
    -o "cache_dir=${SCRATCH}/cache-${slug}" "--junit-xml=${junit}") >"$out" 2>&1 || rc=$?
  tail -n 15 "$out" >&2

  if [[ "$rc" -eq 124 ]]; then
    record "integration[${pkg}]" fail "exceeded the ${SUITE_TIMEOUT}s budget and was killed"
    continue
  fi
  if [[ ! -f "$junit" ]]; then
    record "integration[${pkg}]" fail "pytest exited ${rc} without a junit report; see ${out}"
    continue
  fi
  counts="$("$PYTHON_BIN" - "$junit" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
totals = [0, 0, 0]
for suite in suites:
    for index, key in enumerate(("tests", "failures", "errors")):
        totals[index] += int(suite.get(key) or 0)
print(" ".join(str(value) for value in totals))
PY
)"
  read -r p_tests p_failed p_errors <<<"$counts"
  TOTAL_TESTS=$((TOTAL_TESTS + p_tests))
  if [[ "$p_failed" -gt 0 || "$p_errors" -gt 0 ]]; then
    record "integration[${pkg}]" fail "${p_failed} failed, ${p_errors} error(s); see ${out}"
  elif [[ "$rc" -ne 0 && "$p_tests" -gt 0 ]]; then
    record "integration[${pkg}]" fail "junit is clean but pytest exited ${rc}; see ${out}"
  else
    record "integration[${pkg}]" pass "${p_tests} integration test(s) passed"
  fi
done

# Zero integration tests across every package is a failed gate, exactly as in test-unit.sh:
# an empty suite run against a live stack proves nothing at all.
if [[ "$TOTAL_TESTS" -eq 0 ]]; then
  record "integration-coverage" fail \
    "0 integration tests ran against the stack - a green check over zero tests is forbidden"
fi

if [[ "$FAILURES" -eq 0 ]]; then
  TESTS_PASSED=true
fi

finish
