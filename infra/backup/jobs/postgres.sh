#!/usr/bin/env bash
# postgres - consistent logical dump + WAL window. Implements ./postgres-dump.md.
#
# STATUS: written, NEVER EXECUTED against a real database. [NEEDS-HOST].
#
# Method (postgres-dump.md): pg_dump -Fc --serializable-deferrable. A file-level copy of a
# running PGDATA is torn unless the volume snapshot is atomic, and this VPS guarantees no such
# thing. --serializable-deferrable waits for a snapshot that cannot see a concurrent write
# anomaly, so the dump is point-in-time consistent without taking a lock that blocks the API.
#
# Memory: STREAM, never buffer. pg_dump -> zstd -> age -> file in one pipe. The job ceiling is
# 256 MB RSS (../scope.md s5); a 2 GB dump held in memory would breach the 1024 MB free-RAM floor
# and OOM something the kernel chose rather than something we chose.
#
# --jobs is deliberately never raised above 2: -Fc with parallel jobs multiplies connections
# against a server capped at 60 (../../capacity/thresholds.md s3).
#
# Privacy: correlation_id, scope, duration, archive bytes, table count, outcome. NEVER a table's
# contents, a bound parameter, or any part of DATABASE_URL.
set -Eeuo pipefail

BK_SCOPE=postgres
BK_COMPRESS=yes
# shellcheck source=./_common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/_common.sh"

PSQL_QUIET=(--no-align --tuples-only --quiet)

# Count user tables. Taken from information_schema at archive time and from the dump's table of
# contents at verify time, so the two numbers come from independent paths and a mismatch means
# something real rather than one query echoing itself.
live_table_count() {
  psql "$DATABASE_URL" "${PSQL_QUIET[@]}" -c \
    "select count(*) from information_schema.tables
      where table_schema not in ('pg_catalog','information_schema')
        and table_type='BASE TABLE'" 2>/dev/null | tr -d '[:space:]'
}

do_run() {
  bk_begin
  bk_require_tools pg_dump psql
  bk_require_env DATABASE_URL
  local archive tables
  archive="$(bk_archive_path 'dump.zst.age')"

  tables="$(live_table_count)"
  [[ "$tables" =~ ^[0-9]+$ ]] \
    || bk_die_env "the database did not answer a table count; nothing was dumped"
  [[ "$tables" -gt 0 ]] \
    || bk_fail "the database reports 0 user tables; refusing to call an empty dump a backup"

  # One pipe, no temporary file. pipefail makes a pg_dump failure fail the job instead of
  # yielding a valid, encrypted archive of a truncated dump - the most dangerous possible output.
  bk_log "dumping (serializable-deferrable, streaming; connection string never logged)"
  pg_dump --format=custom --compress=0 --serializable-deferrable --no-password \
          --dbname "$DATABASE_URL" \
    | bk_encrypt_stdin_to "$archive"

  bk_write_manifest "$archive" \
    "method=pg_dump-Fc-serializable-deferrable" \
    "table_count=${tables}" \
    "tool_version=$(pg_dump --version | awk '{print $NF}')"
  bk_log "run complete in $(bk_elapsed)s"
}

# postgres-dump.md "Verification": decrypt to a STREAM (never to disk), pg_restore --list parses
# the table of contents, table count matches the manifest. A dump that cannot be listed is
# FAILED, not "taken".
do_verify() {
  bk_begin
  bk_require_tools pg_restore
  bk_assert_sidecar "$BK_ARCHIVE"
  local toc tables
  toc="$(bk_tmpdir)/toc"
  bk_decrypt_to_stdout "$BK_ARCHIVE" | pg_restore --list >"$toc" \
    || bk_fail "pg_restore --list could not parse the archive; the dump is unreadable"
  # TABLE entries only; `TABLE DATA` lines are excluded so this matches the information_schema
  # BASE TABLE count taken at archive time.
  tables="$(grep -cE '^[0-9]+; [0-9]+ [0-9]+ TABLE ' "$toc" || true)"
  bk_compare_count "table count" "${tables:-0}" "$BK_MANIFEST" table_count
  bk_log "verify complete in $(bk_elapsed)s"
}

do_probe() {
  bk_require_tools psql
  bk_require_env DATABASE_URL
  psql "$DATABASE_URL" "${PSQL_QUIET[@]}" -c 'select 1' >/dev/null 2>&1 \
    || bk_die_env "PostgreSQL did not answer"
}

# The isolated restore target, never production. bk_assert_isolated_target already refuses
# production-looking names; requiring a per-target URL variable additionally stops a drill from
# silently inheriting DATABASE_URL and overwriting the live database.
restore_target_url_var() {
  printf 'RESTORE_DATABASE_URL_%s' \
    "$(printf '%s' "$BK_TARGET" | tr '[:lower:]-' '[:upper:]_')"
}

do_probe_restore_target() {
  local var; var="$(restore_target_url_var)"
  bk_require_tools psql
  bk_require_env "$var"
  [[ "${!var}" != "${DATABASE_URL:-}" ]] \
    || bk_die_misuse "${var} names the same database as DATABASE_URL; a drill never restores over production"
  psql "${!var}" "${PSQL_QUIET[@]}" -c 'select 1' >/dev/null 2>&1 \
    || bk_die_env "the isolated restore target did not answer"
}

do_restore() {
  bk_begin
  bk_require_tools pg_restore psql
  local var archive manifest ts
  var="$(restore_target_url_var)"
  bk_require_env "$var"
  [[ "${!var}" != "${DATABASE_URL:-}" ]] \
    || bk_die_misuse "${var} names the same database as DATABASE_URL; refusing"
  archive="$(bk_find_restore_archive)"
  bk_assert_sidecar "$archive"

  # --single-transaction: a half-restored database is not a restore. --no-owner/--no-privileges:
  # the drill target has its own role, and replaying production grants into it would be a
  # privilege change nobody reviewed.
  bk_decrypt_to_stdout "$archive" \
    | pg_restore --dbname "${!var}" --single-transaction --no-owner --no-privileges \
    || bk_fail "pg_restore into the isolated target failed"

  # The watermark the erasure replay needs, as a machine fact for restore-drill.sh:621-624.
  # A timestamp, never a subject reference.
  manifest="$(find "$BK_ARCHIVE_DIR" -maxdepth 2 -type f \
                -name "${BK_SCOPE}.manifest.json" -print -quit || true)"
  ts="$(bk_manifest_field "${manifest:-/nonexistent}" created_at || true)"
  [[ -n "$ts" ]] && bk_fact archive_timestamp "$ts"
  bk_log "restored into the isolated target in $(bk_elapsed)s - NOT released: the erasure replay must verify zero residuals first"
}

bk_parse_args "$@"
case "$BK_VERB" in
  run)                  do_run ;;
  verify)               do_verify ;;
  probe)                do_probe ;;
  restore)              do_restore ;;
  probe-restore-target) do_probe_restore_target ;;
esac
