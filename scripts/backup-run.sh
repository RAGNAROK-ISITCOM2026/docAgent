#!/usr/bin/env bash
# Run the DocAgent backup jobs for one scope, then VERIFY every archive produced.
#
# An unverified archive is not a backup. Verification is therefore part of the
# job and not an extra: a job whose archive cannot be re-read through its own
# format is reported FAILED, never "taken".
#
# Mutates: writes archives into the staging directory and, with --yes and a
# named --target, pushes them to the off-VPS destination. It never reads a
# backup back into a live store (that is restore-drill.sh), never deletes a
# store, and never reads or prints key material - the encryption key is
# referenced by the NAME in BACKUP_KEY_REF and resolved by the job's own secret
# store.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
SCOPE=""
TARGET=""
ASSUME_YES=false
JSON_OUTPUT=false
PLAN_ONLY=false
LIST_SCOPES=false
INCLUDE_QDRANT=false
STAGING_DIR="${BACKUP_STAGING_DIR:-/var/lib/docagent/backup/staging}"
OUT_DIR=""
JOB_TIMEOUT="${BACKUP_JOB_TIMEOUT_SECONDS:-3600}"
VERIFY_TIMEOUT="${BACKUP_VERIFY_TIMEOUT_SECONDS:-900}"
CORRELATION_ID="${CORRELATION_ID:-}"

# ---------------------------------------------------------------------------
# The backup scope catalogue - one row per store, from infra/backup/README.md
# section 3. This list IS the scope contract; it is reviewable before any of
# the stores exists.
#
# Not backed up, deliberately: Redis (cache only, rebuildable), in-flight
# RabbitMQ messages (references, re-published by the API), LangGraph
# checkpoints past their 7-day retention, container scratch tmpfs.
# ---------------------------------------------------------------------------
SCOPES=(postgres objects tinyauth qdrant config)

declare -A SCOPE_STORE=(
  [postgres]="PostgreSQL - source of truth"
  [objects]="VersityGW POSIX volume"
  [tinyauth]="Tinyauth SQLite"
  [qdrant]="Qdrant collections"
  [config]="Configuration bundle"
)

declare -A SCOPE_CAPTURES=(
  [postgres]="schema+data, audit log, retention policies, rights-request register"
  [objects]="originals, rendered pages, OCR artifacts, snapshots, exports"
  [tinyauth]="accounts and sessions store"
  [qdrant]="collections, points, payload filters"
  [config]="compose files, collector config, log allowlist, tool allowlist, pins.lock"
)

declare -A SCOPE_METHOD=(
  [postgres]="consistent logical dump + WAL window"
  [objects]="volume snapshot or verified file-level sync"
  [tinyauth]="SQLite online backup API - never a copy of a live file"
  [qdrant]="snapshot API"
  [config]="versioned bundle"
)

# How the produced archive is re-read. A scope with no verification method has
# no business being in this table.
declare -A SCOPE_VERIFY=(
  [postgres]="decrypt to stream, pg_restore --list, compare table count to manifest"
  [objects]="object count + per-object checksum against the manifest"
  [tinyauth]="open the restored copy, PRAGMA integrity_check, compare row counts"
  [qdrant]="snapshot manifest parse, compare point count per collection"
  [config]="tar listing, compose config render, pins.lock digest match"
)

declare -A SCOPE_TOOLS=(
  [postgres]="pg_dump pg_restore"
  [objects]="rsync tar"
  [tinyauth]="sqlite3"
  [qdrant]="curl"
  [config]="tar"
)

# Variable NAMES the job needs. Values are never read or printed here.
declare -A SCOPE_ENVS=(
  [postgres]="DATABASE_URL"
  [objects]="S3_ENDPOINT VGW_DATA_ROOT"
  [tinyauth]="TINYAUTH_DB_PATH"
  [qdrant]="QDRANT_URL"
  [config]=""
)

# A suspiciously small archive is an archive-size anomaly, which
# infra/backup/README.md section 4 requires an alert on. Floor, not a target.
declare -A SCOPE_MIN_BYTES=(
  [postgres]="4096"
  [objects]="1024"
  [tinyauth]="1024"
  [qdrant]="1024"
  [config]="1024"
)

# Personal data in the archive => erasure replay applies on restore.
declare -A SCOPE_PERSONAL_DATA=(
  [postgres]="yes"
  [objects]="yes"
  [tinyauth]="yes"
  [qdrant]="yes - vectors are personal data"
  [config]="no"
)

# Optional scopes exist only behind a compose profile.
declare -A SCOPE_OPTIONAL=(
  [postgres]="no"
  [objects]="no"
  [tinyauth]="no"
  [qdrant]="yes - qdrant profile"
  [config]="no"
)

# The off-VPS activation gate. Every one of these must be recorded true before
# a single archive leaves this host (infra/backup/README.md section 4,
# infra/observability/README.md). Names only - values are read, never printed.
OFFVPS_GATE_VARS=(
  OFFVPS_DPA_SIGNED
  OFFVPS_REGION
  OFFVPS_ENCRYPTION_VERIFIED
  OFFVPS_ERASURE_PROVEN
)

# Documents that define the jobs this script dispatches. Missing document =>
# missing prerequisite, because the script would otherwise run an undefined job.
REQUIRED_DOCS=(
  infra/backup/scope.md
  infra/backup/encryption.md
  infra/backup/retention.md
  infra/backup/restore/runbook.md
  infra/backup/restore/erasure-replay.md
)

usage() {
  cat <<'TXT'
backup-run.sh - run the backup jobs for one scope and verify every archive

Usage:
  scripts/backup-run.sh --scope <scope> --target <name> --yes [options]
  scripts/backup-run.sh --scope <scope> --plan [--json]
  scripts/backup-run.sh --list-scopes [--json]
  scripts/backup-run.sh --help

Options:
  --scope SCOPE        all | postgres | objects | tinyauth | qdrant | config
  --target NAME        Named backup destination, recorded in the run manifest.
                       Required for anything that writes off-VPS.
  --yes                Actually run the jobs. Without BOTH --yes and --target the
                       script prints the plan and exits non-zero.
  --plan               Print the plan for the scope and exit 0 without running a job.
                       Exit 0 here means "the plan was printed", NOT "a backup exists".
  --list-scopes        Print the scope catalogue and exit 0. Read-only.
  --include-qdrant     Include the qdrant scope even when the profile is not detected.
  --json               Machine-readable result on stdout; progress goes to stderr.
  --staging-dir DIR    Archive staging directory (default: $BACKUP_STAGING_DIR or
                       /var/lib/docagent/backup/staging). Must be outside the repo.
  --out-dir DIR        Also write the run manifest into DIR.
  --job-timeout SECS   Per-job timeout (default: $BACKUP_JOB_TIMEOUT_SECONDS or 3600).
  --verify-timeout SECS Per-verification timeout (default: 900).
  --correlation-id ID  Correlation id for the run log (default: generated).
  --repo-root DIR      Repository root (default: the parent of scripts/).

Gates asserted before any job runs
  key custody      BACKUP_KEY_REF is set and is NOT the same reference as
                   STORAGE_ENCRYPTION_KEY_REF - compromising the live disk key must
                   not open the backups. References are compared by name; no key
                   value is read, printed or written anywhere.
  destination      BACKUP_DESTINATION_URL is set, uses https:// or ssh://, is not a
                   loopback / private / metadata address, and is not inside this
                   host's data volume. A copy on the data volume is not a backup.
  off-VPS gate     OFFVPS_DPA_SIGNED, OFFVPS_REGION, OFFVPS_ENCRYPTION_VERIFIED and
                   OFFVPS_ERASURE_PROVEN are all recorded before an archive leaves.
  staging          staging directory is outside the repository working tree, so an
                   archive can never be added to git.
  scope documents  infra/backup/scope.md, encryption.md, retention.md and the two
                   restore documents exist - an undefined job is not run.
  job contract     infra/backup/jobs/<scope>.sh exists and is executable.

Job contract (each scope delegates to its own job script)
  infra/backup/jobs/<scope>.sh run    --staging DIR --correlation-id ID
  infra/backup/jobs/<scope>.sh verify --archive FILE --manifest FILE
  run     writes exactly one encrypted archive plus a .sha256 sidecar and nothing
          in plaintext; it resolves the key by the name in BACKUP_KEY_REF.
  verify  re-reads the archive through its own format and exits non-zero when the
          content is not readable. Verification failure fails the run.

Privacy
  The run log and manifest carry correlation_id, store name, duration, archive
  size, checksum and outcome. No filename from a tenant document, no excerpt, no
  key material, no connection string.

Exit codes
  0  every job in the scope ran AND every archive was verified
  1  a gate failed, a job failed, or an archive did not verify
  2  misuse, or a missing prerequisite (no --yes/--target, no scope document, no
     job script, missing tool, unset required variable)
  3  the environment is unavailable (store unreachable, destination unreachable)

This script never exits 0 for a backup it did not take or could not verify.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ_FAILURES=0
RESULT_STATUS=""
PYTHON_BIN=""

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

# An unset variable, an absent document or a missing tool is a missing
# prerequisite, not a gate that ran and failed. CI must tell the two apart, so
# these are counted separately and reported as exit 2.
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
    "${SCOPE:-}" "${CORRELATION_ID:-}" "${BACKUP_TAKEN:-false}" <<'PY'
import json, os, sys

name, version, status, failures, scope, correlation_id, taken = sys.argv[1:8]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "scope": scope,
    "correlation_id": correlation_id,
    "backup_taken": taken == "true",
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

BACKUP_TAKEN=false

finish() {
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -gt 0 ]]; then
    log "${SCRIPT_NAME}: ${FAILURES} failure(s) - this scope has NO verified backup"
    exit 1
  fi
  if [[ "$BACKUP_TAKEN" != true ]]; then
    # Reaching here with nothing taken would be the worst outcome: a green run
    # over an unexecuted job.
    log "${SCRIPT_NAME}: internal guard - no job executed, refusing to report success"
    exit 2
  fi
  log "${SCRIPT_NAME}: scope '${SCOPE}' backed up and every archive verified"
  exit 0
}

print_scope_table() {
  local scope
  printf '%s\n' "Backup scope catalogue (infra/backup/README.md section 3)"
  for scope in "${SCOPES[@]}"; do
    printf '\n  scope            %s\n' "$scope"
    printf '    store          %s\n' "${SCOPE_STORE[$scope]}"
    printf '    captures       %s\n' "${SCOPE_CAPTURES[$scope]}"
    printf '    method         %s\n' "${SCOPE_METHOD[$scope]}"
    printf '    verified by    %s\n' "${SCOPE_VERIFY[$scope]}"
    printf '    tools          %s\n' "${SCOPE_TOOLS[$scope]:-none}"
    printf '    env names      %s\n' "${SCOPE_ENVS[$scope]:-none}"
    printf '    min bytes      %s\n' "${SCOPE_MIN_BYTES[$scope]}"
    printf '    personal data  %s\n' "${SCOPE_PERSONAL_DATA[$scope]}"
    printf '    optional       %s\n' "${SCOPE_OPTIONAL[$scope]}"
  done
  printf '\n%s\n' "Not backed up: Redis (cache), in-flight RabbitMQ messages,"
  printf '%s\n' "expired LangGraph checkpoints, container scratch tmpfs."
}

selected_scopes() {
  local scope
  if [[ "$SCOPE" != "all" ]]; then
    printf '%s\n' "$SCOPE"
    return 0
  fi
  for scope in "${SCOPES[@]}"; do
    if [[ "${SCOPE_OPTIONAL[$scope]}" == no* ]]; then
      printf '%s\n' "$scope"
    elif [[ "$scope" == "qdrant" ]] && qdrant_enabled; then
      printf '%s\n' "$scope"
    fi
  done
}

qdrant_enabled() {
  [[ "$INCLUDE_QDRANT" == true ]] && return 0
  [[ "${COMPOSE_PROFILES:-}" == *qdrant* ]] && return 0
  return 1
}

print_plan() {
  local scope
  # With --json the plan is human output, so it goes to stderr and stdout stays
  # parseable.
  {
    printf 'plan: backup-run.sh\n'
    printf '  scope          %s\n' "$SCOPE"
    printf '  target         %s\n' "${TARGET:-<none - required with --yes>}"
    printf '  staging        %s\n' "$STAGING_DIR"
    printf '  destination    name in BACKUP_DESTINATION_URL (value never printed)\n'
    printf '  key            name in BACKUP_KEY_REF (value never read)\n'
    printf '  correlation_id %s\n' "${CORRELATION_ID:-<generated at run time>}"
    printf '  jobs:\n'
    while IFS= read -r scope; do
      [[ -z "$scope" ]] && continue
      printf '    %s\n' "$scope"
      printf '      method %s\n' "${SCOPE_METHOD[$scope]}"
      printf '      verify %s\n' "${SCOPE_VERIFY[$scope]}"
    done < <(selected_scopes)
    printf '  nothing has been written. No backup exists from this plan.\n'
  } >&"$PLAN_FD"
}

# --- gate helpers ----------------------------------------------------------

url_scheme() { printf '%s' "${1%%://*}"; }

url_host() {
  local rest="${1#*://}"
  rest="${rest%%/*}"
  rest="${rest##*@}"   # drop any userinfo without ever printing it
  rest="${rest%%:*}"
  printf '%s' "$rest"
}

# A destination that resolves to this machine is not off-VPS. Checked on the
# literal host: no DNS lookup is performed, the runtime job re-resolves.
host_is_local_or_private() {
  local host="$1"
  case "$host" in
    localhost|localhost.localdomain|*.localhost) return 0 ;;
    127.*|0.0.0.0|::1|'[::1]') return 0 ;;
    10.*|192.168.*|169.254.*|metadata|metadata.*|*.internal) return 0 ;;
    172.1[6-9].*|172.2[0-9].*|172.3[01].*) return 0 ;;
    100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) return 0 ;;
  esac
  return 1
}

gate_key_custody() {
  local backup_ref="${BACKUP_KEY_REF:-}" prod_ref="${STORAGE_ENCRYPTION_KEY_REF:-}"
  if [[ -z "$backup_ref" ]]; then
    record_missing "key-ref-set" "BACKUP_KEY_REF is unset - no archive may be written"
    return
  fi
  record "key-ref-set" pass "BACKUP_KEY_REF present (name only)"
  if [[ -n "$prod_ref" && "$backup_ref" == "$prod_ref" ]]; then
    record "key-distinct-from-production" fail \
      "BACKUP_KEY_REF names the same reference as STORAGE_ENCRYPTION_KEY_REF"
    return
  fi
  if [[ -z "$prod_ref" ]]; then
    record_missing "key-distinct-from-production" \
      "STORAGE_ENCRYPTION_KEY_REF unset - distinctness cannot be proven"
    return
  fi
  record "key-distinct-from-production" pass "two distinct key references"
}

gate_destination() {
  local url="${BACKUP_DESTINATION_URL:-}" scheme host
  if [[ -z "$url" ]]; then
    record_missing "destination-set" "BACKUP_DESTINATION_URL is unset"
    return
  fi
  record "destination-set" pass "BACKUP_DESTINATION_URL present (value not printed)"
  scheme="$(url_scheme "$url")"
  case "$scheme" in
    https|ssh) record "destination-scheme" pass "scheme ${scheme}" ;;
    *) record "destination-scheme" fail "scheme must be https or ssh" ;;
  esac
  host="$(url_host "$url")"
  if [[ -z "$host" ]]; then
    record "destination-off-vps" fail "destination has no host component"
  elif host_is_local_or_private "$host"; then
    record "destination-off-vps" fail \
      "destination host is loopback, private or a metadata address"
  else
    record "destination-off-vps" pass "destination host is not local or private"
  fi
  if [[ "$url" == *"@"* && "$scheme" == "https" ]]; then
    record "destination-no-embedded-credentials" fail \
      "https destination carries userinfo - move the credential to the secret store"
  else
    record "destination-no-embedded-credentials" pass "no userinfo in an https URL"
  fi
}

gate_offvps_activation() {
  local var value missing=() not_true=()
  for var in "${OFFVPS_GATE_VARS[@]}"; do
    value="${!var:-}"
    if [[ -z "$value" ]]; then
      missing+=("$var")
    elif [[ "$var" != "OFFVPS_REGION" && "$value" != "true" ]]; then
      not_true+=("$var")
    fi
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "offvps-activation-gate" "unrecorded: ${missing[*]}"
    return
  fi
  if [[ ${#not_true[@]} -gt 0 ]]; then
    record "offvps-activation-gate" fail "not confirmed: ${not_true[*]}"
    return
  fi
  record "offvps-activation-gate" pass \
    "DPA, region, encryption and proven erasure all recorded"
}

gate_staging() {
  local resolved
  resolved="$(cd "$STAGING_DIR" 2>/dev/null && pwd || printf '%s' "$STAGING_DIR")"
  case "$resolved" in
    "$REPO_ROOT"|"$REPO_ROOT"/*)
      record "staging-outside-repo" fail \
        "staging directory is inside the repository working tree"
      return
      ;;
  esac
  record "staging-outside-repo" pass "staging directory is outside the repository"
  if [[ ! -d "$STAGING_DIR" ]]; then
    record_missing "staging-exists" "staging directory does not exist: ${STAGING_DIR}"
    return
  fi
  if [[ ! -w "$STAGING_DIR" ]]; then
    record "staging-writable" fail "staging directory is not writable"
    return
  fi
  record "staging-exists" pass "staging directory present and writable"
}

gate_documents() {
  local doc missing=()
  for doc in "${REQUIRED_DOCS[@]}"; do
    [[ -f "$doc" ]] || missing+=("$doc")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "scope-documents" "missing: ${missing[*]}"
    return
  fi
  record "scope-documents" pass "scope, encryption, retention and restore docs present"
}

gate_job_scripts() {
  local scope job missing=() not_exec=()
  while IFS= read -r scope; do
    [[ -z "$scope" ]] && continue
    job="infra/backup/jobs/${scope}.sh"
    if [[ ! -f "$job" ]]; then
      missing+=("$job")
    elif [[ ! -x "$job" ]]; then
      not_exec+=("$job")
    fi
  done < <(selected_scopes)
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "job-scripts" "no job implementation: ${missing[*]}"
    return
  fi
  if [[ ${#not_exec[@]} -gt 0 ]]; then
    record "job-scripts" fail "not executable: ${not_exec[*]}"
    return
  fi
  record "job-scripts" pass "every selected scope has an executable job script"
}

gate_tools() {
  local scope tool missing=()
  for tool in timeout sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
  done
  while IFS= read -r scope; do
    [[ -z "$scope" ]] && continue
    for tool in ${SCOPE_TOOLS[$scope]}; do
      command -v "$tool" >/dev/null 2>&1 || missing+=("${tool} (${scope})")
    done
  done < <(selected_scopes)
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "tools-present" "missing tool(s): ${missing[*]}"
    return
  fi
  record "tools-present" pass "every tool the selected jobs need is present"
}

gate_env_names() {
  local scope var missing=()
  while IFS= read -r scope; do
    [[ -z "$scope" ]] && continue
    for var in ${SCOPE_ENVS[$scope]:-}; do
      [[ -n "${!var:-}" ]] || missing+=("${var} (${scope})")
    done
  done < <(selected_scopes)
  if [[ ${#missing[@]} -gt 0 ]]; then
    record_missing "store-variables-set" "unset: ${missing[*]}"
    return
  fi
  record "store-variables-set" pass "every store variable the scope needs is set"
}

# --- execution -------------------------------------------------------------

run_scope_job() {
  local scope="$1" job="infra/backup/jobs/${scope}.sh" rc=0
  local archive="" manifest="${RUN_DIR}/${scope}.manifest.json" started elapsed
  started="$(date -u +%s)"
  log "job ${scope}: ${SCOPE_METHOD[$scope]} (correlation_id=${CORRELATION_ID})"
  rc=0
  timeout "$JOB_TIMEOUT" "$job" run \
      --staging "$STAGING_DIR" --correlation-id "$CORRELATION_ID" \
      --manifest "$manifest" >&2 || rc=$?
  if (( rc != 0 )); then
    record "job-${scope}" fail "job exited ${rc} - no archive for this store"
    return
  fi
  elapsed=$(( $(date -u +%s) - started ))
  archive="$(find "$STAGING_DIR" -maxdepth 1 -type f \
    -name "${scope}-${CORRELATION_ID}.*" ! -name '*.sha256' -print -quit)"
  if [[ -z "$archive" ]]; then
    record "job-${scope}" fail "job reported success but produced no archive"
    return
  fi
  record "job-${scope}" pass "archive produced in ${elapsed}s"
  verify_archive "$scope" "$archive" "$manifest"
}

verify_archive() {
  local scope="$1" archive="$2" manifest="$3" size min rc=0
  size="$(stat -c '%s' -- "$archive" 2>/dev/null || printf '0')"
  min="${SCOPE_MIN_BYTES[$scope]}"
  if [[ "$size" -lt "$min" ]]; then
    record "verify-size-${scope}" fail "archive ${size}B below the ${min}B floor"
    return
  fi
  record "verify-size-${scope}" pass "archive ${size}B"
  if [[ ! -f "${archive}.sha256" ]]; then
    record "verify-checksum-${scope}" fail "no .sha256 sidecar - integrity unprovable"
    return
  fi
  if ! ( cd "$(dirname -- "$archive")" && sha256sum -c --status \
      "$(basename -- "${archive}.sha256")" ); then
    record "verify-checksum-${scope}" fail "checksum mismatch - archive is corrupt"
    return
  fi
  record "verify-checksum-${scope}" pass "sha256 matches the sidecar"
  # Structural verification: the job re-reads its own format. Without this an
  # archive is a file of the right size, which proves nothing.
  rc=0
  timeout "$VERIFY_TIMEOUT" "infra/backup/jobs/${scope}.sh" verify \
      --archive "$archive" --manifest "$manifest" >&2 || rc=$?
  if (( rc != 0 )); then
    record "verify-content-${scope}" fail "format verification exited ${rc}"
    return
  fi
  record "verify-content-${scope}" pass "${SCOPE_VERIFY[$scope]}"
  if find "$STAGING_DIR" -maxdepth 1 -type f -name "${scope}-*.plain*" \
      -print -quit | grep -q .; then
    record "verify-no-plaintext-${scope}" fail "plaintext intermediate left in staging"
    return
  fi
  record "verify-no-plaintext-${scope}" pass "no plaintext intermediate in staging"
}

# --- argument parsing ------------------------------------------------------

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --plan) PLAN_ONLY=true; shift ;;
    --list-scopes) LIST_SCOPES=true; shift ;;
    --include-qdrant) INCLUDE_QDRANT=true; shift ;;
    --scope) [[ $# -ge 2 ]] || die_misuse "--scope needs a value"; SCOPE="$2"; shift 2 ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs a name"; TARGET="$2"; shift 2 ;;
    --staging-dir)
      [[ $# -ge 2 ]] || die_misuse "--staging-dir needs a directory"
      STAGING_DIR="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --job-timeout)
      [[ $# -ge 2 ]] || die_misuse "--job-timeout needs seconds"; JOB_TIMEOUT="$2"; shift 2 ;;
    --verify-timeout)
      [[ $# -ge 2 ]] || die_misuse "--verify-timeout needs seconds"
      VERIFY_TIMEOUT="$2"; shift 2 ;;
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

PLAN_FD=1
if [[ "$JSON_OUTPUT" == true ]]; then
  PLAN_FD=2
  resolve_python || die_env "python3 or .venv/bin/python is required for --json"
fi

if [[ "$LIST_SCOPES" == true ]]; then
  print_scope_table
  exit 0
fi

[[ -n "$SCOPE" ]] || die_misuse "--scope is required (see --list-scopes)"
if [[ "$SCOPE" != "all" ]]; then
  valid=false
  for known in "${SCOPES[@]}"; do
    [[ "$SCOPE" == "$known" ]] && valid=true
  done
  [[ "$valid" == true ]] || die_misuse "unknown scope: ${SCOPE}"
fi

case "$JOB_TIMEOUT" in ''|*[!0-9]*) die_misuse "--job-timeout must be seconds" ;; esac
case "$VERIFY_TIMEOUT" in ''|*[!0-9]*) die_misuse "--verify-timeout must be seconds" ;; esac

if [[ "$PLAN_ONLY" == true ]]; then
  print_plan
  RESULT_STATUS="plan"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  exit 0
fi

if [[ "$ASSUME_YES" != true || -z "$TARGET" ]]; then
  print_plan
  log "refusing to run: a backup writes off-VPS, so it needs --yes and --target"
  exit 2
fi

case "$TARGET" in
  *[!a-zA-Z0-9._-]*) die_misuse "--target must be a plain name: [A-Za-z0-9._-]" ;;
esac

if [[ -z "$CORRELATION_ID" ]]; then
  CORRELATION_ID="bkp-$(date -u +%Y%m%dT%H%M%SZ)-$$"
fi

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

RUN_DIR="${SCRATCH}/run"
mkdir -p "$RUN_DIR"

log "${SCRIPT_NAME}: scope=${SCOPE} target=${TARGET} correlation_id=${CORRELATION_ID}"
log "gates:"
gate_key_custody
gate_destination
gate_offvps_activation
gate_staging
gate_documents
gate_job_scripts

if [[ "$FAILURES" -gt 0 ]]; then
  log ""
  log "no job was run and no archive exists"
  RESULT_STATUS="fail"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -eq "$PREREQ_FAILURES" ]]; then
    log "every failure above is a missing prerequisite, not a violated gate"
    exit 2
  fi
  exit 1
fi

log "prerequisites:"
gate_tools
gate_env_names
if [[ "$FAILURES" -gt 0 ]]; then
  log ""
  log "missing prerequisite - no job was run"
  RESULT_STATUS="fail"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -eq "$PREREQ_FAILURES" ]]; then
    exit 2
  fi
  exit 1
fi

# Reachability. A store or destination that cannot be reached is an unavailable
# environment, not a failed gate - CI must tell the two apart.
UNREACHABLE=()
while IFS= read -r scope_name; do
  [[ -z "$scope_name" ]] && continue
  if ! timeout 30 "infra/backup/jobs/${scope_name}.sh" probe >&2; then
    UNREACHABLE+=("${scope_name} (${SCOPE_STORE[$scope_name]})")
  fi
done < <(selected_scopes)
if [[ ${#UNREACHABLE[@]} -gt 0 ]]; then
  die_env "store(s) unreachable: ${UNREACHABLE[*]} - nothing was backed up"
fi

log "jobs:"
while IFS= read -r scope_name; do
  [[ -z "$scope_name" ]] && continue
  run_scope_job "$scope_name"
done < <(selected_scopes)

if [[ "$FAILURES" -eq 0 ]]; then
  BACKUP_TAKEN=true
  if [[ -n "$OUT_DIR" ]]; then
    mkdir -p "$OUT_DIR"
    for manifest_file in "${RUN_DIR}"/*.manifest.json; do
      if [[ -f "$manifest_file" ]]; then
        cp -- "$manifest_file" "${OUT_DIR}/"
      fi
    done
  fi
fi

finish
