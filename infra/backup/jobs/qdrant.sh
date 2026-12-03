#!/usr/bin/env bash
# qdrant - snapshot API, only when the `qdrant` compose profile is enabled.
# Implements ./qdrant-snapshot.md. Phase P2.
#
# STATUS: written, NEVER EXECUTED. The scope is optional and OFF BY DEFAULT. [NEEDS-HOST].
#
# VECTORS ARE PERSONAL DATA. Not "derived data", not "just numbers": a vector is produced from
# document content and can be attacked to approximate that content, so it carries the SAME ACL,
# retention and erasure as the document it came from. Everything below follows from that -- the
# scope is subject to the erasure replay, and a point must be deletable by tenant_id +
# document_id with a control search that then returns 0.
#
# CAPACITY GATE, read before enabling: the `qdrant` profile BREAKS the free-RAM floor. Base plus
# qdrant commits 7360m of 8192m, leaving 832m against a 1024m floor
# (../../capacity/budget.md s3). The profile is not a flag to flip; it needs a documented
# re-budget, and the expected answer is to move Qdrant OFF-VPS -- which is itself gated on the
# off-VPS checklist including proven erasure.
#
# The inverse trap, worth stating: enabling the profile silently adds a personal-data store that
# nothing backs up until this job exists. Enabling `qdrant` without this job is a retention and
# erasure gap, not merely a capacity one.
#
# Privacy: collection names and counts only. Never a point payload, never a document id, never a
# vector, never a tenant reference.
set -Eeuo pipefail

BK_SCOPE=qdrant
BK_COMPRESS=no   # snapshots are already compressed archives
# shellcheck source=./_common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/_common.sh"

# curl, per the spec's Tools row. --fail makes an HTTP error an exit code instead of a body that
# happens to contain the word "error"; -sS keeps progress off stdout but keeps real errors.
QC=(curl --fail --silent --show-error --max-time 120)

collections() {
  "${QC[@]}" "${QDRANT_URL}/collections" \
    | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/gp'
}

point_count() {
  "${QC[@]}" "${QDRANT_URL}/collections/$1" \
    | sed -n 's/.*"points_count"[[:space:]]*:[[:space:]]*\([0-9]*\).*/\1/p' | head -1
}

do_run() {
  bk_begin
  bk_require_tools curl tar sed
  bk_require_env QDRANT_URL
  local archive work col total=0 n ncol=0 snapname
  archive="$(bk_archive_path 'snapshot.tar.age')"
  work="$(bk_tmpdir)/snapshots"
  mkdir -p "$work"

  # Per-collection snapshot through the snapshot API. Collection names and counts are the only
  # things recorded; the per-collection count list is written INSIDE the archive.
  while IFS= read -r col; do
    [[ -z "$col" ]] && continue
    ncol=$(( ncol + 1 ))
    n="$(point_count "$col")"; n="${n:-0}"
    total=$(( total + n ))
    snapname="$("${QC[@]}" -X POST "${QDRANT_URL}/collections/${col}/snapshots" \
                 | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)"
    [[ -n "$snapname" ]] || bk_fail "the snapshot API returned no snapshot name for a collection"
    "${QC[@]}" -o "${work}/${col}.snapshot" \
      "${QDRANT_URL}/collections/${col}/snapshots/${snapname}" \
      || bk_fail "a collection snapshot could not be downloaded"
    printf '%s %s\n' "$col" "$n" >>"${work}/point-counts.txt"
    # Leave no server-side snapshot behind: it is a second, unencrypted copy of personal data
    # sitting on the VPS disk.
    "${QC[@]}" -X DELETE "${QDRANT_URL}/collections/${col}/snapshots/${snapname}" >/dev/null \
      || bk_log "WARNING: a server-side snapshot could not be deleted; it is an unencrypted copy of personal data and must be removed by hand"
  done < <(collections)

  [[ "$ncol" -gt 0 ]] \
    || bk_fail "the snapshot API reported no collections; refusing to call an empty archive a backup"
  chmod -R 0600 "$work" 2>/dev/null || true

  tar --create --numeric-owner --file - --directory "$work" . \
    | bk_encrypt_stdin_to "$archive"

  bk_write_manifest "$archive" \
    "method=qdrant-snapshot-api" \
    "collection_count=${ncol}" \
    "point_count_total=${total}"
  bk_log "run complete in $(bk_elapsed)s"
}

# qdrant-snapshot.md "Verification": parse the snapshot manifest, compare point count per
# collection against the manifest, and record per-collection counts for verify-counts.
do_verify() {
  bk_begin
  bk_require_tools tar awk
  bk_assert_sidecar "$BK_ARCHIVE"
  local work ncol total
  work="$(bk_tmpdir)/verify"
  mkdir -p "$work"
  bk_decrypt_to_stdout "$BK_ARCHIVE" | tar --extract --file - --directory "$work" \
    || bk_fail "the snapshot archive could not be extracted"
  [[ -f "${work}/point-counts.txt" ]] \
    || bk_fail "the archive carries no per-collection count list, so its contents cannot be proven"

  ncol="$(grep -c . "${work}/point-counts.txt" || true)"
  total="$(awk '{s+=$2} END{print s+0}' "${work}/point-counts.txt")"
  bk_compare_count "collection count"  "${ncol:-0}"  "$BK_MANIFEST" collection_count
  bk_compare_count "point count total" "${total:-0}" "$BK_MANIFEST" point_count_total

  # Every collection in the list must have a snapshot file beside it. A count without its data
  # is a number, not a backup.
  local col
  while read -r col _; do
    [[ -z "$col" ]] && continue
    [[ -s "${work}/${col}.snapshot" ]] \
      || bk_fail "a collection is counted in the archive but its snapshot file is absent or empty"
  done <"${work}/point-counts.txt"
  bk_log "every counted collection has a non-empty snapshot"
  bk_log "verify complete in $(bk_elapsed)s"
}

do_probe() {
  bk_require_tools curl
  bk_require_env QDRANT_URL
  "${QC[@]}" "${QDRANT_URL}/collections" >/dev/null 2>&1 \
    || bk_die_env "Qdrant did not answer; if the qdrant profile is off this scope is not applicable"
}

do_restore() {
  bk_begin
  bk_require_tools curl tar
  local archive target_url work col
  archive="$(bk_find_restore_archive)"
  bk_assert_sidecar "$archive"
  target_url="${RESTORE_QDRANT_URL:-}"
  [[ -n "$target_url" ]] \
    || bk_die_misuse "restore requires RESTORE_QDRANT_URL naming an isolated instance"
  [[ "$target_url" != "${QDRANT_URL:-}" ]] \
    || bk_die_misuse "RESTORE_QDRANT_URL is the live instance; a drill never restores over production"

  work="$(bk_tmpdir)/restore"
  mkdir -p "$work"
  bk_decrypt_to_stdout "$archive" | tar --extract --file - --directory "$work" \
    || bk_fail "the snapshot archive could not be extracted"
  while read -r col _; do
    [[ -z "$col" ]] && continue
    "${QC[@]}" -X POST "${target_url}/collections/${col}/snapshots/upload" \
        -F "snapshot=@${work}/${col}.snapshot" >/dev/null \
      || bk_fail "a collection snapshot could not be uploaded to the isolated instance"
  done <"${work}/point-counts.txt"
  bk_log "restored in $(bk_elapsed)s - NOT released: vectors are personal data, so the erasure replay must verify a control search returning 0 points first"
}

bk_parse_args "$@"
case "$BK_VERB" in
  run)                  do_run ;;
  verify)               do_verify ;;
  probe)                do_probe ;;
  restore)              do_restore ;;
  probe-restore-target) bk_die_misuse "probe-restore-target is implemented by the postgres job only" ;;
esac
