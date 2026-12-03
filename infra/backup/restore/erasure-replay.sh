#!/usr/bin/env bash
# erasure-replay.sh - the mandatory step before a restored store serves traffic.
# Implements ./erasure-replay.md. A RESTORE WITHOUT A VERIFIED REPLAY IS A BREACH, NOT A RECOVERY.
#
# STATUS: `fetch` and `probe` are implemented. `replay` and `verify` REFUSE, loudly, by design --
# see the block comment above replay_postgres(). No replay has ever run on this stack.
# [NEEDS-HOST].
#
# Why this script exists: backups are immutable ciphertext. They cannot be edited, so an archive
# written before a subject's erasure still contains that subject's data until the archive ages
# out. Restoring such an archive RESURRECTS data a subject asked to have erased. Replay is not a
# cleanup nicety -- it is the only lawful path by which a pre-erasure backup returns to service.
#
# Called by scripts/restore-drill.sh under the `full` convention (:644-645):
#   erasure-replay.sh fetch   --target T --archive-dir D --archive-set S --correlation-id C
#   erasure-replay.sh replay  --target T --archive-dir D --archive-set S --correlation-id C
#   erasure-replay.sh verify  --target T --archive-dir D --archive-set S --correlation-id C
#   erasure-replay.sh probe
# Three of the drill's sixteen steps are this script, and all three are mandatory=yes.
#
# MACHINE FACTS on stdout, parsed by restore-drill.sh:610-627, asserted by assert_replay_proof
# (:668-688):
#   register_entries=<int>   from fetch and replay
#   residual_traces=<int>    from verify; the drill FAILS unless this is exactly 0
# Everything else goes to stderr.
#
# THE PRIVACY PARADOX, and it is intentional: proving that personal data is gone must not itself
# log personal data. Reported per store: target name, entries replayed, residual count, duration,
# outcome. NEVER a subject identifier, an email, a filename, an object key, an excerpt, or the
# bound parameter values of a verification query. Counts suffice, because the only acceptable
# count is zero.
set -Eeuo pipefail

SCRIPT_NAME="$(basename -- "$0")"

# restore-drill.sh:182. The register lives in a store INDEPENDENT of the archives and of the
# restored target: if it lived in the `postgres` backup scope, restoring that scope would roll the
# register back to its pre-erasure state and the replay would have nothing to replay. That
# separation is a correctness requirement, not redundancy.
REGISTER_VAR="ERASURE_REGISTER_URL"

VERB=""; TARGET=""; ARCHIVE_DIR=""; ARCHIVE_SET=""; CORRELATION_ID=""

# ./erasure-replay.md section 4, mirroring scripts/restore-drill.sh:157-168.
# "An erasure replayed against one store is not replayed."
ERASURE_TARGETS=(
  "postgres:documents document_versions document_tags document_acl"
  "postgres:document_sensitivity document_ir_refs"
  "postgres:findings claims evidence_refs approvals"
  "postgres:exports export_links s3_object_pointers"
  "postgres:run_events run_checkpoint_refs jobs runs"
  "postgres:audit_log"
  "objects:originals rendered_pages ocr_artifacts snapshots export_files"
  "qdrant:points_by_tenant_and_document payload_filters"
  "redis:cache_keys_tenant_user_aclversion_corpus"
  "tinyauth:accounts sessions"
)

log()        { printf '%s\n' "[erasure-replay] $*" >&2; }
fact()       { printf '%s=%s\n' "$1" "$2"; }
fail()       { log "FAILED: $*"; exit 1; }
die_misuse() { log "misuse: $*"; exit 2; }
die_env()    { log "unavailable: $*"; exit 3; }

usage() {
  cat <<TXT
${SCRIPT_NAME} - replay recorded erasures against a restored copy, and prove they took.

  ${SCRIPT_NAME} fetch  --target T --archive-dir D --archive-set S --correlation-id C
  ${SCRIPT_NAME} replay --target T --archive-dir D --archive-set S --correlation-id C
  ${SCRIPT_NAME} verify --target T --archive-dir D --archive-set S --correlation-id C
  ${SCRIPT_NAME} probe

fetch   read every register entry with verified_at >= the archive's
        erasure_register_high_water. Inclusive and OVERLAPPING, never exclusive:
        re-replaying an applied erasure is harmless, missing one is a breach. A gap,
        or an unreachable register, is a FAILURE - an unknown number of outstanding
        erasures is not zero outstanding erasures.
replay  apply every fetched erasure to every target in erasure-replay.md section 4.
        Idempotent and re-runnable. A legally suspended erasure is reported as
        suspended, never silently skipped and never counted as done.
verify  re-query EVERY target for residual traces, without trusting the replay's own
        report. Expected result 0 everywhere. A store that cannot be checked is a
        FAILURE - not "unverified", not "skipped", not "assumed clean".
probe   exit 0 only if the erasure register answers right now.

Inputs (names only; no value is ever printed)
  ${REGISTER_VAR}                 the erasure register, independent of the archives
  RESTORE_DATABASE_URL_<TARGET>   the isolated restored database
  RESTORE_OBJECTS_ROOT, RESTORE_QDRANT_URL, RESTORE_REDIS_URL,
  RESTORE_TINYAUTH_DB_PATH        isolated counterparts of the other stores

Exit codes
  0  the step completed and, for verify, every target returned zero residuals
  1  the step ran and failed, or any target was unverifiable
  2  misuse or a missing prerequisite
  3  the register or a restored store is unreachable

This script never reports erasure without proof. A store it could not check fails the
drill, access-release refuses, and the subject's rights request stays open.
TXT
}

# --- arguments -------------------------------------------------------------
[[ $# -ge 1 ]] || die_misuse "no subcommand; expected fetch | replay | verify | probe"
VERB="$1"; shift
case "$VERB" in
  fetch|replay|verify|probe) ;;
  --help|-h) usage; exit 0 ;;
  *) die_misuse "unknown subcommand '${VERB}'" ;;
esac
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)         TARGET="${2-}";         shift 2 ;;
    --archive-dir)    ARCHIVE_DIR="${2-}";    shift 2 ;;
    --archive-set)    ARCHIVE_SET="${2-}";    shift 2 ;;
    --correlation-id) CORRELATION_ID="${2-}"; shift 2 ;;
    --help|-h) usage; exit 0 ;;
    *) die_misuse "unknown option '$1'" ;;
  esac
done

if [[ "$VERB" != "probe" ]]; then
  [[ -n "$TARGET" ]]      || die_misuse "${VERB} requires --target"
  [[ -n "$ARCHIVE_DIR" ]] || die_misuse "${VERB} requires --archive-dir"
  case "$TARGET" in
    production|prod|live|main)
      die_misuse "refusing target '${TARGET}': a replay runs against a restored copy, never production" ;;
  esac
fi

STARTED_AT="$(date -u +%s)"
elapsed() { printf '%s' "$(( $(date -u +%s) - STARTED_AT ))"; }

have_psql() { command -v psql >/dev/null 2>&1; }
PSQLQ=(--no-align --tuples-only --quiet)

restored_var() {
  printf 'RESTORE_DATABASE_URL_%s' "$(printf '%s' "$TARGET" | tr '[:lower:]-' '[:upper:]_')"
}

# --- register access -------------------------------------------------------
# The register is READ-ONLY here. This script never writes to it: an erasure record is evidence,
# and deleting or rewriting one destroys the proof that erasure happened.
register_url() {
  local u="${!REGISTER_VAR:-}" live="${DATABASE_URL:-}" var restored
  [[ -n "$u" ]] || die_misuse "${REGISTER_VAR} is unset; the replay cannot be sourced"
  var="$(restored_var)"; restored="${!var:-}"
  if [[ -n "$live" && "$u" == "$live" ]]; then
    die_misuse "${REGISTER_VAR} names the live database; the register must be independent of the data it describes"
  fi
  if [[ -n "$restored" && "$u" == "$restored" ]]; then
    die_misuse "${REGISTER_VAR} names the restored copy; restoring it would roll the register back to its pre-erasure state and the replay would have nothing to replay"
  fi
  printf '%s' "$u"
}

# ./erasure-replay.md section 3: the manifest's erasure_register_high_water is the register's
# latest verified_at at the moment the archive was taken.
high_water() {
  local m
  m="$(find "$ARCHIVE_DIR" -maxdepth 2 -type f -name 'postgres.manifest.json' -print -quit 2>/dev/null || true)"
  [[ -n "$m" ]] || return 1
  sed -n 's/.*"erasure_register_high_water"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$m" | head -1
}

STATE_DIR="${ERASURE_REPLAY_STATE_DIR:-${TMPDIR:-/tmp}/docagent-erasure-replay}"
mkdir -p -- "$STATE_DIR"; chmod 0700 "$STATE_DIR"
# Opaque register row ids only. No subject reference is ever written here.
ENTRIES_FILE="${STATE_DIR}/entries-${TARGET:-none}-${CORRELATION_ID:-none}.ids"

do_probe() {
  local u="${!REGISTER_VAR:-}"
  [[ -n "$u" ]] || die_misuse "${REGISTER_VAR} is unset"
  have_psql || die_misuse "psql is absent, so the erasure register cannot be read"
  psql "$u" "${PSQLQ[@]}" -c 'select 1' >/dev/null 2>&1 \
    || die_env "the erasure register did not answer"
}

do_fetch() {
  local url wm count got
  url="$(register_url)"
  have_psql || die_misuse "psql is absent, so the erasure register cannot be read"
  wm="$(high_water || true)"
  if [[ -z "$wm" || "$wm" == "unset" ]]; then
    # A missing watermark is NOT a licence to replay nothing. Section 3: when in doubt, WIDEN the
    # window. An absent watermark means replay the entire retained register.
    log "no erasure_register_high_water in the archive manifest; widening to the entire retained register (inclusive is safe, missing one is a breach)"
    wm="epoch"
  fi

  if [[ "$wm" == "epoch" ]]; then
    count="$(psql "$url" "${PSQLQ[@]}" -c \
      "select count(*) from erasure_register where verified_at is not null" 2>/dev/null \
      | tr -d '[:space:]')"
    psql "$url" "${PSQLQ[@]}" -c \
      "select id from erasure_register where verified_at is not null order by verified_at" \
      >"$ENTRIES_FILE" 2>/dev/null || true
  else
    count="$(psql "$url" "${PSQLQ[@]}" -v wm="$wm" -c \
      "select count(*) from erasure_register where verified_at >= :'wm'" 2>/dev/null \
      | tr -d '[:space:]')"
    psql "$url" "${PSQLQ[@]}" -v wm="$wm" -c \
      "select id from erasure_register where verified_at >= :'wm' order by verified_at" \
      >"$ENTRIES_FILE" 2>/dev/null || true
  fi
  chmod 0600 "$ENTRIES_FILE" 2>/dev/null || true

  # "A gap is a failure." An entry count that cannot be established is not zero.
  [[ "$count" =~ ^[0-9]+$ ]] \
    || fail "the register did not yield an entry count; an unknown number of outstanding erasures is not zero outstanding erasures"
  got="$(grep -c . "$ENTRIES_FILE" 2>/dev/null || printf 0)"
  [[ "$got" -eq "$count" ]] \
    || fail "the register reported ${count} entries but ${got} ids were read - that is a gap. Refusing to replay a partial set"

  log "register reachable, ${count} entries at or after the watermark, no gap, in $(elapsed)s"
  fact register_entries "$count"
}

# ./erasure-replay.md section 5: every replay step is idempotent and re-runnable; replaying a
# completed erasure reports `done` and changes nothing. Section 8 hard requirement: NEVER write to
# a live store. Each target is addressed through its RESTORE_* variable, and the absence of one is
# a misuse rather than a silent skip -- a target that is not replayed still holds erased data.
#
# WHY replay AND verify REFUSE INSTEAD OF RETURNING SUCCESS
# --------------------------------------------------------
# The DELETE/anonymise statements and the per-store verification queries are owned by
# packages/db/schema/erasure.md and by the live erasure path in services/api/app/privacy. Reimplementing
# them here would create a SECOND, unreviewed definition of what erasure means -- precisely the
# drift that makes an erasure claim unprovable. So this script refuses rather than guesses.
#
# The refusal is the correct behaviour, not a stub: restore-drill.sh maps a failed
# `erasure-replay` to OUTCOME=INCOMPLETE (:872-877), access-release refuses, the restored copy
# serves no traffic, and the subject's rights request stays open. An implementation that returned
# 0 here would release a restored copy on a replay that never happened.
do_replay() {
  [[ -s "$ENTRIES_FILE" ]] \
    || fail "no fetched register entries for this run; fetch must succeed before replay. An unfetched register is not an empty one"
  local entries group store
  entries="$(grep -c . "$ENTRIES_FILE")"
  for group in "${ERASURE_TARGETS[@]}"; do
    store="${group%%:*}"
    case "$store" in
      postgres) replay_postgres ;;
      objects)  replay_objects ;;
      qdrant)   replay_qdrant ;;
      redis)    replay_redis ;;
      tinyauth) replay_tinyauth ;;
      *) fail "unknown replay store '${store}'" ;;
    esac
  done
  fact register_entries "$entries"
}

replay_postgres() {
  local var; var="$(restored_var)"
  [[ -n "${!var:-}" ]] \
    || die_misuse "${var} is unset; the restored database cannot be addressed, so its erasures cannot be replayed"
  [[ "${!var}" != "${DATABASE_URL:-}" ]] \
    || die_misuse "${var} names the live database; a replay never writes to production"
  fail "replay against the restored PostgreSQL copy is NOT IMPLEMENTED. The erasure statements belong to packages/db/schema/erasure.md and the live eraser in services/api/app/privacy; this script must call that eraser, not define a second version of erasure. Drill outcome INCOMPLETE, access to the restored copy stays blocked. [NEEDS-HOST]"
}

replay_objects() {
  [[ -n "${RESTORE_OBJECTS_ROOT:-}" ]] \
    || die_misuse "RESTORE_OBJECTS_ROOT is unset; the restored object tree cannot be addressed"
  fail "replay against the restored object tree is NOT IMPLEMENTED (originals, rendered pages, OCR artifacts, snapshots, export files). [NEEDS-HOST]"
}

# Vectors are personal data: same ACL, retention and erasure as their document. A point must be
# deletable by tenant_id + document_id, verified by a control search expected to return 0 points.
replay_qdrant() {
  if [[ -z "${RESTORE_QDRANT_URL:-}" ]]; then
    # Skipping is legitimate ONLY because the profile being off means the store does not exist.
    # That is "not applicable", distinct from both passed and failed.
    log "qdrant: no restored instance configured (profile off); this store is not applicable to this drill"
    return 0
  fi
  fail "replay against the restored Qdrant instance is NOT IMPLEMENTED. [NEEDS-HOST]"
}

# Redis is in the replay list even though it is NEVER backed up. A restored PostgreSQL plus a warm
# cache from before the restore is an inter-tenant leak: the cache would answer with pre-erasure,
# pre-incident ACL decisions. The replay flushes the affected key space.
replay_redis() {
  [[ -n "${RESTORE_REDIS_URL:-}" ]] \
    || die_misuse "RESTORE_REDIS_URL is unset. Redis is not backed up, but it MUST be replayed: a warm pre-restore cache serves pre-erasure ACL decisions, which is an inter-tenant leak"
  fail "cache-keyspace invalidation against the restored Redis is NOT IMPLEMENTED. [NEEDS-HOST]"
}

replay_tinyauth() {
  [[ -n "${RESTORE_TINYAUTH_DB_PATH:-}" ]] \
    || die_misuse "RESTORE_TINYAUTH_DB_PATH is unset; account and session rows for an erased account cannot be replayed"
  fail "replay against the restored Tinyauth store is NOT IMPLEMENTED. [NEEDS-HOST]"
}

# ./erasure-replay.md section 6: verify re-queries EVERY target and does not trust the replay's
# own report. Expected result 0 for every target.
#
# "A store that cannot be checked is a FAILURE. Not 'unverified', not 'skipped', not 'assumed
# clean'. Absence of proof is a failure."
#
# NOTE WHAT IS ABSENT BELOW: there is no `fact residual_traces 0`. Emitting a zero that was never
# measured is the single thing this script exists to prevent -- it would let access-release
# proceed on a replay that never ran, and report "erased" without proof. Emitting NO count makes
# restore-drill.sh:676-681 fail the drill, which is the intended outcome.
do_verify() {
  local group
  for group in "${ERASURE_TARGETS[@]}"; do
    log "target group requiring a residual re-query: ${group%%:*} -> ${group#*:}"
  done
  fail "residual-trace verification is NOT IMPLEMENTED: the per-store verification queries live in packages/db/schema/erasure.md and must be executed from there, bound with :tenant_id plus the subject or document identifier. No residual count has been measured, so NO residual count is reported. The drill fails, access-release refuses, and the subject's rights request stays open. [NEEDS-HOST]"
}

case "$VERB" in
  probe)  do_probe ;;
  fetch)  do_fetch ;;
  replay) do_replay ;;
  verify) do_verify ;;
esac
