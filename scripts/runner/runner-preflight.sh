#!/usr/bin/env bash
# Assert the self-hosted runner host can take a job without breaching the VPS budget.
# Read-only: it inspects /proc, /sys/fs/cgroup, df and the container runtime, and changes nothing.
#
# The runner shares 8 GB / 4 vCPU with the production stack. infra/capacity/budget.md commits
# 6592m of that and reserves a 1024m free floor, leaving 576m of headroom. A build that ignores
# the floor does not fail the build - it degrades the API plane serving tenant documents. That is
# why this runs before every build and every deploy, not just at install time.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
MODE="install"
ALLOW_DOCKER_GROUP=false

# The floor from infra/capacity/budget.md section 1. Never breached, in any mode.
MEM_FLOOR_MB=1024

usage() {
  cat <<'TXT'
runner-preflight.sh - assert the runner host baseline. Changes nothing.

Usage:
  scripts/runner/runner-preflight.sh [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --mode MODE            install (default) | build | deploy. Selects the thresholds and the
                         runtime checks appropriate to the stage.
  --allow-docker-group   Accept a root Docker daemon reached via the `docker` group instead of
                         rootless Docker. This is NOT the baseline: membership of the `docker`
                         group is effective root on the host, so the runner could read every
                         tenant volume. Requires a recorded ADR (runbook 15, step 3). The
                         acceptance is written into the JSON output so it cannot stay invisible.
  --repo-root DIR        Repository root (default: the parent of scripts/).

Modes and their memory thresholds (MemAvailable, in MB)
  install   1536   the 1024 floor + the 512 the runner unit is allowed (github-runner@.service)
  build     2048   the floor + the runner + room for BuildKit to unpack layers
  deploy    1280   the floor + a modest margin; deploy pulls by digest, it does not build

Checks
  not-root          the runner must never run as root; a job would then own the host
  cgroup2           cgroup v2 unified hierarchy with the memory and pids controllers, so the
                    systemd unit's MemoryMax/TasksMax are actually enforceable
  container-runtime rootless Docker, or a BuildKit socket; see --allow-docker-group
  mem-headroom      MemAvailable at or above the mode threshold
  disk-space        free space on the container data root (10 GB build, 5 GB install/deploy)
  buildx            build mode only: docker buildx present and the daemon reachable
  compose           deploy mode only: docker compose v2 present and the daemon reachable

Exit codes
  0  the baseline holds for this mode
  1  a check ran and failed (too little RAM or disk, running as root, docker-group daemon)
  2  misuse, or a missing prerequisite (a tool is not installed at all)
  3  the environment is unavailable (no cgroup v2, daemon unreachable, python3 absent for --json)

There is no flag that skips a check. Fix the cause.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
# Set when a check cannot run at all, as opposed to running and failing. Drives exit 2 / 3.
MISSING_PREREQ=""
ENV_UNAVAILABLE=""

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
    --mode)
      [[ $# -ge 2 ]] || die_misuse "--mode needs a value: install, build or deploy"
      MODE="$2"; shift 2 ;;
    --allow-docker-group) ALLOW_DOCKER_GROUP=true; shift ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

case "$MODE" in
  install|build|deploy) ;;
  *) die_misuse "unknown --mode: ${MODE} (expected install, build or deploy)" ;;
esac

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || { log "error: python3 is required for --json"; exit 3; }
fi

case "$MODE" in
  install) MEM_REQUIRED_MB=1536; DISK_REQUIRED_GB=5 ;;
  build)   MEM_REQUIRED_MB=2048; DISK_REQUIRED_GB=10 ;;
  deploy)  MEM_REQUIRED_MB=1280; DISK_REQUIRED_GB=5 ;;
esac

log "${SCRIPT_NAME}: mode=${MODE} mem>=${MEM_REQUIRED_MB}MB disk>=${DISK_REQUIRED_GB}GB" \
    "floor=${MEM_FLOOR_MB}MB"

# --- not-root ---------------------------------------------------------------
# A job on a root runner owns the host, and the host holds tenant documents.
if [[ "${EUID}" -eq 0 ]]; then
  record "not-root" fail \
    "running as uid 0; run as the gh-runner user, never root, and never via sudo"
else
  record "not-root" pass "uid=${EUID}"
fi

# --- cgroup2 ----------------------------------------------------------------
# Without the memory and pids controllers the systemd unit's caps are decoration.
if [[ ! -e /sys/fs/cgroup/cgroup.controllers ]]; then
  record "cgroup2" fail "no cgroup v2 unified hierarchy at /sys/fs/cgroup/cgroup.controllers"
  ENV_UNAVAILABLE="cgroup v2 unified hierarchy"
else
  controllers="$(cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null || true)"
  missing_controllers=()
  for c in memory pids; do
    [[ " ${controllers} " == *" ${c} "* ]] || missing_controllers+=("$c")
  done
  if [[ ${#missing_controllers[@]} -gt 0 ]]; then
    record "cgroup2" fail \
      "controllers absent at the root: ${missing_controllers[*]}; MemoryMax/TasksMax unenforceable"
    ENV_UNAVAILABLE="cgroup v2 controllers: ${missing_controllers[*]}"
  else
    # Rootless Docker also needs the controllers delegated into the user slice.
    user_cg="/sys/fs/cgroup/user.slice/user-${EUID}.slice/user@${EUID}.service/cgroup.controllers"
    if [[ -r "$user_cg" ]]; then
      delegated="$(cat "$user_cg" 2>/dev/null || true)"
      if [[ " ${delegated} " == *" memory "* && " ${delegated} " == *" pids "* ]]; then
        record "cgroup2" pass "root and delegated user slice both expose memory and pids"
      else
        record "cgroup2" fail \
          "memory/pids not delegated to the user slice; rootless limits will not apply"
      fi
    else
      record "cgroup2" pass "root hierarchy exposes memory and pids (user slice not readable)"
    fi
  fi
fi

# --- container-runtime ------------------------------------------------------
# Baseline is rootless Docker or a BuildKit socket. The docker group is root-equivalent.
runtime_detail=""
runtime_status=""
docker_present=false
command -v docker >/dev/null 2>&1 && docker_present=true

buildkit_sock=""
if [[ -n "${BUILDKIT_HOST:-}" ]]; then
  buildkit_sock="${BUILDKIT_HOST}"
elif [[ -n "${XDG_RUNTIME_DIR:-}" && -S "${XDG_RUNTIME_DIR}/buildkit/buildkitd.sock" ]]; then
  buildkit_sock="${XDG_RUNTIME_DIR}/buildkit/buildkitd.sock"
fi

rootless=false
rootless_reason=""
if [[ -n "${DOCKER_HOST:-}" && "${DOCKER_HOST}" == *"/user/"* ]]; then
  rootless=true
  rootless_reason="DOCKER_HOST points at a per-user socket"
elif [[ -n "${XDG_RUNTIME_DIR:-}" && -S "${XDG_RUNTIME_DIR}/docker.sock" ]]; then
  rootless=true
  rootless_reason="per-user docker.sock under XDG_RUNTIME_DIR"
elif [[ "$docker_present" == true ]]; then
  # Ask the daemon itself; this is the authoritative answer when it is reachable.
  if docker_sec="$(docker info --format '{{join .SecurityOptions ","}}' 2>/dev/null)"; then
    if [[ "$docker_sec" == *"rootless"* ]]; then
      rootless=true
      rootless_reason="daemon reports the rootless security option"
    fi
  fi
fi

if [[ "$rootless" == true ]]; then
  runtime_status=pass
  runtime_detail="rootless Docker: ${rootless_reason}"
elif [[ -n "$buildkit_sock" ]]; then
  runtime_status=pass
  runtime_detail="BuildKit socket available (no rootless Docker needed)"
elif [[ "$docker_present" == false ]]; then
  runtime_status=fail
  runtime_detail="neither docker nor a BuildKit socket; install rootless Docker with"
  runtime_detail+=" dockerd-rootless-setuptool.sh install"
  MISSING_PREREQ="rootless Docker or a BuildKit socket"
elif ! docker info >/dev/null 2>&1; then
  runtime_status=fail
  runtime_detail="docker is installed but the daemon is unreachable; start the rootless"
  runtime_detail+=" user service"
  ENV_UNAVAILABLE="docker daemon unreachable"
elif [[ "$ALLOW_DOCKER_GROUP" == true ]]; then
  # Explicit, named, and recorded - not a silent downgrade.
  runtime_status=pass
  runtime_detail="root daemon accepted via --allow-docker-group; the docker group is effective"
  runtime_detail+=" root on the host - an ADR is required (runbook 15 step 3)"
  log "  WARNING: accepting a root Docker daemon. The runner can read every tenant volume."
else
  runtime_status=fail
  runtime_detail="a root Docker daemon reached via the docker group is not the baseline; use"
  runtime_detail+=" rootless Docker, or pass --allow-docker-group and record an ADR"
fi
record "container-runtime" "$runtime_status" "$runtime_detail"

# --- mem-headroom -----------------------------------------------------------
# MemAvailable, not MemFree: the kernel's own estimate of what a new workload can claim.
if [[ ! -r /proc/meminfo ]]; then
  record "mem-headroom" fail "/proc/meminfo is not readable"
  ENV_UNAVAILABLE="/proc/meminfo"
else
  mem_available_kb="$(awk '/^MemAvailable:/ {print $2; exit}' /proc/meminfo)"
  if [[ -z "${mem_available_kb:-}" ]]; then
    record "mem-headroom" fail "MemAvailable absent from /proc/meminfo (kernel too old)"
    ENV_UNAVAILABLE="MemAvailable in /proc/meminfo"
  else
    mem_available_mb=$((mem_available_kb / 1024))
    if [[ "$mem_available_mb" -lt "$MEM_FLOOR_MB" ]]; then
      mem_detail="${mem_available_mb}MB available is below the ${MEM_FLOOR_MB}MB system floor;"
      mem_detail+=" the stack is already short of RAM"
      record "mem-headroom" fail "$mem_detail"
    elif [[ "$mem_available_mb" -lt "$MEM_REQUIRED_MB" ]]; then
      mem_detail="${mem_available_mb}MB available, ${MEM_REQUIRED_MB}MB needed in ${MODE} mode"
      mem_detail+=" without breaching the ${MEM_FLOOR_MB}MB floor"
      record "mem-headroom" fail "$mem_detail"
    else
      record "mem-headroom" pass \
        "${mem_available_mb}MB available >= ${MEM_REQUIRED_MB}MB (floor ${MEM_FLOOR_MB}MB)"
    fi
  fi
fi

# --- disk-space -------------------------------------------------------------
# Image builds fail mid-layer on a full disk, which looks like a flaky build and is not.
data_root=""
if [[ "$docker_present" == true ]]; then
  data_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
fi
if [[ -z "$data_root" || ! -d "$data_root" ]]; then
  for candidate in /var/lib/docker /var/lib /; do
    if [[ -d "$candidate" ]]; then data_root="$candidate"; break; fi
  done
fi
if [[ -z "$data_root" ]]; then
  record "disk-space" fail "no container data root could be resolved"
  ENV_UNAVAILABLE="container data root"
else
  # -P for POSIX single-line output, -k for KiB, so parsing is stable across df versions.
  avail_kb="$(df -Pk "$data_root" 2>/dev/null | awk 'NR==2 {print $4; exit}')"
  if [[ -z "${avail_kb:-}" ]]; then
    record "disk-space" fail "df could not read ${data_root}"
    ENV_UNAVAILABLE="df on ${data_root}"
  else
    avail_gb=$((avail_kb / 1024 / 1024))
    if [[ "$avail_gb" -lt "$DISK_REQUIRED_GB" ]]; then
      record "disk-space" fail \
        "${avail_gb}GB free on ${data_root}, ${DISK_REQUIRED_GB}GB needed in ${MODE} mode"
    else
      record "disk-space" pass "${avail_gb}GB free on ${data_root} >= ${DISK_REQUIRED_GB}GB"
    fi
  fi
fi

# --- buildx (build mode only) ----------------------------------------------
if [[ "$MODE" == "build" ]]; then
  if [[ "$docker_present" == false ]]; then
    record "buildx" fail "docker is not installed, so buildx cannot be present"
    MISSING_PREREQ="${MISSING_PREREQ:-docker with the buildx plugin}"
  elif ! docker buildx version >/dev/null 2>&1; then
    record "buildx" fail "docker buildx is absent; build.yml calls 'docker buildx build'"
    MISSING_PREREQ="${MISSING_PREREQ:-docker buildx plugin}"
  elif ! docker info >/dev/null 2>&1; then
    record "buildx" fail "buildx is present but the daemon is unreachable"
    ENV_UNAVAILABLE="${ENV_UNAVAILABLE:-docker daemon unreachable}"
  else
    record "buildx" pass "docker buildx present and the daemon answers"
  fi
else
  record "buildx" skip "not required in ${MODE} mode"
fi

# --- compose (deploy mode only) --------------------------------------------
if [[ "$MODE" == "deploy" ]]; then
  if [[ "$docker_present" == false ]]; then
    record "compose" fail "docker is not installed, so compose v2 cannot be present"
    MISSING_PREREQ="${MISSING_PREREQ:-docker with the compose v2 plugin}"
  elif ! docker compose version >/dev/null 2>&1; then
    record "compose" fail "docker compose v2 is absent; deploy-stack.sh requires it"
    MISSING_PREREQ="${MISSING_PREREQ:-docker compose v2 plugin}"
  elif ! docker info >/dev/null 2>&1; then
    record "compose" fail "compose is present but the daemon is unreachable"
    ENV_UNAVAILABLE="${ENV_UNAVAILABLE:-docker daemon unreachable}"
  else
    record "compose" pass "docker compose v2 present and the daemon answers"
  fi
else
  record "compose" skip "not required in ${MODE} mode"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -eq 0 ]]; then
  log "${SCRIPT_NAME}: baseline holds for ${MODE} mode"
  exit 0
fi

# A missing tool or an absent kernel feature is not the same as a breached budget: CI has to be
# able to tell "fix the host" from "this host cannot take the job right now".
if [[ -n "$MISSING_PREREQ" ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} failure(s); missing prerequisite: ${MISSING_PREREQ}"
  exit 2
fi
if [[ -n "$ENV_UNAVAILABLE" ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} failure(s); environment unavailable: ${ENV_UNAVAILABLE}"
  exit 3
fi
log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
exit 1
