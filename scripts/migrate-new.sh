#!/usr/bin/env bash
# Scaffold one Alembic migration carrying every declaration packages/db/migrations/README.md requires.
# Writes exactly one new file under packages/db/migrations/versions/ and never touches a database.
#
# The scaffold is deliberately unusable until a human fills it in: every declaration starts
# as a literal TODO(...) marker that scripts/migrate-check.sh rejects. A migration that adds
# a personal-data column without its retention and erasure entries is the failure mode this
# project refuses to ship, so the markers are not a convenience - they are the gate's input.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"

REPO_ROOT=""
MIGRATIONS_DIR="packages/db/migrations"
SLUG=""
PERSONAL_DATA="undecided"
PHASE=""
DRY_RUN=false

usage() {
  cat <<'TXT'
migrate-new.sh - scaffold a migration with the required docstring declarations

Usage:
  scripts/migrate-new.sh <slug> [options]

Arguments:
  <slug>               snake_case summary of the one logical change, e.g.
                       add_findings_severity_index. Becomes NNNN_<slug>.py and the
                       revision id. 3-60 chars, ^[a-z][a-z0-9_]*$, no trailing '_'.

Options:
  --help               Show this help and exit 0. Touches nothing.
  --personal-data      The change adds a column or store holding personal data. Pre-fills
                       'Personal data: YES' and leaves TODO(retention) / TODO(erasure) that
                       the author MUST replace - migrate-check.sh fails while they survive.
  --no-personal-data   The change adds no personal data. Pre-fills 'Personal data: NO'.
  --phase P            Expand/contract phase: expand | backfill | contract | none.
  --dry-run            Print the scaffold on stdout and write nothing.
  --migrations-dir D   Migration root (default: packages/db/migrations).
  --repo-root DIR      Repository root (default: the parent of scripts/).

Without --personal-data or --no-personal-data the declaration is left as
TODO(personal-data): the author has to decide explicitly. Unknown sensitivity is treated as
sensitive, so "I forgot to say" must not pass as "no personal data".

What the scaffold declares (packages/db/migrations/README.md section 3)
  Purpose · Tables and columns · Personal data · Retention · Erasure · Tenant isolation ·
  Expand/contract phase · Rollback plan.

After scaffolding you must
  1. replace every TODO(...) marker;
  2. for a personal-data column, add its row to packages/db/schema/retention.md AND
     packages/db/schema/erasure.md in THIS change, each citing the revision id - the citation is
     what migrate-check.sh verifies;
  3. fill a rollback plan from packages/db/migrations/rollback/plan-template.md;
  4. run scripts/migrate-check.sh --offline and get a green result.

Exit codes
  0  the scaffold was written (or printed, with --dry-run)
  1  the revision chain already has multiple heads - merge them first, by hand
  2  misuse, or a prerequisite is missing: no alembic.ini, no env.py, no versions/
     directory, a bad slug, or the target file already exists
  3  not used: this script never contacts an environment
TXT
}

log() { printf '%s\n' "$*" >&2; }
die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_gate() { log "error: $*"; exit 1; }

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
    --personal-data) PERSONAL_DATA="yes"; shift ;;
    --no-personal-data) PERSONAL_DATA="no"; shift ;;
    --dry-run) DRY_RUN=true; shift ;;
    --phase)
      [[ $# -ge 2 ]] || die_misuse "--phase needs a value"
      PHASE="$2"; shift 2 ;;
    --migrations-dir)
      [[ $# -ge 2 ]] || die_misuse "--migrations-dir needs a directory"
      MIGRATIONS_DIR="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    -*) die_misuse "unknown option: $1" ;;
    *)
      [[ -z "$SLUG" ]] || die_misuse "only one slug is accepted (got '${SLUG}' and '$1')"
      SLUG="$1"; shift ;;
  esac
done

[[ -n "$SLUG" ]] || die_misuse "a slug is required, e.g. '${SCRIPT_NAME} add_findings_severity'"
[[ "$SLUG" =~ ^[a-z][a-z0-9_]{2,59}$ ]] \
  || die_misuse "slug must match ^[a-z][a-z0-9_]{2,59}$ (got '${SLUG}')"
[[ "$SLUG" != *__* && "$SLUG" != *_ ]] \
  || die_misuse "slug must not end with '_' or contain '__'"

case "$PHASE" in
  ''|expand|backfill|contract|none) : ;;
  *) die_misuse "--phase must be expand, backfill, contract or none (got '${PHASE}')" ;;
esac

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

VERSIONS_DIR="${MIGRATIONS_DIR}/versions"
missing=()
[[ -f "${MIGRATIONS_DIR}/alembic.ini" ]] || missing+=("${MIGRATIONS_DIR}/alembic.ini")
[[ -f "${MIGRATIONS_DIR}/env.py" ]] || missing+=("${MIGRATIONS_DIR}/env.py")
[[ -d "$VERSIONS_DIR" ]] || missing+=("${VERSIONS_DIR}/")
if [[ ${#missing[@]} -gt 0 ]]; then
  log "error: Alembic is not in place yet; missing: ${missing[*]}"
  log "A scaffold placed now could not join a revision chain, so this is a prerequisite:"
  log "  .venv/bin/pip install alembic && .venv/bin/alembic init ${MIGRATIONS_DIR}"
  log "Then commit alembic.ini with a single head enforced and an env.py that reads"
  log "DATABASE_URL by name (never an inline URL), and re-run this script."
  exit 2
fi

# ------------------------------------------------------------------ position in the chain
mapfile -t VERSION_FILES < <(find "$VERSIONS_DIR" -maxdepth 1 -type f -name '*.py' \
  ! -name '__init__.py' | sort)

declare -A FILE_OF_REV=()
declare -A HAS_CHILD=()
MAX_NUMBER=0
for file in "${VERSION_FILES[@]+"${VERSION_FILES[@]}"}"; do
  base="$(basename "$file")"
  [[ "$base" =~ ^([0-9]{4})_ ]] || die_misuse "existing file '${base}' breaks the
 NNNN_snake_case naming convention; fix it before adding a migration"
  number="${BASH_REMATCH[1]}"
  (( 10#$number > MAX_NUMBER )) && MAX_NUMBER=$((10#$number))
  rev="$(read_assignment "$file" revision)"
  [[ -n "$rev" ]] || die_misuse "existing file '${base}' has no 'revision' assignment"
  FILE_OF_REV["$rev"]="$base"
  down="$(read_assignment "$file" down_revision)"
  [[ -n "$down" ]] && HAS_CHILD["$down"]=1
done

heads=()
for rev in "${!FILE_OF_REV[@]}"; do
  [[ -n "${HAS_CHILD[$rev]:-}" ]] || heads+=("$rev")
done
mapfile -t HEADS_SORTED < <(printf '%s\n' "${heads[@]+"${heads[@]}"}" | sort)

DOWN_REVISION=""
if [[ ${#VERSION_FILES[@]} -eq 0 ]]; then
  log "${SCRIPT_NAME}: no migration yet - this one becomes the root revision"
elif [[ ${#HEADS_SORTED[@]} -eq 1 ]]; then
  DOWN_REVISION="${HEADS_SORTED[0]}"
else
  die_gate "the chain has ${#HEADS_SORTED[@]} heads (${HEADS_SORTED[*]-none}). Merge them by
 hand with 'alembic merge' and review the result; a scaffold must never pick a parent for you."
fi

NUMBER="$(printf '%04d' $((MAX_NUMBER + 1)))"
REVISION="${NUMBER}_${SLUG}"
TARGET="${VERSIONS_DIR}/${REVISION}.py"
[[ -e "$TARGET" ]] && die_misuse "${TARGET} already exists - pick another slug"
[[ -z "${FILE_OF_REV[$REVISION]:-}" ]] \
  || die_misuse "revision id '${REVISION}' is already used by ${FILE_OF_REV[$REVISION]}"

# ------------------------------------------------------------------ declaration bodies
PHASE_VALUE="${PHASE:-TODO(phase): expand | backfill | contract | none}"

case "$PERSONAL_DATA" in
  yes)
    PD_VALUE="YES"
    RETENTION_BODY="$(cat <<'BODY'
    TODO(retention): one line per personal-data column, exactly as added to
      packages/db/schema/retention.md in THIS change, citing this revision id:
        <table>.<column> -> <duration> -> <end-of-life action>
BODY
)"
    ERASURE_BODY="$(cat <<'BODY'
    TODO(erasure): one line per personal-data column, exactly as added to
      packages/db/schema/erasure.md in THIS change, citing this revision id:
        <table>.<column> -> <erasure action> -> <verification query>
BODY
)"
    ;;
  no)
    PD_VALUE="NO"
    RETENTION_BODY="    Not applicable: this migration adds no column holding personal data."
    ERASURE_BODY="    Not applicable: this migration adds no column holding personal data."
    ;;
  *)
    PD_VALUE="TODO(personal-data): YES or NO - decide explicitly. Unknown sensitivity is
      treated as Sensitive, so an unanswered question is not a NO."
    RETENTION_BODY="$(cat <<'BODY'
    TODO(retention): if any column above holds personal data, add its row to
      packages/db/schema/retention.md in THIS change (citing this revision id) and repeat it here:
        <table>.<column> -> <duration> -> <end-of-life action>
      Otherwise write: Not applicable.
BODY
)"
    ERASURE_BODY="$(cat <<'BODY'
    TODO(erasure): if any column above holds personal data, add its row to
      packages/db/schema/erasure.md in THIS change (citing this revision id) and repeat it here:
        <table>.<column> -> <erasure action> -> <verification query>
      Otherwise write: Not applicable.
BODY
)"
    ;;
esac

DOWN_LITERAL="None"
[[ -n "$DOWN_REVISION" ]] && DOWN_LITERAL="\"${DOWN_REVISION}\""

render() {
  cat <<PY
"""${SLUG//_/ }

    Purpose: TODO(purpose): the domain and the intent, not the mechanism.

    Tables and columns: TODO(tables): every table and column created, altered or dropped,
      one per line.

    Personal data: ${PD_VALUE}

    Retention:
${RETENTION_BODY}

    Erasure:
${ERASURE_BODY}

    Tenant isolation: TODO(isolation): for every table created or altered, state that
      tenant_id is present and NOT NULL, that each foreign key is composite so a child row
      cannot point at another tenant's parent, that every new index leads with tenant_id,
      and which inter-tenant leak test now covers the new read path (failing before this
      change, passing after).

    Expand/contract phase: ${PHASE_VALUE}

    Rollback plan: TODO(rollback): the authoritative recovery path, from
      packages/db/migrations/rollback/plan-template.md. A compensating migration, a restore plus
      erasure replay, or a documented acceptance that the change is irreversible.
      "We can downgrade" is not a plan if the downgrade drops data.

    Revision ID: ${REVISION}
    Revises: ${DOWN_REVISION:-<root>}
"""

from alembic import op
import sqlalchemy as sa

revision = "${REVISION}"
down_revision = ${DOWN_LITERAL}
branch_labels = None
depends_on = None

# Long DDL takes a lock; failing fast beats stalling the API plane.
LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "60s"


def _bound_locks() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")


def upgrade() -> None:
    _bound_locks()
    raise NotImplementedError(
        "TODO(ddl): one logical change, no data migration mixed in. Index creation uses"
        " CREATE INDEX CONCURRENTLY outside the transaction; a new constraint is added"
        " NOT VALID and validated separately."
    )


def downgrade() -> None:
    # Forward-only policy: write a downgrade only where it is genuinely reversible and
    # loses no row. Otherwise leave this raising and rely on the Rollback plan above.
    raise NotImplementedError(
        "TODO(ddl): implement a lossless downgrade, or state in the Rollback plan that"
        " this change is irreversible and how recovery actually happens."
    )
PY
}

if [[ "$DRY_RUN" == true ]]; then
  log "${SCRIPT_NAME}: dry run - would write ${TARGET}"
  render
  exit 0
fi

render > "$TARGET"
log "${SCRIPT_NAME}: wrote ${TARGET}"
log ""
log "Revision id : ${REVISION}"
log "Parent      : ${DOWN_REVISION:-<root>}"
log "Personal data declared: ${PERSONAL_DATA}"
log ""
log "Next, in THIS change:"
log "  1. replace every TODO(...) marker in the file;"
if [[ "$PERSONAL_DATA" != "no" ]]; then
  log "  2. for each personal-data column, add a row to packages/db/schema/retention.md and"
  log "     packages/db/schema/erasure.md, each citing the revision id '${REVISION}';"
else
  log "  2. no personal data declared - if that changes, the retention and erasure rows"
  log "     land in the same change, citing '${REVISION}';"
fi
log "  3. fill the rollback plan from packages/db/migrations/rollback/plan-template.md;"
log "  4. extend the inter-tenant leak test for any new read path;"
log "  5. run: scripts/migrate-check.sh --offline"
printf '%s\n' "$TARGET"
exit 0
