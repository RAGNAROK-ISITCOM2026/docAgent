#!/usr/bin/env bash
# Release gate: create a synthetic test document, request its erasure, then prove no trace
# remains in any active store. Mutates the TARGET environment (it creates and erases one
# synthetic document); it never writes to this repository. A store it could not check is never
# reported as erased: absence of proof is a failure, exactly as the privacy rules require.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
EXECUTE=false
TARGET=""
PROD_ACK=false
LIST_MODE=""

# ---------------------------------------------------------------------------------------------
# 1. The stores. This list is the gate's own enumeration and is cross-checked against the
# repository's retention and erasure tables below: a store named there and missing here turns
# this gate RED instead of being silently skipped.
#
# Each record: store_id | what must no longer exist | env var NAME | tool | proof required
#
# `checkpoints` was removed from this list. No migration creates a checkpoint relation,
# nothing writes one, and the design deliberately does not add one: a serialised run state
# would carry content rather than references, and references are what make an erasure
# provable by cascade. Its row here claimed this gate proved an erasure that had nothing to
# erase. It returns only alongside a retention row, a RUNNABLE erasure proof, a purge job
# and a DPIA update -- and note this comment sits ABOVE the array on purpose: the array is
# read line-by-line, so a comment inside it is parsed as a store id.
# ---------------------------------------------------------------------------------------------
STORES=(
  "postgres|document, version, IR, finding, approval rows|DATABASE_URL|psql|row count 0"
  "postgres-audit|audit entries de-identified, history kept|DATABASE_URL|psql|no actor, no excerpt"
  "objects-documents|originals, rendered pages, OCR artefacts|VGW_DATA_ROOT|none|no key, no version"
  "objects-quarantine|quarantined upload of the document|VGW_DATA_ROOT|none|no key"
  "objects-exports|export files and their pointers|VGW_DATA_ROOT|none|no key, link revoked"
  "qdrant|points by tenant_id + document_id|QDRANT_URL|curl|control search returns 0"
  "redis|cache, progress and lock keys|REDIS_URL|redis-cli|scan returns 0 keys"
  "rabbitmq|pending jobs and DLQ messages|RABBITMQ_URL|curl|no message references it"
  "worker-temp|OCR and agent scratch files|OCR_SCRATCH_DIR|none|no file matches the marker"
  "logs-traces|log lines, spans, labels|OBS_EXTERNAL_LOKI_ENDPOINT|curl|log-leak gate: no canary"
  "identity|account rows and sessions|TINYAUTH_DB_PATH|none|account and session gone"
  "backups|in-scope sets, replay obligation|BACKUP_DESTINATION_URL|none|restore drill replays it"
  "provider|provider-side copies for the mode|DOCAGENT_API_BASE_URL|curl|deletion or retention"
  "exported-copies|copies delivered already (art. 19)|DOCAGENT_API_BASE_URL|curl|recipients told"
)

# ---------------------------------------------------------------------------------------------
# 2. Retention rows, mirrored from services/api/app/privacy/README.md. A duration that is
# unlimited or absent is a failure, not a detail: no store may hold personal data forever.
# Each record: store_id | duration | end-of-life action
# ---------------------------------------------------------------------------------------------
RETENTION_ROWS=(
  "postgres|tenant-defined, contract end + 30 days max|full deletion"
  "postgres-audit|12 months|deletion; identity pseudonymised"
  "objects-documents|same as the document|full deletion"
  "objects-quarantine|7 days|deletion"
  "objects-exports|file 7 days; link 15 minutes|deletion + link revocation"
  "qdrant|same as the document|point deletion"
  "redis|1 hour maximum|TTL"
  "rabbitmq|7 days|expiry"
  "worker-temp|end of job|destruction"
  "logs-traces|30 days|deletion"
  "identity|usage period + 30 days|deletion; pseudonymised in audit"
  "backups|30 days rolling|expiry + erasure register replay"
  "provider|provider-stated, recorded at activation|deletion request or stated retention"
  "exported-copies|recipient-held|art. 19 notification"
)

# ---------------------------------------------------------------------------------------------
# 3. Procedure checks. Erasing rows is not the gate; the gate is the procedure around it.
# Each record: check_id | what must hold
# ---------------------------------------------------------------------------------------------
PROCEDURE_CHECKS=(
  "request-verified|identity verified without excessive collection, request recorded"
  "access-blocked-first|access to the document is blocked before any store is touched"
  "jobs-cancelled|running OCR and agent jobs for the document are cancelled"
  "register-recorded|an erasure_register entry exists and is held separately from the data"
  "per-store-proof|the report carries a proof per store, not a global claim"
  "no-proof-no-pass|a store reporting erased without proof is rejected by this gate"
  "failed-store-keeps-open|a failing store leaves the request open and access blocked"
  "alert-on-failure|a failed step raises an alert instead of closing the request"
  "second-run-idempotent|re-running the erasure succeeds and reports the same result"
  "third-run-after-failure|the procedure is re-runnable after a partial failure"
  "legal-hold-suspends|a legal retention obligation suspends erasure with reason and date"
  "deadline-respected|the request is answered within one month, or an extension is recorded"
  "report-not-logged|the proof report is stored, never written to a log line"
  "no-marker-in-report|the report carries identifiers and counts, no content and no filename"
)

usage() {
  cat <<'TXT'
erasure-e2e-test.sh - release gate: after an erasure, no trace of the document remains in any
                      active store, and every store reports proof

Usage:
  scripts/erasure-e2e-test.sh [--list-stores|--list-retention|--list-procedure]
  scripts/erasure-e2e-test.sh --target <env> [--json]
  scripts/erasure-e2e-test.sh --target <env> --yes [--json]

Options:
  --help                      Show this help and exit 0. Touches nothing.
  --list-stores               Print the enumerated stores and exit 0. Asserts nothing and emits
                              no gate result, so it can never be mistaken for a pass.
  --list-retention            Print the retention row expected for each store, then exit 0.
  --list-procedure            Print the procedure checks, then exit 0.
  --json                      Emit the machine-readable gate result on stdout; progress on stderr.
  --target <env>              Named environment to run against. Required; never defaulted.
  --yes                       Actually create and erase the synthetic test document. Without it
                              the script runs the read-only preflight and prints the plan.
  --i-understand-production   Required in addition to --yes when --target looks like production.
  --repo-root DIR             Repository root (default: the parent of scripts/).

Store enumeration and drift
  The store list lives at the top of this file so it can be reviewed before the services exist.
  It is cross-checked against db/README.md's per-store table and against packages/db/schema/erasure.md
  and packages/db/schema/retention.md. A store or table named there with no verification step here is a
  FAILURE, not a skip: that is what makes a newly added store break this gate loudly instead of
  slipping through unverified. A retention row that is missing or unlimited fails too.

Never "erased" without proof
  Every store must return positive proof: a count of zero, an absent key, a control search with
  no hit, a revoked link, a replayable register entry. A store this script could not reach, could
  not query, or that answers without proof is recorded as unattempted or failed - never as
  erased. Exit 0 requires a proof from every enumerated store and a pass on every procedure
  check. There is no flag that relaxes this and no code path where silence becomes green.

Exit codes
  0  the gate executed: the document was erased and every store returned proof
  1  a trace remained, a store claimed erasure without proof, a procedure check failed, or the
     repository's retention/erasure tables name a store this script does not verify
  2  misuse, missing prerequisite, or a fully reachable target without --yes (plan printed)
  3  environment unavailable: a store, tool or endpoint was missing, so the gate did not execute

JSON result
  The shared shape plus "unattempted", "gate_executed" and "exit_code". "gate_executed" is false
  whenever a single enumerated store or procedure check lacks a pass/fail verdict.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
UNATTEMPTED=0
PROVEN=0
EXPECTED_IDS=()
ERASURE_REQUESTED=false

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
    "$executed" "$code" "$PROVEN" "${#STORES[@]}" <<'PY'
import json, os, sys

name, version, status, failures, unattempted, executed, code, proven, stores = sys.argv[1:10]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "unattempted": int(unattempted),
    "stores_total": int(stores),
    "stores_proven": int(proven),
    "gate_executed": executed == "true",
    "exit_code": int(code),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

# Exit 0 is reachable only from here, and only when every store returned proof and every
# procedure check passed. Anything the run never reached becomes unattempted first, so an
# unverified store can never read as an erased one.
conclude() {
  local id status executed code
  for id in ${EXPECTED_IDS[@]+"${EXPECTED_IDS[@]}"}; do
    has_verdict "$id" || record "$id" skip "no proof produced - this store or check was not run"
  done
  if [[ "$FAILURES" -gt 0 ]]; then
    status="fail"; code=1
  elif [[ "$UNATTEMPTED" -gt 0 || "$PROVEN" -ne "${#STORES[@]}" ]]; then
    status="unavailable"; code=3
  else
    status="pass"; code=0
  fi
  executed=false
  [[ "$code" -eq 0 || "$code" -eq 1 ]] && executed=true
  [[ "$JSON_OUTPUT" == true ]] && emit_json "$status" "$executed" "$code"
  log "${SCRIPT_NAME}: stores proven ${PROVEN}/${#STORES[@]} failures=${FAILURES}"
  log "${SCRIPT_NAME}: unattempted=${UNATTEMPTED}"
  case "$code" in
    0) log "${SCRIPT_NAME}: gate executed, every store returned proof of erasure" ;;
    1) log "${SCRIPT_NAME}: ${FAILURES} finding(s). The erasure request stays OPEN and access"
       log "${SCRIPT_NAME}: to the subject's data stays blocked until every store proves it." ;;
    3) log "${SCRIPT_NAME}: GATE DID NOT EXECUTE - no erasure may be reported as complete."
       log "${SCRIPT_NAME}: an unverified store is not an erased store. The gate remains open." ;;
  esac
  exit "$code"
}

# -------------------------------------------------------------------- enumeration cross-checks

# Names used in the repository's tables, mapped to the store ids verified above. A name that is
# NOT in this map is treated as an unverified store and fails the gate - that is the mechanism
# that makes a newly introduced store break this script instead of slipping through.
declare -A STORE_ALIAS=(
  [postgresql]="postgres"
  [postgres]="postgres"
  [auditlog]="postgres-audit"
  [versitygw]="objects-documents"
  [objectstorage]="objects-documents"
  [objects]="objects-documents"
  [quarantine]="objects-quarantine"
  [exports]="objects-exports"
  [qdrant]="qdrant"
  [redis]="redis"
  [rabbitmq]="rabbitmq"
  [workertemp]="worker-temp"
  [loki]="logs-traces"
  [alloy]="logs-traces"
  [tempo]="logs-traces"
  [prometheus]="logs-traces"
  [logs]="logs-traces"
  [traces]="logs-traces"
  [logstraces]="logs-traces"
  [tinyauth]="identity"
  [identity]="identity"
  [backups]="backups"
  [provider]="provider"
  # Art. 19 (notification of erasure/rectification to recipients). Copies already delivered are a
  # DISTINCT erasure target, not a sub-case of object storage: we no longer hold them, so the
  # obligation is to notify the recipient rather than to delete, and it needs its own register
  # row with its own verification. Without this alias a register label such as "Exported copies"
  # normalises to `exportedcopies`, matches no key, and classify_store_name reports it unmapped -
  # which is why that row had to be carried under `Object storage` until now.
  [exportedcopies]="exported-copies"
)

# Writes the markdown table reader. A targeted parser, not a grep over every pipe character:
# picking up the wrong table would invent drift that is not there.
write_table_reader() {
  cat >"${SCRATCH}/table.py" <<'PY'
"""Print the cells of one column of the markdown table that follows a header line.

argv: file, header regex, 1-based column index.
Cells are split on commas, stripped of backticks, bold markers and parenthesised notes.
"""
import re
import sys

path, header_pattern, column = sys.argv[1], sys.argv[2], int(sys.argv[3])
rows, inside = [], False
for line in open(path, encoding="utf-8"):
    line = line.rstrip("\n")
    if not inside:
        if re.search(header_pattern, line):
            inside = True
        continue
    if not line.startswith("|"):
        break
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if len(cells) < column or set(cells[column - 1]) <= {"-", " "}:
        continue
    for piece in cells[column - 1].split(","):
        piece = re.sub(r"\(.*?\)", "", piece)
        piece = piece.replace("`", "").replace("*", "").strip()
        if piece:
            rows.append(piece)
for value in dict.fromkeys(rows):
    print(value)
PY
}

normalise_name() { printf '%s' "$1" | tr 'A-Z' 'a-z' | tr -cd 'a-z'; }

store_verified() {
  printf '%s\n' "${STORES[@]}" | cut -d'|' -f1 | grep -qx -- "$1"
}

# Classifies one cell of a store column. Prints nothing and returns:
#   0 verified   1 unmapped   2 placeholder (an empty-table marker, not a store)
classify_store_name() {
  local name="$1" key mapped
  key="$(normalise_name "$name")"
  # A placeholder row such as "_(empty - no table exists yet)_" carries no store name. It is
  # not a store, and it is not drift either - but it must never be counted as covered.
  [[ -n "$key" ]] || return 2
  case "$key" in
    empty|none|tbd|na) return 2 ;;
  esac
  mapped="${STORE_ALIAS[$key]:-}"
  if [[ -n "$mapped" ]]; then
    store_verified "$mapped" && return 0
    printf '%s -> %s' "$name" "$mapped"
    return 1
  fi
  if store_verified "$name"; then
    return 0
  fi
  printf '%s (unmapped)' "$name"
  return 1
}

# db/README.md section 5 names each store and its hard rules. A store listed there that this
# gate does not verify would be silently skipped, so it is a failure.
check_db_readme_stores() {
  local id="enumeration:db-readme-stores"
  expect_item "$id"
  local path="db/README.md"
  if [[ ! -f "$path" ]]; then
    record "$id" skip "${path} is absent - the store enumeration cannot be cross-checked"
    return
  fi
  local unverified=() name msg rc count=0
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    msg="$(classify_store_name "$name")" && rc=0 || rc=$?
    [[ "$rc" -eq 2 ]] && continue
    count=$((count + 1))
    [[ "$rc" -eq 1 ]] && unverified+=("$msg")
  done < <(python3 "${SCRATCH}/table.py" "$path" '^\| *Store *\| *Responsibility' 1)
  if [[ "$count" -eq 0 ]]; then
    record "$id" fail "no per-store table found in ${path} - the enumeration cannot be checked"
    return
  fi
  if [[ ${#unverified[@]} -gt 0 ]]; then
    record "$id" fail "store(s) in ${path} with no verification step here: ${unverified[*]}"
    return
  fi
  record "$id" pass "all ${count} store(s) named in ${path} have a verification step here"
}

# packages/db/schema/erasure.md is the authoritative table/column -> action -> verification query map.
# Its absence does not soften the gate: it means the gate cannot know the full target list.
check_erasure_table() {
  local id="enumeration:db-erasure-table"
  expect_item "$id"
  local path="packages/db/schema/erasure.md"
  if [[ ! -f "$path" ]]; then
    record "$id" skip "${path} is absent - the per-table erasure actions are declared nowhere"
    return
  fi
  # PostgreSQL tables are enumerated from db/README.md's domain table, so a new table does not
  # need to be hardcoded here - but a new STORE does, and that is the point.
  local pg_tables="${SCRATCH}/pg-tables.txt"
  : >"$pg_tables"
  if [[ -f db/README.md ]]; then
    python3 "${SCRATCH}/table.py" db/README.md '^\| *Domain *\| *Tables' 2 >"$pg_tables"
  fi
  # Two tables matter in this file: the per-column register, and the per-store obligations table
  # that names the stores and their proof. Both are read; a store named in either must be
  # verified here.
  local names="${SCRATCH}/erasure-names.txt"
  : >"$names"
  python3 "${SCRATCH}/table.py" "$path" '^\| *Store *\| *Table *\| *Column' 1 >>"$names"
  python3 "${SCRATCH}/table.py" "$path" '^\| *Store *\| *Erasure action' 1 >>"$names"
  local unverified=() name msg rc count=0
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    msg="$(classify_store_name "$name")" && rc=0 || rc=$?
    [[ "$rc" -eq 2 ]] && continue
    # A register row names a PostgreSQL table rather than a store; the table list comes from
    # db/README.md so a new table does not have to be hardcoded here - but a new STORE does.
    if [[ "$rc" -eq 1 ]] && grep -qx -- "$name" "$pg_tables"; then
      store_verified postgres && rc=0 || msg="${name} -> postgres"
    fi
    count=$((count + 1))
    [[ "$rc" -eq 1 ]] && unverified+=("$msg")
  done <"$names"
  if [[ "$count" -eq 0 ]]; then
    record "$id" fail "no store named in ${path} - the erasure actions cannot be cross-checked"
    return
  fi
  if [[ ${#unverified[@]} -gt 0 ]]; then
    record "$id" fail "declared in ${path} but not verified here: ${unverified[*]}"
    return
  fi
  record "$id" pass "all ${count} store(s) named in ${path} map to a verification step here"
}

retention_row() {
  local wanted="$1" entry
  for entry in "${RETENTION_ROWS[@]}"; do
    if [[ "${entry%%|*}" == "$wanted" ]]; then
      printf '%s' "$entry"
      return 0
    fi
  done
  return 1
}

# Every store must carry a finite retention row. A missing or unlimited duration fails.
check_retention_rows() {
  local id="enumeration:retention-rows"
  expect_item "$id"
  local store_id rec row duration action missing=() unlimited=()
  for rec in "${STORES[@]}"; do
    store_id="${rec%%|*}"
    if ! row="$(retention_row "$store_id")"; then
      missing+=("$store_id")
      continue
    fi
    IFS='|' read -r _ duration action <<<"$row"
    if [[ -z "$duration" || -z "$action" ]]; then
      missing+=("$store_id")
    elif printf '%s' "$duration" | grep -qiE 'unlimited|forever|indefinite|none'; then
      unlimited+=("$store_id")
    fi
  done
  if [[ ${#missing[@]} -gt 0 || ${#unlimited[@]} -gt 0 ]]; then
    record "$id" fail \
      "retention row missing for: ${missing[*]:-none}; unlimited for: ${unlimited[*]:-none}"
    return
  fi
  local path="packages/db/schema/retention.md"
  if [[ ! -f "$path" ]]; then
    record "$id" skip \
      "every store carries a finite row here, but ${path} is absent so nothing confirms them"
    return
  fi
  # Same drift rule as the erasure table: a store that may hold personal data according to
  # retention.md and has no verification step here would be purged without ever being checked.
  local name msg rc count=0 unverified=()
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    msg="$(classify_store_name "$name")" && rc=0 || rc=$?
    [[ "$rc" -eq 2 ]] && continue
    count=$((count + 1))
    [[ "$rc" -eq 1 ]] && unverified+=("$msg")
  done < <(python3 "${SCRATCH}/table.py" "$path" '^\| *Store *\| *What may hold' 1)
  if [[ ${#unverified[@]} -gt 0 ]]; then
    record "$id" fail "store(s) in ${path} with no verification step here: ${unverified[*]}"
    return
  fi
  record "$id" pass "every store carries a finite row; ${count} store(s) in ${path} cross-checked"
}

# -------------------------------------------------------------------------------------- probing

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

TEST_MARKER=""

generate_marker() {
  local raw
  raw="$(od -An -tx1 -N6 /dev/urandom | tr -d ' \n')"
  [[ -n "$raw" ]] || die_misuse "cannot read /dev/urandom - no test marker can be generated"
  TEST_MARKER="ERZ$(date -u +%Y%m%dT%H%M%SZ)X$(printf '%s' "$raw" | tr 'a-f' 'A-F')"
}

# Creates the synthetic document whose erasure is then proven. Deliberately not implemented
# against a guessed contract: packages/contracts is the single source of truth and has no
# OpenAPI document yet, so a fabricated upload would erase nothing and prove nothing.
create_test_document() {
  local id="lifecycle:create-test-document"
  expect_item "$id"
  if ! tool_present curl; then
    record "$id" skip "'curl' is not installed on this runner; no document can be created"
    return 1
  fi
  if ! env_set DOCAGENT_API_BASE_URL; then
    record "$id" skip "\$DOCAGENT_API_BASE_URL is not set for target '${TARGET}'"
    return 1
  fi
  if ! probe_http DOCAGENT_API_BASE_URL; then
    record "$id" skip "the api endpoint named by \$DOCAGENT_API_BASE_URL did not answer"
    return 1
  fi
  # packages/contracts/openapi/api-v1.yaml -- NOT packages/contracts/openapi.yaml, which has
  # never existed here. The old path meant this branch fired on every environment, so the skip
  # reason reported was always "no OpenAPI document" when the real reason is the one below:
  # the upload/OCR/run/export driver is not bound to the contract yet. A wrong reason on a
  # skipped gate is worse than no reason: it sends the reader to fix the wrong thing.
  if [[ ! -f packages/contracts/openapi/api-v1.yaml ]]; then
    record "$id" fail \
      "packages/contracts/openapi/api-v1.yaml is absent from the checkout; the contract is a committed artefact, so this is a repository or script defect, not an unavailable environment"
    return 1
  fi
  record "$id" skip "upload, OCR, run and export driver not bound to the contract yet"
  return 1
}

request_erasure() {
  local id="lifecycle:request-erasure"
  expect_item "$id"
  record "$id" skip "no test document exists, so no erasure request was opened"
  return 1
}

# Each store is verified for POSITIVE proof. Anything short of that is unattempted or failed.
verify_store() {
  local rec="$1" store_id what var tool proof
  IFS='|' read -r store_id what var tool proof <<<"$rec"
  local id="store:${store_id}"
  expect_item "$id"
  if [[ "$ERASURE_REQUESTED" != true ]]; then
    record "$id" skip "no erasure ran; '${proof}' for ${what} was never obtained"
    return
  fi
  if [[ "$tool" != "none" ]] && ! tool_present "$tool"; then
    record "$id" skip "cannot obtain '${proof}': '${tool}' is not installed on this runner"
    return
  fi
  if ! env_set "$var"; then
    record "$id" skip "cannot obtain '${proof}': \$${var} is not set for target '${TARGET}'"
    return
  fi
  if [[ "$tool" == curl ]] && ! probe_http "$var"; then
    record "$id" skip "cannot obtain '${proof}': endpoint named by \$${var} did not answer"
    return
  fi
  # The per-store prober lands with the stores themselves. Each one must return the proof named
  # in the record and then call: PROVEN=$((PROVEN + 1)); record "$id" pass "<proof obtained>".
  # Until then the store is unverified, and an unverified store is not an erased store.
  record "$id" skip "prober for ${what} not implemented; '${proof}' cannot be produced"
}

verify_procedure() {
  local rec="$1" check_id what
  IFS='|' read -r check_id what <<<"$rec"
  local id="procedure:${check_id}"
  expect_item "$id"
  if [[ "$ERASURE_REQUESTED" != true ]]; then
    record "$id" skip "no erasure ran; cannot assert that ${what}"
    return
  fi
  record "$id" skip "assertion for '${what}' is not implemented against a live privacy service"
}

# ------------------------------------------------------------------------------------------ main

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --list-stores) LIST_MODE="stores"; shift ;;
    --list-retention) LIST_MODE="retention"; shift ;;
    --list-procedure) LIST_MODE="procedure"; shift ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) EXECUTE=true; shift ;;
    --i-understand-production) PROD_ACK=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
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
  stores)
    printf 'stores (%d) - id | what must no longer exist | env var NAME | tool | proof\n' \
      "${#STORES[@]}"
    printf '%s\n' "${STORES[@]}"
    exit 0 ;;
  retention)
    printf 'retention rows (%d) - store | duration | end of life\n' "${#RETENTION_ROWS[@]}"
    printf '%s\n' "${RETENTION_ROWS[@]}"
    exit 0 ;;
  procedure)
    printf 'procedure checks (%d)\n' "${#PROCEDURE_CHECKS[@]}"
    printf '%s\n' "${PROCEDURE_CHECKS[@]}"
    exit 0 ;;
esac

command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required to emit the JSON result"
[[ -n "$TARGET" ]] || die_misuse "--target <env> is required; this gate never guesses a target"
case "$TARGET" in
  *prod*|*production*|*live*)
    [[ "$PROD_ACK" == true ]] || die_misuse \
      "target '${TARGET}' looks like production; add --i-understand-production" ;;
esac

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

write_table_reader
generate_marker
log "${SCRIPT_NAME}: target='${TARGET}' execute=${EXECUTE} stores=${#STORES[@]}"
log "${SCRIPT_NAME}: test marker ${TEST_MARKER}"

check_db_readme_stores
check_erasure_table
check_retention_rows

if [[ "$EXECUTE" != true ]]; then
  log "${SCRIPT_NAME}: preflight only. Plan if re-run with --yes:"
  log "  create one synthetic document, erase it, then demand proof from ${#STORES[@]} store(s)"
  log "  and assert ${#PROCEDURE_CHECKS[@]} procedure check(s)."
  # Stores and procedure checks are enumerated even in plan mode, so the report names every one
  # of them as unproven rather than leaving them invisible.
  for store_rec in "${STORES[@]}"; do expect_item "store:${store_rec%%|*}"; done
  for proc_rec in "${PROCEDURE_CHECKS[@]}"; do expect_item "procedure:${proc_rec%%|*}"; done
  expect_item "lifecycle:create-test-document"
  expect_item "lifecycle:request-erasure"
  conclude
fi

if create_test_document; then
  if request_erasure; then
    ERASURE_REQUESTED=true
  fi
fi

for store_rec in "${STORES[@]}"; do verify_store "$store_rec"; done
for proc_rec in "${PROCEDURE_CHECKS[@]}"; do verify_procedure "$proc_rec"; done

conclude
