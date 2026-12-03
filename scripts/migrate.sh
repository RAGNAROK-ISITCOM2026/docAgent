#!/usr/bin/env bash
# Apply Alembic migrations to a named target, asserting a single head first. MUTATES a schema.
#
# Multiple heads is a merge error for a human to resolve, never something this script fixes.
# The target is named explicitly and --yes is required, so nothing is applied by accident and
# production is never a default. DATABASE_URL is read by name and never printed, logged, or
# written to an artifact.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
MIGRATIONS_DIR="packages/db/migrations"
JSON_OUTPUT=false
TARGET=""
CONFIRMED=false
PLAN_ONLY=false
PRODUCTION_ACK=false
APPLY_TIMEOUT="${MIGRATE_TIMEOUT_SECONDS:-900}"
PROBE_TIMEOUT="${MIGRATE_PROBE_TIMEOUT_SECONDS:-60}"
LOCK_TIMEOUT="${MIGRATE_LOCK_TIMEOUT:-5s}"
STATEMENT_TIMEOUT="${MIGRATE_STATEMENT_TIMEOUT:-300s}"
CONNECT_ATTEMPTS=3

# Named targets, allowlisted. An unlisted name is refused rather than guessed.
KNOWN_TARGETS=(dev test ci staging production)

usage() {
  cat <<'TXT'
migrate.sh - apply migrations to a named target, asserting a single head first

Usage:
  scripts/migrate.sh --target <env> --yes [options]
  scripts/migrate.sh --target <env> --plan          # dry run, mutates nothing

Options:
  --help                      Show this help and exit 0. Touches nothing.
  --target <env>              dev | test | ci | staging | production. Required, never
                              defaulted - production is only ever reached by typing it.
  --yes                       Confirm the mutation. Without it, the plan is printed and the
                              script exits non-zero.
  --i-understand-production   Additionally required when --target production.
  --plan                      Print the plan and exit 0 without applying anything.
  --json                      Emit a machine-readable result on stdout (progress to stderr).
  --migrations-dir D          Migration root (default: packages/db/migrations).
  --repo-root DIR             Repository root (default: the parent of scripts/).

Order of operations
  1. scripts/migrate-check.sh runs first and must be green: one head, naming, the
     docstring declarations, the isolation proof and the privacy gate. A migration that
     adds a personal-data column without its retention and erasure entries never reaches
     a database through this script.
  2. The head count is asserted again directly against Alembic. Two heads exits 1.
  3. The plan is printed: current revision, head, and every pending revision id.
  4. 'alembic upgrade head' runs once, under a timeout, with lock_timeout and
     statement_timeout set so long DDL fails fast instead of stalling the API plane.
     The apply is NOT retried: a half-applied DDL must be read by a human, not hammered.
  5. The resulting revision is re-checked against the head.

Re-running after a successful apply is a no-op: with nothing pending the script reports
"already at head" and exits 0.

Inputs (names only; no value is ever printed)
  DATABASE_URL                      read by Alembic's env.py; required
  MIGRATE_TIMEOUT_SECONDS           apply timeout, default 900
  MIGRATE_PROBE_TIMEOUT_SECONDS     per-probe timeout, default 60
  MIGRATE_LOCK_TIMEOUT              default 5s
  MIGRATE_STATEMENT_TIMEOUT         default 300s

Exit codes
  0  migrations applied, or nothing was pending, or --plan printed the plan
  1  a gate failed, the chain has multiple heads, or the apply itself failed
  2  misuse or a missing prerequisite (no --target, no --yes, no Alembic, no migration,
     DATABASE_URL unset)
  3  the database named by DATABASE_URL is unreachable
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
    pass) log "  pass  ${id}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }
die_gate() { log "error: $*"; exit 1; }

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
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

print_plan() {
  log ""
  log "PLAN"
  log "  target            : ${TARGET:-<none given>}"
  log "  migrations        : ${VERSIONS_DIR}"
  log "  database          : the value of DATABASE_URL (withheld on purpose)"
  log "  action            : alembic -c ${ALEMBIC_INI} upgrade head"
  log "  apply timeout     : ${APPLY_TIMEOUT}s, no retry"
  log "  lock timeout      : ${LOCK_TIMEOUT}"
  log "  statement timeout : ${STATEMENT_TIMEOUT}"
  log "  confirmed         : ${CONFIRMED}"
  log ""
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --plan) PLAN_ONLY=true; shift ;;
    --i-understand-production) PRODUCTION_ACK=true; shift ;;
    --target)
      [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --migrations-dir)
      [[ $# -ge 2 ]] || die_misuse "--migrations-dir needs a directory"
      MIGRATIONS_DIR="$2"; shift 2 ;;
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

VERSIONS_DIR="${MIGRATIONS_DIR}/versions"
ALEMBIC_INI="${MIGRATIONS_DIR}/alembic.ini"
ENV_PY="${MIGRATIONS_DIR}/env.py"

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || die_env "python3 is required for --json"
fi
command -v timeout >/dev/null 2>&1 || die_env "coreutils 'timeout' is required to bound the apply"

# ------------------------------------------------------------------ confirmation, first
if [[ -z "$TARGET" ]]; then
  print_plan
  die_misuse "no --target: this script never picks an environment for you, and never
 defaults to production"
fi

target_known=false
for known in "${KNOWN_TARGETS[@]}"; do
  [[ "$TARGET" == "$known" ]] && target_known=true
done
if [[ "$target_known" != true ]]; then
  die_misuse "unknown --target '${TARGET}'; allowed: ${KNOWN_TARGETS[*]}"
fi

if [[ "$TARGET" == "production" && "$PRODUCTION_ACK" != true ]]; then
  print_plan
  die_misuse "--target production also requires --i-understand-production"
fi

if [[ "$PLAN_ONLY" != true && "$CONFIRMED" != true ]]; then
  print_plan
  die_misuse "no --yes: nothing was applied. Re-run with --yes to confirm, or --plan for an
 explicit dry run"
fi

# ------------------------------------------------------------------ prerequisites
missing=()
[[ -f "$ALEMBIC_INI" ]] || missing+=("${ALEMBIC_INI}")
[[ -f "$ENV_PY" ]] || missing+=("${ENV_PY}")
[[ -d "$VERSIONS_DIR" ]] || missing+=("${VERSIONS_DIR}/")
if [[ ${#missing[@]} -gt 0 ]]; then
  log "error: Alembic is not in place yet; missing: ${missing[*]}"
  log "  .venv/bin/pip install alembic && .venv/bin/alembic init ${MIGRATIONS_DIR}"
  log "There is no schema to apply, which is a missing prerequisite (2), not a success."
  exit 2
fi

mapfile -t VERSION_FILES < <(find "$VERSIONS_DIR" -maxdepth 1 -type f -name '*.py' \
  ! -name '__init__.py' | sort)
if [[ ${#VERSION_FILES[@]} -eq 0 ]]; then
  log "error: ${VERSIONS_DIR}/ holds no migration - nothing to apply is a missing"
  log "prerequisite, not a pass. Scaffold one with: scripts/migrate-new.sh <slug>"
  exit 2
fi

ALEMBIC=""
if [[ -x ".venv/bin/alembic" ]]; then
  ALEMBIC=".venv/bin/alembic"
elif command -v alembic >/dev/null 2>&1; then
  ALEMBIC="$(command -v alembic)"
fi
if [[ -z "$ALEMBIC" ]]; then
  log "error: no alembic executable (.venv/bin/alembic or alembic on PATH)"
  log "install it with: .venv/bin/pip install alembic"
  exit 2
fi

[[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is not set (name only; the value is
 never printed by this script)"

log "${SCRIPT_NAME}: target ${TARGET}, ${#VERSION_FILES[@]} migration file(s)"

# ------------------------------------------------------------------ gates before any DDL
CHECK_SCRIPT="$(dirname "$0")/migrate-check.sh"
if [[ ! -x "$CHECK_SCRIPT" ]]; then
  die_misuse "${CHECK_SCRIPT} is missing or not executable; the privacy and single-head gates
 cannot be skipped"
fi
set +e
"$CHECK_SCRIPT" --repo-root "$REPO_ROOT" --migrations-dir "$MIGRATIONS_DIR" >/dev/null
check_status=$?
set -e
case "$check_status" in
  0) record "migrate_check" pass "chain, declarations, isolation proof and privacy gate green" ;;
  1)
    record "migrate_check" fail "migrate-check.sh failed; re-run it for the detail"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    die_gate "refusing to apply: the migration gate is red"
    ;;
  3) die_env "migrate-check.sh could not reach the database named by DATABASE_URL" ;;
  *) die_misuse "migrate-check.sh reported a missing prerequisite (exit ${check_status})" ;;
esac

# Head count asserted directly against Alembic as well: the gate script parses the files,
# this reads the tool's own view. Both must agree on exactly one head.
attempt=1
heads_raw=""
while [[ "$attempt" -le "$CONNECT_ATTEMPTS" ]]; do
  if heads_raw="$(timeout "$PROBE_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" heads 2>&1)"; then
    break
  fi
  heads_raw=""
  log "  ..   alembic heads attempt ${attempt}/${CONNECT_ATTEMPTS} failed"
  attempt=$((attempt + 1))
  [[ "$attempt" -le "$CONNECT_ATTEMPTS" ]] && sleep $((attempt * 2))
done
[[ -n "$heads_raw" ]] || die_env "could not read the revision heads through Alembic (host and
 credentials withheld)"

mapfile -t HEAD_LINES < <(grep -Eo '^[0-9a-z_]+' <<<"$heads_raw" | sort -u)
if [[ ${#HEAD_LINES[@]} -ne 1 ]]; then
  record "single_head" fail "${#HEAD_LINES[@]} heads: ${HEAD_LINES[*]-none}"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  die_gate "multiple heads is a merge error. A human resolves it with 'alembic merge' and
 reviews the result; this script will not choose a lineage for you."
fi
HEAD_REVISION="${HEAD_LINES[0]}"
record "single_head" pass "head ${HEAD_REVISION}"

current_raw="$(timeout "$PROBE_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" current 2>&1)" \
  || die_env "the database named by DATABASE_URL is unreachable (host and credentials withheld)"
CURRENT_REVISION="$(grep -Eo '^[0-9a-z_]+' <<<"$current_raw" | head -1 || true)"

log ""
log "  current revision : ${CURRENT_REVISION:-<none applied>}"
log "  head revision    : ${HEAD_REVISION}"
print_plan

if [[ "$CURRENT_REVISION" == "$HEAD_REVISION" ]]; then
  record "apply" skip "already at head ${HEAD_REVISION}; nothing pending"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: already at head, nothing applied"
  exit 0
fi

if [[ "$PLAN_ONLY" == true ]]; then
  record "apply" skip "--plan: nothing applied"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: plan printed, nothing applied"
  exit 0
fi

# ------------------------------------------------------------------ apply, once
# Bounded locks so DDL fails fast rather than blocking the API plane behind a lock queue.
export PGOPTIONS="-c lock_timeout=${LOCK_TIMEOUT} -c statement_timeout=${STATEMENT_TIMEOUT}"

log "${SCRIPT_NAME}: applying to ${TARGET} (single attempt, ${APPLY_TIMEOUT}s budget)"
set +e
timeout "$APPLY_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" upgrade head >&2
apply_status=$?
set -e

if [[ "$apply_status" -eq 124 ]]; then
  record "apply" fail "timed out after ${APPLY_TIMEOUT}s"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  die_gate "the apply timed out. Do NOT re-run blindly: read alembic_version and the server
 logs first, then decide between resuming and the written rollback plan."
fi
if [[ "$apply_status" -ne 0 ]]; then
  record "apply" fail "alembic upgrade head exited ${apply_status}"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  die_gate "the apply failed. The migration is not retried automatically; follow the Rollback
 plan declared in the failing migration's docstring."
fi
record "apply" pass "upgraded towards ${HEAD_REVISION}"

verify_raw="$(timeout "$PROBE_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" current 2>&1)" \
  || die_env "the database became unreachable right after the apply"
AFTER_REVISION="$(grep -Eo '^[0-9a-z_]+' <<<"$verify_raw" | head -1 || true)"
if [[ "$AFTER_REVISION" == "$HEAD_REVISION" ]]; then
  record "verify" pass "database is at ${AFTER_REVISION}"
else
  record "verify" fail "expected ${HEAD_REVISION}, database reports ${AFTER_REVISION:-<none>}"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed after the apply"
  exit 1
fi
log "${SCRIPT_NAME}: ${TARGET} is at ${HEAD_REVISION}"
exit 0
