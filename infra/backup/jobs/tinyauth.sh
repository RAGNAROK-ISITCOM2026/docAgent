#!/usr/bin/env bash
# tinyauth - SQLite online backup, never a file copy. Implements ./tinyauth-sqlite.md.
#
# STATUS: written, NEVER EXECUTED against a real database. [NEEDS-HOST].
#
# Why `cp` is forbidden: a cp of a live SQLite database copies pages mid-transaction and may miss
# the -wal file entirely. The result opens without error and fails PRAGMA integrity_check -- or
# worse, opens CLEAN while silently missing the most recent accounts. Nobody discovers that until
# the day nobody can authenticate.
#
# `sqlite3 <db> ".backup <out>"` is the online backup API: a read lock per page batch, producing
# a consistent single file that already includes WAL content. It is the only acceptable method,
# so this job never reads the database file directly.
#
# -wal and -shm are deliberately NOT backed up as separate files. They are not independently
# meaningful, and restoring a stale pair next to a fresh main file is corruption with extra steps.
#
# Restore side effect, stated because users must be told: restoring this store INVALIDATES EVERY
# SESSION -- everyone re-authenticates. Plan it together with TINYAUTH_SESSION_SECRET rotation
# (../keys.md s6) rather than logging everyone out twice.
#
# Privacy: correlation_id, scope, duration, archive bytes, row counts, outcome. NEVER an account
# email, a username, a session token, a password hash, or TINYAUTH_SESSION_SECRET in any form.
set -Eeuo pipefail

BK_SCOPE=tinyauth
BK_COMPRESS=yes
# shellcheck source=./_common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/_common.sh"

# Totals only. Per-table counts are summed into one number so no table-name/row-count pair can
# hint at how many accounts exist for a given tenant.
sum_row_counts() {
  local db="$1" total=0 t n
  while IFS= read -r t; do
    [[ -z "$t" ]] && continue
    n="$(sqlite3 -readonly "$db" "select count(*) from \"${t}\"" 2>/dev/null || printf 0)"
    total=$(( total + ${n:-0} ))
  done < <(sqlite3 -readonly "$db" \
             "select name from sqlite_master where type='table' and name not like 'sqlite_%'" \
             2>/dev/null)
  printf '%s' "$total"
}

table_count() {
  sqlite3 -readonly "$1" \
    "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'" \
    2>/dev/null | tr -d '[:space:]'
}

do_run() {
  bk_begin
  bk_require_tools sqlite3
  bk_require_env TINYAUTH_DB_PATH
  [[ -f "$TINYAUTH_DB_PATH" ]] || bk_die_env "the Tinyauth database file is not present"
  local archive snapshot rows tables integrity
  archive="$(bk_archive_path 'sqlite.zst.age')"

  # The online backup API needs a destination FILE; it cannot write to a pipe. The snapshot
  # therefore lands in the private 0600 tmpdir -- NOT in staging, because backup-run.sh:617-619
  # fails the run if a plaintext intermediate appears there, and it is right to. The tmpdir is
  # removed on every exit path by the trap in _common.sh.
  snapshot="$(bk_tmpdir)/tinyauth.sqlite"
  bk_log "online backup via the SQLite backup API (never a file copy)"
  sqlite3 "$TINYAUTH_DB_PATH" ".backup '${snapshot}'" \
    || bk_fail "the SQLite online backup API failed; no archive was written"
  chmod 0600 "$snapshot"

  # Verify the snapshot BEFORE encrypting. Encrypting a corrupt database yields a perfectly valid
  # archive of something useless, and we would not find out until the restore.
  integrity="$(sqlite3 -readonly "$snapshot" 'PRAGMA integrity_check' 2>/dev/null | head -1)"
  [[ "$integrity" == "ok" ]] \
    || bk_fail "the snapshot failed PRAGMA integrity_check; refusing to archive a corrupt database"

  tables="$(table_count "$snapshot")"
  rows="$(sum_row_counts "$snapshot")"

  bk_encrypt_stdin_to "$archive" <"$snapshot"

  bk_write_manifest "$archive" \
    "method=sqlite-online-backup-api" \
    "table_count=${tables:-0}" \
    "row_count_total=${rows:-0}"
  bk_log "run complete in $(bk_elapsed)s"
}

# tinyauth-sqlite.md "Verification": open the restored copy, PRAGMA integrity_check returns `ok`
# (any other string is FAILED), row counts match the manifest.
do_verify() {
  bk_begin
  bk_require_tools sqlite3
  bk_assert_sidecar "$BK_ARCHIVE"
  local copy integrity rows tables
  copy="$(bk_tmpdir)/verify.sqlite"
  bk_decrypt_to_stdout "$BK_ARCHIVE" >"$copy" || bk_fail "the archive could not be decrypted"
  chmod 0600 "$copy"

  integrity="$(sqlite3 -readonly "$copy" 'PRAGMA integrity_check' 2>/dev/null | head -1)"
  [[ "$integrity" == "ok" ]] \
    || bk_fail "PRAGMA integrity_check did not return ok; the archived database is corrupt"
  bk_log "integrity_check: ok"

  tables="$(table_count "$copy")"
  rows="$(sum_row_counts "$copy")"
  bk_compare_count "table count"     "${tables:-0}" "$BK_MANIFEST" table_count
  bk_compare_count "row count total" "${rows:-0}"   "$BK_MANIFEST" row_count_total
  bk_log "verify complete in $(bk_elapsed)s"
}

do_probe() {
  bk_require_tools sqlite3
  bk_require_env TINYAUTH_DB_PATH
  [[ -f "$TINYAUTH_DB_PATH" && -r "$TINYAUTH_DB_PATH" ]] \
    || bk_die_env "the Tinyauth database file is not readable"
  sqlite3 -readonly "$TINYAUTH_DB_PATH" 'select 1' >/dev/null 2>&1 \
    || bk_die_env "the Tinyauth database did not answer"
}

do_restore() {
  bk_begin
  bk_require_tools sqlite3
  local archive dest integrity
  archive="$(bk_find_restore_archive)"
  bk_assert_sidecar "$archive"
  dest="${RESTORE_TINYAUTH_DB_PATH:-}"
  [[ -n "$dest" ]] \
    || bk_die_misuse "restore requires RESTORE_TINYAUTH_DB_PATH naming an isolated destination"
  [[ "$dest" != "${TINYAUTH_DB_PATH:-}" ]] \
    || bk_die_misuse "RESTORE_TINYAUTH_DB_PATH is the live database; a drill never restores over production"
  mkdir -p -- "$(dirname -- "$dest")"

  bk_decrypt_to_stdout "$archive" >"$dest" \
    || bk_fail "decryption into the isolated destination failed"
  chmod 0600 "$dest"
  integrity="$(sqlite3 -readonly "$dest" 'PRAGMA integrity_check' 2>/dev/null | head -1)"
  [[ "$integrity" == "ok" ]] || bk_fail "the restored database fails integrity_check"
  bk_log "restored in $(bk_elapsed)s - every session in this copy is invalid by design. NOT released: the erasure replay must verify zero residuals first"
}

bk_parse_args "$@"
case "$BK_VERB" in
  run)                  do_run ;;
  verify)               do_verify ;;
  probe)                do_probe ;;
  restore)              do_restore ;;
  probe-restore-target) bk_die_misuse "probe-restore-target is implemented by the postgres job only" ;;
esac
