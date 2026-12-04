#!/usr/bin/env bash
# The security gate: dependency audit, image scan, and the hardening assertions. Read-only -
# it starts nothing and changes nothing. The hardening and env-example assertions are delegated
# to the two scripts that already own them; this one composes and arbitrates their verdicts.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
TOOL_TIMEOUT=900
SCAN_IMAGES=()
DEPS_ONLY=false

HARDENING_SCRIPT="scripts/ci-verify-hardening.sh"
ENV_EXAMPLES_SCRIPT="scripts/ci-verify-env-examples.sh"
SCAN_POLICY="infra/docker/scan/policy.md"
PINS_LOCK="infra/docker/pins.lock"

# infra/docker/scan/policy.md section 2: CRITICAL and HIGH fail, with or without an available
# fix. --ignore-unfixed is therefore never passed - an unfixable CRITICAL still fails the gate.
SCAN_FAIL_SEVERITIES="CRITICAL,HIGH"

usage() {
  cat <<'TXT'
test-security.sh - dependency audit, image scan and the hardening assertions, as one gate

Usage:
  scripts/test-security.sh [options]

Options:
  --help               Show this help and exit 0. Touches nothing.
  --json               Emit a machine-readable result on stdout (progress goes to stderr).
  --image REF          Image reference to scan. Repeatable.
                       Default: $DOCAGENT_SCAN_IMAGES (whitespace-separated).
  --timeout SECONDS    Per-tool wall-clock budget (default: 900).
  --repo-root DIR      Repository root (default: the parent of scripts/).
  --deps-only          Run the dependency audits and env-example check only. hardening and
                       image-scan are reported NOT APPLICABLE, naming the CI job that runs
                       them: a hosted runner has no built image and no rendered compose env.

What this gate asserts
  deps-audit[python]   pip-audit over each services/*/uv.lock - the locks the images install
                       with `uv sync --frozen` - not over whatever happens to be installed.
                       No lockfile means no audit: that is a missing prerequisite.
  deps-audit[node]     bun audit. Reported NOT APPLICABLE while no package.json exists, since
                       there are no Node dependencies to audit - not "skipped".
  image-scan[<ref>]    trivy image, scanners vuln+secret+misconfig, failing on the severities
                       infra/docker/scan/policy.md section 2 declares. The thresholds are read
                       from that file, never invented here.
  hardening            delegated to scripts/ci-verify-hardening.sh --synth-env
                       --require-rendered: Dockerfile pinning, non-root USER, compose port and
                       capability policy, workflow pinning and permissions.
  env-examples         delegated to scripts/ci-verify-env-examples.sh: every infra/env example
                       carries variable NAMES only.

Deliberately not duplicated here
  gitleaks runs as its own CI gate over the full history (ci.yml, gate 5).
  syft / SBOM generation is a build-stage gate - see infra/docker/scan/sbom.md.

Exit codes
  0  every assertion ran and passed
  1  an assertion genuinely failed - a security gate was violated
  2  misuse, or a prerequisite is missing (a scanner, an audit tool, a lockfile)
  3  the environment is unavailable (no docker, no built image, no scanner database)

Precedence: 1 outranks 3, and 3 outranks 2. A real violation is always the headline. A missing
tool is never reported as a pass, and never as a violation either - the two stay distinct so CI
can tell a broken runner from a broken build.

Sub-script exit codes are mapped, not swallowed: 0 pass, 1 failure, 2 prerequisite,
3 environment. The gate never turns another script's 2 into a green tick.

Privacy: it prints CVE ids, package names, severities, file paths and counts. It never prints a
dependency's contents, an env value, a token, or anything to the right of an '=' in a config.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ=0
ENV_UNAVAILABLE=0
NOT_APPLICABLE=0

SCRATCH=""
JSON_PY="python3"

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}  ${detail}" ;;
    fail) FAILURES=$((FAILURES + 1)); log "  FAIL  ${id}: ${detail}" ;;
    prereq) PREREQ=$((PREREQ + 1)); log "  PREREQ MISSING  ${id}: ${detail}" ;;
    unavailable)
      ENV_UNAVAILABLE=$((ENV_UNAVAILABLE + 1))
      log "  UNAVAILABLE  ${id}: ${detail}"
      ;;
    n/a)
      NOT_APPLICABLE=$((NOT_APPLICABLE + 1))
      log "  NOT APPLICABLE  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

decide_exit() {
  if [[ "$FAILURES" -gt 0 ]]; then printf '1'; return 0; fi
  if [[ "$ENV_UNAVAILABLE" -gt 0 ]]; then printf '3'; return 0; fi
  if [[ "$PREREQ" -gt 0 ]]; then printf '2'; return 0; fi
  printf '0'
}

cleanup() {
  if [[ -n "$SCRATCH" && -d "$SCRATCH" ]]; then
    rm -rf "$SCRATCH"
  fi
}
trap 'cleanup' EXIT

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

emit_json() {
  local status="fail" ids statuses details
  [[ "$1" == "0" ]] && status="pass"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _PREREQ="$PREREQ" _UNAVAILABLE="$ENV_UNAVAILABLE" _NA="$NOT_APPLICABLE"
  "$JSON_PY" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$1" <<'PY'
import json, os, sys

name, version, status, failures, exit_code = sys.argv[1:6]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "exit_code": int(exit_code),
    "failures": int(failures),
    "prerequisites_missing": int(os.environ["_PREREQ"]),
    "environment_unavailable": int(os.environ["_UNAVAILABLE"]),
    "not_applicable": int(os.environ["_NA"]),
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
    --deps-only) DEPS_ONLY=true; shift ;;
    --image)
      [[ $# -ge 2 ]] || die_misuse "--image needs an image reference"
      SCAN_IMAGES+=("$2"); shift 2 ;;
    --timeout)
      [[ $# -ge 2 ]] || die_misuse "--timeout needs a number of seconds"
      TOOL_TIMEOUT="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ "$TOOL_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--timeout must be a whole number of seconds"

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

command -v timeout >/dev/null 2>&1 || die_misuse \
  "coreutils 'timeout' is required so every scanner has a wall-clock budget"

if [[ ${#SCAN_IMAGES[@]} -eq 0 && -n "${DOCAGENT_SCAN_IMAGES:-}" ]]; then
  read -r -a SCAN_IMAGES <<<"${DOCAGENT_SCAN_IMAGES}"
fi

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  JSON_PY="${REPO_ROOT}/.venv/bin/python"
elif ! command -v python3 >/dev/null 2>&1; then
  log "error: no interpreter for report parsing: neither .venv/bin/python nor python3"
  exit 2
fi

SCRATCH="$(mktemp -d)"

log "${SCRIPT_NAME}: security gate over ${REPO_ROOT}"

# --------------------------------------------------------------------- delegated assertions
# Map the sub-script's exit code; never collapse its 2 or 3 into a pass or into a failure.
run_delegated() {
  local id="$1" script="$2"
  shift 2
  local rc=0 out err failed
  out="${SCRATCH}/${id}.json"
  err="${SCRATCH}/${id}.err"
  if [[ ! -x "$script" ]]; then
    record "$id" prereq "${script} is absent or not executable (chmod +x)"
    return 0
  fi
  # `cmd || rc=$?`, never `if ! cmd; then rc=$?`: inside the then-branch of a negation $? is the
  # negated status, i.e. 0 - a delegated gate's failure would be recorded as a pass.
  timeout "$TOOL_TIMEOUT" "$script" "$@" --json >"$out" 2>"$err" || rc=$?
  tail -n 40 "$err" >&2
  failed="$("$JSON_PY" - "$out" <<'PY'
import json, sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        print(json.load(handle).get("failures", "?"))
except Exception:
    print("?")
PY
)"
  case "$rc" in
    0) record "$id" pass "${script} reported no violation" ;;
    1) record "$id" fail "${script} reported ${failed} violation(s); see its output above" ;;
    2) record "$id" prereq "${script} is missing a prerequisite (its exit 2)" ;;
    3) record "$id" unavailable "${script} found its environment unavailable (its exit 3)" ;;
    124) record "$id" fail "${script} exceeded the ${TOOL_TIMEOUT}s budget and was killed" ;;
    *) record "$id" fail "${script} exited ${rc}, which its contract does not define" ;;
  esac
}

# --synth-env builds a throwaway env from the KEY names in infra/env/*.env.example, so no real
# env file is read. --require-rendered forbids degrading to source-text assertions when docker
# compose is unavailable: a half-run hardening check must report 3, not a weaker pass.
if [[ "$DEPS_ONLY" == true ]]; then
  # Not a pass: recorded as n/a with the job that owns the check, so the JSON shows where it ran.
  record "hardening" n/a \
    "--deps-only: run by the ci-cd.yml gates job after it renders compose with the CI env"
else
  run_delegated "hardening" "$HARDENING_SCRIPT" --synth-env --require-rendered
fi
run_delegated "env-examples" "$ENV_EXAMPLES_SCRIPT"

# --------------------------------------------------------------------- dependency audit: python
audit_python() {
  local locks=() lock
  if ! command -v pip-audit >/dev/null 2>&1; then
    record "deps-audit[python]" prereq \
      "pip-audit is absent; install it with: uv tool install pip-audit"
    return 0
  fi
  if ! command -v uv >/dev/null 2>&1; then
    record "deps-audit[python]" prereq "uv is absent and is needed to export the uv.lock files"
    return 0
  fi
  # The released set is per service: each Dockerfile runs `uv sync --frozen` against its own
  # services/<name>/uv.lock. There is no root workspace lock, and auditing the installed venv
  # instead would audit the developer's machine, not the release.
  for lock in services/*/uv.lock; do
    [[ -f "$lock" ]] && locks+=("$lock")
  done
  if [[ ${#locks[@]} -eq 0 ]]; then
    record "deps-audit[python]" prereq \
      "no services/*/uv.lock exists, so there is no resolved dependency set to audit"
    return 0
  fi
  for lock in "${locks[@]}"; do
    audit_python_lock "$lock"
  done
}

audit_python_lock() {
  local lock="$1" dir name rc=0 req out
  dir="$(dirname "$lock")"
  name="$(basename "$dir")"
  req="${SCRATCH}/requirements-${name}.txt"
  out="${SCRATCH}/pip-audit-${name}.txt"
  # --all-extras audits a superset of what any image installs. --no-emit-local drops the
  # repository's own path packages (docagent-shared, docagent-contracts): they have no
  # advisories, and pip cannot hash-verify a directory, so leaving them in aborts the audit.
  if ! (cd "$dir" && timeout "$TOOL_TIMEOUT" uv export --frozen --no-emit-project \
       --no-emit-local --all-extras --format requirements-txt) \
       >"$req" 2>"${SCRATCH}/uv-export-${name}.err"; then
    record "deps-audit[python:${name}]" fail \
      "uv export --frozen failed: ${lock} is out of date with its manifest, so the audited set \
would not be the released set"
    return 0
  fi
  # The export is fully pinned and hashed, so pip need not resolve anything: --disable-pip.
  timeout "$TOOL_TIMEOUT" pip-audit --strict --disable-pip --requirement "$req" \
    >"$out" 2>&1 || rc=$?
  tail -n 30 "$out" >&2
  case "$rc" in
    0) record "deps-audit[python:${name}]" pass "no known vulnerability in ${lock}" ;;
    124) record "deps-audit[python:${name}]" fail "pip-audit exceeded the ${TOOL_TIMEOUT}s budget" ;;
    *) record "deps-audit[python:${name}]" fail \
         "pip-audit reported findings or could not reach an advisory source (exit ${rc})" ;;
  esac
}

# --------------------------------------------------------------------- dependency audit: node
audit_node() {
  local rc=0 out="${SCRATCH}/bun-audit.txt"
  if [[ ! -f "package.json" ]]; then
    record "deps-audit[node]" n/a \
      "no package.json exists, so there is no Node dependency set. This is an empty set, not a \
skipped check - it becomes a real gate the moment apps/web ships a manifest"
    return 0
  fi
  if ! command -v bun >/dev/null 2>&1; then
    record "deps-audit[node]" prereq "bun is absent; install it from https://bun.sh"
    return 0
  fi
  if [[ ! -f "bun.lock" ]]; then
    record "deps-audit[node]" prereq \
      "package.json exists but bun.lock does not; refusing to audit an unlocked tree"
    return 0
  fi
  timeout "$TOOL_TIMEOUT" bun audit --audit-level=high >"$out" 2>&1 || rc=$?
  tail -n 30 "$out" >&2
  case "$rc" in
    0) record "deps-audit[node]" pass "no advisory at high or above" ;;
    124) record "deps-audit[node]" fail "bun audit exceeded the ${TOOL_TIMEOUT}s budget" ;;
    *) record "deps-audit[node]" fail "bun audit reported findings (exit ${rc})" ;;
  esac
}

# --------------------------------------------------------------------- image scan
scan_images() {
  local placeholders=0
  if [[ ! -f "$SCAN_POLICY" ]]; then
    record "scan-policy" prereq \
      "${SCAN_POLICY} is absent: the severities that fail a scan must come from the policy, not \
from a number written into this script"
    return 0
  fi
  if grep -q '^| CRITICAL |' "$SCAN_POLICY" && grep -q '^| HIGH |' "$SCAN_POLICY"; then
    record "scan-policy" pass \
      "${SCAN_POLICY} declares CRITICAL and HIGH failing; scanning at ${SCAN_FAIL_SEVERITIES}"
  else
    record "scan-policy" fail \
      "${SCAN_POLICY} no longer declares the CRITICAL and HIGH rows this gate enforces: the \
policy and the gate have drifted apart"
    return 0
  fi

  if ! command -v trivy >/dev/null 2>&1; then
    record "image-scan" prereq \
      "trivy is absent; install it, or run this gate on the build runner where it lives \
(infra/docker/scan/policy.md section 1 places the image scan on the self-hosted build stage)"
    return 0
  fi

  if [[ ${#SCAN_IMAGES[@]} -eq 0 ]]; then
    if [[ -f "$PINS_LOCK" ]]; then
      placeholders="$(grep -c 'sha256:0\{64\}' "$PINS_LOCK" || true)"
    fi
    record "image-scan" unavailable \
      "no image reference given: pass --image or set DOCAGENT_SCAN_IMAGES. Nothing has been \
built yet - ${PINS_LOCK} still carries ${placeholders} zero-placeholder digest(s), so no \
docagent-api / -web / -worker-ocr / -worker-agent / -edge-auth image exists to scan"
    return 0
  fi

  if ! docker info >/dev/null 2>&1; then
    record "image-scan" unavailable \
      "the docker daemon does not answer, so no local image can be resolved for scanning"
    return 0
  fi

  local ref
  for ref in "${SCAN_IMAGES[@]}"; do
    scan_one_image "$ref"
  done
}

scan_one_image() {
  local ref="$1" rc=0 report slug counts
  slug="$(printf '%s' "$ref" | tr -c 'A-Za-z0-9._-' '-')"
  report="${SCRATCH}/trivy-${slug}.json"
  # --exit-code stays 0 on purpose: a non-zero exit then means an operational error (no
  # database, unresolvable reference), which policy section 1 treats as a failure of its own
  # rather than as "no findings". Findings are counted from the report instead.
  timeout "$TOOL_TIMEOUT" trivy image \
    --quiet --exit-code 0 --format json --output "$report" \
    --scanners vuln,secret,misconfig \
    --severity "$SCAN_FAIL_SEVERITIES" \
    "$ref" 2>"${SCRATCH}/trivy-${slug}.err" || rc=$?
  if [[ "$rc" -eq 124 ]]; then
    record "image-scan[${ref}]" fail "trivy exceeded the ${TOOL_TIMEOUT}s budget and was killed"
    return 0
  fi
  if [[ "$rc" -ne 0 || ! -s "$report" ]]; then
    tail -n 20 "${SCRATCH}/trivy-${slug}.err" >&2
    # policy section 1: "A stale or unavailable database fails the build - an unscanned image is
    # not a clean image." So this is exit 1 territory, not a runner problem.
    record "image-scan[${ref}]" fail \
      "trivy could not complete the scan (exit ${rc}); an unscanned image is not a clean image"
    return 0
  fi
  counts="$("$JSON_PY" - "$report" <<'PY'
import json, sys

with open(sys.argv[1], encoding="utf-8") as handle:
    report = json.load(handle)

vulns, secrets, misconfigs, ids = 0, 0, 0, []
for result in report.get("Results") or []:
    for item in result.get("Vulnerabilities") or []:
        vulns += 1
        identifier = item.get("VulnerabilityID")
        if identifier and identifier not in ids:
            ids.append(identifier)
    secrets += len(result.get("Secrets") or [])
    for item in result.get("Misconfigurations") or []:
        if item.get("Status") == "FAIL":
            misconfigs += 1
print(vulns, secrets, misconfigs, ",".join(ids[:10]) or "none")
PY
)"
  read -r n_vulns n_secrets n_misconf id_list <<<"$counts"
  if [[ "$n_vulns" -gt 0 || "$n_secrets" -gt 0 || "$n_misconf" -gt 0 ]]; then
    record "image-scan[${ref}]" fail \
      "${n_vulns} vulnerability(ies) at ${SCAN_FAIL_SEVERITIES}, ${n_secrets} secret(s) in a \
layer, ${n_misconf} failing misconfiguration(s); first ids: ${id_list}"
  else
    record "image-scan[${ref}]" pass "clean at ${SCAN_FAIL_SEVERITIES}"
  fi
}

audit_python
audit_node
if [[ "$DEPS_ONLY" == true ]]; then
  record "image-scan" n/a \
    "--deps-only: images exist only on the build runner; the ci-cd.yml build job scans each one"
else
  scan_images
fi

EXIT_CODE="$(decide_exit)"

if [[ "$JSON_OUTPUT" == true ]]; then
  emit_json "$EXIT_CODE"
fi

log "${SCRIPT_NAME}: ${FAILURES} failure(s), ${PREREQ} prerequisite(s) missing, \
${ENV_UNAVAILABLE} unavailable, ${NOT_APPLICABLE} not applicable"

case "$EXIT_CODE" in
  1) log "${SCRIPT_NAME}: a security gate was VIOLATED" ;;
  2) log "${SCRIPT_NAME}: the gate could not be fully run - prerequisite missing. NOT a pass." ;;
  3) log "${SCRIPT_NAME}: the gate could not be fully run - environment unavailable. NOT a pass." ;;
  *) log "${SCRIPT_NAME}: every security assertion ran and passed" ;;
esac
exit "$EXIT_CODE"
