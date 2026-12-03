#!/usr/bin/env bash
# verify-counts.sh - restore step 10. Compare what was restored against what the archive said it
# contained. Called by scripts/restore-drill.sh:140 under the `full` convention (:644-645):
#
#   verify-counts.sh --target T --archive-dir D --archive-set S --correlation-id C
#
# STATUS: written, NEVER EXECUTED. No restore has happened on this stack. [NEEDS-HOST].
#
# What this step is for, and what it is NOT for:
#   IS      proving the restored copy holds the same COUNTS the manifest recorded at archive time.
#           A restore that silently dropped a table, half the objects or a collection is a restore
#           that looks successful and is not.
#   IS NOT  proving erasure. That is `erasure-replay.sh verify`, which runs after this and is the
#           only step entitled to say a subject's data is gone. Matching counts after a replay are
#           expected to DIFFER from the archive for erased rows, which is why the two steps are
#           separate and ordered.
#
# Counts come from the PLAINTEXT manifests -- that is why those manifests exist: a restore must
# know what it is restoring before it can decrypt anything (../encryption.md section 4).
#
# PRIVACY: counts and store names only. Never a filename, an object key, a row value, a tenant
# reference, or any part of a connection string.
set -Eeuo pipefail

SCRIPT_NAME="$(basename -- "$0")"
TARGET=""; ARCHIVE_DIR=""; ARCHIVE_SET=""; CORRELATION_ID=""

log()        { printf '%s\n' "[verify-counts] $*" >&2; }
fail()       { log "FAILED: $*"; exit 1; }
die_misuse() { log "misuse: $*"; exit 2; }
die_env()    { log "unavailable: $*"; exit 3; }

usage() {
  cat <<TXT
${SCRIPT_NAME} - restore step 10: the restored copy's counts match the archive manifests.

  ${SCRIPT_NAME} --target T --archive-dir D --archive-set S --correlation-id C

Per scope, re-count the restored store and compare against the archive manifest:

  postgres  table count          vs table_count
  objects   object count         vs object_count
  tinyauth  table and row totals vs table_count, row_count_total
  qdrant    collections, points  vs collection_count, point_count_total
  config    file entry count     vs entry_count

A mismatch is FAILED. A count that cannot be established is ALSO failed: absence of proof is not
proof. A scope whose manifest is missing is failed too - a restore nobody can describe is not a
verified restore. `qdrant` is skipped only when the profile is off, which is NOT APPLICABLE
rather than passed.

Inputs (names only; no value is ever printed)
  RESTORE_DATABASE_URL_<TARGET>  RESTORE_OBJECTS_ROOT  RESTORE_QDRANT_URL
  RESTORE_TINYAUTH_DB_PATH       RESTORE_CONFIG_DIR

Exit codes
  0  every restored scope's counts match its manifest
  1  a count mismatched, or a count could not be established
  2  misuse or a missing prerequisite
  3  a restored store is unreachable
TXT
}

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

[[ -n "$TARGET" ]]      || die_misuse "--target is required"
[[ -n "$ARCHIVE_DIR" ]] || die_misuse "--archive-dir is required"
[[ -d "$ARCHIVE_DIR" ]] || die_env "the archive directory is not present"
case "$TARGET" in
  production|prod|live|main)
    die_misuse "refusing target '${TARGET}': counts are verified against a restored copy, never production" ;;
esac

STARTED_AT="$(date -u +%s)"
elapsed() { printf '%s' "$(( $(date -u +%s) - STARTED_AT ))"; }

MISMATCHES=0
CHECKED=0

manifest_for()   { find "$ARCHIVE_DIR" -maxdepth 2 -type f -name "${1}.manifest.json" -print -quit 2>/dev/null; }
manifest_field() { sed -n "s/.*\"${2}\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^\",}]*\)\"\{0,1\}.*/\1/p" "$1" 2>/dev/null | head -1; }

no_manifest() {
  log "${1}: NOT VERIFIED - no manifest in the archive set"
  MISMATCHES=$(( MISMATCHES + 1 )); CHECKED=$(( CHECKED + 1 ))
}

# One comparison. An unequal count and an unestablishable count are both failures; they are
# reported differently so an operator can tell "wrong" from "unknown", but neither passes.
compare() {
  local scope="$1" label="$2" observed="$3" expected="$4"
  CHECKED=$(( CHECKED + 1 ))
  if [[ -z "$expected" ]]; then
    log "${scope}: ${label} NOT VERIFIED - the manifest records no such count"
    MISMATCHES=$(( MISMATCHES + 1 )); return
  fi
  if [[ -z "$observed" ]]; then
    log "${scope}: ${label} NOT VERIFIED - the restored store did not yield a count"
    MISMATCHES=$(( MISMATCHES + 1 )); return
  fi
  if [[ "$observed" != "$expected" ]]; then
    log "${scope}: ${label} MISMATCH - restored ${observed}, archive recorded ${expected}"
    MISMATCHES=$(( MISMATCHES + 1 )); return
  fi
  log "${scope}: ${label} ${observed} matches the archive"
}

restored_db_var() { printf 'RESTORE_DATABASE_URL_%s' "$(printf '%s' "$TARGET" | tr '[:lower:]-' '[:upper:]_')"; }
PSQLQ=(--no-align --tuples-only --quiet)

check_postgres() {
  local m var url tables
  m="$(manifest_for postgres)"; [[ -n "$m" ]] || { no_manifest postgres; return; }
  var="$(restored_db_var)"; url="${!var:-}"
  [[ -n "$url" ]] || die_misuse "${var} is unset; the restored database cannot be counted"
  command -v psql >/dev/null 2>&1 || die_misuse "psql is absent; the restored database cannot be counted"
  tables="$(psql "$url" "${PSQLQ[@]}" -c \
    "select count(*) from information_schema.tables
      where table_schema not in ('pg_catalog','information_schema')
        and table_type='BASE TABLE'" 2>/dev/null | tr -d '[:space:]')"
  compare postgres "table count" "$tables" "$(manifest_field "$m" table_count)"
}

check_objects() {
  local m count
  m="$(manifest_for objects)"; [[ -n "$m" ]] || { no_manifest objects; return; }
  [[ -n "${RESTORE_OBJECTS_ROOT:-}" ]] \
    || die_misuse "RESTORE_OBJECTS_ROOT is unset; the restored object tree cannot be counted"
  [[ -d "$RESTORE_OBJECTS_ROOT" ]] || die_env "the restored object tree is not present"
  # The per-object checksum list the archive carries is not itself an object.
  count="$(find "$RESTORE_OBJECTS_ROOT" -type f ! -path '*/_manifest/*' | wc -l | tr -d '[:space:]')"
  compare objects "object count" "$count" "$(manifest_field "$m" object_count)"
}

check_tinyauth() {
  local m db tables t n total=0
  m="$(manifest_for tinyauth)"; [[ -n "$m" ]] || { no_manifest tinyauth; return; }
  db="${RESTORE_TINYAUTH_DB_PATH:-}"
  [[ -n "$db" ]] || die_misuse "RESTORE_TINYAUTH_DB_PATH is unset; the restored account store cannot be counted"
  [[ -f "$db" ]] || die_env "the restored Tinyauth database is not present"
  command -v sqlite3 >/dev/null 2>&1 || die_misuse "sqlite3 is absent; the restored account store cannot be counted"
  tables="$(sqlite3 -readonly "$db" \
    "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'" \
    2>/dev/null | tr -d '[:space:]')"
  while IFS= read -r t; do
    [[ -z "$t" ]] && continue
    n="$(sqlite3 -readonly "$db" "select count(*) from \"${t}\"" 2>/dev/null || printf 0)"
    total=$(( total + ${n:-0} ))
  done < <(sqlite3 -readonly "$db" \
             "select name from sqlite_master where type='table' and name not like 'sqlite_%'" 2>/dev/null)
  compare tinyauth "table count"     "$tables" "$(manifest_field "$m" table_count)"
  compare tinyauth "row count total" "$total"  "$(manifest_field "$m" row_count_total)"
}

check_qdrant() {
  local m ncol col total=0 n
  m="$(manifest_for qdrant)"
  if [[ -z "$m" && -z "${RESTORE_QDRANT_URL:-}" ]]; then
    log "qdrant: not applicable - the profile is off and the archive set holds no qdrant manifest"
    return 0
  fi
  [[ -n "$m" ]] || {
    log "qdrant: NOT VERIFIED - a restored instance is configured but the archive set holds no qdrant manifest"
    MISMATCHES=$(( MISMATCHES + 1 )); CHECKED=$(( CHECKED + 1 )); return
  }
  [[ -n "${RESTORE_QDRANT_URL:-}" ]] \
    || die_misuse "RESTORE_QDRANT_URL is unset but the archive set contains a qdrant scope; vectors are personal data and cannot be left uncounted"
  command -v curl >/dev/null 2>&1 || die_misuse "curl is absent; the restored vector store cannot be counted"
  local -a QC=(curl --fail --silent --show-error --max-time 60)
  ncol=0
  while IFS= read -r col; do
    [[ -z "$col" ]] && continue
    ncol=$(( ncol + 1 ))
    n="$("${QC[@]}" "${RESTORE_QDRANT_URL}/collections/${col}" 2>/dev/null \
         | sed -n 's/.*"points_count"[[:space:]]*:[[:space:]]*\([0-9]*\).*/\1/p' | head -1)"
    total=$(( total + ${n:-0} ))
  done < <("${QC[@]}" "${RESTORE_QDRANT_URL}/collections" 2>/dev/null \
           | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/gp')
  compare qdrant "collection count"  "$ncol"  "$(manifest_field "$m" collection_count)"
  compare qdrant "point count total" "$total" "$(manifest_field "$m" point_count_total)"
}

check_config() {
  local m count
  m="$(manifest_for config)"; [[ -n "$m" ]] || { no_manifest config; return; }
  [[ -n "${RESTORE_CONFIG_DIR:-}" ]] \
    || die_misuse "RESTORE_CONFIG_DIR is unset; the restored config bundle cannot be counted"
  [[ -d "$RESTORE_CONFIG_DIR" ]] || die_env "the restored config bundle is not present"
  count="$(find "$RESTORE_CONFIG_DIR" -type f | wc -l | tr -d '[:space:]')"
  compare config "entry count" "$count" "$(manifest_field "$m" entry_count)"
}

log "comparing restored counts against the archive manifests (correlation_id=${CORRELATION_ID:-unset})"
check_postgres
check_objects
check_tinyauth
check_qdrant
check_config

if (( MISMATCHES > 0 )); then
  fail "${MISMATCHES} of ${CHECKED} count check(s) did not verify; the restored copy is NOT confirmed to match its archive and stays blocked"
fi
if (( CHECKED == 0 )); then
  fail "no count was checked at all; a restore nobody can describe is not a verified restore"
fi
log "all ${CHECKED} count check(s) match the archive manifests, in $(elapsed)s"
log "NOTE: matching counts prove the restore is COMPLETE. They prove nothing about erasure - erasure-replay.sh verify is the only step entitled to say a subject's data is gone."
