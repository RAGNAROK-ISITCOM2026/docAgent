#!/usr/bin/env bash
# Shared implementation of the backup job contract. Sourced by the five scope jobs; never run
# directly, and deliberately NOT executable.
#
# STATUS: written, NEVER EXECUTED against a real store. No backup has been taken on this stack,
# no archive has been encrypted, and no restore drill has run. `../restore/drill-log.md` remains
# the authority on that and stays [NEEDS-HOST]. Every path here fails closed when a tool, a key
# reference or a store is absent -- that is the designed state, not a defect.
#
# --- the contract, as the callers actually define it -----------------------------------------
# scripts/backup-run.sh:189-191 documents three verbs, but scripts/restore-drill.sh binds two
# more. All five are implemented, because a job that answers three of five verbs makes the
# restore drill fail on a missing implementation rather than on a real finding:
#
#   run                  --staging DIR --correlation-id ID [--manifest FILE]
#                        backup-run.sh:574-576
#   verify               --archive FILE --manifest FILE
#                        backup-run.sh:613-614
#   probe                (no flags)
#                        backup-run.sh:760
#   restore              --target T --archive-dir DIR --archive-set SET --correlation-id ID
#                        restore-drill.sh:135-139 via the `full` convention at :644-645
#   probe-restore-target --target T            (postgres only)
#                        restore-drill.sh:829-830
#
# `run` writes exactly ONE encrypted archive plus a .sha256 sidecar and nothing in plaintext.
# The caller locates it with
#   find "$STAGING_DIR" -maxdepth 1 -type f -name "<scope>-<cid>.*" ! -name '*.sha256'
# (backup-run.sh:582-583), so the FILENAME IS PART OF THE CONTRACT. The caller also fails the
# run if any file matching "<scope>-*.plain*" survives in staging (backup-run.sh:617-619).
#
# NOTE a divergence, resolved in favour of the code: ../encryption.md section 3 draws the
# staging layout as `<staging>/<run-id>/postgres.dump.zst.age`. backup-run.sh searches
# `<staging>` at maxdepth 1 for `<scope>-<cid>.*`. The caller wins -- it is the thing that runs --
# so archives are `<staging>/<scope>-<cid>.<ext>`, keeping encryption.md's extensions. The
# document should be reconciled to match; flagged in the report rather than silently diverged.
#
# --- envelope -------------------------------------------------------------------------------
# ../encryption.md section 2: compress (zstd -3) -> encrypt (age v1) -> digest (sha256 over the
# CIPHERTEXT, in a sidecar). Digesting the ciphertext lets the off-VPS destination verify
# integrity without being able to decrypt. `objects` sets BK_COMPRESS=no: already-compressed
# media gains nothing and costs the 0.5 CPU the job is budgeted.
#
# --- privacy, not disableable ---------------------------------------------------------------
# Nothing here logs a connection string, a filename, an object key, an account identifier, a row
# value, a bound parameter or any key material. Only correlation_id, scope, counts, byte sizes,
# durations and outcomes are emitted. Manifest fields are an allowlist (../encryption.md s4) and
# bk_write_manifest REFUSES a value shaped like a path or free text rather than escaping it.

set -Eeuo pipefail

# Archives and manifests must not be world-readable even for the moment they sit in staging.
umask 077

BK_SCOPE="${BK_SCOPE:?_common.sh sourced without BK_SCOPE}"
BK_COMPRESS="${BK_COMPRESS:-yes}"

BK_VERB=""
BK_STAGING=""
BK_CORRELATION_ID=""
BK_MANIFEST=""
BK_ARCHIVE=""
BK_TARGET=""
BK_ARCHIVE_DIR=""
BK_ARCHIVE_SET=""
BK_STARTED_AT=""

# --- output ---------------------------------------------------------------------------------
# Progress to stderr; stdout carries only `key=value` machine facts, which
# restore-drill.sh:610-627 parses (keys: residual_traces, register_entries, archive_timestamp).
bk_log()  { printf '%s\n' "[${BK_SCOPE}] $*" >&2; }
bk_fact() { printf '%s=%s\n' "$1" "$2"; }

# Exit codes mirror the callers' vocabulary (backup-run.sh:205-210):
#   1 ran and failed | 2 misuse or missing prerequisite | 3 environment unavailable
bk_fail()       { bk_log "FAILED: $*"; exit 1; }
bk_die_misuse() { bk_log "misuse: $*"; exit 2; }
bk_die_env()    { bk_log "unavailable: $*"; exit 3; }

bk_print_usage() {
  cat <<TXT
${BK_SCOPE}.sh - backup job for the '${BK_SCOPE}' scope.
Called by scripts/backup-run.sh and scripts/restore-drill.sh; not meant to be run by hand.

  ${BK_SCOPE}.sh run                  --staging DIR --correlation-id ID [--manifest FILE]
  ${BK_SCOPE}.sh verify               --archive FILE --manifest FILE
  ${BK_SCOPE}.sh probe
  ${BK_SCOPE}.sh restore              --target T --archive-dir DIR --archive-set SET \\
                                      --correlation-id ID
  ${BK_SCOPE}.sh probe-restore-target --target T

run      writes exactly one encrypted archive plus a .sha256 sidecar into DIR and nothing in
         plaintext, named <scope>-<correlation-id>.<ext> because the caller finds it by pattern.
verify   re-reads the archive through its own format and compares counts against the manifest.
         Non-zero fails the whole run; an unverified archive is never reported as taken.
probe    exits 0 only if this scope's store answers right now.
restore  decrypts into an ISOLATED target. Refuses a target that is not isolated. A restored
         copy serves no traffic until the erasure replay verifies zero residuals.
probe-restore-target
         exits 0 only if the isolated restore target is reachable AND is not production.

Exit codes: 0 ok | 1 ran and failed | 2 misuse or missing prerequisite | 3 store unavailable

This script never exits 0 for an archive it did not write, or could not verify.
TXT
}

# --- argument parsing -----------------------------------------------------------------------
bk_parse_args() {
  [[ $# -ge 1 ]] || bk_die_misuse "no verb given; expected run | verify | probe | restore | probe-restore-target"
  BK_VERB="$1"; shift
  case "$BK_VERB" in
    run|verify|probe|restore|probe-restore-target) ;;
    --help|-h) bk_print_usage; exit 0 ;;
    *) bk_die_misuse "unknown verb '${BK_VERB}'" ;;
  esac

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --staging)        BK_STAGING="${2-}";        shift 2 ;;
      --correlation-id) BK_CORRELATION_ID="${2-}"; shift 2 ;;
      --manifest)       BK_MANIFEST="${2-}";       shift 2 ;;
      --archive)        BK_ARCHIVE="${2-}";        shift 2 ;;
      --target)         BK_TARGET="${2-}";         shift 2 ;;
      --archive-dir)    BK_ARCHIVE_DIR="${2-}";    shift 2 ;;
      --archive-set)    BK_ARCHIVE_SET="${2-}";    shift 2 ;;
      --help|-h)        bk_print_usage; exit 0 ;;
      *) bk_die_misuse "unknown option '$1' for verb '${BK_VERB}'" ;;
    esac
  done

  case "$BK_VERB" in
    run)
      [[ -n "$BK_STAGING" ]]        || bk_die_misuse "run requires --staging DIR"
      [[ -n "$BK_CORRELATION_ID" ]] || bk_die_misuse "run requires --correlation-id ID"
      bk_assert_id "$BK_CORRELATION_ID"
      [[ -d "$BK_STAGING" ]] || bk_die_misuse "staging directory does not exist"
      [[ -w "$BK_STAGING" ]] || bk_die_misuse "staging directory is not writable"
      ;;
    verify)
      [[ -n "$BK_ARCHIVE" ]]  || bk_die_misuse "verify requires --archive FILE"
      [[ -f "$BK_ARCHIVE" ]]  || bk_fail "archive does not exist"
      [[ -n "$BK_MANIFEST" ]] || bk_die_misuse "verify requires --manifest FILE"
      [[ -f "$BK_MANIFEST" ]] || bk_fail "manifest does not exist, so the archive's contents cannot be proven"
      ;;
    restore)
      [[ -n "$BK_TARGET" ]]      || bk_die_misuse "restore requires --target NAME"
      [[ -n "$BK_ARCHIVE_DIR" ]] || bk_die_misuse "restore requires --archive-dir DIR"
      [[ -d "$BK_ARCHIVE_DIR" ]] || bk_die_env "archive directory is not present"
      bk_assert_isolated_target "$BK_TARGET"
      ;;
    probe-restore-target)
      [[ -n "$BK_TARGET" ]] || bk_die_misuse "probe-restore-target requires --target NAME"
      bk_assert_isolated_target "$BK_TARGET"
      ;;
  esac
}

# The correlation id becomes part of a filename. Constrain it instead of trusting it: a value
# containing a slash or `..` would write outside the staging directory.
bk_assert_id() {
  [[ "$1" =~ ^[A-Za-z0-9_-]{1,64}$ ]] \
    || bk_die_misuse "identifier must match ^[A-Za-z0-9_-]{1,64}$"
}

# A restore drill restores into an isolated copy, never over production. Fail closed: the target
# must be explicitly non-production. `production` and `prod` are refused outright, and an
# unrecognised name is refused too rather than assumed safe.
bk_assert_isolated_target() {
  local t="$1"
  bk_assert_id "$t"
  case "$t" in
    production|prod|live|main)
      bk_die_misuse "refusing target '${t}': a restore drill never writes to production" ;;
    drill|drill-*|restore|restore-*|isolated|isolated-*|test|ci|staging) ;;
    *)
      bk_die_misuse "target '${t}' is not a recognised isolated target (drill*, restore*, isolated*, test, ci, staging). Refusing rather than guessing" ;;
  esac
}

# --- prerequisites --------------------------------------------------------------------------
bk_require_tools() {
  local missing=() t
  for t in "$@"; do command -v "$t" >/dev/null 2>&1 || missing+=("$t"); done
  [[ ${#missing[@]} -eq 0 ]] || bk_die_misuse "required tool(s) absent: ${missing[*]}"
}

bk_require_env() {
  local missing=() v
  for v in "$@"; do [[ -n "${!v:-}" ]] || missing+=("$v"); done
  # NAMES only. The value of DATABASE_URL, TINYAUTH_DB_PATH, QDRANT_URL, S3_ENDPOINT etc. is
  # never printed, logged or written to a file by anything in this repository.
  [[ ${#missing[@]} -eq 0 ]] || bk_die_misuse "required variable(s) unset: ${missing[*]}"
}

# --- key handling ---------------------------------------------------------------------------
# A reference is resolved to a value exactly once, into a file under mode 0600 inside a tmpdir
# that is removed on every exit path. The value is never echoed, logged, or passed as a command
# argument -- argv is world-readable through /proc, so `age -r <key>` would publish it.
#
# Resolution order, no fallback beyond it:
#   1. $DOCAGENT_SECRET_RESOLVER <ref>   the operator's secret-store adapter, prints to stdout
#   2. a readable file whose path IS the ref
#   3. an environment variable whose NAME is the ref
# An unresolvable reference fails closed. It never degrades to "write it unencrypted", which
# would ship tenant data to an off-VPS destination in the clear.
#
# The scratch directory is created HERE, at source time, in the main shell -- not lazily inside
# bk_tmpdir(). Every caller writes `$(bk_tmpdir)/x`, which runs the function in a command
# substitution subshell; creating the directory there would register the cleanup trap in that
# subshell, and the trap would fire the instant the substitution ended, deleting the directory
# before the caller could write to it. That bug is not theoretical: it was caught by running
# `config.sh run`, which failed with "listing: No such file or directory".
BK_TMPDIR="$(mktemp -d "${TMPDIR:-/tmp}/docagent-backup-${BK_SCOPE}.XXXXXXXX")"
chmod 0700 "$BK_TMPDIR"
# shellcheck disable=SC2064  # expand BK_TMPDIR now, not at trap time
trap "rm -rf -- '${BK_TMPDIR}'" EXIT INT TERM

# Resolved key material, decrypted databases and plaintext intermediates only ever live under
# this directory, so the trap above is the single thing that guarantees they do not outlive the
# process on any exit path -- success, failure, or signal.
bk_tmpdir() { printf '%s' "$BK_TMPDIR"; }

bk_resolve_ref_to_file() {
  local ref="$1" kind="$2" out
  out="$(bk_tmpdir)/${kind}"
  : >"$out"; chmod 0600 "$out"
  if [[ -n "${DOCAGENT_SECRET_RESOLVER:-}" ]]; then
    command -v "$DOCAGENT_SECRET_RESOLVER" >/dev/null 2>&1 \
      || bk_die_misuse "DOCAGENT_SECRET_RESOLVER names a command that is not executable"
    "$DOCAGENT_SECRET_RESOLVER" "$ref" >"$out" 2>/dev/null \
      || bk_die_misuse "the secret resolver could not resolve the ${kind} reference"
  elif [[ -f "$ref" && -r "$ref" ]]; then
    cat -- "$ref" >"$out"
  elif [[ -n "${!ref:-}" ]]; then
    printf '%s\n' "${!ref}" >"$out"
  else
    bk_die_misuse "the ${kind} reference resolves to nothing (no resolver, no readable file, no such variable). Refusing: an unencrypted archive is not an option"
  fi
  [[ -s "$out" ]] || bk_die_misuse "the ${kind} reference resolved to an empty value"
  printf '%s' "$out"
}

# The recipient is a PUBLIC key: the backup host encrypts to it and cannot decrypt. That is why
# `run` needs no private key at all, and only `verify`/`restore` need BACKUP_KEY_REF.
bk_recipient_file() {
  bk_require_env BACKUP_RECIPIENT_REF
  bk_resolve_ref_to_file "$BACKUP_RECIPIENT_REF" recipient
}

bk_identity_file() {
  bk_require_env BACKUP_KEY_REF
  # ../encryption.md section 1, re-asserted at the point of use. backup-run.sh checks it
  # statically, but a job must never decrypt an archive with the production disk key.
  if [[ -n "${STORAGE_ENCRYPTION_KEY_REF:-}" \
        && "${BACKUP_KEY_REF}" == "${STORAGE_ENCRYPTION_KEY_REF}" ]]; then
    bk_die_misuse "BACKUP_KEY_REF names the same reference as STORAGE_ENCRYPTION_KEY_REF; the backup key must be distinct from the production key"
  fi
  bk_resolve_ref_to_file "$BACKUP_KEY_REF" identity
}

# --- the archive ----------------------------------------------------------------------------
bk_archive_path() { printf '%s/%s-%s.%s' "$BK_STAGING" "$BK_SCOPE" "$BK_CORRELATION_ID" "$1"; }

# Stream stdin through the envelope into $1. Nothing is ever buffered to disk in plaintext: the
# only file created is the ciphertext, so the caller's no-plaintext assertion holds by
# construction rather than by cleanup. `set -o pipefail` is on, so a failure of pg_dump / tar /
# sqlite3 upstream fails the job instead of producing a short, well-formed, encrypted archive
# of nothing -- which is the single most dangerous output this code could produce.
bk_encrypt_stdin_to() {
  local out="$1" recipient
  bk_require_tools age sha256sum
  recipient="$(bk_recipient_file)"
  if [[ "$BK_COMPRESS" == "yes" ]]; then
    bk_require_tools zstd
    zstd -3 -T1 -q -c | age --encrypt --recipients-file "$recipient" --output "$out"
  else
    age --encrypt --recipients-file "$recipient" --output "$out"
  fi
  [[ -s "$out" ]] || bk_fail "the envelope produced an empty archive"
  # Digest the ciphertext, written in the archive's own directory so that `sha256sum -c` works
  # from there -- which is how backup-run.sh:607-609 invokes it.
  ( cd "$(dirname -- "$out")" \
    && sha256sum -- "$(basename -- "$out")" >"$(basename -- "$out").sha256" )
  chmod 0600 "$out" "${out}.sha256"
  bk_log "archive written: $(bk_archive_bytes "$out") bytes of ciphertext + sha256 sidecar"
}

# Decrypt $1 to stdout. Used by `verify` and `restore` only.
bk_decrypt_to_stdout() {
  local archive="$1" identity
  bk_require_tools age
  identity="$(bk_identity_file)"
  if [[ "$BK_COMPRESS" == "yes" ]]; then
    bk_require_tools zstd
    age --decrypt --identity "$identity" -- "$archive" | zstd -d -q -c
  else
    age --decrypt --identity "$identity" -- "$archive"
  fi
}

bk_archive_bytes()  { stat -c '%s' -- "$1" 2>/dev/null || printf '0'; }
bk_archive_sha256() { awk '{print $1; exit}' <"${1}.sha256" 2>/dev/null || printf ''; }

# Locate this scope's archive inside a restore archive directory. --archive-set selects a run;
# an empty set is refused rather than resolved to "the newest thing lying around", because
# restoring an unidentified archive makes the erasure watermark meaningless.
bk_find_restore_archive() {
  [[ -n "$BK_ARCHIVE_SET" ]] \
    || bk_die_misuse "restore requires a non-empty --archive-set: the erasure replay watermark comes from the archive set's manifest, so an unidentified archive cannot be lawfully restored"
  bk_assert_id "$BK_ARCHIVE_SET"
  local found
  found="$(find "$BK_ARCHIVE_DIR" -maxdepth 2 -type f \
            -name "${BK_SCOPE}-${BK_ARCHIVE_SET}.*" ! -name '*.sha256' -print -quit)"
  [[ -n "$found" ]] || bk_die_env "no ${BK_SCOPE} archive for the requested archive set"
  printf '%s' "$found"
}

# Integrity before decryption: the sidecar is checked first so a corrupt archive fails without
# the key ever being resolved.
bk_assert_sidecar() {
  local archive="$1"
  [[ -f "${archive}.sha256" ]] || bk_fail "no .sha256 sidecar; integrity is unprovable"
  ( cd "$(dirname -- "$archive")" \
    && sha256sum -c --status -- "$(basename -- "${archive}.sha256")" ) \
    || bk_fail "checksum mismatch; the archive is corrupt and will not be decrypted"
}

# --- the manifest ---------------------------------------------------------------------------
# Plaintext on purpose (../encryption.md section 4): a restore must know what it is restoring
# before it can decrypt anything. It therefore carries COUNTS AND IDENTIFIERS ONLY.
#
# Forbidden, and refused rather than escaped: any filename, object key, bucket path, tenant
# display name, email, subject reference or SQL text. The per-object checksum list lives INSIDE
# the encrypted archive -- an object key is a filename, and filenames are personal data here.
bk_write_manifest() {
  local archive="$1"; shift
  [[ -n "$BK_MANIFEST" ]] || { bk_log "no --manifest given; counts not recorded"; return 0; }
  local kv k v pairs=() bytes sha
  bytes="$(bk_archive_bytes "$archive")"
  sha="$(bk_archive_sha256 "$archive")"
  for kv in "$@"; do
    k="${kv%%=*}"; v="${kv#*=}"
    [[ "$v" =~ ^[A-Za-z0-9_.:+-]*$ ]] \
      || bk_fail "manifest field '${k}' is not a count or an identifier; a filename or free text must never enter the plaintext manifest"
    pairs+=("$k=$v")
  done
  mkdir -p -- "$(dirname -- "$BK_MANIFEST")"
  {
    printf '{\n'
    printf '  "scope": "%s",\n'          "$BK_SCOPE"
    printf '  "correlation_id": "%s",\n' "$BK_CORRELATION_ID"
    printf '  "created_at": "%s",\n'     "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf '  "archive_bytes": %s,\n'    "${bytes:-0}"
    printf '  "archive_sha256": "%s",\n' "$sha"
    # The NAME in BACKUP_KEY_REF, never the key. This is the one manifest field whose misuse
    # would write key material into a plaintext file, so it is written from the ref, never
    # from a resolved value.
    printf '  "key_ref": "%s",\n'        "${BACKUP_KEY_REF:-}"
    printf '  "erasure_register_high_water": "%s"' "${BACKUP_ERASURE_HIGH_WATER:-unset}"
    for kv in "${pairs[@]+"${pairs[@]}"}"; do
      printf ',\n  "%s": "%s"' "${kv%%=*}" "${kv#*=}"
    done
    printf '\n}\n'
  } >"$BK_MANIFEST"
  chmod 0600 "$BK_MANIFEST"
  bk_log "manifest written (counts and identifiers only)"
}

bk_manifest_field() {
  local manifest="$1" field="$2"
  [[ -f "$manifest" ]] || return 1
  sed -n "s/.*\"${field}\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^\",}]*\)\"\{0,1\}.*/\1/p" \
    "$manifest" | head -1
}

# Compare a count re-read from the archive against the count recorded at archive time.
# A mismatch is FAILED, never a warning: an archive whose contents disagree with its manifest is
# not a backup, it is a file of the right size. A MISSING count is also FAILED -- absence of
# proof is not proof.
bk_compare_count() {
  local label="$1" observed="$2" manifest="$3" field="$4" expected
  expected="$(bk_manifest_field "$manifest" "$field" || true)"
  [[ -n "$expected" ]] \
    || bk_fail "${label}: the manifest records no ${field}, so the archive's contents cannot be proven"
  [[ "$observed" == "$expected" ]] \
    || bk_fail "${label}: archive has ${observed}, manifest recorded ${expected}"
  bk_log "${label}: ${observed} matches the manifest"
}

bk_begin()   { BK_STARTED_AT="$(date -u +%s)"; }
bk_elapsed() { printf '%s' "$(( $(date -u +%s) - ${BK_STARTED_AT:-$(date -u +%s)} ))"; }
