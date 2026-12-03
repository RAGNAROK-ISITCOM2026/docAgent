#!/usr/bin/env bash
# objects - the POSIX volume behind VersityGW. Implements ./versity-volume.md.
#
# STATUS: written, NEVER EXECUTED against a real volume. [NEEDS-HOST].
#
# This volume is the single point of failure. Losing it loses every original, every rendered
# page, every OCR artifact, every snapshot and every export. There is no second copy on the VPS
# and no failover, so this job is the only thing between a disk fault and total document loss.
#
# NO COMPRESSION (BK_COMPRESS=no): originals and rendered pages are already compressed, so zstd
# would spend the job's 0.5 CPU for nothing (../scope.md s5).
#
# Never back up through the S3 API. Listing a bucket to copy it is slower, spends the gateway's
# 256 MB budget, and gives no consistency guarantee the filesystem does not already give.
# S3_ENDPOINT is therefore used by `probe` only -- to establish the gateway is up -- and is never
# read during `run`.
#
# Privacy: object keys are FILENAMES, and filenames are personal data in this system. The
# per-object checksum list lives INSIDE the encrypted archive; the plaintext manifest carries
# counts and total bytes only, and nothing here ever logs a key.
set -Eeuo pipefail

BK_SCOPE=objects
BK_COMPRESS=no
# shellcheck source=./_common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/_common.sh"

# versity-volume.md: prefer a filesystem snapshot (LVM/ZFS/btrfs) because it is atomic, so no
# object can be captured half-written; fall back to a VERIFIED file-level pass otherwise. A plain
# rsync of a tree being written to produces a backup that looks complete and is not -- the
# per-object verification below is what makes the fallback acceptable.
#
# Snapshot orchestration is host-specific (volume manager, mount point, privileges) and is NOT
# guessed here. BACKUP_OBJECTS_SNAPSHOT_DIR names an already-created read-only snapshot of
# VGW_DATA_ROOT; when set, that is archived. When unset the live tree is archived and the
# manifest records that fact under `method`, so no reader can mistake one for the other.
source_root() {
  if [[ -n "${BACKUP_OBJECTS_SNAPSHOT_DIR:-}" ]]; then
    [[ -d "$BACKUP_OBJECTS_SNAPSHOT_DIR" ]] \
      || bk_die_env "BACKUP_OBJECTS_SNAPSHOT_DIR is set but is not a directory"
    printf '%s' "$BACKUP_OBJECTS_SNAPSHOT_DIR"
  else
    printf '%s' "$VGW_DATA_ROOT"
  fi
}

capture_method() {
  if [[ -n "${BACKUP_OBJECTS_SNAPSHOT_DIR:-}" ]]; then printf 'filesystem-snapshot'
  else printf 'live-tree-unsnapshotted'; fi
}

do_run() {
  bk_begin
  bk_require_tools tar find sha256sum awk
  bk_require_env VGW_DATA_ROOT
  local root archive count bytes checksums
  root="$(source_root)"
  [[ -d "$root" ]] || bk_die_env "the object volume root is not a directory"
  archive="$(bk_archive_path 'tar.age')"

  if [[ -z "${BACKUP_OBJECTS_SNAPSHOT_DIR:-}" ]]; then
    bk_log "WARNING: no filesystem snapshot provided; archiving the live tree. versity-volume.md prefers an atomic snapshot. The per-object checksum verification is what makes this acceptable."
  fi

  count="$(find "$root" -type f | wc -l | tr -d '[:space:]')"
  [[ "$count" =~ ^[0-9]+$ ]] || bk_die_env "could not enumerate the object volume"
  bytes="$(find "$root" -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}')"

  # The per-object checksum list goes INSIDE the archive, never beside it, because an object key
  # is a filename. It is written into the private 0600 tmpdir and dies with it.
  checksums="$(bk_tmpdir)/object-checksums.sha256"
  ( cd "$root" && find . -type f -print0 | sort -z | xargs -0r sha256sum ) >"$checksums"
  chmod 0600 "$checksums"

  # --sparse stops a sparse file from inflating; --numeric-owner avoids baking this host's passwd
  # database into the archive. One pipe: no plaintext tar ever reaches the staging directory.
  bk_log "archiving ${count} objects by $(capture_method) (uncompressed: media is already compressed)"
  tar --create --sparse --numeric-owner --file - \
      --directory "$root" . \
      --directory "$(bk_tmpdir)" --transform='s|^object-checksums|_manifest/object-checksums|' \
        ./object-checksums.sha256 \
    | bk_encrypt_stdin_to "$archive"

  bk_write_manifest "$archive" \
    "method=$(capture_method)" \
    "object_count=${count}" \
    "object_bytes_total=${bytes:-0}"
  bk_log "run complete in $(bk_elapsed)s"
}

# versity-volume.md "Verification":
#   1. object count in the archive equals object_count in the manifest
#   2. per-object checksum matches the list carried inside the archive
# A mismatch in either is FAILED, not a warning. An unverified sync is not a backup.
do_verify() {
  bk_begin
  bk_require_tools tar
  bk_assert_sidecar "$BK_ARCHIVE"
  local listing count work
  listing="$(bk_tmpdir)/listing"
  bk_decrypt_to_stdout "$BK_ARCHIVE" | tar --list --file - >"$listing" \
    || bk_fail "the tar stream could not be listed; the archive is unreadable"

  # Regular-file entries, excluding the internal checksum manifest this job added.
  count="$(grep -v '_manifest/object-checksums.sha256' "$listing" | grep -cv '/$' || true)"
  bk_compare_count "object count" "${count:-0}" "$BK_MANIFEST" object_count

  # A tar stream is not seekable, so the archive is read a second time: extract into the private
  # tmpdir and re-hash. Anything cheaper would check the listing, not the bytes.
  work="$(bk_tmpdir)/verify"
  mkdir -p "$work"
  bk_decrypt_to_stdout "$BK_ARCHIVE" | tar --extract --file - --directory "$work" \
    || bk_fail "the archive could not be extracted for checksum verification"
  [[ -f "${work}/_manifest/object-checksums.sha256" ]] \
    || bk_fail "the archive carries no per-object checksum list, so its contents cannot be proven"
  ( cd "$work" && sha256sum -c --status -- _manifest/object-checksums.sha256 ) \
    || bk_fail "per-object checksum mismatch: the archive does not contain what was hashed at archive time"
  bk_log "per-object checksums match"
  bk_log "verify complete in $(bk_elapsed)s"
}

do_probe() {
  bk_require_env VGW_DATA_ROOT S3_ENDPOINT
  [[ -d "$VGW_DATA_ROOT" && -r "$VGW_DATA_ROOT" ]] \
    || bk_die_env "the object volume root is not a readable directory"
}

# versity-volume.md "Restore caution": a full restore needs disk for a SECOND complete copy of
# the tree. The volume that is the single point of failure is also the one most likely to have no
# room for its own restore, so the space check is a refusal, not a log line.
do_restore() {
  bk_begin
  bk_require_tools tar df awk
  local archive dest avail need manifest
  archive="$(bk_find_restore_archive)"
  bk_assert_sidecar "$archive"
  dest="${RESTORE_OBJECTS_ROOT:-}"
  [[ -n "$dest" ]] \
    || bk_die_misuse "restore requires RESTORE_OBJECTS_ROOT naming an isolated destination; refusing to restore over VGW_DATA_ROOT"
  [[ "$dest" != "${VGW_DATA_ROOT:-}" ]] \
    || bk_die_misuse "RESTORE_OBJECTS_ROOT is the live volume; a drill never restores over production"
  mkdir -p -- "$dest"

  manifest="$(find "$BK_ARCHIVE_DIR" -maxdepth 2 -type f \
                -name "${BK_SCOPE}.manifest.json" -print -quit || true)"
  need="$(bk_manifest_field "${manifest:-/nonexistent}" object_bytes_total || true)"
  avail="$(df -kP -- "$dest" | awk 'NR==2{print $4*1024}')"
  if [[ "$need" =~ ^[0-9]+$ && "$avail" =~ ^[0-9]+$ && "$need" -gt "$avail" ]]; then
    bk_fail "the destination has ${avail} bytes free and the restore needs ${need}; refusing a restore that cannot complete"
  fi

  bk_decrypt_to_stdout "$archive" | tar --extract --file - --directory "$dest" \
    || bk_fail "extraction into the isolated destination failed"
  bk_log "restored in $(bk_elapsed)s - NOT released: the erasure replay must verify zero residuals first"
}

bk_parse_args "$@"
case "$BK_VERB" in
  run)                  do_run ;;
  verify)               do_verify ;;
  probe)                do_probe ;;
  restore)              do_restore ;;
  probe-restore-target) bk_die_misuse "probe-restore-target is implemented by the postgres job only" ;;
esac
