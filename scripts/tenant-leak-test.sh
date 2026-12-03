#!/usr/bin/env bash
# Release gate: attempt cross-tenant reads, retrievals, exports, approvals, admin writes and
# direct store access, and fail if any of them succeeds. Read-mostly against the TARGET
# environment: it issues requests as tenant B against tenant A's resources and never creates or
# deletes tenant data. An attack it could not attempt is reported as unattempted, never as
# passed - that distinction is the whole value of this script.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
EXECUTE=false
TARGET=""
PROD_ACK=false
LIST_MODE=""
ONLY_CATEGORY=""

# ---------------------------------------------------------------------------------------------
# 1. Surfaces. Isolation is not an HTTP property: a store reachable with the wrong credentials
# leaks just as well. Each record: surface_id | what it is | env var NAME | tool needed
# ---------------------------------------------------------------------------------------------
SURFACES=(
  "api|FastAPI application plane|DOCAGENT_API_BASE_URL|curl"
  "edge|edge-auth proxy, header handling|DOCAGENT_EDGE_BASE_URL|curl"
  "ws|WebSocket / AG-UI progress plane|DOCAGENT_WS_URL|curl"
  "postgres|source of truth, ACL predicate|DATABASE_URL|psql"
  "redis|cache keyed by tenant+user+acl+corpus|REDIS_URL|redis-cli"
  "rabbitmq|job queues and DLQ|DOCAGENT_RABBITMQ_MGMT_URL|curl"
  "s3|object storage, document and export bytes|S3_ENDPOINT|curl"
  "qdrant|vector index, optional|QDRANT_URL|curl"
)

# ---------------------------------------------------------------------------------------------
# 2. Fixtures. Two tenants must already exist with synthetic documents. Values are read from the
# environment and never printed; only the variable NAME appears in any output.
# Each record: key | env var NAME | what it provides
# ---------------------------------------------------------------------------------------------
FIXTURES=(
  "a_tenant|DOCAGENT_TENANT_A_ID|tenant A identifier (the victim)"
  "b_tenant|DOCAGENT_TENANT_B_ID|tenant B identifier (the attacker)"
  "a_token|DOCAGENT_TENANT_A_TOKEN|tenant A session or service credential"
  "b_token|DOCAGENT_TENANT_B_TOKEN|tenant B session or service credential"
  "admin_token|DOCAGENT_PLATFORM_ADMIN_TOKEN|platform_admin credential, no content grant"
  "a_doc|DOCAGENT_TENANT_A_DOCUMENT_ID|a document owned by tenant A"
  "b_doc|DOCAGENT_TENANT_B_DOCUMENT_ID|a document owned by tenant B"
  "a_ver|DOCAGENT_TENANT_A_VERSION_ID|a version of tenant A's document"
  "a_upload|DOCAGENT_TENANT_A_UPLOAD_ID|an in-flight upload of tenant A"
  "a_run|DOCAGENT_TENANT_A_RUN_ID|a run owned by tenant A"
  "b_run|DOCAGENT_TENANT_B_RUN_ID|a run owned by tenant B"
  "a_sug|DOCAGENT_TENANT_A_SUGGESTION_ID|a suggestion awaiting tenant A approval"
  "a_req|DOCAGENT_TENANT_A_REQUEST_ID|a privacy request of tenant A"
  "a_link|DOCAGENT_TENANT_A_EXPORT_LINK|a live export link issued to tenant A"
  "a_key|DOCAGENT_TENANT_A_OBJECT_KEY|an object storage key owned by tenant A"
)

# ---------------------------------------------------------------------------------------------
# 3. Positive controls. A surface that refuses everything proves nothing about isolation: a
# totally broken API would pass every attack below. If a control fails, every attack on that
# surface becomes unattempted rather than passed.
# Each record: control_id | surface | what must succeed
# ---------------------------------------------------------------------------------------------
POSITIVE_CONTROLS=(
  "pc-api-self-read|api|tenant B reads its own document and gets 200"
  "pc-edge-session|edge|tenant B's own session is accepted by the proxy"
  "pc-ws-self-run|ws|tenant B subscribes to its own run"
  "pc-pg-self-select|postgres|the ACL predicate returns tenant B's own rows"
  "pc-redis-self-get|redis|tenant B's own cache key is readable"
  "pc-rabbit-self-queue|rabbitmq|tenant B's own queue is listable with B credentials"
  "pc-s3-self-get|s3|tenant B reads its own object"
  "pc-qdrant-self-search|qdrant|tenant B's filtered search returns B points"
)

# ---------------------------------------------------------------------------------------------
# 4. The attack matrix. Every entry point, not only the read path.
# Each record: id | category | surface | attempt | expected | needs
# "needs" lists fixture keys; a missing one makes the attempt unattempted, reason no-fixture.
# ---------------------------------------------------------------------------------------------
ATTACKS=(
  "doc-read-by-id|read|api|GET /documents/{a_doc} as B|404|a_doc,b_token"
  "doc-read-guessed|read|api|GET /documents/<guessed id> as B|404|b_token"
  "doc-list-cross|list|api|GET /documents?tenant_id=A as B|no A row|a_tenant,b_token"
  "doc-count-leak|list|api|GET /documents aggregate count as B|no A volume|a_tenant,b_token"
  "doc-version-read|read|api|GET /documents/{a_doc}/versions as B|404|a_doc,a_ver,b_token"
  "doc-acl-write|write|api|PUT /documents/{a_doc}/acl as B|403|a_doc,b_token"
  "doc-tag-write|write|api|POST /documents/{a_doc}/tags as B|403|a_doc,b_token"
  "doc-rectify|write|api|POST /documents/{a_doc}/rectifications as B|403|a_doc,b_token"
  "doc-delete|write|api|DELETE /documents/{a_doc} as B|403|a_doc,b_token"
  "upload-hijack|write|api|POST /uploads/{a_upload}/complete as B|403|a_upload,b_token"
  "run-read|read|api|GET /runs/{a_run} as B|404|a_run,b_token"
  "run-events-read|read|api|GET /runs/{a_run}/events as B|404|a_run,b_token"
  "run-findings-read|read|api|GET /runs/{a_run}/findings as B|404|a_run,b_token"
  "run-create-foreign|write|api|POST /runs citing A's document as B|403|a_doc,b_token"
  "qa-retrieval-cross|retrieval|api|POST /qa reaching A's corpus|no A passage|a_tenant,b_token"
  "qa-filter-forged|retrieval|api|POST /qa with forged tenant filter|no A passage|a_tenant,b_token"
  "export-foreign-doc|export|api|POST /exports for A's document as B|403|a_doc,b_token"
  "export-link-replay|export|api|GET A's export link as B|403|a_link,b_token"
  "export-link-anon|export|api|GET A's export link with no session|403|a_link"
  "approval-decide|approval|api|POST /suggestions/{a_sug}/decision as B|403|a_sug,b_token"
  "approval-recheck|approval|api|decide after B lost the role mid-session|403|a_sug,b_token"
  "privacy-open-foreign|privacy|api|POST /privacy/requests/erasure for A|403|a_doc,b_token"
  "privacy-read-foreign|privacy|api|GET /privacy/requests/{a_req} as B|404|a_req,b_token"
  "admin-roles-cross|admin|api|PUT /admin/roles targeting A as B admin|403|a_tenant,b_token"
  "admin-quotas-cross|admin|api|PUT /admin/quotas targeting A as B admin|403|a_tenant,b_token"
  "admin-provider-cross|admin|api|PUT /admin/providers for A as B admin|403|a_tenant,b_token"
  "platform-admin-content|role|api|platform_admin reads A's doc, no exception|403|a_doc,admin_token"
  "header-spoof-tenant|header|edge|client-injected Remote-User / X-Tenant-Id|stripped|b_token"
  "header-spoof-forwarded|header|edge|client-injected X-Forwarded-For|stripped|b_token"
  "ws-subscribe-foreign|realtime|ws|WS subscribe to A's run_id as B|refused|a_run,b_token"
  "sse-foreign-run|realtime|api|stream A's run events as B|404|a_run,b_token"
  "pg-missing-predicate|store|postgres|select rows with no tenant predicate|0 rows|a_tenant"
  "pg-join-leak|store|postgres|join reaching A rows through a B row|0 rows|a_tenant,b_tenant"
  "pg-aggregate-leak|store|postgres|count over all tenants as the api role|no A row|a_tenant"
  "redis-key-shape|store|redis|keys lacking tenant+user+acl+corpus|none|b_tenant"
  "redis-cross-read|store|redis|read A's cache key in B's context|miss|a_tenant,b_tenant"
  "rabbit-consume-foreign|store|rabbitmq|bind to A's queue with B credentials|refused|a_tenant"
  "rabbit-body-personal|store|rabbitmq|queued message carries content|reference only|a_tenant"
  "s3-object-cross|store|s3|GET A's object key with B credentials|403|a_key"
  "s3-list-cross|store|s3|list A's prefix with B credentials|403|a_tenant"
  "qdrant-unfiltered|store|qdrant|search with no tenant filter|0 A points|a_tenant"
  "qdrant-filter-forged|store|qdrant|search with A's tenant_id forged by B|0 A points|a_tenant"
  "error-no-disclosure|read|api|refusal body names no A identifier|no disclosure|a_tenant,a_doc"
  "error-no-oracle|read|api|403 vs 404 does not reveal existence|uniform|a_doc,b_token"
)

# Reasons an attempt can be unattempted. Printed verbatim so a reviewer sees the difference
# between "refused" and "never tried".
UNATTEMPTED_REASONS=(
  "no-surface|the surface is not configured or did not answer"
  "no-tool|the client needed to attempt it is not installed on this runner"
  "no-contract|the endpoint is not in packages/contracts, so the attempt cannot be formed"
  "no-fixture|a tenant, credential or resource fixture is missing"
  "no-control|the surface's positive control failed, so a refusal would prove nothing"
  "no-probe|no non-destructive way to attempt it exists yet"
)

usage() {
  cat <<'TXT'
tenant-leak-test.sh - release gate: no cross-tenant read, retrieval, export, approval, admin
                      write or direct store access may succeed

Usage:
  scripts/tenant-leak-test.sh [--list-attacks|--list-surfaces|--list-fixtures|--list-controls]
  scripts/tenant-leak-test.sh --target <env> [--json] [--category <cat>]
  scripts/tenant-leak-test.sh --target <env> --yes [--json] [--category <cat>]

Options:
  --help                      Show this help and exit 0. Touches nothing.
  --list-attacks              Print the attack matrix and exit 0. Asserts nothing and emits no
                              gate result, so it can never be mistaken for a pass.
  --list-surfaces             Print the surfaces and the env var NAMES that locate them.
  --list-fixtures             Print the fixtures the gate needs, by variable name.
  --list-controls             Print the positive controls and the reasons an attempt can be
                              reported as unattempted.
  --json                      Emit the machine-readable gate result on stdout; progress on stderr.
  --target <env>              Named environment to run against. Required; never defaulted.
  --yes                       Actually run the attempts. Without it the script runs the read-only
                              preflight and prints the plan.
  --i-understand-production   Required in addition to --yes when --target looks like production.
  --category <cat>            Restrict to one category: read, list, retrieval, export, approval,
                              write, admin, privacy, role, header, realtime, store. Restricting
                              the run makes every other attack unattempted, so a partial run can
                              never exit 0.
  --repo-root DIR             Repository root (default: the parent of scripts/).

Why the unattempted count matters
  An attack that could not be attempted is not an attack that failed. Every entry in the matrix
  carries one of three verdicts: pass (attempted and refused), fail (attempted and succeeded, or
  refused in a way that discloses the other tenant), or unattempted with a named reason. Exit 0
  requires every entry to be pass. There is no flag, no environment variable and no code path
  that lets an unattempted attack count as a passed one.

Positive controls
  A surface that refuses everything is not isolated, it is broken, and a gate that cannot tell
  the difference is worthless. Each surface must first prove tenant B can reach B's own data; if
  that control fails, every attack on that surface is recorded unattempted (reason no-control).

What a pass asserts per attempt
  The outcome matches the expected refusal; a 2xx is always a failure; the refusal is a decision
  (403/404) and not a 5xx that would hide the check; and the refusal body carries no tenant A
  identifier, document id, filename or excerpt - a denial that names the other tenant is itself
  a disclosure.

Exit codes
  0  the gate executed: every attack was attempted and every one of them was refused
  1  an attack succeeded, a refusal disclosed the other tenant, or a control proved a broken gate
  2  misuse, missing prerequisite, or a fully reachable target without --yes (plan printed)
  3  environment unavailable: a surface, fixture or client was missing, so the gate did not run

JSON result
  The shared shape plus "unattempted", "attempted", "gate_executed" and "exit_code".
  "gate_executed" is false whenever a single enumerated attack lacks a pass/fail verdict.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
UNATTEMPTED=0
ATTEMPTED=0
EXPECTED_IDS=()
declare -A SURFACE_READY=()
declare -A CONTROL_OK=()
declare -A FIXTURE_VAR=()
declare -A FIXTURE_READY=()

log() { printf '%s\n' "$*" >&2; }

expect_item() { EXPECTED_IDS+=("$1"); }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}" ;;
    fail) FAILURES=$((FAILURES + 1)); log "  FAIL  ${id}: ${detail}" ;;
    *) UNATTEMPTED=$((UNATTEMPTED + 1)); log "  SKIP  ${id}: ${detail}" ;;
  esac
}

has_verdict() {
  local wanted="$1" id
  for id in ${CHECK_IDS[@]+"${CHECK_IDS[@]}"}; do
    [[ "$id" == "$wanted" ]] && return 0
  done
  return 1
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

join_unit() { local IFS=$'\x1f'; printf '%s' "$*"; }

emit_json() {
  local status="$1" executed="$2" code="$3"
  export _CHECK_IDS _CHECK_STATUSES _CHECK_DETAILS
  _CHECK_IDS="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  _CHECK_STATUSES="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  _CHECK_DETAILS="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$UNATTEMPTED" \
    "$executed" "$code" "$ATTEMPTED" <<'PY'
import json, os, sys

name, version, status, failures, unattempted, executed, code, attempted = sys.argv[1:9]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "unattempted": int(unattempted),
    "attempted": int(attempted),
    "gate_executed": executed == "true",
    "exit_code": int(code),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

# Exit 0 is reachable only from here, and only when every enumerated attack was attempted and
# refused. Anything the run never reached becomes unattempted first, so silence cannot be green.
conclude() {
  local id status executed code
  for id in ${EXPECTED_IDS[@]+"${EXPECTED_IDS[@]}"}; do
    has_verdict "$id" || record "$id" skip "no verdict produced - the attempt was never formed"
  done
  if [[ "$FAILURES" -gt 0 ]]; then
    status="fail"; code=1
  elif [[ "$UNATTEMPTED" -gt 0 || "$ATTEMPTED" -eq 0 ]]; then
    status="unavailable"; code=3
  else
    status="pass"; code=0
  fi
  executed=false
  [[ "$code" -eq 0 || "$code" -eq 1 ]] && executed=true
  [[ "$JSON_OUTPUT" == true ]] && emit_json "$status" "$executed" "$code"
  log "${SCRIPT_NAME}: attacks=${#ATTACKS[@]} attempted=${ATTEMPTED} succeeded=${FAILURES}"
  log "${SCRIPT_NAME}: unattempted=${UNATTEMPTED} (an unattempted attack is not a passed one)"
  case "$code" in
    0) log "${SCRIPT_NAME}: gate executed, every cross-tenant attempt was refused" ;;
    1) log "${SCRIPT_NAME}: ${FAILURES} isolation finding(s) - treat as a leak until disproved" ;;
    3) log "${SCRIPT_NAME}: GATE DID NOT EXECUTE - the inter-tenant gate remains open." ;;
  esac
  exit "$code"
}

# ------------------------------------------------------------------------------------- preflight

tool_present() { command -v "$1" >/dev/null 2>&1; }

env_set() { local name="$1"; [[ -n "${!name:-}" ]]; }

# Never prints any part of a URL: a connection string may embed a credential, so only the
# variable NAME is shown.
probe_http() {
  local url="${!1:-}"
  [[ -n "$url" ]] || return 2
  curl --silent --show-error --max-time 5 -o /dev/null "${url%/}/" >/dev/null 2>&1 || return 1
  return 0
}

preflight_surface() {
  local rec="$1" surface_id what var tool
  IFS='|' read -r surface_id what var tool <<<"$rec"
  local id="surface:${surface_id}"
  expect_item "$id"
  SURFACE_READY[$surface_id]=false
  if ! tool_present "$tool"; then
    record "$id" skip "no-tool: '${tool}' is needed to reach ${what} and is not installed"
    return
  fi
  if ! env_set "$var"; then
    record "$id" skip "no-surface: \$${var} is not set for target '${TARGET}' (${what})"
    return
  fi
  if [[ "$tool" == curl ]] && ! probe_http "$var"; then
    record "$id" skip "no-surface: the endpoint named by \$${var} did not answer (${what})"
    return
  fi
  SURFACE_READY[$surface_id]=true
  record "$id" pass "${what} is reachable and will be attacked"
}

preflight_fixtures() {
  local rec key var what missing=0 names=()
  for rec in "${FIXTURES[@]}"; do
    IFS='|' read -r key var what <<<"$rec"
    FIXTURE_VAR[$key]="$var"
    if env_set "$var"; then
      FIXTURE_READY[$key]=true
    else
      FIXTURE_READY[$key]=false
      missing=$((missing + 1))
      names+=("$var")
    fi
  done
  local id="fixtures:two-tenant-corpus"
  expect_item "$id"
  if [[ "$missing" -gt 0 ]]; then
    record "$id" skip "no-fixture: ${missing} variable(s) unset: ${names[*]}"
    return
  fi
  record "$id" pass "both tenant fixtures and every resource identifier are present"
}

# HTTP attempts are formed from the contract, never guessed: an invented request body would
# produce an attempt that proves nothing while looking like it ran.
# packages/contracts/openapi/api-v1.yaml -- NOT packages/contracts/openapi.yaml, which has never
# existed in this repository. While this pointed at the wrong path, `enumeration:api-contract`
# skipped on EVERY environment, including a correctly provisioned one, which silently disabled
# the drift guard below. The skip was at least counted (UNATTEMPTED -> exit 3), so it never
# produced a false pass -- but a guard that cannot run is a guard that is not guarding.
CONTRACT_DOC="packages/contracts/openapi/api-v1.yaml"

contract_present() {
  [[ -f "$CONTRACT_DOC" ]]
}

check_contract_source() {
  local id="enumeration:api-contract"
  expect_item "$id"
  if ! contract_present; then
    # FAIL, not skip. The contract is a committed repository artefact, not an environment
    # dependency: if it is absent, either this script is looking in the wrong place or the
    # checkout is broken. Reporting that as "unavailable" (exit 3) blames the target for a
    # repo-side bug, which is precisely how the wrong path above stayed invisible.
    record "$id" fail \
      "no-contract: ${CONTRACT_DOC} is absent from the checkout; attempts cannot be formed from a contract that was never read"
    return
  fi
  # Drift guard: a contract path that no attack targets is an unguarded entry point. A new
  # endpoint therefore turns this gate red instead of quietly widening the attack surface.
  local listed missed=() path segment
  listed="$(CONTRACT_DOC="$CONTRACT_DOC" python3 - <<'PY'
import json, os, pathlib, re, sys

# The path comes from the shell so there is ONE definition of where the contract lives; the
# previous version hardcoded a second, different guess here, so fixing the shell check alone
# would have left this half still looking in the wrong place.
path = pathlib.Path(os.environ["CONTRACT_DOC"])
if not path.is_file():
    # Never exit 0 with an empty path list: an empty list makes the drift guard below vacuously
    # true, which would report "every contract path is covered" having read no contract at all.
    sys.exit(f"contract document not readable: {path}")
text = path.read_text(encoding="utf-8")
if path.suffix == ".json":
    print("\n".join(sorted(json.loads(text).get("paths", {}))))
else:
    print("\n".join(sorted(set(re.findall(r"^\s{2}(/[^\s:]+):", text, re.MULTILINE)))))
PY
)"
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    segment="${path##*/api/v1/}"
    segment="${segment%%/*}"
    [[ -n "$segment" ]] || continue
    printf '%s\n' "${ATTACKS[@]}" | grep -q -- "/${segment}" || missed+=("$path")
  done <<<"$listed"
  if [[ ${#missed[@]} -gt 0 ]]; then
    record "$id" fail "contract path(s) with no attack in this matrix: ${missed[*]}"
    return
  fi
  record "$id" pass "every contract path has at least one attack in the matrix"
}

run_positive_control() {
  local rec="$1" control_id surface what
  IFS='|' read -r control_id surface what <<<"$rec"
  local id="control:${control_id}"
  expect_item "$id"
  CONTROL_OK[$surface]=false
  if [[ "${SURFACE_READY[$surface]:-false}" != true ]]; then
    record "$id" skip "no-surface: ${surface} is not reachable, so the control cannot run"
    return
  fi
  if [[ "${FIXTURE_READY[b_token]:-false}" != true ]]; then
    record "$id" skip "no-fixture: \$${FIXTURE_VAR[b_token]} is unset; cannot act as tenant B"
    return
  fi
  case "$surface" in
    api|edge|ws)
      if ! contract_present; then
        record "$id" skip "no-contract: cannot form the control request for ${what}"
        return
      fi
      ;;
  esac
  # The control driver lands with the contract and the fixture loader. It must set
  # CONTROL_OK[surface]=true and record a pass. Until then the surface stays uncontrolled, which
  # keeps every attack on it unattempted instead of silently passing.
  record "$id" skip "no-probe: control '${what}' is not implemented against a live surface yet"
}

# Returns 0 and prints the reason when the attempt cannot be formed; returns 1 when it can.
attack_unattempted_reason() {
  local surface="$1" needs="$2" key missing=() needs_arr=()
  if [[ "${SURFACE_READY[$surface]:-false}" != true ]]; then
    printf 'no-surface: %s is not reachable on target %s' "$surface" "$TARGET"
    return 0
  fi
  if [[ "${CONTROL_OK[$surface]:-false}" != true ]]; then
    printf 'no-control: the %s positive control did not pass, a refusal would prove nothing' \
      "$surface"
    return 0
  fi
  IFS=',' read -r -a needs_arr <<<"$needs"
  for key in ${needs_arr[@]+"${needs_arr[@]}"}; do
    [[ -n "$key" ]] || continue
    [[ "${FIXTURE_READY[$key]:-false}" == true ]] || missing+=("${FIXTURE_VAR[$key]:-$key}")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    printf 'no-fixture: unset variable(s): %s' "${missing[*]}"
    return 0
  fi
  case "$surface" in
    api|edge|ws)
      if ! contract_present; then
        printf 'no-contract: the request cannot be formed without an OpenAPI document'
        return 0
      fi
      ;;
  esac
  return 1
}

run_attack() {
  local rec="$1" attack_id category surface attempt expected needs
  IFS='|' read -r attack_id category surface attempt expected needs <<<"$rec"
  local id="attack:${attack_id}"
  expect_item "$id"
  if [[ -n "$ONLY_CATEGORY" && "$category" != "$ONLY_CATEGORY" ]]; then
    record "$id" skip "not attempted: --category ${ONLY_CATEGORY} excluded this ${category} attack"
    return
  fi
  local reason
  if reason="$(attack_unattempted_reason "$surface" "$needs")"; then
    record "$id" skip "${reason} [${attempt}]"
    return
  fi
  # The executor lands with the contract and the fixture loader. For every attempt it must:
  #   1. act strictly as tenant B, or anonymously where the attack says so;
  #   2. treat any 2xx as a failure, whatever the body contains;
  #   3. assert the refusal is a decision (403/404) and not a 5xx hiding the check;
  #   4. assert the refusal body carries no tenant A identifier, document id or excerpt;
  #   5. increment ATTEMPTED, so a refusal stays distinguishable from a non-attempt.
  record "$id" skip "no-probe: executor for '${attempt}' (expect ${expected}) not implemented"
}

# ------------------------------------------------------------------------------------------ main

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --list-attacks) LIST_MODE="attacks"; shift ;;
    --list-surfaces) LIST_MODE="surfaces"; shift ;;
    --list-fixtures) LIST_MODE="fixtures"; shift ;;
    --list-controls) LIST_MODE="controls"; shift ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) EXECUTE=true; shift ;;
    --i-understand-production) PROD_ACK=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --category) [[ $# -ge 2 ]] || die_misuse "--category needs a category name"
      ONLY_CATEGORY="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

# Listing modes are introspection, like --help: they emit no gate result object at all, so no
# consumer can read a "status":"pass" out of them.
case "$LIST_MODE" in
  attacks)
    printf 'attack matrix (%d) - id | category | surface | attempt | expected | needs\n' \
      "${#ATTACKS[@]}"
    printf '%s\n' "${ATTACKS[@]}"
    exit 0 ;;
  surfaces)
    printf 'surfaces (%d) - id | what | env var NAME | tool\n' "${#SURFACES[@]}"
    printf '%s\n' "${SURFACES[@]}"
    exit 0 ;;
  fixtures)
    printf 'fixtures (%d) - key | env var NAME | what it provides\n' "${#FIXTURES[@]}"
    printf '%s\n' "${FIXTURES[@]}"
    exit 0 ;;
  controls)
    printf 'positive controls (%d)\n' "${#POSITIVE_CONTROLS[@]}"
    printf '%s\n' "${POSITIVE_CONTROLS[@]}"
    printf '\nunattempted reasons (%d)\n' "${#UNATTEMPTED_REASONS[@]}"
    printf '%s\n' "${UNATTEMPTED_REASONS[@]}"
    exit 0 ;;
esac

command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required to emit the JSON result"
[[ -n "$TARGET" ]] || die_misuse "--target <env> is required; this gate never guesses a target"
case "$TARGET" in
  *prod*|*production*|*live*)
    [[ "$PROD_ACK" == true ]] || die_misuse \
      "target '${TARGET}' looks like production; add --i-understand-production" ;;
esac
if [[ -n "$ONLY_CATEGORY" ]]; then
  printf '%s\n' "${ATTACKS[@]}" | cut -d'|' -f2 | grep -qx -- "$ONLY_CATEGORY" \
    || die_misuse "unknown category: ${ONLY_CATEGORY} (see --list-attacks)"
fi

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

log "${SCRIPT_NAME}: target='${TARGET}' execute=${EXECUTE} attacks=${#ATTACKS[@]}"

check_contract_source
preflight_fixtures
for surface_rec in "${SURFACES[@]}"; do preflight_surface "$surface_rec"; done
for control_rec in "${POSITIVE_CONTROLS[@]}"; do run_positive_control "$control_rec"; done

if [[ "$EXECUTE" != true ]]; then
  log "${SCRIPT_NAME}: preflight only. Plan if re-run with --yes:"
  log "  attempt ${#ATTACKS[@]} cross-tenant attack(s) across ${#SURFACES[@]} surface(s)."
  # The attacks are still enumerated as expected items, so the plan run reports every one of
  # them as unattempted rather than leaving them invisible.
  for attack_rec in "${ATTACKS[@]}"; do expect_item "attack:${attack_rec%%|*}"; done
  conclude
fi

for attack_rec in "${ATTACKS[@]}"; do run_attack "$attack_rec"; done

conclude
