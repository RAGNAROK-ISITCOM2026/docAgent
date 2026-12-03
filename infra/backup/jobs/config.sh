#!/usr/bin/env bash
# config - the versioned configuration bundle. Implements ./config-bundle.md.
# The only scope with no personal data, and therefore the only one exempt from erasure replay.
#
# STATUS: written, never executed as part of a real backup run. Unlike the other four scopes this
# job needs no live store, so `run` and `verify` are exercisable from a checkout alone.
#
# The point is NOT disaster recovery of text files -- those are in git. The point is answering
# "what was the configuration when this archive was taken?" A restored database under a different
# log allowlist, a different tool allowlist or different image digests is not the system that
# produced the data.
#
# WHAT MUST NEVER GO IN: infra/env/*.env. Those are the rendered files holding real values. They
# are git-ignored for the same reason they are excluded here -- a config bundle containing an env
# file is a backup of your secrets, encrypted with a key whose whole purpose is to be recoverable
# by an operator under stress. Only *.env.example (names with empty values) is in scope.
# The exclusion is enforced TWICE: by the include list, and by an assertion over the listing that
# runs BEFORE anything is encrypted.
set -Eeuo pipefail

BK_SCOPE=config
BK_COMPRESS=yes
# shellcheck source=./_common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/_common.sh"

# This script lives at <root>/infra/backup/jobs/.
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"

# config-bundle.md "What goes in". A missing path is skipped with a log line rather than failing
# the bundle: the tool allowlist and the qdrant compose file legitimately may not exist yet.
bundle_paths() {
  local p
  for p in \
      infra/compose \
      infra/observability/alloy/config.alloy \
      infra/observability/allowlist.json \
      infra/docker/pins.lock \
      infra/docker/hardening.md \
      packages/contracts/VERSION
  do
    [[ -e "${REPO_ROOT}/${p}" ]] && printf '%s\n' "$p"
  done
  # The agent tool allowlist, wherever it currently lives. Named explicitly rather than globbed
  # across the tree, so the bundle cannot silently widen into something unreviewed.
  for p in \
      services/worker-agent/orchestrator/tool_allowlist.json \
      services/worker-agent/agents/tool_allowlist.json \
      infra/observability/tool-allowlist.json
  do
    [[ -e "${REPO_ROOT}/${p}" ]] && printf '%s\n' "$p"
  done
  # Variable NAMES only: *.env.example is committed and holds empty values.
  local f
  while IFS= read -r f; do
    [[ -n "$f" ]] && printf '%s\n' "${f#"${REPO_ROOT}/"}"
  done < <(find "${REPO_ROOT}/infra/env" -maxdepth 1 -name '*.env.example' 2>/dev/null | sort)
}

# Fail closed on the one mistake that would turn this bundle into a secret leak.
assert_no_env_files() {
  local listing="$1"
  if grep -oE '[^/[:space:]]*\.env(\.[^/[:space:]]*)?$' "$listing" 2>/dev/null \
     | grep -vE '\.env\.example$' | grep -q .; then
    bk_fail "a rendered .env file reached the bundle listing; refusing to encrypt a backup of your secrets"
  fi
}

do_run() {
  bk_begin
  bk_require_tools tar sha256sum
  local archive listing count pins_sha
  archive="$(bk_archive_path 'tar.zst.age')"

  local -a paths=()
  while IFS= read -r p; do [[ -n "$p" ]] && paths+=("$p"); done < <(bundle_paths)
  [[ ${#paths[@]} -gt 0 ]] \
    || bk_fail "no configuration paths resolved; an empty bundle is not a backup"

  # Produce the listing and assert on it first, so the secret check happens before encryption.
  listing="$(bk_tmpdir)/listing"
  ( cd "$REPO_ROOT" && tar --create --numeric-owner --exclude='*.env' --exclude-vcs \
        --verbose --file /dev/null -- "${paths[@]}" ) >"$listing" 2>/dev/null \
    || bk_fail "the bundle listing could not be produced"
  assert_no_env_files "$listing"
  count="$(grep -cv '/$' "$listing" || true)"

  pins_sha="$(sha256sum "${REPO_ROOT}/infra/docker/pins.lock" | awk '{print $1}')"

  ( cd "$REPO_ROOT" && tar --create --numeric-owner --exclude='*.env' --exclude-vcs \
        --file - -- "${paths[@]}" ) \
    | bk_encrypt_stdin_to "$archive"

  bk_write_manifest "$archive" \
    "method=tar-zstd-versioned-bundle" \
    "entry_count=${count:-0}" \
    "pins_sha256=${pins_sha}"
  bk_log "run complete in $(bk_elapsed)s"
}

# config-bundle.md "Verification":
#   1. tar listing parses and contains every expected path
#   2. `docker compose config` renders from the bundled compose files (STATIC render, no daemon
#      action, nothing started)
#   3. pins.lock digests match the digest recorded in the manifest
# A bundle that cannot render is FAILED -- a config backup you cannot read is a file.
do_verify() {
  bk_begin
  bk_require_tools tar sha256sum
  bk_assert_sidecar "$BK_ARCHIVE"
  local work listing count pins_sha f ok=0
  work="$(bk_tmpdir)/verify"
  mkdir -p "$work"
  bk_decrypt_to_stdout "$BK_ARCHIVE" | tar --extract --file - --directory "$work" \
    || bk_fail "the bundle could not be extracted; it does not parse as a tar archive"

  listing="$(bk_tmpdir)/verify-listing"
  ( cd "$work" && find . -mindepth 1 ) >"$listing"
  assert_no_env_files "$listing"
  count="$(find "$work" -type f | wc -l | tr -d '[:space:]')"
  bk_compare_count "entry count" "${count:-0}" "$BK_MANIFEST" entry_count

  [[ -f "${work}/infra/docker/pins.lock" ]] \
    || bk_fail "the bundle carries no pins.lock, so the running image digests cannot be established"
  pins_sha="$(sha256sum "${work}/infra/docker/pins.lock" | awk '{print $1}')"
  bk_compare_count "pins.lock digest" "$pins_sha" "$BK_MANIFEST" pins_sha256

  # Static render only: `docker compose config` parses and interpolates, starts nothing and needs
  # no daemon. Values are deliberately NOT in the bundle, so an unset-variable error still proves
  # the structure parsed. If the CLI is absent the check is REPORTED as not performed -- never
  # silently passed.
  if docker compose version >/dev/null 2>&1; then
    for f in "${work}"/infra/compose/compose.yaml; do
      [[ -f "$f" ]] || continue
      if docker compose -f "$f" config --quiet >/dev/null 2>&1; then
        ok=1
      elif docker compose -f "$f" config 2>&1 | grep -qiE 'required variable|is not set'; then
        ok=1
        bk_log "compose render reached variable interpolation: structure is valid, values are absent by design"
      fi
    done
    [[ "$ok" -eq 1 ]] \
      || bk_fail "the bundled compose file does not render; the bundle is unreadable as configuration"
    bk_log "compose render: structure valid (static render, nothing started)"
  else
    bk_log "NOT VERIFIED: the docker compose CLI is absent, so the render check did not run. Reported, not passed."
  fi
  bk_log "verify complete in $(bk_elapsed)s"
}

# No store to reach: the bundle is built from the checkout, so the only thing that can make this
# scope unavailable is a missing path.
do_probe() {
  [[ -d "${REPO_ROOT}/infra/compose" ]] \
    || bk_die_env "infra/compose is not present; there is no configuration to bundle"
  [[ -f "${REPO_ROOT}/infra/docker/pins.lock" ]] \
    || bk_die_env "infra/docker/pins.lock is not present"
}

do_restore() {
  bk_begin
  bk_require_tools tar
  local archive dest
  archive="$(bk_find_restore_archive)"
  bk_assert_sidecar "$archive"
  # config-bundle.md: the bundle is unpacked into a SCRATCH TREE, never over the working tree.
  # Restore step 9 reads it to answer "what was the configuration?"; it does not reinstate it.
  dest="${RESTORE_CONFIG_DIR:-}"
  [[ -n "$dest" ]] \
    || bk_die_misuse "restore requires RESTORE_CONFIG_DIR naming a scratch directory; this bundle is never unpacked over the working tree"
  mkdir -p -- "$dest"
  case "$(cd -- "$dest" && pwd)/" in
    "${REPO_ROOT}/"*) bk_die_misuse "RESTORE_CONFIG_DIR is inside the repository; refusing to overwrite the working tree" ;;
  esac
  bk_decrypt_to_stdout "$archive" | tar --extract --file - --directory "$dest" \
    || bk_fail "the bundle could not be extracted into the scratch tree"
  bk_log "config bundle unpacked into the scratch tree in $(bk_elapsed)s"
}

bk_parse_args "$@"
case "$BK_VERB" in
  run)                  do_run ;;
  verify)               do_verify ;;
  probe)                do_probe ;;
  restore)              do_restore ;;
  probe-restore-target) bk_die_misuse "probe-restore-target is implemented by the postgres job only" ;;
esac
