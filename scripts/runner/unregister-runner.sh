#!/usr/bin/env bash
# De-register the runner and remove its local credentials. MUTATES: deletes the runner record on
# GitHub and the .runner / .credentials files. It does NOT touch the deployed stack.
#
# Safe to run when the runner is already unregistered: that is the normal steady state for an
# ephemeral runner between jobs, so it reports it and exits 0 rather than failing.
#
# Like registration, the removal token is read at run time from a prompt or a named environment
# variable - never from a flag.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ASSUME_YES=false
INSTANCE="gh-runner"
TOKEN_ENV=""
REPO_SLUG=""
FORCE_LOCAL=false

RUNNER_USER="gh-runner"
OPT_BASE="/opt/github-runner"

usage() {
  cat <<'TXT'
unregister-runner.sh - de-register the runner and remove its credentials. MUTATES.

Usage:
  sudo scripts/runner/unregister-runner.sh --yes

Options:
  --help               Show this help and exit 0. Touches nothing.
  --instance NAME      Install instance to unregister (default: gh-runner).
  --token-env VARNAME  Read the removal token from this environment variable. Pass the NAME,
                       never the value. Without it, the token is read from a prompt.
  --repo OWNER/NAME    Repository the runner is registered with. Only used to print the right
                       `gh api` command in messages. Default: derived from the origin remote.
  --force-local        Delete the local .runner / .credentials files even though GitHub could
                       not be reached. Use only when the repository or the runner record is
                       already gone. It leaves an orphaned record if one still exists - go and
                       delete it in repository settings, because an orphaned record keeps a
                       valid credential pointing at this host.
  --yes                Actually unregister. Without it the plan is printed and the script
                       exits 2 having changed nothing.
  --json               Emit a machine-readable result on stdout (progress to stderr).
  --repo-root DIR      Repository root (default: the parent of scripts/).

Getting a removal token (short-lived, single-use, and NOT the registration token)
  gh api -X POST repos/OWNER/NAME/actions/runners/remove-token --jq .token

Order of operations when decommissioning
  1. Stop the service first, so no job is running while the credentials disappear:
       sudo systemctl disable --now github-runner@<instance>
  2. sudo scripts/runner/unregister-runner.sh --yes
  Removing the runner only blocks CI. It never touches the deployed stack or any tenant data.

Exit codes
  0  unregistered, or already unregistered (idempotent - it says which)
  1  a gate failed (the removal was rejected, or local files survived the removal)
  2  misuse, missing prerequisite, no token supplied, or --yes absent (plan only)
  3  the environment is unavailable (no runner installed, no TTY for the prompt)

The token is never printed, never logged, and never stored by this script.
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

RM_TOKEN=""
cleanup() {
  RM_TOKEN=""
  unset RM_TOKEN
  return 0
}
trap cleanup EXIT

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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --force-local) FORCE_LOCAL=true; shift ;;
    --token-env)
      [[ $# -ge 2 ]] || die_misuse "--token-env needs a variable NAME, not a value"
      TOKEN_ENV="$2"; shift 2 ;;
    --repo)
      [[ $# -ge 2 ]] || die_misuse "--repo needs OWNER/NAME"
      REPO_SLUG="$2"; shift 2 ;;
    --instance)
      [[ $# -ge 2 ]] || die_misuse "--instance needs a name"
      INSTANCE="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --token|--token=*)
      log "error: --token is not accepted, by design."
      log "  A token on the command line is recorded in your shell history and is visible in"
      log "  'ps' to every user on this host. Use the prompt, or --token-env VARNAME."
      exit 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || die_env "python3 is required for --json"
fi
[[ "$INSTANCE" =~ ^[a-zA-Z0-9_-]+$ ]] || die_misuse "--instance must be [a-zA-Z0-9_-]+"

INSTALL_DIR="${OPT_BASE}/${INSTANCE}"

if [[ -z "$REPO_SLUG" ]]; then
  if command -v git >/dev/null 2>&1 \
     && git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    origin="$(git -C "$REPO_ROOT" remote get-url origin 2>/dev/null || true)"
    if [[ "$origin" =~ ^[^@]+@[^:]+:([^/]+)/(.+)$ ]]; then
      REPO_SLUG="${BASH_REMATCH[1]}/${BASH_REMATCH[2]%.git}"
    elif [[ "$origin" =~ ^https?://[^/]+/([^/]+)/(.+)$ ]]; then
      REPO_SLUG="${BASH_REMATCH[1]}/${BASH_REMATCH[2]%.git}"
    fi
  fi
fi
REPO_SLUG="${REPO_SLUG:-OWNER/NAME}"

print_plan() {
  local src="interactive prompt"
  [[ -z "$TOKEN_ENV" ]] || src="environment variable named ${TOKEN_ENV} (value never read aloud)"
  cat >&2 <<PLAN
${SCRIPT_NAME}: plan (nothing has been changed)

  instance           ${INSTANCE}
  install dir        ${INSTALL_DIR}
  token source       ${src}
  force local        ${FORCE_LOCAL}

  Removes the runner record on GitHub and deletes ${INSTALL_DIR}/.runner and .credentials.
  Does NOT stop the systemd unit, delete the runner binaries, or touch the deployed stack.
PLAN
}

# --- nothing installed ------------------------------------------------------
if [[ ! -d "$INSTALL_DIR" ]]; then
  record "installed" skip "no runner directory at ${INSTALL_DIR}"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: no runner is installed at ${INSTALL_DIR}; nothing to unregister"
  exit 0
fi

# --- already unregistered ---------------------------------------------------
# This is the normal state of an ephemeral runner between jobs. Report it and succeed.
if [[ ! -f "${INSTALL_DIR}/.runner" && ! -f "${INSTALL_DIR}/.credentials" ]]; then
  record "already-unregistered" pass \
    "no .runner and no .credentials in ${INSTALL_DIR}; already unregistered"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: already unregistered - nothing to do."
  log "  For an ephemeral runner this is also the expected state between jobs."
  log "  If a stale runner still appears in repository settings, delete it there: the local"
  log "  credential is gone, so the record is orphaned."
  exit 0
fi

if [[ "$ASSUME_YES" != true ]]; then
  print_plan
  log ""
  log "refusing to act without --yes"
  exit 2
fi

# --- who may run this -------------------------------------------------------
id -u "$RUNNER_USER" >/dev/null 2>&1 || \
  die_env "user ${RUNNER_USER} does not exist; this host has no configured runner"
RUNNER_UID="$(id -u "$RUNNER_USER")"
PRIV_PREFIX=()
if [[ "${EUID}" -eq 0 ]]; then
  command -v runuser >/dev/null 2>&1 || die_misuse "runuser is required to drop to ${RUNNER_USER}"
  PRIV_PREFIX=(runuser -u "$RUNNER_USER" --)
elif [[ "${EUID}" -eq "$RUNNER_UID" ]]; then
  PRIV_PREFIX=()
else
  log "error: run this as root (it drops to ${RUNNER_USER}) or as ${RUNNER_USER} itself."
  log "  ${INSTALL_DIR} is mode 0750 owned by ${RUNNER_USER}; uid ${EUID} cannot remove the"
  log "  credentials there."
  log "  Either:  sudo scripts/runner/${SCRIPT_NAME} --yes"
  log "       or:  sudo -u ${RUNNER_USER} scripts/runner/${SCRIPT_NAME} --yes"
  exit 2
fi

[[ -x "${INSTALL_DIR}/config.sh" ]] || \
  die_env "${INSTALL_DIR}/config.sh is missing; cannot de-register cleanly"

# --- warn if the service is still up ---------------------------------------
# Pulling credentials out from under a running job leaves a half-finished workflow and a
# confusing GitHub-side state. Refuse; do not stop the unit on the operator's behalf.
if command -v systemctl >/dev/null 2>&1; then
  if systemctl is-active --quiet "github-runner@${INSTANCE}" 2>/dev/null; then
    log "  WARNING: github-runner@${INSTANCE} is still active. Stop it first:"
    log "  WARNING:   sudo systemctl disable --now github-runner@${INSTANCE}"
    record "service-stopped" fail \
      "github-runner@${INSTANCE} is active; stop it before removing the credentials"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    exit 1
  fi
  record "service-stopped" pass "github-runner@${INSTANCE} is not active"
else
  record "service-stopped" skip "systemctl unavailable; could not confirm the unit is stopped"
fi

# --- obtain the token -------------------------------------------------------
if [[ -n "$TOKEN_ENV" ]]; then
  [[ "$TOKEN_ENV" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || \
    die_misuse "--token-env must be a variable name, got: ${TOKEN_ENV}"
  RM_TOKEN="${!TOKEN_ENV:-}"
  [[ -n "$RM_TOKEN" ]] || die_misuse "the environment variable named ${TOKEN_ENV} is empty"
  record "token-source" pass "read from the environment variable named on the command line"
elif [[ "$FORCE_LOCAL" == true ]]; then
  record "token-source" skip "--force-local: no token requested, GitHub will not be contacted"
else
  if [[ ! -r /dev/tty ]]; then
    die_env "no TTY available for the token prompt; use --token-env VARNAME in automation"
  fi
  log ""
  log "Paste the removal token (it will not be shown, and is not stored). Obtain it with:"
  log "  gh api -X POST repos/${REPO_SLUG}/actions/runners/remove-token --jq .token"
  IFS= read -rs RM_TOKEN < /dev/tty || die_env "could not read the token from the TTY"
  log ""
  [[ -n "$RM_TOKEN" ]] || die_misuse "no token entered"
  record "token-source" pass "read from an interactive prompt, not echoed"
fi

# --- remove -----------------------------------------------------------------
if [[ "$FORCE_LOCAL" == true && -z "$RM_TOKEN" ]]; then
  record "remove-remote" skip "--force-local: the GitHub-side record was not removed"
  log "  WARNING: the GitHub-side runner record was NOT removed. If one still exists, delete"
  log "  WARNING: it in repository settings - an orphaned record keeps a credential for this"
  log "  WARNING: host alive."
else
  log ""
  log "  de-registering instance ${INSTANCE}"
  # Same honest caveat as registration: argv of this child is briefly visible in /proc to the
  # same user. The removal token is short-lived and single-use.
  set +e
  "${PRIV_PREFIX[@]}" env -C "$INSTALL_DIR" ./config.sh remove --token "$RM_TOKEN" >&2
  remove_rc=$?
  set -e
  RM_TOKEN=""
  unset RM_TOKEN

  if [[ "$remove_rc" -ne 0 ]]; then
    record "remove-remote" fail "config.sh remove exited ${remove_rc}"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    log "${SCRIPT_NAME}: removal failed. Common causes: an expired or already-used removal"
    log "  token, a registration token used instead of a removal token, or no admin rights."
    log "  The local credentials were left in place on purpose: deleting them without removing"
    log "  the GitHub record would orphan a live credential. If the record is already gone,"
    log "  re-run with --force-local."
    exit 1
  fi
  record "remove-remote" pass "runner record removed and local credentials deleted"
fi

# --- verify -----------------------------------------------------------------
# Never report "removed" without checking. A surviving .credentials is a live credential.
leftovers=()
for f in .runner .credentials .credentials_rsaparams; do
  [[ -e "${INSTALL_DIR}/${f}" ]] && leftovers+=("$f")
done

if [[ ${#leftovers[@]} -gt 0 ]]; then
  if [[ "$FORCE_LOCAL" == true ]]; then
    for f in "${leftovers[@]}"; do
      rm -f -- "${INSTALL_DIR}/${f}"
    done
    remaining=()
    for f in .runner .credentials .credentials_rsaparams; do
      [[ -e "${INSTALL_DIR}/${f}" ]] && remaining+=("$f")
    done
    if [[ ${#remaining[@]} -gt 0 ]]; then
      record "local-clean" fail "files still present after --force-local: ${remaining[*]}"
    else
      record "local-clean" pass "local credential files deleted (--force-local)"
    fi
  else
    record "local-clean" fail \
      "credential files survived the removal: ${leftovers[*]} - treat them as live credentials"
  fi
else
  record "local-clean" pass "no .runner, .credentials or .credentials_rsaparams remain"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
  exit 1
fi

log ""
log "${SCRIPT_NAME}: unregistered. CI can no longer run on this host."
log "The deployed stack was not touched. To finish decommissioning:"
log "  sudo systemctl disable --now github-runner@${INSTANCE}"
log "and confirm the runner no longer appears in repository settings."
exit 0
