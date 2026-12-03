#!/usr/bin/env bash
# Drive the end-to-end user journey upload -> OCR -> run -> review -> export against a running
# DocAgent. MUTATES the target: it creates a document, a run, a review decision and an export,
# then requests erasure of what it created. Synthetic corpus only, never a tenant document.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
CONFIRMED=false
LIST_ONLY=false
TARGET=""
API_BASE_URL="${DOCAGENT_E2E_API_BASE_URL:-}"
TENANT_ID="${DOCAGENT_E2E_TENANT_ID:-}"
CORPUS_DIR="evaluation/datasets/synthetic"
STEP_TIMEOUT=120
JOURNEY_TIMEOUT=1800
OUT_DIR=""

CONTRACT_GLOB="packages/contracts/openapi"
PROVENANCE_KEY="corpus-origin"
PROVENANCE_VALUE="synthetic"

# The journey, in order. Each entry is: id | call | terminal condition | assertion.
# This table is the contract: it is what the script drives once the API exists, and what a
# reviewer checks the implementation against. Routes come from services/api/README.md.
JOURNEY=(
  "upload-session|POST /api/v1/documents/uploads|an upload_id and an object ref are returned|\
the caller needs the editor role; a reader is refused 403 and the tenant filter is applied \
before the session is created"
  "upload-complete|POST /api/v1/documents/uploads/{upload_id}/complete|a document_id and a \
validation report are returned|antivirus verdict present; unknown sensitivity is treated as \
Sensitive; an unavailable scanner leaves the document in quarantine and the journey stops here"
  "ocr-wait|GET /api/v1/documents/{document_id}|OCR status reaches a terminal state within the \
step budget|a Document IR exists with per-page confidence and the needs_review share; no page \
text is ever written to a log or to this script's output"
  "run-create|POST /api/v1/runs|a run_id and an execution plan are returned|the POST carries an \
Idempotency-Key; the plan grants no permission, selects no tool outside the allowlist, and \
preserves every human review that policy imposes"
  "run-stream|GET /api/v1/runs/{run_id}/events|the stream reaches a completion event|progress \
events carry identifiers, step states and timings only - no document content, no prompt, no \
model response"
  "findings-read|GET /api/v1/runs/{run_id}/findings|findings are returned with their Evidence \
Pack|every finding cites a page and a block; a finding without evidence fails the journey"
  "review-decision|POST /api/v1/suggestions/{id}/decision|the decision is audited and a new \
document version exists|the reviewer role is required; the decision is refused when the \
mandatory review was not performed; the audit entry carries run_id and correlation_id"
  "export-create|POST /api/v1/exports|an artifact ref and a short-lived link are returned|the \
export is refused before the required validation; the link is user-bound, revocable, and \
returns 403 for a different user of the same tenant"
  "audit-trail|GET /api/v1/runs/{run_id}|every step above appears in the audit trail|each entry \
carries tenant_id, user_id, job_id, run_id and correlation_id, and no personal data"
  "self-cleanup|DELETE /api/v1/documents/{document_id}|an erasure job_id is returned and access \
is blocked immediately|the journey leaves nothing behind; the per-store erasure proof is \
asserted by scripts/erasure-e2e-test.sh, which this script does not duplicate"
)

usage() {
  cat <<'TXT'
test-e2e.sh - drive the upload -> OCR -> run -> review -> export journey end to end

Usage:
  scripts/test-e2e.sh --yes --target local|ci|staging [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --list-journey         Print the journey steps and their assertions, then exit 0.
                         Touches nothing and needs no environment.
  --yes                  Confirm that the target may be written to. This journey creates a
                         document, a run, a review decision and an export.
  --target NAME          Named environment: local, ci or staging. No default. A production
                         target is refused outright: a journey test writes real objects.
  --api-base-url URL     Base URL. Default: $DOCAGENT_E2E_API_BASE_URL. HTTPS, or http on
                         loopback only. TLS verification is never disabled.
  --tenant-id ID         Tenant the journey runs as. Default: $DOCAGENT_E2E_TENANT_ID.
  --corpus DIR           Synthetic corpus (default: evaluation/datasets/synthetic). The
                         directory must declare `corpus-origin: synthetic` in a provenance file;
                         any other origin is refused before a single byte is uploaded.
  --step-timeout SECS    Per-step budget (default: 120).
  --journey-timeout SECS Whole-journey budget (default: 1800).
  --out-dir DIR          Keep the per-step results in DIR.
  --repo-root DIR        Repository root (default: the parent of scripts/).

Credentials
  Read from the environment by NAME only, never passed on the command line and never printed:
    DOCAGENT_E2E_EDITOR_TOKEN     drives upload, run creation and export
    DOCAGENT_E2E_REVIEWER_TOKEN   drives the review decision
    DOCAGENT_E2E_READER_TOKEN     used only to prove a role is refused
  Three identities, not one: the journey includes human review, and a single all-powerful token
  would make the review assertion vacuous.

What this journey does NOT cover, on purpose
  Cross-tenant access      scripts/tenant-leak-test.sh
  Personal data in logs    scripts/log-leak-test.sh
  Proof of erasure         scripts/erasure-e2e-test.sh
  Those three are release gates in their own right. This script asserts the happy path and the
  role refusals inside one tenant, and cleans up after itself.

Exit codes
  0  every journey step ran and passed
  1  a step failed, or an assertion was violated
  2  misuse, or a prerequisite is missing (no corpus, no provenance, no contract, no token)
  3  the environment is unavailable (no API, no OCR worker, nothing answered)

Precedence: 1 outranks 3, and 3 outranks 2. This script never exits 0 because it could not run,
and it never reports a step as passed that it did not execute.

Today, in this repository
  There is no API, no OCR worker, no agent worker runtime, no store and no committed OpenAPI
  document, so no step can run. Preflight names each missing component and exits 3. Use
  --list-journey to read the contract this file will enforce once P0 lands.

Privacy: the script prints step ids, HTTP status codes, document_id / run_id / correlation_id,
durations and counts. It never prints a filename, a document, an excerpt, a prompt, a model
response, a token or an email - not even for a synthetic corpus, because the rule must hold
where it is tested.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ=0
ENV_UNAVAILABLE=0
BLOCKED=0

SCRATCH=""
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
    # A step that never started. Counted separately so it can never be mistaken for a pass and
    # never inflates the unavailable count that decides the exit code.
    blocked) BLOCKED=$((BLOCKED + 1)); log "  BLOCKED  ${id}: ${detail}" ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

decide_exit() {
  if [[ "$FAILURES" -gt 0 ]]; then printf '1'; return 0; fi
  if [[ "$ENV_UNAVAILABLE" -gt 0 ]]; then printf '3'; return 0; fi
  if [[ "$PREREQ" -gt 0 ]]; then printf '2'; return 0; fi
  # A blocked step with no other cause recorded would mean the script lost track of its own
  # journey. Report the environment as unavailable rather than return a green tick.
  if [[ "$BLOCKED" -gt 0 ]]; then printf '3'; return 0; fi
  printf '0'
}

cleanup() {
  if [[ -n "$SCRATCH" && -d "$SCRATCH" ]]; then
    rm -rf "$SCRATCH"
  fi
}
trap 'cleanup' EXIT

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
  export _PREREQ="$PREREQ" _UNAVAILABLE="$ENV_UNAVAILABLE" _BLOCKED="$BLOCKED"
  export _STEPS="${#JOURNEY[@]}"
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
    "steps_blocked": int(os.environ["_BLOCKED"]),
    "journey_steps": int(os.environ["_STEPS"]),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

finish() {
  local code
  code="$(decide_exit)"
  if [[ "$JSON_OUTPUT" == true ]]; then
    emit_json "$code"
  fi
  case "$code" in
    0) log "${SCRIPT_NAME}: the full journey ran and passed (${#JOURNEY[@]} step(s))" ;;
    1) log "${SCRIPT_NAME}: ${FAILURES} journey assertion(s) FAILED" ;;
    2) log "${SCRIPT_NAME}: ${PREREQ} prerequisite(s) missing - the journey did NOT run" ;;
    3) log "${SCRIPT_NAME}: the environment is unavailable - the journey did NOT run. \
${BLOCKED} step(s) blocked. This is not a pass." ;;
    *) : ;;
  esac
  exit "$code"
}

print_journey() {
  local entry id call terminal assertion
  printf '%s\n' "Journey: upload -> OCR -> run -> review -> export"
  printf '%s\n' "${#JOURNEY[@]} steps, in order. Each step must satisfy its assertion."
  printf '\n'
  for entry in "${JOURNEY[@]}"; do
    IFS='|' read -r id call terminal assertion <<<"$entry"
    printf '%s\n' "$id"
    printf '  call      %s\n' "$call"
    printf '  until     %s\n' "$terminal"
    printf '  assert    %s\n' "$assertion"
    printf '\n'
  done
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --list-journey) LIST_ONLY=true; shift ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --target)
      [[ $# -ge 2 ]] || die_misuse "--target needs a name"
      TARGET="$2"; shift 2 ;;
    --api-base-url)
      [[ $# -ge 2 ]] || die_misuse "--api-base-url needs a URL"
      API_BASE_URL="$2"; shift 2 ;;
    --tenant-id)
      [[ $# -ge 2 ]] || die_misuse "--tenant-id needs an id"
      TENANT_ID="$2"; shift 2 ;;
    --corpus)
      [[ $# -ge 2 ]] || die_misuse "--corpus needs a directory"
      CORPUS_DIR="$2"; shift 2 ;;
    --step-timeout)
      [[ $# -ge 2 ]] || die_misuse "--step-timeout needs seconds"
      STEP_TIMEOUT="$2"; shift 2 ;;
    --journey-timeout)
      [[ $# -ge 2 ]] || die_misuse "--journey-timeout needs seconds"
      JOURNEY_TIMEOUT="$2"; shift 2 ;;
    --out-dir)
      [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"
      OUT_DIR="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ "$LIST_ONLY" == true ]]; then
  print_journey
  exit 0
fi

[[ "$STEP_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--step-timeout must be a whole number"
[[ "$JOURNEY_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--journey-timeout must be a whole number"

if [[ -n "$TARGET" ]]; then
  case "$TARGET" in
    local|ci|staging) : ;;
    *) die_misuse "--target must be local, ci or staging; this journey writes documents, runs \
and exports and will not point at '${TARGET}'" ;;
  esac
fi

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

command -v timeout >/dev/null 2>&1 || die_misuse \
  "coreutils 'timeout' is required so every step has a wall-clock budget"
command -v curl >/dev/null 2>&1 || die_misuse "curl is required to drive the journey"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  JSON_PY="${REPO_ROOT}/.venv/bin/python"
elif ! command -v python3 >/dev/null 2>&1; then
  die_misuse "no interpreter for response parsing: neither .venv/bin/python nor python3"
fi

SCRATCH="$(mktemp -d)"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
fi

log "${SCRIPT_NAME}: preflight (read-only; nothing is uploaded yet)"

# ------------------------------------------------------------- preflight: the units under test
# Name each deployment unit the journey needs, so the message says which thing to build next
# rather than "environment not ready".
missing_units=()
[[ -f "services/api/pyproject.toml" ]] || missing_units+=("api")
[[ -f "services/worker-ocr/pyproject.toml" ]] || missing_units+=("worker-ocr")
[[ -f "services/worker-agent/pyproject.toml" ]] || missing_units+=("worker-agent")
if [[ ${#missing_units[@]} -eq 0 ]]; then
  record "units" pass "api, worker-ocr and worker-agent distributions exist"
else
  record "units" unavailable \
    "deployment unit(s) with no runnable distribution: ${missing_units[*]}. The journey needs \
api (routes), worker-ocr (OCR + Document IR) and worker-agent (the run), plus postgres, redis, \
rabbitmq and an object store"
fi

if compgen -G "${CONTRACT_GLOB}*" >/dev/null; then
  record "contract" pass "an OpenAPI document exists under packages/contracts"
else
  record "contract" prereq \
    "no ${CONTRACT_GLOB}* document: the routes this journey drives are specified in \
services/api/README.md but not yet frozen in packages/contracts, so no response could be \
validated against the contract"
fi

if [[ -n "$API_BASE_URL" ]]; then
  case "$API_BASE_URL" in
    https://*|http://127.0.0.1*|http://localhost*)
      record "api-base-url" pass "set (value withheld; HTTPS or loopback)" ;;
    *)
      record "api-base-url" prereq \
        "must be HTTPS, or http on loopback only. TLS verification is never disabled, and a \
journey that writes documents does not run over plain http to a remote host" ;;
  esac
  readiness_rc=0
  curl --fail --silent --show-error --max-time "$STEP_TIMEOUT" \
    --output /dev/null "${API_BASE_URL%/}/readyz" || readiness_rc=$?
  if [[ "$readiness_rc" -eq 0 ]]; then
    record "readiness[/readyz]" pass "the API reports ready"
  else
    record "readiness[/readyz]" unavailable \
      "GET \$API_BASE_URL/readyz failed (curl exit ${readiness_rc}); there is nothing to drive"
  fi
else
  record "api-base-url" unavailable \
    "no base URL: set DOCAGENT_E2E_API_BASE_URL or pass --api-base-url. The journey would have \
probed GET /readyz, then driven ${#JOURNEY[@]} steps from POST /api/v1/documents/uploads to \
POST /api/v1/exports"
fi

if [[ -n "$TENANT_ID" ]]; then
  record "tenant" pass "tenant id supplied (identifier only)"
else
  record "tenant" prereq \
    "no tenant: set DOCAGENT_E2E_TENANT_ID or pass --tenant-id. Every call must carry a \
tenant_id, so the journey cannot be driven without one"
fi

# Three identities, by NAME only - no value is ever read into a variable that could be printed.
missing_tokens=()
for token_name in DOCAGENT_E2E_EDITOR_TOKEN DOCAGENT_E2E_REVIEWER_TOKEN \
                  DOCAGENT_E2E_READER_TOKEN; do
  [[ -n "${!token_name:-}" ]] || missing_tokens+=("$token_name")
done
if [[ ${#missing_tokens[@]} -eq 0 ]]; then
  record "identities" pass "3 role credentials present in the environment (names only)"
else
  record "identities" prereq \
    "credential(s) absent from the environment: ${missing_tokens[*]}. The journey needs three \
distinct roles: one token for all of them would make the review and refusal assertions vacuous"
fi

# ------------------------------------------------------------- preflight: the corpus
# Corpus rule: synthetic or genuinely anonymized documents only. Provenance is checked before
# anything is uploaded, and an undeclared corpus is refused rather than assumed safe.
if [[ ! -d "$CORPUS_DIR" ]]; then
  record "corpus" prereq \
    "${CORPUS_DIR} does not exist. Build the synthetic corpus first \
(evaluation/datasets/README.md); no client document may be used here under any circumstance"
else
  mapfile -t provenance_files < <(
    find "$CORPUS_DIR" -maxdepth 1 -type f \
      \( -iname 'PROVENANCE*' -o -iname 'MANIFEST*' -o -iname 'README*' \) | sort
  )
  declared=false
  for pfile in "${provenance_files[@]+"${provenance_files[@]}"}"; do
    if grep -qE "^[[:space:]]*${PROVENANCE_KEY}:[[:space:]]*${PROVENANCE_VALUE}" "$pfile"; then
      declared=true
      break
    fi
  done
  doc_count="$(find "$CORPUS_DIR" -type f -not -iname 'PROVENANCE*' -not -iname 'MANIFEST*' \
    -not -iname 'README*' | wc -l)"
  if [[ "$declared" == true && "$doc_count" -gt 0 ]]; then
    # Count only. A corpus filename is still a filename, and filenames are not logged here.
    record "corpus" pass "${doc_count} document(s), origin declared ${PROVENANCE_VALUE}"
  elif [[ "$declared" != true ]]; then
    record "corpus" prereq \
      "${CORPUS_DIR} does not declare '${PROVENANCE_KEY}: ${PROVENANCE_VALUE}' in a PROVENANCE, \
MANIFEST or README file. An undeclared corpus is refused: fail closed, never assume synthetic"
  else
    record "corpus" prereq "${CORPUS_DIR} declares its origin but holds no document"
  fi
fi

# ------------------------------------------------------------- verdict before any mutation
PREFLIGHT_CODE="$(decide_exit)"
if [[ "$PREFLIGHT_CODE" != "0" ]]; then
  log "${SCRIPT_NAME}: preflight did not clear - nothing was uploaded, created or exported"
  log "${SCRIPT_NAME}: the ${#JOURNEY[@]} step(s) below are the contract this script drives"
  while IFS='|' read -r step_id step_call step_until step_assert; do
    record "step[${step_id}]" blocked "${step_call} - until ${step_until} - assert ${step_assert}"
  done < <(printf '%s\n' "${JOURNEY[@]}")
  finish
fi

# ------------------------------------------------------------- confirmation
if [[ "$CONFIRMED" != true || -z "$TARGET" ]]; then
  log "${SCRIPT_NAME}: PLAN (nothing has been changed)"
  log "  target        ${TARGET:-<none>}"
  log "  tenant        ${TENANT_ID}"
  log "  corpus        ${CORPUS_DIR} (synthetic, declared)"
  log "  steps         ${#JOURNEY[@]}: see --list-journey"
  log "  cleanup       DELETE /api/v1/documents/{document_id} for everything it created"
  die_misuse "pass --yes and --target local|ci|staging to execute this plan"
fi

# ------------------------------------------------------------- the journey
# Reached only when every unit, the contract, the corpus, the tenant and the three identities
# are present. Each step is implemented by a function named run_step_<id with _ for ->, which
# returns non-zero on a failed assertion. A missing implementation is a failure, never a skip.
log "${SCRIPT_NAME}: driving ${#JOURNEY[@]} step(s) against target ${TARGET}"

JOURNEY_DEADLINE=$(( $(date -u +%s) + JOURNEY_TIMEOUT ))

for entry in "${JOURNEY[@]}"; do
  IFS='|' read -r step_id step_call step_until step_assert <<<"$entry"
  if [[ "$(date -u +%s)" -ge "$JOURNEY_DEADLINE" ]]; then
    record "step[${step_id}]" fail "the ${JOURNEY_TIMEOUT}s journey budget was exhausted"
    continue
  fi
  handler="run_step_${step_id//-/_}"
  if ! declare -F "$handler" >/dev/null; then
    # P0 lands the handlers one at a time. Until a handler exists its step is a failure of this
    # gate, not a silent omission: the journey is green only when every step really ran.
    record "step[${step_id}]" fail \
      "no handler ${handler} is implemented yet, so the step was not executed. Contract: \
${step_call} - until ${step_until} - assert ${step_assert}"
    continue
  fi
  # The handler runs in this shell, not under `timeout`: steps hand document_id and run_id to
  # one another, and a subshell could not pass them back. Each handler therefore bounds its own
  # I/O with curl --max-time "$STEP_TIMEOUT"; the journey deadline above is the outer bound.
  step_rc=0
  "$handler" "$STEP_TIMEOUT" || step_rc=$?
  if [[ "$step_rc" -eq 0 ]]; then
    record "step[${step_id}]" pass "${step_call}"
  elif [[ "$step_rc" -eq 124 ]]; then
    record "step[${step_id}]" fail "exceeded the ${STEP_TIMEOUT}s step budget"
  else
    record "step[${step_id}]" fail "${step_call} failed its assertion (exit ${step_rc})"
  fi
done

finish
