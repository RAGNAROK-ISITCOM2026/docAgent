#!/usr/bin/env bash
# Install the GitHub Actions runner for a pinned version, checksum-verified. MUTATES the host:
# creates the gh-runner user, unpacks the runner under /opt, installs the systemd unit template.
# It does NOT register the runner (register-runner.sh) and does NOT enable the unit.
#
# Two rules drive the shape of this script:
#   1. Never pipe a download into a shell. The tarball is fetched to a scratch dir, its SHA-256 is
#      compared against a pin, and only then is it extracted.
#   2. An unverified archive is not installed at all. A half-installed runner that someone later
#      registers is worse than a clear refusal.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ASSUME_YES=false
VERSION=""
EXPECTED_SHA=""
TARBALL=""
INSTANCE="gh-runner"
INSTALL_DEPS=false

RUNNER_USER="gh-runner"
RUNNER_GROUP="gh-runner"
OPT_BASE="/opt/github-runner"
STATE_BASE="/var/lib/github-runner"
UNIT_DST="/etc/systemd/system/github-runner@.service"
ARCH_SUFFIX="linux-x64"

# --- The checksum pin register ----------------------------------------------
# version -> SHA-256 of actions-runner-linux-x64-<version>.tar.gz
#
# DELIBERATELY EMPTY. The same rule as infra/docker/pins.lock: a digest nobody resolved is not
# written down as a guess. An invented checksum is worse than no checksum, because it looks like
# verification. Until a line is added here (or --sha256 is passed), this script refuses.
#
# To add a pin, take the value from the release page's "SHA-256 Checksum" line:
#   gh release view v<version> --repo actions/runner | grep -i -A2 'linux-x64'
# then verify it against your own download before trusting it:
#   sha256sum actions-runner-linux-x64-<version>.tar.gz
# and add:  RUNNER_SHA256["<version>"]="<64 hex chars>"
declare -A RUNNER_SHA256=()

usage() {
  cat <<'TXT'
install-self-hosted-runner.sh - install a pinned, checksum-verified Actions runner. MUTATES.

Usage:
  sudo scripts/runner/install-self-hosted-runner.sh --version <pinned> --yes

Options:
  --help               Show this help and exit 0. Touches nothing.
  --version X.Y.Z      Runner version to install, without a leading 'v'. Required.
                       There is no default: a floating version is the same defect as a
                       floating image tag.
  --sha256 HEX         Expected SHA-256 of the release tarball (64 hex chars). Required unless
                       the version already appears in this script's pin register.
  --tarball PATH       Use an already-downloaded tarball instead of fetching it. Still
                       checksum-verified. For hosts with no outbound access to GitHub.
  --instance NAME      systemd template instance and directory name (default: gh-runner).
                       Matches `systemctl enable --now github-runner@<NAME>`.
  --install-deps       Run the runner's own bin/installdependencies.sh, which installs OS
                       packages. Off by default: this script does not install system packages
                       behind the operator's back. It prints the command instead.
  --yes                Actually perform the installation. Without it the plan is printed and
                       the script exits 2 having changed nothing.
  --json               Emit a machine-readable result on stdout (progress goes to stderr).
  --repo-root DIR      Repository root (default: the parent of scripts/).

What it does, in order
  1. Verifies it is running as root (it must create a user and write to /opt and /etc).
  2. Resolves the expected SHA-256 from --sha256 or the pin register. Refuses if neither.
  3. Creates the system user/group `gh-runner` - no login shell, no password, not in `docker`.
  4. Downloads the tarball to a scratch directory (or uses --tarball).
  5. Verifies SHA-256. On mismatch: deletes the download and exits 1 without extracting.
  6. Extracts to /opt/github-runner/<instance>, owned by gh-runner, mode 0750.
  7. Creates the work directory /var/lib/github-runner/<instance>/_work.
  8. Installs scripts/runner/github-runner@.service to /etc/systemd/system/ and reloads
     the systemd daemon. It does NOT enable or start the unit.

What it deliberately does not do
  - It does not register the runner. Registration needs a short-lived token that must not pass
    through a flag: see register-runner.sh.
  - It does not add gh-runner to the `docker` group. That is effective root on the host, and
    this host holds tenant documents. Use rootless Docker.
  - It does not enable the unit, so no job can arrive before step 4 of runbook 15 (the fork-PR
    lockdown) has been done.

Exit codes
  0  installed, or already installed at this version (idempotent)
  1  a gate failed (checksum mismatch, download failed, extraction failed)
  2  misuse, missing prerequisite, or --yes absent (plan only)
  3  the environment is unavailable (no systemd, python3 absent for --json)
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

SCRATCH=""
cleanup() {
  # Runs on success and on failure, so a rejected tarball never lingers on disk.
  [[ -n "$SCRATCH" && -d "$SCRATCH" ]] && rm -rf -- "$SCRATCH"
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
    --install-deps) INSTALL_DEPS=true; shift ;;
    --version)
      [[ $# -ge 2 ]] || die_misuse "--version needs a value, for example 2.321.0"
      VERSION="$2"; shift 2 ;;
    --sha256)
      [[ $# -ge 2 ]] || die_misuse "--sha256 needs a 64-character hex digest"
      EXPECTED_SHA="$2"; shift 2 ;;
    --tarball)
      [[ $# -ge 2 ]] || die_misuse "--tarball needs a path"
      TARBALL="$2"; shift 2 ;;
    --instance)
      [[ $# -ge 2 ]] || die_misuse "--instance needs a name"
      INSTANCE="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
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

[[ -n "$VERSION" ]] || die_misuse "--version is required; there is no default version on purpose"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || \
  die_misuse "--version must look like 2.321.0 (no leading 'v'), got: ${VERSION}"
[[ "$INSTANCE" =~ ^[a-zA-Z0-9_-]+$ ]] || die_misuse "--instance must be [a-zA-Z0-9_-]+"

# Resolve the expected checksum before anything else: with no pin there is nothing to install.
if [[ -z "$EXPECTED_SHA" ]]; then
  EXPECTED_SHA="${RUNNER_SHA256[$VERSION]:-}"
fi
if [[ -z "$EXPECTED_SHA" ]]; then
  log "error: no SHA-256 pin for runner version ${VERSION}."
  log "  This is the fail-closed state, not a defect: the pin register in this script is empty"
  log "  because no release has been verified for this project yet."
  log "  Resolve it, then either pass --sha256 <hex> or add the line to RUNNER_SHA256:"
  log "    gh release view v${VERSION} --repo actions/runner | grep -i -A2 'linux-x64'"
  exit 2
fi
EXPECTED_SHA="$(printf '%s' "$EXPECTED_SHA" | tr '[:upper:]' '[:lower:]')"
[[ "$EXPECTED_SHA" =~ ^[0-9a-f]{64}$ ]] || \
  die_misuse "the expected SHA-256 must be exactly 64 hex characters"

TARBALL_NAME="actions-runner-${ARCH_SUFFIX}-${VERSION}.tar.gz"
DOWNLOAD_URL="https://github.com/actions/runner/releases/download/v${VERSION}/${TARBALL_NAME}"
INSTALL_DIR="${OPT_BASE}/${INSTANCE}"
WORK_DIR="${STATE_BASE}/${INSTANCE}/_work"
UNIT_SRC="${REPO_ROOT}/scripts/runner/github-runner@.service"

print_plan() {
  cat >&2 <<PLAN
${SCRIPT_NAME}: plan (nothing has been changed)

  runner version     ${VERSION}
  tarball            ${TARBALL:-${DOWNLOAD_URL}}
  expected sha256    ${EXPECTED_SHA}
  system user        ${RUNNER_USER}:${RUNNER_GROUP} (no login shell, not in the docker group)
  install dir        ${INSTALL_DIR}  (owner ${RUNNER_USER}, mode 0750)
  work dir           ${WORK_DIR}  (owner ${RUNNER_USER}, mode 0750)
  systemd unit       ${UNIT_SRC}
                     -> ${UNIT_DST}  (installed, NOT enabled)
  install OS deps    ${INSTALL_DEPS}

  Not done here: registration (register-runner.sh) and enabling the unit.
PLAN
}

# --- privilege gate ---------------------------------------------------------
# Refuse early and loudly. Most of this needs root; discovering that at step 6 would leave a
# user created, a tarball unpacked, and no unit installed.
if [[ "${EUID}" -ne 0 ]]; then
  log "error: ${SCRIPT_NAME} needs root: it creates a system user and writes to ${OPT_BASE}"
  log "  and ${UNIT_DST}. It refuses rather than install half of itself."
  log "  Re-run as:  sudo scripts/runner/install-self-hosted-runner.sh --version ${VERSION} --yes"
  print_plan
  exit 2
fi

# --- prerequisites ----------------------------------------------------------
for tool in sha256sum tar install id getent useradd groupadd; do
  command -v "$tool" >/dev/null 2>&1 || die_misuse "required tool missing: ${tool}"
done
if [[ -z "$TARBALL" ]]; then
  command -v curl >/dev/null 2>&1 || \
    die_misuse "curl is required to download the tarball, or pass --tarball PATH"
fi
command -v systemctl >/dev/null 2>&1 || die_env "systemd is required; systemctl not found"
[[ -f "$UNIT_SRC" ]] || die_misuse "unit template not found: ${UNIT_SRC}"

if [[ -n "$TARBALL" ]]; then
  [[ -f "$TARBALL" ]] || die_misuse "--tarball does not exist: ${TARBALL}"
fi

if [[ "$ASSUME_YES" != true ]]; then
  print_plan
  log ""
  log "refusing to act without --yes"
  exit 2
fi

log "${SCRIPT_NAME}: installing runner ${VERSION} as instance '${INSTANCE}'"

# --- idempotence ------------------------------------------------------------
# Re-running after a partial failure must be safe. If this exact version is already unpacked,
# skip extraction rather than clobber a configured runner's .runner/.credentials files.
ALREADY_AT_VERSION=false
if [[ -f "${INSTALL_DIR}/bin/Runner.Listener" && -f "${INSTALL_DIR}/.runner-version" ]]; then
  installed_version="$(cat "${INSTALL_DIR}/.runner-version" 2>/dev/null || true)"
  if [[ "$installed_version" == "$VERSION" ]]; then
    ALREADY_AT_VERSION=true
  fi
fi

# --- user -------------------------------------------------------------------
if id -u "$RUNNER_USER" >/dev/null 2>&1; then
  record "runner-user" pass "${RUNNER_USER} already exists"
else
  if ! getent group "$RUNNER_GROUP" >/dev/null 2>&1; then
    groupadd --system "$RUNNER_GROUP"
  fi
  # --system: no aging, no mail spool. nologin: the account is not interactive.
  # Home is the state dir, not the install dir, so the unit's ProtectHome stays coherent.
  useradd --system --gid "$RUNNER_GROUP" --shell /usr/sbin/nologin \
          --home-dir "${STATE_BASE}/${INSTANCE}" --no-create-home "$RUNNER_USER"
  record "runner-user" pass "created system user ${RUNNER_USER} (nologin, no docker group)"
fi

# Guard the one mistake that silently undoes the whole hardening story.
if id -nG "$RUNNER_USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
  log "  WARNING: ${RUNNER_USER} is in the 'docker' group - that is effective root on this host."
  log "  WARNING: every tenant volume is readable by any job. Record an ADR or remove it."
  record "no-docker-group" fail "${RUNNER_USER} is a member of the docker group"
else
  record "no-docker-group" pass "${RUNNER_USER} is not in the docker group"
fi

# --- directories ------------------------------------------------------------
install -d -o root -g "$RUNNER_GROUP" -m 0755 "$OPT_BASE"
install -d -o "$RUNNER_USER" -g "$RUNNER_GROUP" -m 0750 "$INSTALL_DIR"
install -d -o "$RUNNER_USER" -g "$RUNNER_GROUP" -m 0750 "${STATE_BASE}/${INSTANCE}"
install -d -o "$RUNNER_USER" -g "$RUNNER_GROUP" -m 0750 "$WORK_DIR"
record "directories" pass "${INSTALL_DIR} and ${WORK_DIR} owned by ${RUNNER_USER}, mode 0750"

# --- download + verify + extract -------------------------------------------
if [[ "$ALREADY_AT_VERSION" == true ]]; then
  record "download" skip "version ${VERSION} already unpacked at ${INSTALL_DIR}"
  record "checksum" skip "nothing downloaded"
  record "extract" skip "already at ${VERSION}; left untouched to preserve any registration"
else
  SCRATCH="$(mktemp -d)"
  chmod 0700 "$SCRATCH"
  archive="${SCRATCH}/${TARBALL_NAME}"

  if [[ -n "$TARBALL" ]]; then
    cp -- "$TARBALL" "$archive"
    record "download" pass "using the local tarball (not re-downloaded)"
  else
    log "  fetching ${DOWNLOAD_URL}"
    # Written to a file, never piped to a shell. --fail so an HTML error page is not "a download".
    if ! curl --fail --location --silent --show-error --proto '=https' --tlsv1.2 \
              --max-time 600 --output "$archive" "$DOWNLOAD_URL"; then
      record "download" fail "could not fetch ${TARBALL_NAME} from the pinned release"
      [[ "$JSON_OUTPUT" == true ]] && emit_json
      log "${SCRIPT_NAME}: download failed; nothing was extracted"
      exit 1
    fi
    record "download" pass "fetched ${TARBALL_NAME} to a scratch directory"
  fi

  actual_sha="$(sha256sum -- "$archive" | awk '{print $1}')"
  if [[ "$actual_sha" != "$EXPECTED_SHA" ]]; then
    rm -f -- "$archive"
    record "checksum" fail \
      "SHA-256 mismatch for ${TARBALL_NAME}: expected ${EXPECTED_SHA}, got ${actual_sha}"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    log "${SCRIPT_NAME}: refusing to extract an unverified archive. The download was deleted."
    log "  Either the pin is wrong or the artifact is not the one that was pinned. Do not"
    log "  'fix' this by updating the pin to the value you just saw."
    exit 1
  fi
  record "checksum" pass "SHA-256 matches the pin for ${VERSION}"

  # Extraction happens only after the checksum matched.
  if ! tar -xzf "$archive" -C "$INSTALL_DIR"; then
    record "extract" fail "tar failed to unpack into ${INSTALL_DIR}"
    [[ "$JSON_OUTPUT" == true ]] && emit_json
    exit 1
  fi
  chown -R "${RUNNER_USER}:${RUNNER_GROUP}" "$INSTALL_DIR"
  printf '%s\n' "$VERSION" > "${INSTALL_DIR}/.runner-version"
  chown "${RUNNER_USER}:${RUNNER_GROUP}" "${INSTALL_DIR}/.runner-version"
  record "extract" pass "unpacked ${VERSION} into ${INSTALL_DIR}"
fi

if [[ ! -x "${INSTALL_DIR}/config.sh" || ! -x "${INSTALL_DIR}/run.sh" ]]; then
  record "layout" fail "config.sh or run.sh missing or not executable in ${INSTALL_DIR}"
else
  record "layout" pass "config.sh and run.sh present"
fi

# --- OS dependencies --------------------------------------------------------
if [[ "$INSTALL_DEPS" == true ]]; then
  if [[ -x "${INSTALL_DIR}/bin/installdependencies.sh" ]]; then
    "${INSTALL_DIR}/bin/installdependencies.sh"
    record "os-deps" pass "ran bin/installdependencies.sh as requested"
  else
    record "os-deps" fail "bin/installdependencies.sh not found in ${INSTALL_DIR}"
  fi
else
  record "os-deps" skip "not requested; run '${INSTALL_DIR}/bin/installdependencies.sh' if needed"
fi

# --- systemd unit -----------------------------------------------------------
install -o root -g root -m 0644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
record "systemd-unit" pass "installed ${UNIT_DST} (not enabled, not started)"

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
  exit 1
fi

log ""
log "${SCRIPT_NAME}: installed. The runner is NOT registered and the unit is NOT enabled."
log "Next, in this order (runbook 15):"
log "  1. step 4 - lock down fork-PR approval and confirm the runner is repository-scoped"
log "  2. scripts/runner/register-runner.sh --ephemeral --labels docagent-vps --yes"
log "  3. sudo systemctl enable --now github-runner@${INSTANCE}"
exit 0
