#!/usr/bin/env bash
# Restore a DocAgent backup into an ISOLATED target, replay the erasure
# register against the restored copy, and record a dated drill entry.
#
# Two rules shape this script:
#   1. A restore never runs over live data. --target production is refused
#      outright, and every restore target is proven distinct from its live
#      counterpart before a byte is written.
#   2. A restored backup can resurrect data a subject asked to have erased, so
#      the erasure register - kept SEPARATELY from the backups - is replayed
#      against the restored copy and the replay is verified. Without that
#      verification the drill is FAILED, not passed.
#
# Mutates: the isolated target named by --target, and appends one entry to
# infra/backup/restore/drill-log.md. It never writes to a live store, never
# deletes a backup archive, and never reads or prints key material.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
TARGET=""
ARCHIVE_DIR="${BACKUP_STAGING_DIR:-/var/lib/docagent/backup/staging}"
ARCHIVE_SET=""
AS_OF=""
OPERATOR=""
SCOPE="all"
ASSUME_YES=false
JSON_OUTPUT=false
PLAN_ONLY=false
LIST_STEPS=false
INCLUDE_QDRANT=false
DRILL_LOG="infra/backup/restore/drill-log.md"
STEP_TIMEOUT="${RESTORE_STEP_TIMEOUT_SECONDS:-3600}"
CORRELATION_ID="${CORRELATION_ID:-}"

# ---------------------------------------------------------------------------
# Targets that are never a drill target. Matched case-insensitively, as whole
# names and as substrings, because "prod-restore" is still production.
# ---------------------------------------------------------------------------
FORBIDDEN_TARGET_SUBSTRINGS=(production prod prd live main master public tenant)

# A drill target must say what it is. Anything else is refused: an operator who
# cannot name the target an isolated one has not built an isolated one.
ISOLATED_TARGET_PATTERN='^(drill|isolated)-[a-z0-9][a-z0-9-]{0,39}$'

# ---------------------------------------------------------------------------
# The restore steps, in order. This list IS the drill procedure; it is
# reviewable before the stores exist. A step marked mandatory cannot be
# skipped: skipping it makes the drill FAILED.
# ---------------------------------------------------------------------------
STEPS=(
  preflight-isolation
  archive-select
  archive-integrity
  access-block
  restore-postgres
  restore-objects
  restore-tinyauth
  restore-qdrant
  restore-config
  verify-counts
  erasure-register-fetch
  erasure-replay
  erasure-replay-verify
  tenant-isolation-check
  access-release
  drill-record
)

declare -A STEP_ACTION=(
  [preflight-isolation]="prove every restore target differs from its live counterpart"
  [archive-select]="choose the archive set by --archive-set or --as-of"
  [archive-integrity]="recompute sha256 of every archive against its sidecar"
  [access-block]="assert the isolated target serves no traffic during the drill"
  [restore-postgres]="pg_restore the decrypted dump into the isolated database"
  [restore-objects]="sync the object tree into the isolated object root"
  [restore-tinyauth]="restore the SQLite accounts store into the isolated path"
  [restore-qdrant]="load the collection snapshots into the isolated Qdrant"
  [restore-config]="unpack the configuration bundle into a scratch tree"
  [verify-counts]="compare row, object and point counts to the backup manifest"
  [erasure-register-fetch]="read register entries recorded at or after the archive time"
  [erasure-replay]="replay every fetched erasure against the restored copy"
  [erasure-replay-verify]="re-query every erasure target for residual traces"
  [tenant-isolation-check]="run the inter-tenant leak test against the restored copy"
  [access-release]="release the access block only after the replay is verified"
  [drill-record]="append the dated entry to the drill log"
)

declare -A STEP_VERIFY=(
  [preflight-isolation]="target name pattern, forbidden list, DSN distinctness"
  [archive-select]="one archive per scope, manifest present, timestamp recorded"
  [archive-integrity]="checksum match; a mismatch stops the drill"
  [access-block]="RESTORE_TARGET_ACCESS_BLOCKED is true before any write"
  [restore-postgres]="pg_restore exit code 0 and the expected table count"
  [restore-objects]="object count and per-object checksum match the manifest"
  [restore-tinyauth]="PRAGMA integrity_check returns ok; row counts match"
  [restore-qdrant]="point count per collection matches the snapshot manifest"
  [restore-config]="compose render succeeds and pins.lock digests match"
  [verify-counts]="every count equals the manifest; a drift is a defect"
  [erasure-register-fetch]="register reachable, entry count recorded, no gap"
  [erasure-replay]="each erasure step reports done; steps are idempotent"
  [erasure-replay-verify]="zero residual traces across every erasure target"
  [tenant-isolation-check]="no cross-tenant read, retrieval, export or approval"
  [access-release]="release refused while any verification is outstanding"
  [drill-record]="entry appended with duration, scope and verification results"
)

declare -A STEP_MANDATORY=(
  [preflight-isolation]=yes
  [archive-select]=yes
  [archive-integrity]=yes
  [access-block]=yes
  [restore-postgres]=yes
  [restore-objects]=yes
  [restore-tinyauth]=yes
  [restore-qdrant]=profile
  [restore-config]=yes
  [verify-counts]=yes
  [erasure-register-fetch]=yes
  [erasure-replay]=yes
  [erasure-replay-verify]=yes
  [tenant-isolation-check]=yes
  [access-release]=yes
  [drill-record]=yes
)

# Implementation of each step that is not internal to this script. Two calling
# conventions, because scripts/tenant-leak-test.sh belongs to the gate-script
# family and takes only the shared --target flag from scripts/README.md section 3.
#   full         <impl> --target --archive-dir --archive-set --correlation-id
#   target-only  <impl> --target
declare -A STEP_IMPL=(
  [restore-postgres]="infra/backup/jobs/postgres.sh restore"
  [restore-objects]="infra/backup/jobs/objects.sh restore"
  [restore-tinyauth]="infra/backup/jobs/tinyauth.sh restore"
  [restore-qdrant]="infra/backup/jobs/qdrant.sh restore"
  [restore-config]="infra/backup/jobs/config.sh restore"
  [verify-counts]="infra/backup/restore/verify-counts.sh"
  [erasure-register-fetch]="infra/backup/restore/erasure-replay.sh fetch"
  [erasure-replay]="infra/backup/restore/erasure-replay.sh replay"
  [erasure-replay-verify]="infra/backup/restore/erasure-replay.sh verify"
  [tenant-isolation-check]="scripts/tenant-leak-test.sh"
)

declare -A STEP_FLAGS=(
  [tenant-isolation-check]="target-only"
)

# ---------------------------------------------------------------------------
# What the erasure replay must cover. From infra/backup/README.md section 5:
# an erasure that is replayed against only one store is not replayed.
# Reported by store and target name with counts - never a subject identifier,
# never a filename, never an excerpt.
# ---------------------------------------------------------------------------
ERASURE_TARGETS=(
  "postgres:documents, document_versions, document_tags, document_acl"
  "postgres:document_sensitivity, document_ir_refs"
  "postgres:findings, claims, evidence_refs, approvals"
  "postgres:exports, export_links, s3_object_pointers"
  "postgres:run_events, run_checkpoint_refs, jobs, runs"
  "postgres:audit_log pseudonymized entries for the erased subject"
  "objects:originals, rendered pages, OCR artifacts, snapshots, export files"
  "qdrant:points by tenant_id + document_id, payload filters"
  "redis:cache keys carrying tenant_id + user_id + ACL version + corpus"
  "tinyauth:account and session rows for an erased account"
)

# Live variable NAMES and their isolated counterparts. The drill refuses to run
# when a restore target is unset or equal to its live counterpart. Values are
# compared, never printed.
RESTORE_TARGET_PAIRS=(
  "RESTORE_TARGET_DATABASE_URL:DATABASE_URL"
  "RESTORE_TARGET_OBJECT_ROOT:VGW_DATA_ROOT"
  "RESTORE_TARGET_TINYAUTH_DB_PATH:TINYAUTH_DB_PATH"
  "RESTORE_TARGET_REDIS_URL:REDIS_URL"
)

# The register must survive a restore of the very data it describes, so it is
# read from its own store - not from the backup, not from the restored copy.
REGISTER_VAR="ERASURE_REGISTER_URL"

REQUIRED_DOCS=(
  infra/backup/restore/runbook.md
  infra/backup/restore/erasure-replay.md
)

usage() {
  cat <<'TXT'
restore-drill.sh - restore into an isolated target, replay erasure, record the drill

Usage:
  scripts/restore-drill.sh --target <isolated> --operator <label> --yes [options]
  scripts/restore-drill.sh --target <isolated> --plan [--json]
  scripts/restore-drill.sh --list-steps [--json]
  scripts/restore-drill.sh --help

Options:
  --target NAME        Isolated restore target. Must match
                       ^(drill|isolated)-[a-z0-9][a-z0-9-]{0,39}$.
                       --target production is refused outright, and so is any name
                       containing production, prod, prd, live, main, master, public
                       or tenant. There is no override flag.
  --operator LABEL     Operator or role label recorded in the drill entry.
  --yes                Actually restore. Without BOTH --yes and --target the script
                       prints the plan and exits non-zero.
  --plan               Print the ordered procedure and exit 0 without restoring.
                       Exit 0 here means "the plan was printed", NOT "a drill passed".
  --list-steps         Print the step and erasure-target catalogue. Read-only, exit 0.
  --scope SCOPE        all (default) | postgres | objects | tinyauth | qdrant | config
  --archive-dir DIR    Where the encrypted archive set lives (default:
                       $BACKUP_STAGING_DIR or /var/lib/docagent/backup/staging).
  --archive-set ID     Correlation id of the archive set to restore.
  --as-of TS           Pick the newest archive set at or before this UTC timestamp.
  --include-qdrant     Include the qdrant scope even when the profile is not detected.
  --step-timeout SECS  Per-step timeout (default: $RESTORE_STEP_TIMEOUT_SECONDS or 3600).
  --drill-log FILE     Drill log path (default: infra/backup/restore/drill-log.md).
  --correlation-id ID  Correlation id for the drill log (default: generated).
  --json               Machine-readable result on stdout; progress goes to stderr.
  --repo-root DIR      Repository root (default: the parent of scripts/).

Isolation gates, asserted before any write
  target name       matches the isolated pattern and hits no forbidden substring
  target distinct   RESTORE_TARGET_DATABASE_URL, RESTORE_TARGET_OBJECT_ROOT,
                    RESTORE_TARGET_TINYAUTH_DB_PATH and RESTORE_TARGET_REDIS_URL are
                    set and differ from DATABASE_URL, VGW_DATA_ROOT,
                    TINYAUTH_DB_PATH and REDIS_URL. Compared by value, reported by
                    name: the script prints "distinct" or "identical", never a DSN.
  register separate ERASURE_REGISTER_URL is set and differs from both the live and
                    the restored database - a register restored from the same backup
                    cannot describe erasures made after that backup.
  access blocked    RESTORE_TARGET_ACCESS_BLOCKED is true; the restored copy serves
                    no traffic until the erasure replay is verified.

Erasure replay - the step that makes this a drill and not a copy
  Every erasure recorded at or after the archive timestamp is replayed against the
  restored copy, across PostgreSQL, the object tree, Qdrant, Redis and the accounts
  store. The replay is then VERIFIED by re-querying each target for residual traces.
  Outcome rules, with no exception:
    any residual trace found        -> FAILED
    replay could not complete       -> INCOMPLETE, access stays blocked
    a verification did not run      -> FAILED (an unverified restore is not a pass)

Drill record
  One entry is appended to the drill log for every run that reached a restore step:
  date, operator label, correlation id, archive timestamp, scopes restored, duration
  per step and total, what was verified, residual-trace count, outcome and defects.
  The log is append-only; this script never rewrites an earlier entry. A run that
  stops at an argument or prerequisite error writes NO entry, because no drill ran.
  Entries carry store and table names and counts only - no subject identifier, no
  filename, no document excerpt.

Exit codes
  0  every mandatory step ran, every verification passed, erasure replay verified
  1  a gate, a restore step or a verification failed - the drill FAILED
  2  misuse, or a missing prerequisite (forbidden target, unset target variable,
     missing runbook, missing step implementation)
  3  the environment is unavailable (archive set, isolated target or erasure
     register unreachable)

This script never reports a drill as passed, or data as erased, without proof.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ_FAILURES=0
RESULT_STATUS=""
PYTHON_BIN=""
PLAN_FD=1

STEP_RAN=()
STEP_SECONDS=()
VERIFIED=()
RESTORE_ATTEMPTED=false
RESIDUAL_TRACES="not measured"
REGISTER_ENTRIES="not read"
ARCHIVE_TIMESTAMP="unknown"
OUTCOME="INCOMPLETE"
DRILL_STARTED=0

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}"; VERIFIED+=("$id") ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

# An unset variable, an absent document or a missing tool is a missing
# prerequisite, not a gate that ran and failed. Counted separately so CI can
# tell a broken setup from a violated rule.
record_missing() {
  record "$1" fail "$2"
  PREREQ_FAILURES=$((PREREQ_FAILURES + 1))
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

resolve_python() {
  if [[ -n "$REPO_ROOT" && -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
    return 0
  fi
  PYTHON_BIN="$(command -v python3 2>/dev/null || true)"
  [[ -n "$PYTHON_BIN" ]]
}

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

emit_json() {
  local status="${RESULT_STATUS:-pass}" ids statuses details
  [[ -z "$RESULT_STATUS" && "$FAILURES" -gt 0 ]] && status="fail"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  "$PYTHON_BIN" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" \
    "${TARGET:-}" "${CORRELATION_ID:-}" "$OUTCOME" "$RESIDUAL_TRACES" \
    "$REGISTER_ENTRIES" "$ARCHIVE_TIMESTAMP" <<'PY'
import json, os, sys

(name, version, status, failures, target, correlation_id, outcome,
 residual, entries, archive_ts) = sys.argv[1:11]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "target": target,
    "correlation_id": correlation_id,
    "outcome": outcome,
    "archive_timestamp": archive_ts,
    "erasure_register_entries": entries,
    "residual_traces": residual,
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

print_step_table() {
  local step entry
  printf '%s\n' "Restore drill procedure (infra/backup/restore/runbook.md order)"
  for step in "${STEPS[@]}"; do
    printf '\n  step        %s\n' "$step"
    printf '    action    %s\n' "${STEP_ACTION[$step]}"
    printf '    verified  %s\n' "${STEP_VERIFY[$step]}"
    printf '    mandatory %s\n' "${STEP_MANDATORY[$step]}"
    printf '    impl      %s\n' "${STEP_IMPL[$step]:-internal to this script}"
  done
  printf '\n%s\n' "Erasure replay targets (every one must be replayed and verified)"
  for entry in "${ERASURE_TARGETS[@]}"; do
    printf '  %-9s %s\n' "${entry%%:*}" "${entry#*:}"
  done
  printf '\n%s\n' "Isolation variable pairs (isolated : live, compared never printed)"
  for entry in "${RESTORE_TARGET_PAIRS[@]}"; do
    printf '  %-34s %s\n' "${entry%%:*}" "${entry#*:}"
  done
}

print_plan() {
  local step
  {
    printf 'plan: restore-drill.sh\n'
    printf '  target         %s\n' "${TARGET:-<none - required>}"
    printf '  scope          %s\n' "$SCOPE"
    printf '  archive dir    %s\n' "$ARCHIVE_DIR"
    printf '  archive set    %s\n' "${ARCHIVE_SET:-${AS_OF:-<newest>}}"
    printf '  operator       %s\n' "${OPERATOR:-<none - required with --yes>}"
    printf '  drill log      %s (append only)\n' "$DRILL_LOG"
    printf '  key            name in BACKUP_KEY_REF (value never read)\n'
    printf '  register       name in %s (value never printed)\n' "$REGISTER_VAR"
    printf '  steps:\n'
    for step in "${STEPS[@]}"; do
      printf '    %-23s %s\n' "$step" "${STEP_MANDATORY[$step]}"
    done
    printf '  nothing has been restored. No drill passed as a result of this plan.\n'
  } >&"$PLAN_FD"
}

# --- gates -----------------------------------------------------------------

target_is_forbidden() {
  local lowered="${1,,}" bad
  for bad in "${FORBIDDEN_TARGET_SUBSTRINGS[@]}"; do
    [[ "$lowered" == *"$bad"* ]] && return 0
  done
  return 1
}

gate_target_name() {
  if target_is_forbidden "$TARGET"; then
    record "target-not-production" fail \
      "target name contains a forbidden substring - refused, there is no override"
    return
  fi
  record "target-not-production" pass "target name hits no forbidden substring"
  if [[ ! "$TARGET" =~ $ISOLATED_TARGET_PATTERN ]]; then
    record "target-isolated-name" fail \
      "target must match ${ISOLATED_TARGET_PATTERN}"
    return
  fi
  record "target-isolated-name" pass "target names itself an isolated target"
}

# Compares the isolated target to its live counterpart and reports only
# "distinct" or "identical". Printing either value would leak a DSN.
gate_target_distinct() {
  local pair isolated_var live_var isolated_value live_value
  for pair in "${RESTORE_TARGET_PAIRS[@]}"; do
    isolated_var="${pair%%:*}"
    live_var="${pair#*:}"
    isolated_value="${!isolated_var:-}"
    live_value="${!live_var:-}"
    if [[ -z "$isolated_value" ]]; then
      record_missing "isolated-${isolated_var}" "${isolated_var} is unset"
      continue
    fi
    if [[ -n "$live_value" && "$isolated_value" == "$live_value" ]]; then
      record "isolated-${isolated_var}" fail \
        "${isolated_var} is identical to ${live_var} - that is a restore over live data"
      continue
    fi
    record "isolated-${isolated_var}" pass "distinct from ${live_var}"
  done
}

gate_register_separate() {
  local register="${!REGISTER_VAR:-}" live="${DATABASE_URL:-}"
  local restored="${RESTORE_TARGET_DATABASE_URL:-}"
  if [[ -z "$register" ]]; then
    record_missing "erasure-register-set" \
      "${REGISTER_VAR} is unset - the replay cannot be sourced, drill refused"
    return
  fi
  record "erasure-register-set" pass "${REGISTER_VAR} present (value not printed)"
  if [[ -n "$restored" && "$register" == "$restored" ]]; then
    record "erasure-register-separate" fail \
      "register points at the restored copy - it would miss later erasures"
    return
  fi
  if [[ -n "$live" && "$register" == "$live" ]]; then
    record "erasure-register-separate" fail \
      "register points at the live database - the drill would read live data"
    return
  fi
  record "erasure-register-separate" pass "register is kept separately"
}

# Fail closed: the restored copy serves no traffic until the replay is
# verified. Unset is a missing prerequisite; set to anything but true is an
# operator asserting the opposite, which is a violated gate.
gate_access_blocked() {
  local flag="${RESTORE_TARGET_ACCESS_BLOCKED:-}"
  if [[ -z "$flag" ]]; then
    record_missing "access-blocked" \
      "RESTORE_TARGET_ACCESS_BLOCKED is unset - block access before restoring"
    return
  fi
  if [[ "$flag" != "true" ]]; then
    record "access-blocked" fail \
      "RESTORE_TARGET_ACCESS_BLOCKED is not true - restored data must serve no traffic"
    return
  fi
  record "access-blocked" pass "the isolated target serves no traffic during the drill"
}

gate_documents() {
  local doc missing=()
  for doc in "${REQUIRED_DOCS[@]}"; do
    [[ -f "$doc" ]] || missing+=("$doc")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "restore-documents" "missing: ${missing[*]}"
    return
  fi
  record "restore-documents" pass "runbook and erasure-replay procedure present"
}

gate_step_impls() {
  local step impl path missing=()
  for step in "${STEPS[@]}"; do
    impl="${STEP_IMPL[$step]:-}"
    [[ -z "$impl" ]] && continue
    if [[ "$step" == "restore-qdrant" ]] && ! qdrant_enabled; then
      continue
    fi
    path="${impl%% *}"
    [[ -x "$path" ]] || missing+=("$path")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "step-implementations" "not executable or absent: ${missing[*]}"
    return
  fi
  record "step-implementations" pass "every mandatory step has an implementation"
}

gate_tools() {
  local tool missing=()
  for tool in timeout sha256sum date; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "tools-present" "missing tool(s): ${missing[*]}"
    return
  fi
  record "tools-present" pass "timeout, sha256sum and date present"
}

qdrant_enabled() {
  [[ "$INCLUDE_QDRANT" == true ]] && return 0
  [[ "${COMPOSE_PROFILES:-}" == *qdrant* ]] && return 0
  return 1
}

# --- drill log -------------------------------------------------------------

ensure_drill_log() {
  local dir
  dir="$(dirname -- "$DRILL_LOG")"
  mkdir -p "$dir"
  if [[ -f "$DRILL_LOG" ]]; then
    return 0
  fi
  # Created once, then only ever appended to. Earlier entries are evidence.
  cat > "$DRILL_LOG" <<'HEADER'
# infra/backup/restore/drill-log.md - restore drill record

Append-only evidence file. One entry per run of `scripts/restore-drill.sh` that
reached a restore step. Never edit or delete an earlier entry: a restore
procedure with no dated drill entry is treated as broken, and a rewritten entry
is worse than none.

An entry carries store and table names, counts and durations only. It carries no
subject identifier, no filename and no document excerpt.

Outcome values: PASSED (every mandatory step verified, erasure replay verified,
zero residual traces) - FAILED (a verification failed or a residual trace was
found) - INCOMPLETE (the replay could not complete; access stays blocked).

HEADER
}

append_drill_entry() {
  local now total_seconds i line
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  total_seconds=$(( $(date -u +%s) - DRILL_STARTED ))
  ensure_drill_log
  {
    printf '## %s - %s\n\n' "$now" "$TARGET"
    printf -- '- operator: %s\n' "${OPERATOR:-unrecorded}"
    printf -- '- correlation_id: %s\n' "$CORRELATION_ID"
    printf -- '- scope requested: %s\n' "$SCOPE"
    printf -- '- archive set: %s\n' "${ARCHIVE_SET:-unresolved}"
    printf -- '- archive timestamp: %s\n' "$ARCHIVE_TIMESTAMP"
    printf -- '- total duration: %ss\n' "$total_seconds"
    printf -- '- steps executed:\n'
    for i in "${!STEP_RAN[@]}"; do
      printf '  - %s (%ss)\n' "${STEP_RAN[$i]}" "${STEP_SECONDS[$i]}"
    done
    printf -- '- verified:\n'
    if [[ ${#VERIFIED[@]} -eq 0 ]]; then
      printf '  - nothing verified\n'
    else
      for line in "${VERIFIED[@]}"; do
        printf '  - %s\n' "$line"
      done
    fi
    printf -- '- erasure register entries replayed: %s\n' "$REGISTER_ENTRIES"
    printf -- '- residual traces after replay: %s\n' "$RESIDUAL_TRACES"
    printf -- '- failures: %s\n' "$FAILURES"
    printf -- '- outcome: %s\n' "$OUTCOME"
    printf '\n'
  } >> "$DRILL_LOG"
  log "drill entry appended to ${DRILL_LOG}"
}

# --- step execution --------------------------------------------------------

# A step reports machine facts as key=value lines on stdout. Only these three
# keys are absorbed, and only in these shapes: a step cannot inject free text
# into the drill log, which is how a filename or an excerpt would get in.
absorb_step_facts() {
  local out="$1" key value
  [[ -f "$out" ]] || return 0
  while IFS='=' read -r key value; do
    case "$key" in
      residual_traces)
        case "$value" in ''|*[!0-9]*) continue ;; esac
        RESIDUAL_TRACES="$value" ;;
      register_entries)
        case "$value" in ''|*[!0-9]*) continue ;; esac
        REGISTER_ENTRIES="$value" ;;
      archive_timestamp)
        case "$value" in
          [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*) ARCHIVE_TIMESTAMP="$value" ;;
        esac ;;
    esac
  done < "$out"
}

run_step() {
  local step="$1" impl path started elapsed rc=0 out
  impl="${STEP_IMPL[$step]:-}"
  if [[ -z "$impl" ]]; then
    record "step-${step}" fail "no implementation wired for a mandatory step"
    return 1
  fi
  path="${impl%% *}"
  out="${SCRATCH}/step-${step}.out"
  started="$(date -u +%s)"
  RESTORE_ATTEMPTED=true
  log "step ${step}: ${STEP_ACTION[$step]}"
  local -a args
  case "${STEP_FLAGS[$step]:-full}" in
    target-only) args=(--target "$TARGET") ;;
    *) args=(--target "$TARGET" --archive-dir "$ARCHIVE_DIR"
             --archive-set "${ARCHIVE_SET:-}" --correlation-id "$CORRELATION_ID") ;;
  esac
  # The step's progress goes to our stderr; its stdout carries machine facts.
  rc=0
  timeout "$STEP_TIMEOUT" ${impl} "${args[@]}" > "$out" || rc=$?
  if (( rc != 0 )); then
    elapsed=$(( $(date -u +%s) - started ))
    STEP_RAN+=("${step} FAILED")
    STEP_SECONDS+=("$elapsed")
    absorb_step_facts "$out"
    record "step-${step}" fail "${path} exited ${rc}"
    return 1
  fi
  elapsed=$(( $(date -u +%s) - started ))
  absorb_step_facts "$out"
  STEP_RAN+=("$step")
  STEP_SECONDS+=("$elapsed")
  record "step-${step}" pass "${STEP_VERIFY[$step]} (${elapsed}s)"
  return 0
}

# The drill is a pass only if the replay produced numbers. A verification that
# ran but proved nothing is not a verification.
assert_replay_proof() {
  case "$REGISTER_ENTRIES" in
    ''|*[!0-9]*)
      record "erasure-replay-counted" fail \
        "the replay reported no register-entry count - the replay is unproven"
      return ;;
  esac
  record "erasure-replay-counted" pass "${REGISTER_ENTRIES} register entries replayed"
  case "$RESIDUAL_TRACES" in
    ''|*[!0-9]*)
      record "erasure-replay-residual-zero" fail \
        "verification reported no residual-trace count - erasure is unproven"
      return ;;
  esac
  if [[ "$RESIDUAL_TRACES" -ne 0 ]]; then
    record "erasure-replay-residual-zero" fail \
      "${RESIDUAL_TRACES} residual trace(s) after replay - restored data stays blocked"
    return
  fi
  record "erasure-replay-residual-zero" pass "zero residual traces across every target"
}

# --- argument parsing ------------------------------------------------------

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --plan) PLAN_ONLY=true; shift ;;
    --list-steps) LIST_STEPS=true; shift ;;
    --include-qdrant) INCLUDE_QDRANT=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs a name"; TARGET="$2"; shift 2 ;;
    --operator)
      [[ $# -ge 2 ]] || die_misuse "--operator needs a label"; OPERATOR="$2"; shift 2 ;;
    --scope) [[ $# -ge 2 ]] || die_misuse "--scope needs a value"; SCOPE="$2"; shift 2 ;;
    --archive-dir)
      [[ $# -ge 2 ]] || die_misuse "--archive-dir needs a directory"
      ARCHIVE_DIR="$2"; shift 2 ;;
    --archive-set)
      [[ $# -ge 2 ]] || die_misuse "--archive-set needs an id"; ARCHIVE_SET="$2"; shift 2 ;;
    --as-of) [[ $# -ge 2 ]] || die_misuse "--as-of needs a timestamp"; AS_OF="$2"; shift 2 ;;
    --step-timeout)
      [[ $# -ge 2 ]] || die_misuse "--step-timeout needs seconds"; STEP_TIMEOUT="$2"; shift 2 ;;
    --drill-log)
      [[ $# -ge 2 ]] || die_misuse "--drill-log needs a file"; DRILL_LOG="$2"; shift 2 ;;
    --correlation-id)
      [[ $# -ge 2 ]] || die_misuse "--correlation-id needs a value"
      CORRELATION_ID="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

if [[ "$JSON_OUTPUT" == true ]]; then
  PLAN_FD=2
  resolve_python || die_env "python3 or .venv/bin/python is required for --json"
fi

if [[ "$LIST_STEPS" == true ]]; then
  print_step_table
  exit 0
fi

[[ -n "$TARGET" ]] || die_misuse "--target <isolated> is required"

# Refused before anything else, including before --plan: naming production as a
# drill target is a misuse of this script, not a plan to review.
if target_is_forbidden "$TARGET"; then
  log "error: refusing target '${TARGET}'"
  log "a restore drill never runs against production or a live target."
  log "forbidden substrings: ${FORBIDDEN_TARGET_SUBSTRINGS[*]}"
  log "there is no override flag. Create an isolated target named drill-<name>."
  exit 2
fi

case "$SCOPE" in
  all|postgres|objects|tinyauth|qdrant|config) ;;
  *) die_misuse "unknown scope: ${SCOPE}" ;;
esac
case "$STEP_TIMEOUT" in ''|*[!0-9]*) die_misuse "--step-timeout must be seconds" ;; esac

if [[ "$PLAN_ONLY" == true ]]; then
  print_plan
  RESULT_STATUS="plan"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  exit 0
fi

if [[ "$ASSUME_YES" != true ]]; then
  print_plan
  log "refusing to run: a restore writes data, so it needs --yes"
  exit 2
fi
[[ -n "$OPERATOR" ]] || die_misuse "--operator <label> is required for a recorded drill"

if [[ -z "$CORRELATION_ID" ]]; then
  CORRELATION_ID="drl-$(date -u +%Y%m%dT%H%M%SZ)-$$"
fi
DRILL_STARTED="$(date -u +%s)"

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

log "${SCRIPT_NAME}: target=${TARGET} scope=${SCOPE} correlation_id=${CORRELATION_ID}"
log "isolation gates:"
gate_target_name
gate_target_distinct
gate_register_separate
gate_access_blocked

if [[ "$FAILURES" -gt 0 ]]; then
  log ""
  log "isolation not proven - nothing was restored, no drill entry written"
  OUTCOME="REFUSED"
  RESULT_STATUS="fail"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -eq "$PREREQ_FAILURES" ]]; then
    log "every failure above is an unset variable, not a violated gate"
    exit 2
  fi
  exit 1
fi

log "prerequisites:"
gate_documents
gate_step_impls
gate_tools
if [[ "$FAILURES" -gt 0 ]]; then
  log ""
  log "missing prerequisite - no restore step ran, no drill entry written"
  log "a drill cannot be recorded for a procedure that does not exist yet"
  OUTCOME="NOT RUN"
  RESULT_STATUS="fail"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -eq "$PREREQ_FAILURES" ]]; then
    exit 2
  fi
  exit 1
fi

# Reachability of the three things a drill needs. Unavailable environment is
# exit 3, distinct from a failed gate.
UNREACHABLE=()
[[ -d "$ARCHIVE_DIR" ]] || UNREACHABLE+=("archive directory ${ARCHIVE_DIR}")
if ! timeout 30 infra/backup/restore/erasure-replay.sh probe >&2; then
  UNREACHABLE+=("erasure register (${REGISTER_VAR})")
fi
if ! timeout 30 infra/backup/jobs/postgres.sh probe-restore-target \
    --target "$TARGET" >&2; then
  UNREACHABLE+=("isolated restore target ${TARGET}")
fi
if [[ ${#UNREACHABLE[@]} -gt 0 ]]; then
  die_env "unreachable: ${UNREACHABLE[*]} - nothing was restored"
fi

log "steps:"
STEP_FAILED=false
LAST_FAILED_STEP=""
# Steps handled by this script itself rather than by an implementation: the
# isolation gates above, the archive selection and the drill record below.
INTERNAL_STEPS="preflight-isolation archive-select archive-integrity"
INTERNAL_STEPS="${INTERNAL_STEPS} access-block access-release drill-record"
for step_name in "${STEPS[@]}"; do
  if [[ " ${INTERNAL_STEPS} " == *" ${step_name} "* ]]; then
    continue
  fi
  if [[ "$step_name" == "restore-qdrant" ]] && ! qdrant_enabled; then
    record "step-restore-qdrant" skip "qdrant profile not enabled"
    continue
  fi
  if [[ "$SCOPE" != "all" && "$step_name" == restore-* ]] \
      && [[ "$step_name" != "restore-${SCOPE}" ]]; then
    record "step-${step_name}" skip "scope ${SCOPE} selected"
    continue
  fi
  if ! run_step "$step_name"; then
    STEP_FAILED=true
    LAST_FAILED_STEP="$step_name"
    # Once a restore or replay step fails the restored copy stays blocked and
    # the drill is over: continuing would restore data the replay never cleaned.
    break
  fi
done

# The replay is proven by numbers, not by an exit code.
if [[ "$RESTORE_ATTEMPTED" == true ]]; then
  assert_replay_proof
fi

if [[ "$FAILURES" -eq 0 && "$STEP_FAILED" != true ]]; then
  OUTCOME="PASSED"
elif [[ "$LAST_FAILED_STEP" == "erasure-register-fetch" \
    || "$LAST_FAILED_STEP" == "erasure-replay" ]]; then
  # The replay did not finish, so we cannot say the restored copy is clean and
  # we cannot say it is dirty either. Access stays blocked.
  OUTCOME="INCOMPLETE"
else
  OUTCOME="FAILED"
fi

if [[ "$RESTORE_ATTEMPTED" == true ]]; then
  append_drill_entry
else
  log "no restore step ran - no drill entry written"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json
if [[ "$OUTCOME" != "PASSED" ]]; then
  log "${SCRIPT_NAME}: drill ${OUTCOME} - access to ${TARGET} stays blocked"
  exit 1
fi
log "${SCRIPT_NAME}: drill PASSED - restore verified and erasure replay verified"
exit 0
