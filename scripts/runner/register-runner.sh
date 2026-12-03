#!/usr/bin/env bash
# Register the installed runner with ONE repository, ephemeral by default. MUTATES: it writes the
# runner's .runner and .credentials files and creates a runner record on GitHub.
#
# The registration token never arrives as a flag. A flag lands in ~/.bash_history, in `ps` output
# for every user on the box, and in any shell trace. It is read from a TTY prompt, or from an
# environment variable whose NAME is given on the command line. It is never echoed and never
# written to a file by this script.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ASSUME_YES=false
EPHEMERAL=true
PERSISTENT_ACCEPTED=false
INSTANCE="gh-runner"
EXTRA_LABELS=""
REPO_SLUG=""
TOKEN_ENV=""
RUNNER_NAME=""
REPLACE=false

RUNNER_USER="gh-runner"
OPT_BASE="/opt/github-runner"
STATE_BASE="/var/lib/github-runner"

# Required by .github/workflows/build.yml and deploy.yml: runs-on [self-hosted, linux, x64,
# docagent-vps]. A missing label means the jobs queue forever against no runner.
BASE_LABELS="self-hosted,linux,x64"

usage() {
  cat <<'TXT'
register-runner.sh - register the runner with one repository, ephemeral by default. MUTATES.

Usage:
  sudo scripts/runner/register-runner.sh --ephemeral --labels docagent-vps --yes

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --ephemeral            One job per registration, then the runner de-registers. DEFAULT.
  --no-ephemeral         Persistent runner. Refused unless --i-accept-persistent-runner-risk
                         is also given. See "Why ephemeral" below.
  --i-accept-persistent-runner-risk
                         Explicit second opt-in for --no-ephemeral. Record an ADR.
  --labels CSV           Extra labels to add, comma-separated (e.g. docagent-vps).
                         self-hosted, linux and x64 are always included.
  --repo OWNER/NAME      Target repository. Default: derived from the `origin` git remote.
                         Repository scope only - an org-wide or enterprise runner is refused.
  --token-env VARNAME    Read the registration token from this environment variable. Pass the
                         NAME, never the value. Without it, the token is read from a prompt.
  --name NAME            Runner name as it appears in repository settings.
                         Default: docagent-vps-<short hostname>.
  --instance NAME        Install instance to register (default: gh-runner), matching
                         install-self-hosted-runner.sh --instance.
  --replace              Replace an existing runner record with the same name.
  --yes                  Actually register. Without it the plan is printed and the script
                         exits 2 having changed nothing.
  --json                 Emit a machine-readable result on stdout (progress to stderr).
  --repo-root DIR        Repository root (default: the parent of scripts/).

Getting a registration token (it expires in about one hour, and is single-use)
  Repository -> Settings -> Actions -> Runners -> New self-hosted runner, or:
    gh api -X POST repos/OWNER/NAME/actions/runners/registration-token --jq .token
  Do NOT paste it into a flag, an env file, a ticket, or a chat message. Prefer the prompt.
  If you must use --token-env, set the variable with a leading space so your shell skips the
  history entry, and unset it immediately afterwards.

Why ephemeral is the default
  A persistent runner keeps the filesystem, the Docker layer cache, any leaked credential and
  any planted binary from job N and hands them to job N+1. On a VPS that also holds tenant
  documents, one poisoned job becomes every later job. Ephemeral means one job per registration:
  the blast radius is a single workflow run. The systemd unit restarts and re-registration is
  needed for the next job, which is the point, not an inconvenience.

Why repository scope only
  An org-wide runner is offered to every repository in the org, including any public one. A
  public repository plus a self-hosted runner is arbitrary code execution from strangers on the
  host that holds tenant documents. This script refuses anything but a single repository.

Exit codes
  0  registered, or already registered with the expected labels (idempotent)
  1  a gate failed (registration rejected, or the resulting labels are wrong)
  2  misuse, missing prerequisite, no token supplied, or --yes absent (plan only)
  3  the environment is unavailable (the runner is not installed, no TTY for the prompt)

The token is never printed, never logged, never stored by this script, and is unset as soon as
the runner's own configure step has consumed it.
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

REG_TOKEN=""
cleanup() {
  # Clear the token from this shell's memory on every exit path, including a failure.
  REG_TOKEN=""
  unset REG_TOKEN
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
    --ephemeral) EPHEMERAL=true; shift ;;
    --no-ephemeral) EPHEMERAL=false; shift ;;
    --i-accept-persistent-runner-risk) PERSISTENT_ACCEPTED=true; shift ;;
    --replace) REPLACE=true; shift ;;
    --labels)
      [[ $# -ge 2 ]] || die_misuse "--labels needs a comma-separated list"
      EXTRA_LABELS="$2"; shift 2 ;;
    --repo)
      [[ $# -ge 2 ]] || die_misuse "--repo needs OWNER/NAME"
      REPO_SLUG="$2"; shift 2 ;;
    --token-env)
      [[ $# -ge 2 ]] || die_misuse "--token-env needs a variable NAME, not a value"
      TOKEN_ENV="$2"; shift 2 ;;
    --name)
      [[ $# -ge 2 ]] || die_misuse "--name needs a value"
      RUNNER_NAME="$2"; shift 2 ;;
    --instance)
      [[ $# -ge 2 ]] || die_misuse "--instance needs a name"
      INSTANCE="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --token|--token=*)
      # Refusing this is the whole point, so refuse it by name rather than as "unknown argument".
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
WORK_DIR="${STATE_BASE}/${INSTANCE}/_work"

# --- the runner must already be installed -----------------------------------
if [[ ! -d "$INSTALL_DIR" ]]; then
  die_env "no runner at ${INSTALL_DIR}; run install-self-hosted-runner.sh first"
fi
[[ -x "${INSTALL_DIR}/config.sh" ]] || \
  die_env "${INSTALL_DIR}/config.sh is missing; the installation is incomplete"
id -u "$RUNNER_USER" >/dev/null 2>&1 || \
  die_env "user ${RUNNER_USER} does not exist; run install-self-hosted-runner.sh first"

# --- who may run this -------------------------------------------------------
# config.sh must run AS gh-runner: it writes .runner and .credentials into a 0750 directory owned
# by that user, and a root-owned credentials file would break the service at start.
RUNNER_UID="$(id -u "$RUNNER_USER")"
PRIV_PREFIX=()
if [[ "${EUID}" -eq 0 ]]; then
  command -v runuser >/dev/null 2>&1 || die_misuse "runuser is required to drop to ${RUNNER_USER}"
  PRIV_PREFIX=(runuser -u "$RUNNER_USER" --)
elif [[ "${EUID}" -eq "$RUNNER_UID" ]]; then
  PRIV_PREFIX=()
else
  log "error: run this as root (it drops to ${RUNNER_USER}) or as ${RUNNER_USER} itself."
  log "  ${INSTALL_DIR} is mode 0750 owned by ${RUNNER_USER}, so your uid ${EUID} cannot"
  log "  write the credentials there, and a root-owned credentials file breaks the service."
  log "  Either:  sudo scripts/runner/${SCRIPT_NAME} ..."
  log "       or:  sudo -u ${RUNNER_USER} scripts/runner/${SCRIPT_NAME} ..."
  exit 2
fi

# --- repository slug --------------------------------------------------------
if [[ -z "$REPO_SLUG" ]]; then
  if command -v git >/dev/null 2>&1 \
     && git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    origin="$(git -C "$REPO_ROOT" remote get-url origin 2>/dev/null || true)"
    # Accept both git@host:owner/name.git and https://host/owner/name(.git)
    if [[ "$origin" =~ ^[^@]+@[^:]+:([^/]+)/(.+)$ ]]; then
      REPO_SLUG="${BASH_REMATCH[1]}/${BASH_REMATCH[2]%.git}"
    elif [[ "$origin" =~ ^https?://[^/]+/([^/]+)/(.+)$ ]]; then
      REPO_SLUG="${BASH_REMATCH[1]}/${BASH_REMATCH[2]%.git}"
    fi
  fi
fi
[[ -n "$REPO_SLUG" ]] || die_misuse "could not derive the repository; pass --repo OWNER/NAME"

# Exactly one slash, and neither half empty: that is what "repository scope" means here.
if [[ ! "$REPO_SLUG" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  log "error: --repo must be exactly OWNER/NAME, got: ${REPO_SLUG}"
  log "  An org-wide or enterprise runner is refused: it would be offered to every repository"
  log "  in the org, including any public one, on the host that holds tenant documents."
  exit 2
fi
RUNNER_URL="https://github.com/${REPO_SLUG}"

# --- labels -----------------------------------------------------------------
LABELS="$BASE_LABELS"
if [[ -n "$EXTRA_LABELS" ]]; then
  LABELS="${LABELS},${EXTRA_LABELS}"
fi
# The workflows select on docagent-vps; without it the jobs never find this runner.
if [[ ",${LABELS}," != *",docagent-vps,"* ]]; then
  log "error: the label 'docagent-vps' is required."
  log "  build.yml and deploy.yml use runs-on: [self-hosted, linux, x64, docagent-vps]."
  log "  Without it every job queues forever against no runner. Pass --labels docagent-vps."
  exit 2
fi

if [[ -z "$RUNNER_NAME" ]]; then
  RUNNER_NAME="docagent-vps-$(hostname -s 2>/dev/null || printf 'host')"
fi

# --- the ephemeral decision -------------------------------------------------
if [[ "$EPHEMERAL" != true && "$PERSISTENT_ACCEPTED" != true ]]; then
  log "error: --no-ephemeral requires --i-accept-persistent-runner-risk as well."
  log "  A persistent runner hands job N's filesystem, Docker cache, leaked credentials and"
  log "  any planted binary to job N+1. On this host that means one poisoned workflow run can"
  log "  reach every later run, and the VPS holds tenant documents."
  log "  If you genuinely need it, pass both flags and record an ADR saying why."
  exit 2
fi

print_plan() {
  local eph="ephemeral (one job per registration)"
  local src="interactive prompt"
  [[ "$EPHEMERAL" == true ]] || eph="PERSISTENT - risk explicitly accepted"
  [[ -z "$TOKEN_ENV" ]] || src="environment variable named ${TOKEN_ENV} (value never read aloud)"
  cat >&2 <<PLAN
${SCRIPT_NAME}: plan (nothing has been changed)

  repository         ${REPO_SLUG}   (repository scope only)
  url                ${RUNNER_URL}
  runner name        ${RUNNER_NAME}
  labels             ${LABELS}
  mode               ${eph}
  install dir        ${INSTALL_DIR}
  work dir           ${WORK_DIR}
  replace existing   ${REPLACE}
  token source       ${src}

  Before registering, confirm runbook 15 step 4 is done: fork-PR workflows require approval for
  all outside collaborators, no workflow uses pull_request_target, the production environment
  has a reviewer, and GITHUB_TOKEN defaults to read-only.
PLAN
}

if [[ "$ASSUME_YES" != true ]]; then
  print_plan
  log ""
  log "refusing to act without --yes"
  exit 2
fi

print_plan

# --- idempotence ------------------------------------------------------------
# An ephemeral runner de-registers itself after each job, so .runner being absent is the normal
# steady state, not an error.
if [[ -f "${INSTALL_DIR}/.runner" ]]; then
  log ""
  if [[ "$REPLACE" != true ]]; then
    record "already-registered" skip \
      "${INSTALL_DIR}/.runner exists; pass --replace to re-register, or unregister first"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    log "${SCRIPT_NAME}: already configured; nothing to do"
    exit 0
  fi
  record "already-registered" pass "existing registration will be replaced (--replace)"
fi

# --- obtain the token -------------------------------------------------------
if [[ -n "$TOKEN_ENV" ]]; then
  [[ "$TOKEN_ENV" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || \
    die_misuse "--token-env must be a variable name, got: ${TOKEN_ENV}"
  # Indirect expansion: the value is read, never printed.
  REG_TOKEN="${!TOKEN_ENV:-}"
  if [[ -z "$REG_TOKEN" ]]; then
    die_misuse "the environment variable named ${TOKEN_ENV} is empty or unset"
  fi
  record "token-source" pass "read from the environment variable named on the command line"
else
  if [[ ! -r /dev/tty ]]; then
    die_env "no TTY available for the token prompt; use --token-env VARNAME in automation"
  fi
  log ""
  log "Paste the registration token (it will not be shown, and is not stored):"
  IFS= read -rs REG_TOKEN < /dev/tty || die_env "could not read the token from the TTY"
  log ""
  [[ -n "$REG_TOKEN" ]] || die_misuse "no token entered"
  record "token-source" pass "read from an interactive prompt, not echoed"
fi

# Shape checks only. These never print the value, not even a prefix: a partial token is still a
# token fragment in a log.
if [[ "${#REG_TOKEN}" -lt 20 ]]; then
  die_misuse "the token looks too short to be a registration token (length checked, not shown)"
fi
if [[ "$REG_TOKEN" =~ ^(gh[pousr]_|github_pat_) ]]; then
  log "error: that is a personal access token, not a runner registration token."
  log "  Registration tokens are short-lived and single-use. Generate one with:"
  log "    gh api -X POST repos/${REPO_SLUG}/actions/runners/registration-token --jq .token"
  exit 2
fi

# --- configure --------------------------------------------------------------
config_args=(
  --unattended
  --url "$RUNNER_URL"
  --name "$RUNNER_NAME"
  --labels "$LABELS"
  --work "$WORK_DIR"
  --disableupdate   # an auto-updating runner is an unpinned binary; update via the installer
)
[[ "$EPHEMERAL" == true ]] && config_args+=(--ephemeral)
[[ "$REPLACE" == true ]] && config_args+=(--replace)

log ""
log "  configuring ${RUNNER_NAME} against ${REPO_SLUG}"

# The token is passed to the runner's own configure step. The residual exposure, stated honestly:
# this one child process's argv is readable in /proc by processes of the same user for the few
# seconds it runs. The official CLI accepts no token on stdin, so it cannot be avoided here. It
# is mitigated by the token being short-lived and single-use - which is why it must never be a
# long-lived PAT, and why the shape check above rejects one.
set +e
"${PRIV_PREFIX[@]}" env -C "$INSTALL_DIR" \
  ./config.sh "${config_args[@]}" --token "$REG_TOKEN" >&2
config_rc=$?
set -e

REG_TOKEN=""
unset REG_TOKEN

if [[ "$config_rc" -ne 0 ]]; then
  record "register" fail "config.sh exited ${config_rc}; the runner is not registered"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: registration failed. Common causes: an expired or already-used token,"
  log "  a token generated for a different repository, or no admin rights on ${REPO_SLUG}."
  exit 1
fi
record "register" pass "runner ${RUNNER_NAME} registered against ${REPO_SLUG}"

# --- verify the result ------------------------------------------------------
if [[ -f "${INSTALL_DIR}/.runner" ]]; then
  record "runner-config" pass "${INSTALL_DIR}/.runner written"
else
  record "runner-config" fail "${INSTALL_DIR}/.runner is absent after a successful configure"
fi

# Re-check the labels from the written config rather than trusting what we asked for.
if [[ -f "${INSTALL_DIR}/.runner" ]] && command -v python3 >/dev/null 2>&1; then
  missing_labels="$(python3 - "${INSTALL_DIR}/.runner" <<'PY'
import json, sys

required = {"self-hosted", "linux", "x64", "docagent-vps"}
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        cfg = json.load(fh)
except (OSError, ValueError):
    print("unreadable")
    raise SystemExit(0)

# The runner stores labels under one of a few keys depending on version; accept any of them.
found = set()
for key in ("agentLabels", "labels", "Labels"):
    for item in cfg.get(key) or []:
        found.add(item["name"] if isinstance(item, dict) else str(item))
print(",".join(sorted(required - found)))
PY
)"
  if [[ "$missing_labels" == "unreadable" ]]; then
    record "labels" skip ".runner could not be parsed; confirm the labels in repository settings"
  elif [[ -n "$missing_labels" ]]; then
    record "labels" fail "required labels absent from .runner: ${missing_labels}"
  else
    record "labels" pass "self-hosted, linux, x64 and docagent-vps are all present"
  fi
else
  record "labels" skip "python3 unavailable; confirm the labels in repository settings"
fi

if [[ "$EPHEMERAL" == true ]]; then
  record "ephemeral" pass "one job per registration"
else
  record "ephemeral" fail \
    "registered as PERSISTENT; risk accepted by flag, but this is not the baseline"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
  exit 1
fi

log ""
log "${SCRIPT_NAME}: registered. Start the hardened unit:"
log "  sudo systemctl enable --now github-runner@${INSTANCE}"
log "  systemctl show github-runner@${INSTANCE} -p MemoryMax -p CPUQuota -p TasksMax"
log "Then confirm the runner shows Idle with the expected labels in repository settings."
exit 0
