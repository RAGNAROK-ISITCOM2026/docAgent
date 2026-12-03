#!/usr/bin/env bash
# Run every Python package's unit suite - one package per pytest invocation - and gate on the
# declared coverage floor. Executes tests only; writes nothing outside its run directory.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
OUT_DIR=""
PYTHON_BIN=""
COVERAGE_MIN=""
PKG_TIMEOUT=900
SELECTED_PACKAGES=()

# Where a coverage floor may be declared. A threshold invented by this script would be a number
# hardcoded in the only place nobody reviews, so an undeclared floor is a missing prerequisite.
COVERAGE_BASELINE="evaluation/baselines/unit-coverage.md"
COVERAGE_KEY="unit-coverage-min"

usage() {
  cat <<'TXT'
test-unit.sh - run the Python unit suites per package and gate on coverage

Usage:
  scripts/test-unit.sh [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --package DIR          Limit the run to this package directory. Repeatable.
                         Default: every discovered directory holding a pyproject.toml.
  --coverage-min N       Coverage floor in percent. Overrides the declared baseline.
  --python PATH          Interpreter to use. Default: <repo-root>/.venv/bin/python.
  --timeout SECONDS      Per-package wall-clock budget (default: 900). Exceeding it fails.
  --out-dir DIR          Keep the junit/coverage artifacts in DIR.
                         Default: a temporary directory removed on exit.
  --repo-root DIR        Repository root (default: the parent of scripts/).

Why one invocation per package
  services/shared and services/worker-agent are separate distributions and each ships its own
  tests/conftest.py. A single pytest run rooted at the repository puts both conftest directories
  on sys.path, one shadows the other, and `from conftest import ...` in the losing package fails
  to collect. Reproduced: 5 collection errors together, both suites green when run separately.
  This script therefore cd's into each package and runs its declared testpaths alone.

What fails the gate (exit 1)
  - any failing or erroring test
  - a suite that collects 0 tests: a green check over zero tests is forbidden
  - a suite that exceeds --timeout
  - measured coverage below the declared floor

What is a missing prerequisite (exit 2)
  - the interpreter is absent, or carries no pytest
  - no Python package was discovered
  - no coverage plugin is installed, so the coverage floor cannot be enforced
  - no coverage floor is declared (see below)

  The coverage floor is never defaulted. It is resolved in this order:
    1. --coverage-min N
    2. $DOCAGENT_UNIT_COVERAGE_MIN
    3. a line `unit-coverage-min: <N>` in evaluation/baselines/unit-coverage.md
  If none of the three answers, the gate cannot run and this exits 2.

Exit codes
  0  every suite passed, collected tests, and met the coverage floor
  1  a gate failed
  2  misuse, or a prerequisite is missing
  3  the environment is unavailable

Precedence: a gate that genuinely failed (1) outranks a missing prerequisite (2). This script
never exits 0 because something could not run.

Privacy: it prints package paths, counts and durations. Test identifiers stay in the junit
artifact; a unit run produces no document content, prompt or personal data.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PREREQ=0
ENV_UNAVAILABLE=0

TOTAL_TESTS=0
TOTAL_FAILED=0
TOTAL_ERRORS=0
TOTAL_SKIPPED=0

SCRATCH=""
KEEP_ARTIFACTS=false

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
      log "  FAIL  ${id}: ${detail}"
      ;;
    prereq)
      PREREQ=$((PREREQ + 1))
      log "  PREREQ MISSING  ${id}: ${detail}"
      ;;
    unavailable)
      ENV_UNAVAILABLE=$((ENV_UNAVAILABLE + 1))
      log "  UNAVAILABLE  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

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

# The exit code is decided before the JSON is emitted so that `status` can never read "pass"
# over a non-zero exit. A parser that trusts `status` must reach the same verdict as CI.
decide_exit() {
  if [[ "$FAILURES" -gt 0 ]]; then printf '1'; return 0; fi
  if [[ "$ENV_UNAVAILABLE" -gt 0 ]]; then printf '3'; return 0; fi
  if [[ "$PREREQ" -gt 0 ]]; then printf '2'; return 0; fi
  printf '0'
}

emit_json() {
  local status="fail" ids statuses details
  [[ "$1" == "0" ]] && status="pass"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  export _TOTALS="${TOTAL_TESTS} ${TOTAL_FAILED} ${TOTAL_ERRORS} ${TOTAL_SKIPPED}"
  export _PREREQ="$PREREQ" _UNAVAILABLE="$ENV_UNAVAILABLE"
  "$PYTHON_BIN" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$1" <<'PY'
import json, os, sys

name, version, status, failures, exit_code = sys.argv[1:6]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


tests, failed, errors, skipped = (int(v) for v in os.environ["_TOTALS"].split())
print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "exit_code": int(exit_code),
    "failures": int(failures),
    "prerequisites_missing": int(os.environ["_PREREQ"]),
    "environment_unavailable": int(os.environ["_UNAVAILABLE"]),
    "totals": {
        "tests": tests, "failed": failed, "errors": errors, "skipped": skipped,
    },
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
    --package)
      [[ $# -ge 2 ]] || die_misuse "--package needs a directory"
      SELECTED_PACKAGES+=("$2"); shift 2 ;;
    --coverage-min)
      [[ $# -ge 2 ]] || die_misuse "--coverage-min needs a number"
      COVERAGE_MIN="$2"; shift 2 ;;
    --python)
      [[ $# -ge 2 ]] || die_misuse "--python needs a path"
      PYTHON_BIN="$2"; shift 2 ;;
    --timeout)
      [[ $# -ge 2 ]] || die_misuse "--timeout needs a number of seconds"
      PKG_TIMEOUT="$2"; shift 2 ;;
    --out-dir)
      [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"
      OUT_DIR="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ "$PKG_TIMEOUT" =~ ^[0-9]+$ ]] || die_misuse "--timeout must be a whole number of seconds"
if [[ -n "$COVERAGE_MIN" && ! "$COVERAGE_MIN" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  die_misuse "--coverage-min must be a number in percent"
fi

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

command -v timeout >/dev/null 2>&1 || die_misuse \
  "coreutils 'timeout' is required so every suite has a wall-clock budget"

# The project venv, not the system interpreter: the system python3 here is 3.14 with neither
# pytest nor pydantic, so a bare `python3` run would fail in a way that looks like a code bug.
if [[ -z "$PYTHON_BIN" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
fi
if [[ ! -x "$PYTHON_BIN" ]]; then
  log "error: interpreter not found: ${PYTHON_BIN}"
  log "create it with: uv sync --all-extras   (or pass --python PATH)"
  exit 2
fi
if ! "$PYTHON_BIN" -c 'import pytest' >/dev/null 2>&1; then
  log "error: ${PYTHON_BIN} has no pytest"
  log "install it with: uv sync --all-extras"
  exit 2
fi

SCRATCH="$(mktemp -d)"
if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  ARTIFACT_DIR="$(cd "$OUT_DIR" && pwd)"
  KEEP_ARTIFACTS=true
else
  ARTIFACT_DIR="$SCRATCH"
fi

# Discover packages the same way .github/workflows/ci.yml does, extended to the repository root
# so a future root distribution is not silently skipped.
if [[ ${#SELECTED_PACKAGES[@]} -gt 0 ]]; then
  PACKAGES=("${SELECTED_PACKAGES[@]}")
  for pkg in "${PACKAGES[@]}"; do
    [[ -f "${pkg}/pyproject.toml" ]] || die_misuse "${pkg}/pyproject.toml does not exist"
  done
else
  mapfile -t PACKAGES < <(
    find . -maxdepth 3 -name pyproject.toml \
      -not -path './.*' -not -path '*/node_modules/*' -not -path '*/.venv/*' \
      -printf '%h\n' | sed 's|^\./||' | sort -u
  )
fi

if [[ ${#PACKAGES[@]} -eq 0 ]]; then
  log "error: no directory holding a pyproject.toml was found under ${REPO_ROOT}"
  log "a unit gate with nothing to run is a missing prerequisite, not a pass"
  exit 2
fi

# A coverage plugin is a prerequisite of the coverage gate, never an optional extra: skipping the
# threshold because the plugin is absent would turn this script into a green tick over no gate.
COVERAGE_ENABLED=false
if "$PYTHON_BIN" -c \
  'import importlib.util as u, sys; sys.exit(0 if u.find_spec("pytest_cov") else 1)' \
  >/dev/null 2>&1; then
  COVERAGE_ENABLED=true
fi

resolve_coverage_min() {
  local declared
  if [[ -n "$COVERAGE_MIN" ]]; then
    record "coverage-floor" pass "${COVERAGE_MIN}% (from --coverage-min)"
    return 0
  fi
  if [[ -n "${DOCAGENT_UNIT_COVERAGE_MIN:-}" ]]; then
    COVERAGE_MIN="$DOCAGENT_UNIT_COVERAGE_MIN"
    record "coverage-floor" pass "${COVERAGE_MIN}% (from DOCAGENT_UNIT_COVERAGE_MIN)"
    return 0
  fi
  if [[ -f "$COVERAGE_BASELINE" ]]; then
    declared="$(sed -n "s/^[[:space:]]*${COVERAGE_KEY}:[[:space:]]*\([0-9.]\{1,\}\).*/\1/p" \
      "$COVERAGE_BASELINE" | head -1)"
    if [[ -n "$declared" ]]; then
      COVERAGE_MIN="$declared"
      record "coverage-floor" pass "${COVERAGE_MIN}% (declared in ${COVERAGE_BASELINE})"
      return 0
    fi
  fi
  record "coverage-floor" prereq \
    "no floor declared: pass --coverage-min, set DOCAGENT_UNIT_COVERAGE_MIN, or add a \
'${COVERAGE_KEY}: <N>' line to ${COVERAGE_BASELINE}"
  return 1
}

log "${SCRIPT_NAME}: ${#PACKAGES[@]} package(s), interpreter ${PYTHON_BIN}"
log "${SCRIPT_NAME}: artifacts in ${ARTIFACT_DIR} (kept: ${KEEP_ARTIFACTS})"

if [[ "$COVERAGE_ENABLED" == true ]]; then
  if ! resolve_coverage_min; then
    COVERAGE_ENABLED=false
  fi
else
  record "coverage-plugin" prereq \
    "pytest-cov is not installed, so the coverage floor cannot be enforced; \
install it with: uv add --dev pytest-cov"
fi

# An ambient PYTEST_ADDOPTS could silence collection, change the plugin set, or add --exitfirst.
# The gate must not depend on the caller's shell.
export PYTEST_ADDOPTS=''

read_junit() {
  local xml="$1"
  "$PYTHON_BIN" - "$xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
totals = [0, 0, 0, 0]
for suite in suites:
    for index, key in enumerate(("tests", "failures", "errors", "skipped")):
        totals[index] += int(suite.get(key) or 0)
print(" ".join(str(value) for value in totals))
PY
}

read_coverage_rate() {
  local xml="$1"
  "$PYTHON_BIN" - "$xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
print(f"{float(root.get('line-rate') or 0.0) * 100:.2f}")
PY
}

at_least() {
  "$PYTHON_BIN" -c \
    'import sys; sys.exit(0 if float(sys.argv[1]) + 1e-9 >= float(sys.argv[2]) else 1)' \
    "$1" "$2"
}

for pkg in "${PACKAGES[@]}"; do
  slug="${pkg//\//-}"
  junit="${ARTIFACT_DIR}/junit-${slug}.xml"
  cov_xml="${ARTIFACT_DIR}/coverage-${slug}.xml"
  out="${ARTIFACT_DIR}/pytest-${slug}.out"

  pytest_args=(
    -m pytest
    --strict-markers
    --strict-config
    -o "cache_dir=${SCRATCH}/cache-${slug}"
    "--junit-xml=${junit}"
  )
  # No -q here on purpose: services/worker-agent already carries -q in its addopts and a second
  # -q suppresses the summary line. Counts come from the junit artifact, not from stdout.
  if [[ "$COVERAGE_ENABLED" == true ]]; then
    pytest_args+=(--cov=. "--cov-report=xml:${cov_xml}" --cov-report=term-missing:skip-covered)
  fi

  log "--- pytest ${pkg}"
  # `cmd || rc=$?`, never `if ! cmd; then rc=$?`: inside the then-branch of a negation $? is the
  # negated status, i.e. 0, which would report every failed suite as a clean run.
  rc=0
  (cd "$pkg" && timeout "$PKG_TIMEOUT" "$PYTHON_BIN" "${pytest_args[@]}") >"$out" 2>&1 || rc=$?
  tail -n 15 "$out" >&2

  if [[ "$rc" -eq 124 ]]; then
    record "pytest[${pkg}]" fail "exceeded the ${PKG_TIMEOUT}s budget and was killed"
    continue
  fi
  if [[ ! -f "$junit" ]]; then
    record "pytest[${pkg}]" fail "pytest exited ${rc} without writing a junit report; see ${out}"
    continue
  fi

  counts="$(read_junit "$junit")"
  read -r p_tests p_failed p_errors p_skipped <<<"$counts"
  TOTAL_TESTS=$((TOTAL_TESTS + p_tests))
  TOTAL_FAILED=$((TOTAL_FAILED + p_failed))
  TOTAL_ERRORS=$((TOTAL_ERRORS + p_errors))
  TOTAL_SKIPPED=$((TOTAL_SKIPPED + p_skipped))

  # Mirrors ci.yml: zero collected tests is a failed gate. An empty suite proves nothing and
  # would otherwise report as the strongest possible result.
  if [[ "$p_tests" -eq 0 ]]; then
    record "pytest[${pkg}]" fail "collected 0 tests - a green check over zero tests is forbidden"
    continue
  fi
  if [[ "$p_failed" -gt 0 || "$p_errors" -gt 0 ]]; then
    record "pytest[${pkg}]" fail \
      "${p_failed} failed, ${p_errors} error(s) of ${p_tests} test(s); see ${out}"
    continue
  fi
  if [[ "$rc" -ne 0 ]]; then
    record "pytest[${pkg}]" fail "junit reports no failure but pytest exited ${rc}; see ${out}"
    continue
  fi
  record "pytest[${pkg}]" pass "${p_tests} passed, ${p_skipped} skipped"

  if [[ "$COVERAGE_ENABLED" == true ]]; then
    if [[ ! -f "$cov_xml" ]]; then
      record "coverage[${pkg}]" fail "no coverage report was written; the floor cannot be checked"
      continue
    fi
    rate="$(read_coverage_rate "$cov_xml")"
    if at_least "$rate" "$COVERAGE_MIN"; then
      record "coverage[${pkg}]" pass "${rate}% >= ${COVERAGE_MIN}%"
    else
      record "coverage[${pkg}]" fail "${rate}% is below the ${COVERAGE_MIN}% floor"
    fi
  fi
done

EXIT_CODE="$(decide_exit)"

if [[ "$JSON_OUTPUT" == true ]]; then
  emit_json "$EXIT_CODE"
fi

log "${SCRIPT_NAME}: ${TOTAL_TESTS} test(s) collected, ${TOTAL_FAILED} failed, \
${TOTAL_ERRORS} error(s), ${TOTAL_SKIPPED} skipped"

case "$EXIT_CODE" in
  1)
    log "${SCRIPT_NAME}: ${FAILURES} gate(s) failed"
    if [[ "$KEEP_ARTIFACTS" != true ]]; then
      log "${SCRIPT_NAME}: re-run with --out-dir DIR to keep the full pytest output"
    fi
    ;;
  3) log "${SCRIPT_NAME}: environment unavailable (${ENV_UNAVAILABLE})" ;;
  2) log "${SCRIPT_NAME}: the suites ran, but ${PREREQ} prerequisite(s) are missing and the \
coverage gate did NOT run. This is not a pass." ;;
  *) log "${SCRIPT_NAME}: every suite passed and met the ${COVERAGE_MIN}% coverage floor" ;;
esac
exit "$EXIT_CODE"
