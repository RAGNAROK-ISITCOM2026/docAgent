#!/usr/bin/env bash
# Gate: assert the Alembic revision chain is reviewable and its privacy declarations complete.
# Read-only. Touches the database only to list pending revisions (skippable with --offline).
#
# This script reports file paths, revision ids, line numbers and COLUMN NAMES. It never
# prints a row value, a connection string, or any part of DATABASE_URL.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
OFFLINE=false
MIGRATIONS_DIR="packages/db/migrations"
SCHEMA_DIR="packages/db/schema"
TIMEOUT_SECONDS="${MIGRATE_CHECK_TIMEOUT_SECONDS:-60}"
CONNECT_ATTEMPTS=3

# Labels every migration docstring must carry (packages/db/migrations/README.md section 3).
REQUIRED_LABELS=(
  'Purpose:'
  'Tables and columns:'
  'Personal data:'
  'Retention:'
  'Erasure:'
  'Tenant isolation:'
  'Expand/contract phase:'
  'Rollback plan:'
)

# Column-name shapes that are personal data in this domain. Matching a name is enough to
# demand a retention and an erasure entry; the gate never looks at values.
PERSONAL_DATA_NAMES='email|e_mail|full_name|first_name|last_name|given_name|surname'
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|display_name|user_name|username|phone|mobile|msisdn"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|address|postal_code|zip_code|birth_date|birthdate|dob"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|national_id|ssn|passport|iban|bank_account|ip_address"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|user_agent|filename|file_name|original_name|excerpt"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|snippet|content_text|document_content|prompt_text"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|completion_text|question_text|avatar|photo|latitude"
PERSONAL_DATA_NAMES="${PERSONAL_DATA_NAMES}|longitude|geo_point|subject_name|cookie|session_token"

usage() {
  cat <<'TXT'
migrate-check.sh - gate the migration chain: one head, naming, declarations, privacy

Usage:
  scripts/migrate-check.sh [options]

Options:
  --help             Show this help and exit 0. Touches nothing.
  --json             Emit a machine-readable result on stdout (progress goes to stderr).
  --offline          Skip the pending-revision listing, which needs the database.
                     The static gates still run and still fail the script.
  --migrations-dir D Migration root (default: packages/db/migrations).
  --schema-dir D     Schema documentation root (default: packages/db/schema).
  --repo-root DIR    Repository root (default: the parent of scripts/).

Gates enforced
  1. single head        - exactly one head revision. Two heads is a merge error for a human
                          to resolve; this script never auto-merges.
  2. chain integrity    - every down_revision resolves, no duplicate revision id, one root.
  3. naming             - NNNN_snake_case_summary.py, zero-padded, unique, no gap from 0001.
  4. declarations       - every label from packages/db/migrations/README.md section 3 is present.
  5. isolation proof    - the 'Tenant isolation:' declaration is filled in.
  6. no open TODO       - no unresolved TODO(...) marker survives in a migration, in
                          particular TODO(retention) and TODO(erasure).
  7. privacy gate       - a migration touching a personal-data column must declare
                          'Personal data: YES', carry filled Retention and Erasure
                          declarations, and be cited by revision id in
                          packages/db/schema/retention.md AND packages/db/schema/erasure.md.
  8. pending            - lists the revisions not yet applied to the target database.

The retention/erasure citation convention: each entry in packages/db/schema/retention.md and
packages/db/schema/erasure.md names the revision id that introduced the column, e.g. "0007_contacts".
That citation is what proves the Definition of Done rule "same change" mechanically.

Inputs (names only; no value is ever printed)
  DATABASE_URL                     read by Alembic; required unless --offline
  MIGRATE_CHECK_TIMEOUT_SECONDS    per-command timeout, default 60

Exit codes
  0  every gate passed (and pending revisions were listed, or --offline was requested)
  1  a gate failed
  2  misuse, or a prerequisite is missing: no alembic.ini, no env.py, no versions/
     directory, no migration at all, no packages/db/schema/retention.md + erasure.md, or no
     alembic executable. "Nothing to check" is a missing prerequisite, never a pass.
  3  the database is unreachable through DATABASE_URL

On exit 2 or 3 no JSON is emitted: the result would describe gates that never ran.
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

# Reads a module-level assignment (revision / down_revision) without executing the file.
read_assignment() {
  local file="$1" name="$2" line value
  line="$(grep -E "^${name}([[:space:]]*:[^=]*)?[[:space:]]*=" "$file" | head -1 || true)"
  [[ -n "$line" ]] || { printf ''; return 0; }
  value="${line#*=}"
  value="${value%%#*}"
  value="${value//[\"\']/}"
  value="${value//[[:space:]]/}"
  [[ "$value" == "None" ]] && value=""
  printf '%s' "$value"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --offline) OFFLINE=true; shift ;;
    --migrations-dir)
      [[ $# -ge 2 ]] || die_misuse "--migrations-dir needs a directory"
      MIGRATIONS_DIR="$2"; shift 2 ;;
    --schema-dir)
      [[ $# -ge 2 ]] || die_misuse "--schema-dir needs a directory"
      SCHEMA_DIR="$2"; shift 2 ;;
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

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || die_env "python3 is required for --json"
fi
command -v timeout >/dev/null 2>&1 || die_env "coreutils 'timeout' is required to bound commands"

# ------------------------------------------------------------------ prerequisites
[[ -d "$MIGRATIONS_DIR" ]] || die_misuse "${MIGRATIONS_DIR} does not exist"
VERSIONS_DIR="${MIGRATIONS_DIR}/versions"
ALEMBIC_INI="${MIGRATIONS_DIR}/alembic.ini"
ENV_PY="${MIGRATIONS_DIR}/env.py"
RETENTION_DOC="${SCHEMA_DIR}/retention.md"
ERASURE_DOC="${SCHEMA_DIR}/erasure.md"

missing=()
[[ -f "$ALEMBIC_INI" ]] || missing+=("${ALEMBIC_INI}")
[[ -f "$ENV_PY" ]] || missing+=("${ENV_PY}")
[[ -d "$VERSIONS_DIR" ]] || missing+=("${VERSIONS_DIR}/")
if [[ ${#missing[@]} -gt 0 ]]; then
  log "error: migration tooling is not in place yet; missing: ${missing[*]}"
  log "Alembic has not been adopted in this repository. Create it with:"
  log "  .venv/bin/pip install alembic && .venv/bin/alembic init ${MIGRATIONS_DIR}"
  log "then commit alembic.ini (single head enforced) and an env.py that reads DATABASE_URL"
  log "by name. Until then there is nothing to gate, which is a missing prerequisite (2),"
  log "not a pass."
  exit 2
fi

missing=()
[[ -f "$RETENTION_DOC" ]] || missing+=("${RETENTION_DOC}")
[[ -f "$ERASURE_DOC" ]] || missing+=("${ERASURE_DOC}")
if [[ ${#missing[@]} -gt 0 ]]; then
  die_misuse "the privacy gate cannot run without ${missing[*]} - create them before the first
 personal-data column exists (db/README.md section 2)"
fi

mapfile -t VERSION_FILES < <(find "$VERSIONS_DIR" -maxdepth 1 -type f -name '*.py' \
  ! -name '__init__.py' | sort)
if [[ ${#VERSION_FILES[@]} -eq 0 ]]; then
  log "error: ${VERSIONS_DIR}/ holds no migration - prerequisite missing, not a pass"
  log "scaffold the first one with: scripts/migrate-new.sh <slug>"
  exit 2
fi

log "${SCRIPT_NAME}: gating ${#VERSION_FILES[@]} migration(s) under ${VERSIONS_DIR}"

# ------------------------------------------------------------------ static gates
declare -A REV_OF_FILE=()
declare -A FILE_OF_REV=()
declare -A DOWN_OF_REV=()
declare -A HAS_CHILD=()
declare -A NUMBER_SEEN=()
NUMBERS=()

for file in "${VERSION_FILES[@]}"; do
  base="$(basename "$file")"
  stem="${base%.py}"
  problems=()

  if [[ ! "$base" =~ ^[0-9]{4}_[a-z][a-z0-9_]*\.py$ ]]; then
    problems+=("name is not NNNN_snake_case_summary.py")
  else
    number="${base:0:4}"
    if [[ -n "${NUMBER_SEEN[$number]:-}" ]]; then
      problems+=("number ${number} is already used by ${NUMBER_SEEN[$number]}")
    else
      NUMBER_SEEN["$number"]="$base"
      NUMBERS+=("$number")
    fi
  fi

  if [[ ${#problems[@]} -eq 0 ]]; then
    record "naming[${base}]" pass "NNNN_snake_case, unique number"
  else
    record "naming[${base}]" fail "${problems[*]}"
  fi

  rev="$(read_assignment "$file" revision)"
  down="$(read_assignment "$file" down_revision)"
  if [[ -z "$rev" ]]; then
    record "chain[${base}]" fail "no module-level 'revision' assignment"
    continue
  fi
  if [[ -n "${FILE_OF_REV[$rev]:-}" ]]; then
    record "chain[${base}]" fail "revision id '${rev}' is already used by ${FILE_OF_REV[$rev]}"
    continue
  fi
  if [[ "$rev" != "$stem" ]]; then
    record "chain[${base}]" fail "revision id '${rev}' must equal the file stem '${stem}' so the
 ordering is readable in a review"
    continue
  fi
  REV_OF_FILE["$file"]="$rev"
  FILE_OF_REV["$rev"]="$base"
  DOWN_OF_REV["$rev"]="$down"
  [[ -n "$down" ]] && HAS_CHILD["$down"]=1
  record "chain[${base}]" pass "revision ${rev}, down_revision ${down:-<root>}"
done

# Contiguous numbering: a gap means a migration was deleted or never committed.
if [[ ${#NUMBERS[@]} -gt 0 ]]; then
  mapfile -t SORTED_NUMBERS < <(printf '%s\n' "${NUMBERS[@]}" | sort)
  expected=1
  gap_detail=""
  for number in "${SORTED_NUMBERS[@]}"; do
    want="$(printf '%04d' "$expected")"
    if [[ "$number" != "$want" ]]; then
      gap_detail="expected ${want}, found ${number}"
      break
    fi
    expected=$((expected + 1))
  done
  if [[ -n "$gap_detail" ]]; then
    record "naming.sequence" fail "numbering is not contiguous from 0001: ${gap_detail}"
  else
    record "naming.sequence" pass "contiguous 0001..$(printf '%04d' $((expected - 1)))"
  fi
fi

# Dangling parents.
dangling=()
for rev in "${!DOWN_OF_REV[@]}"; do
  down="${DOWN_OF_REV[$rev]}"
  [[ -z "$down" ]] && continue
  [[ -n "${FILE_OF_REV[$down]:-}" ]] || dangling+=("${rev} -> ${down}")
done
if [[ ${#dangling[@]} -gt 0 ]]; then
  record "chain.integrity" fail "down_revision does not resolve: ${dangling[*]}"
else
  record "chain.integrity" pass "every down_revision resolves"
fi

# Roots: exactly one revision may have no parent.
roots=()
for rev in "${!DOWN_OF_REV[@]}"; do
  [[ -z "${DOWN_OF_REV[$rev]}" ]] && roots+=("$rev")
done
if [[ ${#roots[@]} -eq 1 ]]; then
  record "chain.root" pass "single root ${roots[0]}"
else
  mapfile -t roots_sorted < <(printf '%s\n' "${roots[@]+"${roots[@]}"}" | sort)
  record "chain.root" fail "${#roots[@]} root revision(s): ${roots_sorted[*]-none}"
fi

# Heads: a revision nobody descends from. More than one is a merge a human must resolve.
heads=()
for rev in "${!FILE_OF_REV[@]}"; do
  [[ -n "${HAS_CHILD[$rev]:-}" ]] || heads+=("$rev")
done
mapfile -t HEADS_SORTED < <(printf '%s\n' "${heads[@]+"${heads[@]}"}" | sort)
if [[ ${#HEADS_SORTED[@]} -eq 1 ]]; then
  record "single_head" pass "head ${HEADS_SORTED[0]}"
else
  record "single_head" fail "${#HEADS_SORTED[@]} heads: ${HEADS_SORTED[*]-none}. This is a merge
 error - a human resolves it with 'alembic merge', the gate never auto-resolves it."
fi

# Declarations, open TODOs, isolation proof, privacy gate.
for file in "${VERSION_FILES[@]}"; do
  base="$(basename "$file")"
  rev="${REV_OF_FILE[$file]:-}"

  absent=()
  for label in "${REQUIRED_LABELS[@]}"; do
    grep -qE "^[[:space:]]*${label}" "$file" || absent+=("${label}")
  done
  if [[ ${#absent[@]} -eq 0 ]]; then
    record "declarations[${base}]" pass "${#REQUIRED_LABELS[@]} required labels present"
  else
    record "declarations[${base}]" fail "docstring is missing: ${absent[*]}"
  fi

  # Open scaffold markers. Reported by marker name and line number only.
  mapfile -t todo_lines < <(grep -nEo 'TODO\([a-z-]+\)' "$file" || true)
  if [[ ${#todo_lines[@]} -eq 0 ]]; then
    record "todo_markers[${base}]" pass "no unresolved scaffold marker"
  else
    record "todo_markers[${base}]" fail "${#todo_lines[@]} unresolved marker(s): \
${todo_lines[*]}"
  fi

  # Each declaration block runs from its own label to the next one, so an empty block is
  # detectable. Parameter expansion only - no parser, nothing executed from the file.
  body="$(cat "$file")"
  isolation="${body#*Tenant isolation:}"
  isolation="${isolation%%Expand/contract phase:*}"
  isolation="${isolation%%Rollback plan:*}"
  if [[ -z "${isolation//[[:space:]]/}" || "$isolation" == "$body" ]]; then
    record "isolation[${base}]" fail "the 'Tenant isolation:' declaration is empty; a new table
 with no isolation statement is rejected (packages/db/migrations/README.md section 5)"
  elif [[ "$isolation" == *'TODO('* ]]; then
    record "isolation[${base}]" fail "the tenant-isolation proof still holds a TODO marker"
  else
    record "isolation[${base}]" pass "tenant-isolation proof present"
  fi

  mapfile -t pd_hits < <(grep -nEoi "\b(${PERSONAL_DATA_NAMES})\b" "$file" \
    | sort -u -t: -k2 || true)
  pd_declaration="${body#*Personal data:}"
  pd_declaration="${pd_declaration%%Retention:*}"
  declares_pd="undecided"
  if [[ "$pd_declaration" =~ ^[[:space:]]*YES ]]; then
    declares_pd="yes"
  elif [[ "$pd_declaration" =~ ^[[:space:]]*(NO|Not[[:space:]]applicable) ]]; then
    declares_pd="no"
  fi

  if [[ "$declares_pd" == "undecided" ]]; then
    record "privacy_gate[${base}]" fail "the 'Personal data:' declaration is neither YES nor
 NO. Unknown sensitivity is treated as Sensitive: an unanswered question is not a NO."
    continue
  fi
  if [[ ${#pd_hits[@]} -eq 0 && "$declares_pd" == "no" ]]; then
    record "privacy_gate[${base}]" pass "no personal-data column name detected, declared NO"
    continue
  fi

  pd_problems=()
  if [[ "$declares_pd" == "no" ]]; then
    pd_problems+=("column name(s) look like personal data (${pd_hits[*]}) but the docstring
 declares 'Personal data: NO' - rename, or declare YES with retention and erasure")
  fi

  retention_block="${body#*Retention:}"
  retention_block="${retention_block%%Erasure:*}"
  erasure_block="${body#*Erasure:}"
  erasure_block="${erasure_block%%Tenant isolation:*}"
  if [[ -z "${retention_block//[[:space:]]/}" || "$retention_block" == "$body" ]]; then
    pd_problems+=("the 'Retention:' declaration is missing or empty")
  elif [[ "$retention_block" == *'TODO('* ]]; then
    pd_problems+=("the 'Retention:' declaration is unresolved")
  fi
  if [[ -z "${erasure_block//[[:space:]]/}" || "$erasure_block" == "$body" ]]; then
    pd_problems+=("the 'Erasure:' declaration is missing or empty")
  elif [[ "$erasure_block" == *'TODO('* ]]; then
    pd_problems+=("the 'Erasure:' declaration is unresolved")
  fi

  if [[ -n "$rev" ]]; then
    grep -qF -- "$rev" "$RETENTION_DOC" \
      || pd_problems+=("${RETENTION_DOC} does not cite revision ${rev}")
    grep -qF -- "$rev" "$ERASURE_DOC" \
      || pd_problems+=("${ERASURE_DOC} does not cite revision ${rev}")
  fi

  if [[ ${#pd_problems[@]} -eq 0 ]]; then
    record "privacy_gate[${base}]" pass \
      "personal data declared, retention and erasure filled and cited for ${rev}"
  else
    record "privacy_gate[${base}]" fail "${pd_problems[*]}"
  fi
done

# ------------------------------------------------------------------ pending revisions
if [[ "$OFFLINE" == true ]]; then
  record "pending" skip "--offline: pending revisions NOT verified against a database"
else
  ALEMBIC=""
  if [[ -x ".venv/bin/alembic" ]]; then
    ALEMBIC=".venv/bin/alembic"
  elif command -v alembic >/dev/null 2>&1; then
    ALEMBIC="$(command -v alembic)"
  fi
  if [[ -z "$ALEMBIC" ]]; then
    log "error: no alembic executable (.venv/bin/alembic or alembic on PATH)"
    log "install it with: .venv/bin/pip install alembic"
    log "or re-run with --offline to assert the static gates only"
    exit 2
  fi
  [[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is not set (name only; the value is
 never printed). Re-run with --offline for the static gates."

  current=""
  attempt=1
  probe_out=""
  while [[ "$attempt" -le "$CONNECT_ATTEMPTS" ]]; do
    if probe_out="$(timeout "$TIMEOUT_SECONDS" "$ALEMBIC" -c "$ALEMBIC_INI" current 2>&1)"; then
      break
    fi
    probe_out=""
    log "  ..   database probe attempt ${attempt}/${CONNECT_ATTEMPTS} failed"
    attempt=$((attempt + 1))
    [[ "$attempt" -le "$CONNECT_ATTEMPTS" ]] && sleep $((attempt * 2))
  done
  if [[ -z "$probe_out" ]]; then
    die_env "the database named by DATABASE_URL is unreachable (host and credentials withheld)
 after ${CONNECT_ATTEMPTS} attempts"
  fi
  current="$(grep -Eo '^[0-9a-z_]+' <<<"$probe_out" | head -1 || true)"

  pending=()
  if [[ ${#HEADS_SORTED[@]} -eq 1 ]]; then
    cursor="${HEADS_SORTED[0]}"
    while [[ -n "$cursor" && "$cursor" != "$current" ]]; do
      pending=("$cursor" "${pending[@]+"${pending[@]}"}")
      cursor="${DOWN_OF_REV[$cursor]:-}"
    done
    if [[ -n "$current" && -z "$cursor" ]]; then
      record "pending" fail "the applied revision '${current}' is not in this chain - the
 database was migrated by a different revision set; do not upgrade, investigate first"
    else
      record "pending" pass "${#pending[@]} pending: ${pending[*]-none}"
    fi
  else
    record "pending" fail "cannot list pending revisions while the chain has multiple heads"
  fi
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} gate(s) failed"
  exit 1
fi
log "${SCRIPT_NAME}: migration chain is reviewable and the privacy declarations are complete"
exit 0
