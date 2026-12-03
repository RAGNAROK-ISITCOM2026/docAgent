#!/usr/bin/env bash
# Sample per-unit memory/CPU, free system RAM and disk, and assert the free-RAM floor.
# Read-only against the stack and the host: it reads /proc, df and `docker stats`, and
# starts, stops or changes nothing. The only thing it writes is its own evidence record.
#
# This is a deploy gate (docs/runbooks/01-deploy-and-rollback.md calls it with --json before
# and after a deploy), so a floor breach must be exit 1 and must not be confused with
# "there was nothing to sample" (exit 3). A probe that cannot sample must never look green.
#
# Every threshold asserted here is READ from infra/capacity/budget.md, never hardcoded: the
# floor, the per-unit mem_limit rows and the committed total. If budget.md cannot be parsed
# the probe exits 2 rather than inventing a number.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
COMPOSE_PROJECT="docagent"
SAMPLES=3
INTERVAL=2
OUT_DIR=""
EVIDENCE_FILE="infra/capacity/probe-log.md"
WRITE_EVIDENCE=true
BUDGET_FILE="infra/capacity/budget.md"
DISK_PATHS=()

usage() {
  cat <<'TXT'
vps-capacity-probe.sh - sample per-unit RSS/CPU, free system RAM and disk; assert the RAM floor

Usage:
  scripts/vps-capacity-probe.sh [--json] [options]

Options:
  --help               Show this help and exit 0. Touches nothing.
  --json               Emit a machine-readable result on stdout (progress goes to stderr).
  --repo-root DIR      Repository root (default: the parent of scripts/).
  --project NAME       Compose project to sample (default: docagent).
  --samples N          Number of samples to take (default: 3).
  --interval SECONDS   Seconds between samples (default: 2).
  --budget-file PATH   Capacity table the thresholds are read from
                       (default: infra/capacity/budget.md).
  --disk-path PATH     Extra filesystem to report. Repeatable. The Docker data root and the
                       repo root are always included.
  --out-dir DIR        Also write the JSON result to DIR/capacity-<utc-timestamp>.json.
  --evidence-file PATH Append-only evidence record (default: infra/capacity/probe-log.md).
                       Created with a header if absent. Existing records are never rewritten.
  --no-evidence        Do not append an evidence record (for a throwaway or CI dry run).

What it asserts
  ram-floor            Free system RAM >= the floor recorded in budget.md section 1.
                       This is the gate: breaching it is exit 1, never a warning.
  unit-within-budget   Per unit, observed memory <= its mem_limit row in budget.md section 2.
                       Over the row is a failure; >= 90% of the row is a warning. A unit above
                       its budgeted share is a move-off-VPS trigger (budget.md section 5).
  committed-total      The sum of the budget rows fits in host RAM minus the floor.
  host-profile         Host vCPU/RAM against the contract profile (8 GB / 4 vCPU). A mismatch
                       is a warning: the sample is simply not comparable to the budget table.
  disk-headroom        Reported, NOT asserted - no disk threshold is recorded in
                       infra/capacity/thresholds.md, so this check is reported as "skip"
                       rather than invented.

Baseline runs
  budget.md section 4 asks for an idle stack sampled for 30 minutes before a limit is
  re-derived: that is `--samples 60 --interval 30`, not the quick default above. "Peak" in
  the output means the peak observed inside the sampling window; the cgroup memory.peak since
  container start is reported separately where the host exposes it, because only the second
  is a true peak.

Exit codes
  0  every check passed and units were actually sampled
  1  a gate failed: the RAM floor is breached, or a unit is over its budget row
  2  misuse, or a missing prerequisite (budget.md absent or unparseable, python3 absent when
     JSON is requested)
  3  the environment is unavailable: docker is unreachable, or no container of the compose
     project is running, so per-unit sampling could not happen
  Precedence: a breached floor is exit 1 even when the stack is absent - a measured gate
  failure outranks an unavailable environment.

Privacy: this probe prints unit names, byte counts, percentages and filesystem paths. It never
reads a document, a log body, an environment value or a container command line.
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
    pass) log "  pass  ${id}  ${detail}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}  ${detail}"
      ;;
    *) log "  ${status}  ${id}  ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    --project) [[ $# -ge 2 ]] || die_misuse "--project needs a name"
      COMPOSE_PROJECT="$2"; shift 2 ;;
    --samples) [[ $# -ge 2 ]] || die_misuse "--samples needs an integer"; SAMPLES="$2"; shift 2 ;;
    --interval) [[ $# -ge 2 ]] || die_misuse "--interval needs seconds"; INTERVAL="$2"; shift 2 ;;
    --budget-file) [[ $# -ge 2 ]] || die_misuse "--budget-file needs a path"
      BUDGET_FILE="$2"; shift 2 ;;
    --disk-path) [[ $# -ge 2 ]] || die_misuse "--disk-path needs a path"
      DISK_PATHS+=("$2"); shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
    --evidence-file) [[ $# -ge 2 ]] || die_misuse "--evidence-file needs a path"
      EVIDENCE_FILE="$2"; shift 2 ;;
    --no-evidence) WRITE_EVIDENCE=false; shift ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ "$SAMPLES" =~ ^[1-9][0-9]*$ ]] || die_misuse "--samples must be a positive integer"
[[ "$INTERVAL" =~ ^[0-9]+$ ]] || die_misuse "--interval must be a non-negative integer"

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required for --json"
fi
[[ -r /proc/meminfo ]] || die_env "/proc/meminfo is not readable - this probe needs a Linux host"
[[ -r "$BUDGET_FILE" ]] || die_misuse \
  "${BUDGET_FILE} is missing: the thresholds are read from it, never hardcoded"

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

# --- thresholds, read from the capacity contract ----------------------------
# budget.md section 1: "**Floor: at least 1024 MB of system RAM stays free.**"
FLOOR_MIB="$(sed -nE 's/.*Floor: at least ([0-9]+) ?MB.*/\1/p' "$BUDGET_FILE" | head -n 1)"
[[ "$FLOOR_MIB" =~ ^[0-9]+$ ]] || die_misuse \
  "could not read the free-RAM floor from ${BUDGET_FILE} - refusing to assume one"

# Rows like "| `web` | 768m | ..." and "| `edge-auth` unit | **192m** | ...". The tree rows
# of a subdivided unit subdivide their parent rather than adding to it, so they are skipped
# on purpose, as is the **Total** row.
declare -A UNIT_BUDGET_MIB=()
while read -r unit mib; do
  [[ -n "$unit" ]] || continue
  UNIT_BUDGET_MIB["$unit"]="$mib"
done < <(sed -nE 's/^\| `([a-z0-9-]+)`( unit)? \| \*{0,2}([0-9]+)m\*{0,2} \|.*/\1 \3/p' \
  "$BUDGET_FILE")
[[ "${#UNIT_BUDGET_MIB[@]}" -gt 0 ]] || die_misuse \
  "could not read any per-unit mem_limit row from ${BUDGET_FILE} section 2"

COMMITTED_MIB="$(sed -nE 's/^\| \*\*Total\*\* \| \*\*([0-9]+)m\*\* \|.*/\1/p' "$BUDGET_FILE" \
  | head -n 1)"
[[ "$COMMITTED_MIB" =~ ^[0-9]+$ ]] || COMMITTED_MIB=""

# --- host sample ------------------------------------------------------------
mem_total_mib="$(awk '/^MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo)"
mem_free_mib="$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)"
[[ "$mem_free_mib" =~ ^[0-9]+$ ]] || die_env "/proc/meminfo has no MemAvailable - cannot sample"
host_cpus="$(getconf _NPROCESSORS_ONLN 2>/dev/null || printf '0')"
loadavg="$(awk '{print $1" "$2" "$3}' /proc/loadavg 2>/dev/null || printf 'unknown')"

log "${SCRIPT_NAME}: project=${COMPOSE_PROJECT} samples=${SAMPLES} interval=${INTERVAL}s"
log "${SCRIPT_NAME}: floor=${FLOOR_MIB} MiB (read from ${BUDGET_FILE})"

# --- per-unit sample --------------------------------------------------------
declare -A UNIT_OBS_MIB=()
declare -A UNIT_LIMIT_MIB=()
declare -A UNIT_CPU_PCT=()
declare -A UNIT_PIDS=()
declare -A UNIT_CGROUP_PEAK_MIB=()
UNITS_SAMPLED=0
STACK_AVAILABLE=true
STACK_DETAIL=""
CONTAINER_IDS=()

to_mib() {
  local raw="$1" num unit
  num="${raw%%[A-Za-z]*}"
  unit="${raw#"$num"}"
  case "$unit" in
    B|b) awk -v n="$num" 'BEGIN{printf "%d", n/1048576}' ;;
    KiB|kB|KB) awk -v n="$num" 'BEGIN{printf "%d", n/1024}' ;;
    MiB|MB) awk -v n="$num" 'BEGIN{printf "%d", n}' ;;
    GiB|GB) awk -v n="$num" 'BEGIN{printf "%d", n*1024}' ;;
    TiB|TB) awk -v n="$num" 'BEGIN{printf "%d", n*1048576}' ;;
    *) printf '0' ;;
  esac
}

# memory.peak is the only true "peak RSS since container start". Its path depends on the
# cgroup driver and on v1 vs v2, so each candidate is tried and an unreadable one is simply
# absent from the output rather than guessed at.
cgroup_peak_mib() {
  local cid="$1" candidate bytes
  for candidate in \
    "/sys/fs/cgroup/system.slice/docker-${cid}.scope/memory.peak" \
    "/sys/fs/cgroup/docker/${cid}/memory.peak" \
    "/sys/fs/cgroup/memory/docker/${cid}/memory.max_usage_in_bytes" \
    "/sys/fs/cgroup/memory/system.slice/docker-${cid}.scope/memory.max_usage_in_bytes"; do
    if [[ -r "$candidate" ]]; then
      bytes="$(cat "$candidate" 2>/dev/null || true)"
      if [[ "$bytes" =~ ^[0-9]+$ ]]; then
        awk -v b="$bytes" 'BEGIN{printf "%d", b/1048576}'
        return 0
      fi
    fi
  done
  return 1
}

if ! command -v docker >/dev/null 2>&1; then
  STACK_AVAILABLE=false
  STACK_DETAIL="docker is not installed on this host"
elif ! docker ps >/dev/null 2>&1; then
  STACK_AVAILABLE=false
  STACK_DETAIL="the docker daemon did not answer 'docker ps'"
else
  mapfile -t CONTAINER_IDS < <(docker ps \
    --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
    --format '{{.ID}}' 2>/dev/null || true)
  if [[ "${#CONTAINER_IDS[@]}" -eq 0 ]]; then
    STACK_AVAILABLE=false
    STACK_DETAIL="no running container carries label\
 com.docker.compose.project=${COMPOSE_PROJECT}"
  fi
fi

if [[ "$STACK_AVAILABLE" == true ]]; then
  for ((s = 1; s <= SAMPLES; s++)); do
    if [[ "$s" -gt 1 && "$INTERVAL" -gt 0 ]]; then
      sleep "$INTERVAL"
    fi
    docker stats --no-stream \
      --format '{{.ID}}\t{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}\t{{.PIDs}}' \
      "${CONTAINER_IDS[@]}" > "${SCRATCH}/stats" 2>/dev/null || true
    while IFS=$'\t' read -r cid cname musage cpu pids; do
      [[ -n "$cid" ]] || continue
      svc="$(docker inspect \
        --format '{{index .Config.Labels "com.docker.compose.service"}}' "$cid" 2>/dev/null \
        || true)"
      [[ -n "$svc" ]] || svc="$cname"
      used="${musage%%/*}"
      limit="${musage##*/}"
      used_mib="$(to_mib "${used// /}")"
      limit_mib="$(to_mib "${limit// /}")"
      cpu_pct="${cpu%\%}"
      prev="${UNIT_OBS_MIB[$svc]:-0}"
      # Keep the maximum across samples: a budget is re-derived from the peak, not the mean.
      if [[ "$used_mib" -gt "$prev" ]]; then
        UNIT_OBS_MIB["$svc"]="$used_mib"
        UNIT_CPU_PCT["$svc"]="$cpu_pct"
        UNIT_PIDS["$svc"]="$pids"
      fi
      UNIT_LIMIT_MIB["$svc"]="$limit_mib"
      if peak="$(cgroup_peak_mib "$cid")"; then
        UNIT_CGROUP_PEAK_MIB["$svc"]="$peak"
      fi
    done < "${SCRATCH}/stats"
  done
  UNITS_SAMPLED="${#UNIT_OBS_MIB[@]}"
  if [[ "$UNITS_SAMPLED" -eq 0 ]]; then
    STACK_AVAILABLE=false
    STACK_DETAIL="docker stats returned no usable row for project ${COMPOSE_PROJECT}"
  fi
fi

# --- assertions -------------------------------------------------------------
if [[ "$mem_free_mib" -lt "$FLOOR_MIB" ]]; then
  record ram-floor fail \
    "free system RAM ${mem_free_mib} MiB is below the ${FLOOR_MIB} MiB floor (budget.md s1)"
  FLOOR_BREACHED=true
else
  record ram-floor pass \
    "free system RAM ${mem_free_mib} MiB >= ${FLOOR_MIB} MiB floor (${mem_total_mib} MiB total)"
  FLOOR_BREACHED=false
fi

if [[ "$host_cpus" == "4" && "$mem_total_mib" -ge 7600 && "$mem_total_mib" -le 8400 ]]; then
  record host-profile pass "${host_cpus} vCPU / ${mem_total_mib} MiB, load ${loadavg}"
else
  record host-profile warn \
    "host is ${host_cpus} vCPU / ${mem_total_mib} MiB; the contract profile is 4 vCPU /\
 8192 MiB, so this sample is not comparable to the budget table"
fi

if [[ -n "$COMMITTED_MIB" ]]; then
  allowance=$((mem_total_mib - FLOOR_MIB))
  if [[ "$COMMITTED_MIB" -le "$allowance" ]]; then
    record committed-total pass \
      "budget.md commits ${COMMITTED_MIB} MiB; this host allows ${allowance} MiB above the floor"
  else
    record committed-total fail \
      "budget.md commits ${COMMITTED_MIB} MiB but only ${allowance} MiB is available above the\
 floor - the table over-commits this host"
  fi
else
  record committed-total skip "no **Total** row found in ${BUDGET_FILE} section 2"
fi

if [[ "$STACK_AVAILABLE" != true ]]; then
  record unit-within-budget skip "not sampled: ${STACK_DETAIL}"
  record unit-cpu skip "not sampled: ${STACK_DETAIL}"
else
  over=()
  near=()
  unbudgeted=()
  for svc in $(printf '%s\n' "${!UNIT_OBS_MIB[@]}" | sort); do
    obs="${UNIT_OBS_MIB[$svc]}"
    budget="${UNIT_BUDGET_MIB[$svc]:-}"
    if [[ -z "$budget" ]]; then
      unbudgeted+=("${svc}=${obs}MiB")
      continue
    fi
    if [[ "$obs" -gt "$budget" ]]; then
      over+=("${svc}=${obs}/${budget}MiB")
    elif [[ $((obs * 100)) -ge $((budget * 90)) ]]; then
      near+=("${svc}=${obs}/${budget}MiB")
    fi
  done
  if [[ "${#over[@]}" -gt 0 ]]; then
    record unit-within-budget fail \
      "over the budget row (budget.md s2; move-off-VPS trigger s5): ${over[*]}"
  else
    record unit-within-budget pass \
      "${UNITS_SAMPLED} unit(s) sampled, each at or under its budget.md row"
  fi
  if [[ "${#near[@]}" -gt 0 ]]; then
    record unit-near-budget warn "at or above 90% of the budget row: ${near[*]}"
  fi
  if [[ "${#unbudgeted[@]}" -gt 0 ]]; then
    record unit-unbudgeted warn \
      "running but absent from ${BUDGET_FILE} section 2: ${unbudgeted[*]}"
  fi
  cpu_summary=()
  for svc in $(printf '%s\n' "${!UNIT_CPU_PCT[@]}" | sort); do
    cpu_summary+=("${svc}=${UNIT_CPU_PCT[$svc]}%")
  done
  record unit-cpu pass "peak observed CPU per unit: ${cpu_summary[*]-none}"
fi

DISK_REPORT=()
docker_root=""
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
fi
DISK_CANDIDATES=("$REPO_ROOT")
[[ -n "$docker_root" ]] && DISK_CANDIDATES+=("$docker_root")
DISK_CANDIDATES+=("${DISK_PATHS[@]+"${DISK_PATHS[@]}"}")
for path in "${DISK_CANDIDATES[@]}"; do
  [[ -d "$path" ]] || continue
  avail="$(df -P -k "$path" 2>/dev/null | awk 'NR==2 {printf "%d", $4/1024}')"
  usepct="$(df -P -k "$path" 2>/dev/null | awk 'NR==2 {print $5}')"
  [[ -n "$avail" ]] || continue
  DISK_REPORT+=("${path}=${usepct} used, ${avail} MiB avail")
done
if [[ "${#DISK_REPORT[@]}" -gt 0 ]]; then
  record disk-headroom skip \
    "reported, not asserted - no disk threshold is recorded in\
 infra/capacity/thresholds.md: ${DISK_REPORT[*]}"
else
  record disk-headroom skip "df returned nothing for the requested paths"
fi

# --- result -----------------------------------------------------------------
STATUS="pass"
[[ "$FAILURES" -gt 0 ]] && STATUS="fail"
if [[ "$STACK_AVAILABLE" != true && "$FAILURES" -eq 0 ]]; then
  STATUS="unmeasured"
fi
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
COMMIT="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || printf 'unknown')"

UNIT_LINES=()
if [[ "$UNITS_SAMPLED" -gt 0 ]]; then
  for svc in $(printf '%s\n' "${!UNIT_OBS_MIB[@]}" | sort); do
    entry="${svc}|${UNIT_OBS_MIB[$svc]}|${UNIT_BUDGET_MIB[$svc]:--}"
    entry="${entry}|${UNIT_LIMIT_MIB[$svc]:--}|${UNIT_CPU_PCT[$svc]:--}"
    entry="${entry}|${UNIT_PIDS[$svc]:--}|${UNIT_CGROUP_PEAK_MIB[$svc]:--}"
    UNIT_LINES+=("$entry")
  done
fi

render_json() {
  local ids statuses details units disks
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  units="$(join_unit "${UNIT_LINES[@]+"${UNIT_LINES[@]}"}")"
  disks="$(join_unit "${DISK_REPORT[@]+"${DISK_REPORT[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _UNITS="$units" _DISKS="$disks"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$STATUS" "$FAILURES" "$TIMESTAMP" \
    "$mem_free_mib" "$FLOOR_MIB" "$mem_total_mib" "$host_cpus" "$UNITS_SAMPLED" \
    "$COMMIT" "$SAMPLES" "$INTERVAL" <<'PY'
import json, os, sys

(name, version, status, failures, ts, free_mib, floor_mib, total_mib, cpus, sampled,
 commit, samples, interval) = sys.argv[1:14]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


def unit(entry):
    svc, obs, budget, limit, cpu, pids, peak = entry.split("|")
    return {
        "unit": svc,
        "observed_peak_mib": int(obs),
        "budget_mib": None if budget == "-" else int(budget),
        "container_mem_limit_mib": None if limit == "-" else int(limit),
        "observed_cpu_percent": None if cpu == "-" else cpu,
        "pids": None if pids == "-" else pids,
        "cgroup_memory_peak_mib": None if peak == "-" else int(peak),
    }


print(json.dumps({
    "script": name,
    "version": version,
    "timestamp": ts,
    "commit": commit,
    "status": status,
    "failures": int(failures),
    "sampling": {"samples": int(samples), "interval_seconds": int(interval)},
    "host": {
        "free_ram_mib": int(free_mib),
        "free_ram_floor_mib": int(floor_mib),
        "total_ram_mib": int(total_mib),
        "online_cpus": int(cpus),
    },
    "units_sampled": int(sampled),
    "units": [unit(e) for e in split("_UNITS")],
    "filesystems": split("_DISKS"),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

RESULT_JSON=""
if [[ "$JSON_OUTPUT" == true || -n "$OUT_DIR" ]]; then
  command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required to render JSON"
  RESULT_JSON="$(render_json)"
fi

RAW_REF="-"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  RAW_REF="${OUT_DIR}/capacity-${stamp}.json"
  printf '%s\n' "$RESULT_JSON" > "$RAW_REF"
  log "${SCRIPT_NAME}: raw result written to ${RAW_REF}"
fi

# --- evidence: append only, never rewrite -----------------------------------
if [[ "$WRITE_EVIDENCE" == true ]]; then
  if [[ ! -e "$EVIDENCE_FILE" ]]; then
    mkdir -p "$(dirname "$EVIDENCE_FILE")"
    cat > "$EVIDENCE_FILE" <<'HDR'
# infra/capacity/probe-log.md — capacity probe evidence (append-only)

Written by `scripts/vps-capacity-probe.sh`, one record per run, oldest first. **Never edit,
reorder or delete a record.** This is the measurement history from which the limits in
[`budget.md`](./budget.md) are re-derived (section 4), and the deploy runbook keeps the
before/after pair as release evidence.

A run that could not sample the stack is recorded as `unmeasured` and carries no per-unit
numbers. A missing number here means nothing was measured; it never means zero.

Records carry unit names, byte counts, percentages and filesystem paths only: no document
content, no tenant filename, no environment value.

HDR
    log "${SCRIPT_NAME}: created evidence file ${EVIDENCE_FILE}"
  fi
  {
    printf '## %s — %s\n\n' "$TIMESTAMP" "$STATUS"
    printf -- '- commit: `%s`\n' "$COMMIT"
    printf -- '- sampling: %s sample(s) at %ss\n' "$SAMPLES" "$INTERVAL"
    printf -- '- host: %s vCPU / %s MiB total, load %s (contract profile 4 vCPU / 8192 MiB)\n' \
      "$host_cpus" "$mem_total_mib" "$loadavg"
    printf -- '- free system RAM: %s MiB (floor %s MiB, read from %s)\n' \
      "$mem_free_mib" "$FLOOR_MIB" "$BUDGET_FILE"
    if [[ "$UNITS_SAMPLED" -gt 0 ]]; then
      printf -- '- units sampled: %s\n' "$UNITS_SAMPLED"
      printf -- '- per-unit observed-peak / budget:\n'
      for line in "${UNIT_LINES[@]}"; do
        IFS='|' read -r svc obs budget _limit cpu pids peak <<< "$line"
        printf '  - `%s`: %s/%s MiB, cpu %s%%, pids %s, cgroup peak %s MiB\n' \
          "$svc" "$obs" "$budget" "$cpu" "$pids" "$peak"
      done
    else
      printf -- '- units sampled: 0 — %s\n' "${STACK_DETAIL:-not sampled}"
    fi
    if [[ "${#DISK_REPORT[@]}" -gt 0 ]]; then
      for entry in "${DISK_REPORT[@]}"; do
        printf -- '- filesystem: %s\n' "$entry"
      done
    fi
    printf -- '- failing checks: %s\n' "$FAILURES"
    printf -- '- raw: %s\n\n' "$RAW_REF"
  } >> "$EVIDENCE_FILE"
  log "${SCRIPT_NAME}: evidence appended to ${EVIDENCE_FILE}"
fi

if [[ "$JSON_OUTPUT" == true ]]; then
  printf '%s\n' "$RESULT_JSON"
fi

# A breached floor is a measured gate failure and outranks an unavailable environment.
if [[ "$FLOOR_BREACHED" == true ]]; then
  log "${SCRIPT_NAME}: RAM FLOOR BREACHED - see docs/runbooks/04-api-memory-pressure.md"
  exit 1
fi
if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} capacity check(s) failed"
  exit 1
fi
if [[ "$STACK_AVAILABLE" != true ]]; then
  log "${SCRIPT_NAME}: per-unit sampling did not happen (${STACK_DETAIL})"
  log "${SCRIPT_NAME}: the host sample is recorded, but this run proves nothing about the stack"
  exit 3
fi
log "${SCRIPT_NAME}: ${UNITS_SAMPLED} unit(s) sampled, floor held at ${mem_free_mib} MiB free"
exit 0
