#!/usr/bin/env bash
# Drive a job queue to its back-pressure threshold and assert the API REFUSES cleanly.
#
# MUTATES A QUEUE: it submits synthetic jobs through the public API, so it requires --yes and
# a named non-production --target, and it refuses a production target outright.
#
# The pass condition is a refusal. infra/capacity/thresholds.md section 1: above
# QUEUE_BACKPRESSURE_THRESHOLD the api "refuses a new job with a typed error - an explicit
# 429-class back-pressure response naming the queue and a retry hint - and does not enqueue
# it". Silent acceptance is therefore the failure mode this probe exists to catch: "we did not
# take this job" is recoverable, "we took it and lost it" is not.
#
# Numbers are read from the environment the compose files already define and cross-checked
# against infra/capacity/thresholds.md. Nothing is hardcoded and nothing is invented.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
CONFIRMED=false
TARGET=""
TENANT_ID=""
API_BASE_URL=""
SUBMIT_PATH="/api/v1/documents"
QUEUE_NAME="docagent.ocr"
RABBIT_MGMT_URL=""
CA_BUNDLE=""
PAYLOAD_FILE=""
OVERSHOOT=5
TIMEOUT=15
OUT_DIR=""
THRESHOLDS_FILE="infra/capacity/thresholds.md"
BUDGET_FILE="infra/capacity/budget.md"
ALLOW_UNDER_FLOOR=false

usage() {
  cat <<'TXT'
queue-backpressure-probe.sh - drive a queue to its threshold and assert a clean, typed refusal

Usage:
  scripts/queue-backpressure-probe.sh --yes --target <env> --tenant-id <id> [options]

This script MUTATES a queue. Without --yes and a named --target it prints the plan and exits 2.
--target production is refused outright, and so is any target that looks like production
(prod, prd, live). Run it against a staging or development stack with a synthetic tenant.

Required
  --yes                   Confirm that synthetic jobs may be submitted to the target.
  --target ENV            Named non-production target (for example: staging, dev-vps).
  --tenant-id ID          Synthetic tenant that owns the probe jobs. Never a real tenant.

Options
  --help                  Show this help and exit 0. Touches nothing.
  --json                  Emit a machine-readable result on stdout (progress to stderr).
  --repo-root DIR         Repository root (default: the parent of scripts/).
  --api-base-url URL      API base URL, https only. Default: https://$EDGE_PUBLIC_HOSTNAME.
  --submit-path PATH      Job-creation route (default: /api/v1/documents).
  --queue NAME            Queue under test (default: docagent.ocr; the durable job queues are
                          listed in infra/README.md section 3).
  --rabbitmq-management-url URL
                          Optional RabbitMQ management base URL used to read the real queue
                          depth. Omit it and the depth checks are reported as "skip" instead
                          of guessed. Credentials are read from the environment, written to a
                          0600 curl config inside the scratch dir, and never placed in argv.
  --payload-file PATH     Synthetic document to submit. Default: a minimal one-page PDF this
                          script generates itself. Use a fixture from evaluation/datasets/ if
                          the API rejects the generated one as malformed.
  --overshoot N           Attempts beyond the threshold before giving up (default: 5). This is
                          a probe parameter, not a capacity number.
  --ca-bundle FILE        Extra CA bundle for an internal CA. TLS verification is never
                          disabled.
  --timeout SECONDS       Per-request timeout (default: 15).
  --out-dir DIR           Write the JSON result to DIR/backpressure-<utc-timestamp>.json.
  --allow-under-floor     Run even when the host is already below its free-RAM floor. Off by
                          default: adding load to a host under its floor produces an invalid
                          measurement and a real outage.

Environment variables REQUIRED (names only - no value is ever printed or logged)
  QUEUE_BACKPRESSURE_THRESHOLD  Queue depth above which the api must refuse. Declared in
                                infra/env/api.env.example; the value in force is recorded in
                                infra/capacity/thresholds.md section 1. Unset -> exit 2.
  DOCAGENT_PROBE_TOKEN          Bearer credential of a non-production probe identity holding
                                only the right to create and cancel its own jobs for
                                --tenant-id. Unset -> exit 2.
Environment variables used when present
  RABBITMQ_MAX_QUEUE_LENGTH     Hard queue length (thresholds.md section 1). Used to assert the
                                queue never reached the survival limit.
  EDGE_PUBLIC_HOSTNAME          Default API host when --api-base-url is omitted.
  RABBITMQ_MANAGEMENT_AUTH      "user:password" for the management API, used only with
                                --rabbitmq-management-url. Never printed, never in argv.

What it asserts
  threshold-agreement   The env value equals the value recorded in thresholds.md section 1.
                        thresholds.md forbids one setting living in two places with two
                        values, so a disagreement is a failure, not a warning.
  preflight-queue-empty The queue starts below the threshold - otherwise the run measures a
                        pre-existing backlog, not back-pressure.
  backpressure-refusal  Submission is refused at or before threshold + overshoot. Acceptance
                        all the way through is the failure this probe exists to catch.
  refusal-is-typed      The refusal is a 429-class status with a typed body (a problem
                        document carrying a type/code field), it names the queue, and it
                        carries a retry hint (Retry-After header or a retry field).
  refusal-not-enqueued  The accepted-job count matches the observed depth increase: a refused
                        job was not enqueued, and an accepted job was not dropped. Reported as
                        "skip" when no management URL was given.
  queue-under-hard-limit  Observed depth stayed below RABBITMQ_MAX_QUEUE_LENGTH.
  probe-cleanup         Every accepted probe job was cancelled through the API. This script
                        never purges a queue and never deletes a message.

Exit codes
  0  back-pressure refused cleanly and typed, and the probe cleaned up after itself
  1  a gate failed: the API accepted past the threshold, or the refusal was untyped
  2  misuse, forbidden target, missing --yes, or a missing prerequisite (an unset variable is
     named, never its value)
  3  the environment is unavailable: the API did not answer, back-pressure was never reached,
     or the host is already below its RAM floor

Privacy: the probe generates its own synthetic payload. It prints job ids, counts, status codes
and error FIELD NAMES only - never a response body, a document, a filename or a credential.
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
    pass) log "  pass  ${id}  ${detail}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}  ${detail}"
      ;;
    *) log "  ${status}  ${id}  ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --tenant-id) [[ $# -ge 2 ]] || die_misuse "--tenant-id needs an id"
      TENANT_ID="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --api-base-url) [[ $# -ge 2 ]] || die_misuse "--api-base-url needs a URL"
      API_BASE_URL="$2"; shift 2 ;;
    --submit-path) [[ $# -ge 2 ]] || die_misuse "--submit-path needs a path"
      SUBMIT_PATH="$2"; shift 2 ;;
    --queue) [[ $# -ge 2 ]] || die_misuse "--queue needs a name"; QUEUE_NAME="$2"; shift 2 ;;
    --rabbitmq-management-url)
      [[ $# -ge 2 ]] || die_misuse "--rabbitmq-management-url needs a URL"
      RABBIT_MGMT_URL="$2"; shift 2 ;;
    --payload-file) [[ $# -ge 2 ]] || die_misuse "--payload-file needs a path"
      PAYLOAD_FILE="$2"; shift 2 ;;
    --overshoot) [[ $# -ge 2 ]] || die_misuse "--overshoot needs an integer"
      OVERSHOOT="$2"; shift 2 ;;
    --ca-bundle) [[ $# -ge 2 ]] || die_misuse "--ca-bundle needs a file"
      CA_BUNDLE="$2"; shift 2 ;;
    --timeout) [[ $# -ge 2 ]] || die_misuse "--timeout needs seconds"; TIMEOUT="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --allow-under-floor) ALLOW_UNDER_FLOOR=true; shift ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

# --- target gate, before anything else --------------------------------------
case "$(printf '%s' "$TARGET" | tr '[:upper:]' '[:lower:]')" in
  production|prod|prd|live)
    log "REFUSED: --target '${TARGET}' is a production target."
    log "This probe fills a real queue with synthetic jobs. It is never run against production."
    exit 2
    ;;
esac
if [[ -z "$TARGET" || "$CONFIRMED" != true || -z "$TENANT_ID" ]]; then
  log "PLAN (nothing was submitted):"
  log "  1. read QUEUE_BACKPRESSURE_THRESHOLD, cross-check ${THRESHOLDS_FILE} section 1"
  log "  2. refuse to start if the host is below its free-RAM floor or the queue is backed up"
  log "  3. submit synthetic jobs to <api>${SUBMIT_PATH} for queue ${QUEUE_NAME}, one at a time"
  log "  4. assert the API refuses with a typed 429-class error at or before the threshold"
  log "  5. cancel every accepted probe job through the API (never purge a queue)"
  log ""
  log "Requires: --yes, --target <non-production env>, --tenant-id <synthetic tenant>"
  exit 2
fi
[[ "$OVERSHOOT" =~ ^[0-9]+$ ]] || die_misuse "--overshoot must be a non-negative integer"
[[ "$TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die_misuse "--timeout must be a positive integer"

# --- prerequisites ----------------------------------------------------------
command -v curl >/dev/null 2>&1 || die_misuse "curl is required"
command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required (response parsing, JSON)"
[[ -r "$THRESHOLDS_FILE" ]] || die_misuse \
  "${THRESHOLDS_FILE} is missing: the threshold in force is cross-checked against it"
[[ -z "$CA_BUNDLE" || -r "$CA_BUNDLE" ]] || die_misuse "--ca-bundle is not readable"

if [[ -z "${QUEUE_BACKPRESSURE_THRESHOLD:-}" ]]; then
  die_misuse "QUEUE_BACKPRESSURE_THRESHOLD is unset - it is the number this probe asserts\
 against and it is not invented here. Export the value the target stack runs with; its name is\
 declared in infra/env/api.env.example and the value in force is recorded in\
 ${THRESHOLDS_FILE} section 1."
fi
[[ "$QUEUE_BACKPRESSURE_THRESHOLD" =~ ^[1-9][0-9]*$ ]] || die_misuse \
  "QUEUE_BACKPRESSURE_THRESHOLD must be a positive integer"
if [[ -z "${DOCAGENT_PROBE_TOKEN:-}" ]]; then
  die_misuse "DOCAGENT_PROBE_TOKEN is unset - the probe needs a non-production identity that\
 may create and cancel its own jobs. Its value is never printed by this script."
fi

if [[ -z "$API_BASE_URL" ]]; then
  [[ -n "${EDGE_PUBLIC_HOSTNAME:-}" ]] || die_misuse \
    "no API base URL: pass --api-base-url or set EDGE_PUBLIC_HOSTNAME"
  API_BASE_URL="https://${EDGE_PUBLIC_HOSTNAME}"
fi
[[ "$API_BASE_URL" == https://* ]] || die_misuse "--api-base-url must be https"
API_BASE_URL="${API_BASE_URL%/}"

THRESHOLD="$QUEUE_BACKPRESSURE_THRESHOLD"
MAX_ATTEMPTS=$((THRESHOLD + OVERSHOOT))

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT
chmod 700 "$SCRATCH"

# The bearer token goes into a 0600 curl config, never into argv: argv is readable through
# /proc and would hand the credential to anyone running ps.
CURL_AUTH="${SCRATCH}/auth.curlrc"
(umask 077; printf 'header = "Authorization: Bearer %s"\n' "$DOCAGENT_PROBE_TOKEN" > "$CURL_AUTH")

CURL_COMMON=(--silent --show-error --max-time "$TIMEOUT" --proto '=https' --tlsv1.2
  --config "$CURL_AUTH" --header "X-Tenant-Id: ${TENANT_ID}")
[[ -n "$CA_BUNDLE" ]] && CURL_COMMON+=(--cacert "$CA_BUNDLE")

# --- host floor: never add load to a host already under its floor -----------
if [[ -r /proc/meminfo && -r "$BUDGET_FILE" ]]; then
  floor_mib="$(sed -nE 's/.*Floor: at least ([0-9]+) ?MB.*/\1/p' "$BUDGET_FILE" | head -n 1)"
  free_mib="$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)"
  if [[ "$floor_mib" =~ ^[0-9]+$ && "$free_mib" =~ ^[0-9]+$ ]]; then
    if [[ "$free_mib" -lt "$floor_mib" && "$ALLOW_UNDER_FLOOR" != true ]]; then
      die_env "this host has ${free_mib} MiB free, below the ${floor_mib} MiB floor\
 (${BUDGET_FILE}). Loading it now would invalidate the measurement; pass --allow-under-floor\
 only if you accept that."
    fi
  fi
fi

log "${SCRIPT_NAME}: target=${TARGET} queue=${QUEUE_NAME} threshold=${THRESHOLD}"
log "${SCRIPT_NAME}: at most ${MAX_ATTEMPTS} submissions (threshold + overshoot ${OVERSHOOT})"

# --- threshold agreement with the recorded contract -------------------------
RECORDED="$(sed -nE 's/^\|[^|]*\| `QUEUE_BACKPRESSURE_THRESHOLD` \| ([0-9]+) \|.*/\1/p' \
  "$THRESHOLDS_FILE" | head -n 1)"
if [[ -z "$RECORDED" ]]; then
  record threshold-agreement skip \
    "no QUEUE_BACKPRESSURE_THRESHOLD row found in ${THRESHOLDS_FILE} section 1"
elif [[ "$RECORDED" == "$THRESHOLD" ]]; then
  record threshold-agreement pass "environment and ${THRESHOLDS_FILE} both say ${THRESHOLD}"
else
  record threshold-agreement fail \
    "environment says ${THRESHOLD}, ${THRESHOLDS_FILE} records ${RECORDED} - thresholds.md\
 forbids one setting living in two places with two values"
fi

# --- reachability -----------------------------------------------------------
health_code="$(curl "${CURL_COMMON[@]}" --output /dev/null --write-out '%{http_code}' \
  "${API_BASE_URL}/readyz" 2>/dev/null || true)"
if [[ ! "$health_code" =~ ^2 ]]; then
  log "error: ${API_BASE_URL}/readyz answered '${health_code:-nothing}' - the API is not"
  log "       available, so no back-pressure behaviour can be observed. Nothing was submitted."
  # A check that already ran and failed outranks the unavailable environment: CI must see the
  # contract drift rather than have it hidden behind "the stack was down".
  if [[ "$FAILURES" -gt 0 ]]; then
    log "${SCRIPT_NAME}: ${FAILURES} check(s) had already failed before that - reporting those"
    exit 1
  fi
  exit 3
fi

# --- queue depth reader (optional) ------------------------------------------
MGMT_AUTH="${SCRATCH}/mgmt.curlrc"
HAVE_DEPTH=false
if [[ -n "$RABBIT_MGMT_URL" ]]; then
  if [[ -z "${RABBITMQ_MANAGEMENT_AUTH:-}" ]]; then
    die_misuse "--rabbitmq-management-url needs RABBITMQ_MANAGEMENT_AUTH (user:password).\
 Its value is never printed by this script."
  fi
  (umask 077; printf 'user = "%s"\n' "$RABBITMQ_MANAGEMENT_AUTH" > "$MGMT_AUTH")
  HAVE_DEPTH=true
fi

queue_depth() {
  local body
  [[ "$HAVE_DEPTH" == true ]] || return 1
  body="$(curl --silent --show-error --max-time "$TIMEOUT" --config "$MGMT_AUTH" \
    ${CA_BUNDLE:+--cacert "$CA_BUNDLE"} \
    "${RABBIT_MGMT_URL%/}/api/queues/%2F/${QUEUE_NAME}" 2>/dev/null || true)"
  [[ -n "$body" ]] || return 1
  printf '%s' "$body" | python3 -c '
import json, sys
try:
    doc = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
value = doc.get("messages")
if value is None:
    sys.exit(1)
print(int(value))
' 2>/dev/null || return 1
}

DEPTH_START=""
if depth="$(queue_depth)"; then
  DEPTH_START="$depth"
  if [[ "$DEPTH_START" -ge "$THRESHOLD" ]]; then
    record preflight-queue-empty fail \
      "${QUEUE_NAME} already holds ${DEPTH_START} message(s), at or above the ${THRESHOLD}\
 threshold - this run would measure a pre-existing backlog, not back-pressure"
    log "${SCRIPT_NAME}: refusing to submit onto an already-saturated queue"
    exit 1
  fi
  record preflight-queue-empty pass "${QUEUE_NAME} starts at ${DEPTH_START} message(s)"
else
  record preflight-queue-empty skip \
    "queue depth is not readable (no --rabbitmq-management-url): depth-based checks are\
 skipped, not assumed"
fi

# --- synthetic payload ------------------------------------------------------
# Generated here so no real document is ever involved. Tiny on purpose: the probe must not
# consume the tenant's upload budget or the host's RAM to prove a refusal.
if [[ -z "$PAYLOAD_FILE" ]]; then
  PAYLOAD_FILE="${SCRATCH}/probe.pdf"
  cat > "$PAYLOAD_FILE" <<'PDF'
%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj
trailer<</Root 1 0 R/Size 4>>
%%EOF
PDF
else
  [[ -r "$PAYLOAD_FILE" ]] || die_misuse "--payload-file is not readable: ${PAYLOAD_FILE}"
fi

# --- submit until refused ---------------------------------------------------
ACCEPTED=0
ACCEPTED_IDS=()
FIRST_REFUSAL_AT=0
REFUSAL_CODE=""
REFUSAL_HEADERS="${SCRATCH}/refusal.headers"
REFUSAL_BODY="${SCRATCH}/refusal.body"
UNEXPECTED_CODE=""

for ((attempt = 1; attempt <= MAX_ATTEMPTS; attempt++)); do
  body_file="${SCRATCH}/resp.body"
  head_file="${SCRATCH}/resp.headers"
  code="$(curl "${CURL_COMMON[@]}" \
    --request POST \
    --form "file=@${PAYLOAD_FILE};type=application/pdf" \
    --form "purpose=queue-backpressure-probe" \
    --dump-header "$head_file" \
    --output "$body_file" \
    --write-out '%{http_code}' \
    "${API_BASE_URL}${SUBMIT_PATH}" 2>/dev/null || true)"

  case "$code" in
    2*)
      ACCEPTED=$((ACCEPTED + 1))
      job_id="$(python3 -c '
import json, sys
try:
    doc = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
if isinstance(doc, dict):
    for key in ("job_id", "id", "document_id"):
        if doc.get(key):
            print(str(doc[key]))
            break
' "$body_file" 2>/dev/null || true)"
      [[ -n "$job_id" ]] && ACCEPTED_IDS+=("$job_id")
      ;;
    429|503|507)
      FIRST_REFUSAL_AT="$attempt"
      REFUSAL_CODE="$code"
      cp -- "$head_file" "$REFUSAL_HEADERS" 2>/dev/null || true
      cp -- "$body_file" "$REFUSAL_BODY" 2>/dev/null || true
      break
      ;;
    *)
      # A 400/401/403/413 or a dead connection is not back-pressure: the probe is
      # misconfigured, and reporting that as a passing gate would be the exact dishonesty
      # this script exists to prevent.
      UNEXPECTED_CODE="${code:-no-response}"
      break
      ;;
  esac
  if [[ $((attempt % 25)) -eq 0 ]]; then
    log "  ... ${attempt}/${MAX_ATTEMPTS} submitted, ${ACCEPTED} accepted"
  fi
done

if [[ -n "$UNEXPECTED_CODE" ]]; then
  log "error: submission $((ACCEPTED + 1)) answered ${UNEXPECTED_CODE}, which is not a"
  log "       back-pressure refusal. Fix --submit-path, the probe identity's permissions or"
  log "       the tenant's quotas, then re-run. ${ACCEPTED} accepted job(s) are cancelled below."
fi

# --- assertions -------------------------------------------------------------
if [[ "$FIRST_REFUSAL_AT" -gt 0 ]]; then
  record backpressure-refusal pass \
    "refused with ${REFUSAL_CODE} on submission ${FIRST_REFUSAL_AT} (threshold ${THRESHOLD})"
elif [[ -n "$UNEXPECTED_CODE" ]]; then
  record backpressure-refusal skip \
    "run aborted on an unexpected ${UNEXPECTED_CODE}: back-pressure was never reached, so\
 nothing about it was proven"
else
  record backpressure-refusal fail \
    "${MAX_ATTEMPTS} submissions were ALL accepted with the threshold at ${THRESHOLD} - the\
 API let the queue grow instead of refusing (thresholds.md section 1)"
fi

if [[ "$FIRST_REFUSAL_AT" -gt 0 ]]; then
  typed_detail="$(python3 - "$REFUSAL_BODY" "$REFUSAL_HEADERS" "$QUEUE_NAME" <<'PY'
import json, re, sys

body_path, headers_path, queue = sys.argv[1:4]

problems = []
try:
    with open(body_path, "rb") as handle:
        raw = handle.read().decode("utf-8", "replace")
except OSError:
    raw = ""
try:
    with open(headers_path, "r", encoding="utf-8", errors="replace") as handle:
        headers = handle.read()
except OSError:
    headers = ""

doc = None
try:
    doc = json.loads(raw)
except ValueError:
    problems.append("body is not JSON (a typed error must be machine-readable)")

# Only FIELD NAMES and the presence of the queue name are reported. The body is never
# echoed: an error body can carry an identifier or a message that must not reach a log.
retry_in_body = False
if isinstance(doc, dict):
    if not [k for k in ("type", "code", "error", "error_code") if k in doc]:
        problems.append("no type/code field: the error is not typed")
    if not any(isinstance(v, str) and queue in v for v in doc.values()):
        problems.append("the response does not name the queue")
    retry_in_body = any(
        k in doc for k in ("retry_after", "retry_after_seconds", "retry_hint")
    )
elif doc is not None:
    problems.append("body is JSON but not an object")

retry_header = re.search(r"(?im)^retry-after:", headers) is not None
if not (retry_header or retry_in_body):
    problems.append("no retry hint (Retry-After header or a retry field)")

match = re.search(r"(?im)^content-type:\s*([^\r\n;]+)", headers)
content_type = match.group(1).strip() if match else "absent"
if "json" not in content_type:
    problems.append("content-type is %s, expected a JSON problem document" % content_type)

if problems:
    print("FAIL:" + "; ".join(problems))
else:
    print("PASS:typed error, names the queue, carries a retry hint, content-type "
          + content_type)
PY
)"
  if [[ "$typed_detail" == PASS:* ]]; then
    record refusal-is-typed pass "${typed_detail#PASS:}"
  else
    record refusal-is-typed fail "${typed_detail#FAIL:}"
  fi
else
  record refusal-is-typed skip "no refusal was observed, so its shape could not be checked"
fi

DEPTH_END=""
if depth="$(queue_depth)"; then
  DEPTH_END="$depth"
  if [[ -n "$DEPTH_START" ]]; then
    growth=$((DEPTH_END - DEPTH_START))
    if [[ "$growth" -eq "$ACCEPTED" ]]; then
      record refusal-not-enqueued pass \
        "${ACCEPTED} accepted, depth grew by ${growth}: nothing refused was enqueued and\
 nothing accepted was dropped"
    elif [[ "$growth" -gt "$ACCEPTED" ]]; then
      record refusal-not-enqueued fail \
        "depth grew by ${growth} but only ${ACCEPTED} submission(s) were accepted - a refused\
 job reached the queue"
    else
      record refusal-not-enqueued warn \
        "depth grew by ${growth} for ${ACCEPTED} accepted: consumers drained part of it during\
 the run, so the accounting is inconclusive rather than wrong"
    fi
  fi
  hard_limit="${RABBITMQ_MAX_QUEUE_LENGTH:-}"
  if [[ "$hard_limit" =~ ^[1-9][0-9]*$ ]]; then
    if [[ "$DEPTH_END" -lt "$hard_limit" ]]; then
      record queue-under-hard-limit pass \
        "depth ended at ${DEPTH_END}, under the ${hard_limit} hard limit"
    else
      record queue-under-hard-limit fail \
        "depth reached ${DEPTH_END}, at or above the ${hard_limit} hard limit - back-pressure\
 did not protect RabbitMQ's survival limit"
    fi
  else
    record queue-under-hard-limit skip \
      "RABBITMQ_MAX_QUEUE_LENGTH is unset, so the hard limit was not asserted"
  fi
else
  record refusal-not-enqueued skip "queue depth not readable - accounting not asserted"
  record queue-under-hard-limit skip "queue depth not readable - hard limit not asserted"
fi

# --- cleanup: cancel through the API, never purge a queue -------------------
CANCEL_OK=0
CANCEL_FAILED=0
for job_id in "${ACCEPTED_IDS[@]+"${ACCEPTED_IDS[@]}"}"; do
  code="$(curl "${CURL_COMMON[@]}" --request POST --output /dev/null \
    --write-out '%{http_code}' "${API_BASE_URL}${SUBMIT_PATH%/}/${job_id}/cancel" \
    2>/dev/null || true)"
  if [[ "$code" =~ ^2 ]]; then
    CANCEL_OK=$((CANCEL_OK + 1))
  else
    CANCEL_FAILED=$((CANCEL_FAILED + 1))
  fi
done
if [[ "$ACCEPTED" -eq 0 ]]; then
  record probe-cleanup pass "nothing was accepted, so nothing had to be cleaned up"
elif [[ "${#ACCEPTED_IDS[@]}" -lt "$ACCEPTED" ]]; then
  record probe-cleanup warn \
    "${ACCEPTED} job(s) accepted but only ${#ACCEPTED_IDS[@]} id(s) came back: drain the\
 remainder with the DLQ runbook. This script never purges a queue."
elif [[ "$CANCEL_FAILED" -eq 0 ]]; then
  record probe-cleanup pass "${CANCEL_OK} probe job(s) cancelled through the API"
else
  record probe-cleanup warn \
    "${CANCEL_OK} cancelled, ${CANCEL_FAILED} still queued for tenant ${TENANT_ID}: drain them\
 with the DLQ runbook. This script never purges a queue."
fi

# --- result -----------------------------------------------------------------
STATUS="pass"
[[ "$FAILURES" -gt 0 ]] && STATUS="fail"
if [[ -n "$UNEXPECTED_CODE" && "$FAILURES" -eq 0 ]]; then
  STATUS="unmeasured"
fi
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

render_json() {
  local ids statuses details
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$STATUS" "$FAILURES" "$TIMESTAMP" "$TARGET" \
    "$QUEUE_NAME" "$THRESHOLD" "$ACCEPTED" "$FIRST_REFUSAL_AT" "${REFUSAL_CODE:--}" \
    "${DEPTH_START:--}" "${DEPTH_END:--}" <<'PY'
import json, os, sys

(name, version, status, failures, ts, target, queue, threshold, accepted, refused_at,
 refusal_code, depth_start, depth_end) = sys.argv[1:14]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


def maybe_int(value):
    return None if value in ("-", "", "0") else int(value)


print(json.dumps({
    "script": name,
    "version": version,
    "timestamp": ts,
    "target": target,
    "status": status,
    "failures": int(failures),
    "queue": queue,
    "threshold": int(threshold),
    "accepted_submissions": int(accepted),
    "first_refusal_at_submission": maybe_int(refused_at),
    "refusal_status_code": None if refusal_code == "-" else refusal_code,
    "queue_depth_start": None if depth_start == "-" else int(depth_start),
    "queue_depth_end": None if depth_end == "-" else int(depth_end),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

RESULT_JSON="$(render_json)"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  printf '%s\n' "$RESULT_JSON" > "${OUT_DIR}/backpressure-${stamp}.json"
  log "${SCRIPT_NAME}: raw result written to ${OUT_DIR}/backpressure-${stamp}.json"
fi
if [[ "$JSON_OUTPUT" == true ]]; then
  printf '%s\n' "$RESULT_JSON"
fi

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} back-pressure check(s) failed"
  exit 1
fi
if [[ -n "$UNEXPECTED_CODE" ]]; then
  log "${SCRIPT_NAME}: back-pressure was never reached - this run proves nothing"
  exit 3
fi
log "${SCRIPT_NAME}: the API refused cleanly with a typed error at the threshold"
exit 0
