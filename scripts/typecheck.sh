#!/usr/bin/env bash
# Run mypy across the Python packages (and tsc across any TypeScript project that exists).
#
# Strictness is not set here: each package's own [tool.mypy] table owns it, and both packages
# declare strict = true. This script only decides WHAT is checked and with WHICH interpreter.
#
# If mypy is absent the gate did not run, so this script exits 2 and names the missing tool.
# It never exits 0 on an unexecuted gate.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ONLY_PACKAGE=""
SCOPE="all"
INCLUDE_TESTS=false
LIST_TARGETS=false

# Directories that are never a type-check target.
EXCLUDE_DIRS=(tests __pycache__ .pytest_cache .mypy_cache .ruff_cache .venv build dist
  node_modules .git)

usage() {
  cat <<'TXT'
typecheck.sh - run mypy over the Python packages; tsc over any TypeScript project

Usage:
  scripts/typecheck.sh [options]
  scripts/typecheck.sh --help

What it runs
  Python  per package (services/*/pyproject.toml), one package per invocation, with the
          package as cwd so its [tool.mypy] table applies:
            mypy --python-executable ./.venv/bin/python <targets>
          --python-executable points mypy at the project venv, so third-party types
          (pydantic) resolve against the versions the lock installed. Without it mypy would
          report "cannot find implementation or library stub" and that would be a fake
          failure, not a real one.

          Targets are the package's top-level source directories that contain Python. tests/
          directories are excluded by default: a package can hold several of them
          (orchestrator/tests, rag/tests, ...) whose module basenames collide, which makes
          mypy report duplicate modules rather than type errors. --include-tests opts in.
          A top-level conftest.py is test scaffolding and is never a target.

          MYPYPATH is taken from the package's [tool.pytest.ini_options] pythonpath, so the
          import graph mypy sees is the one the tests see (worker-agent resolves ../shared
          that way) and no path is written down twice.

  TS      only if a tsconfig.json exists. None does in this repo yet, so the TypeScript
          check reports "skip" with that reason.

Options
  --help              Show this help and exit 0. Touches nothing.
  --json              Emit a machine-readable result on stdout (progress goes to stderr).
  --package NAME      Check only this package (basename under services/, e.g. worker-agent).
  --include-tests     Also pass the tests/ directories to mypy (expect duplicate-module
                      errors where basenames collide).
  --list-targets      Print the discovered targets and MYPYPATH per package and exit 0.
                      Informational: it runs no checker, so it is NOT a gate and a 0 here
                      says nothing about the types.
  --python-only       Skip the TypeScript check.
  --ts-only           Skip the Python check.
  --repo-root DIR     Repository root (default: the parent of scripts/).

Exit codes
  0  every checker that was supposed to run, ran, and reported no error
  1  a checker ran and reported type errors
  2  misuse, or a prerequisite is missing: mypy (today), ./.venv, or a package with no
     Python to check - the gate did NOT run
  3  the environment is unavailable (python3 missing, needed for --json)

Today mypy is NOT installed, so this script exits 2. That is the correct result: CI will stay
red until mypy is added to the project venv. Do not paper over it with `|| true`.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
MISSING=0

log() { printf '%s\n' "$*" >&2; }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}: ${detail}" ;;
    fail)
      FAILURES=$((FAILURES + 1))
      log "  FAIL  ${id}: ${detail}"
      ;;
    missing)
      MISSING=$((MISSING + 1))
      log "  MISS  ${id}: ${detail}"
      ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}

join_unit() {
  local IFS=$'\x1f'
  printf '%s' "$*"
}

emit_json() {
  local status="pass" ids statuses details
  [[ "$FAILURES" -gt 0 || "$MISSING" -gt 0 ]] && status="fail"
  ids="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  statuses="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  details="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  export _CHECK_IDS="$ids" _CHECK_STATUSES="$statuses" _CHECK_DETAILS="$details"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$((FAILURES + MISSING))" <<'PY'
import json, os, sys

name, version, status, failures = sys.argv[1:5]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


# A missing checker is reported as a failed check, never as a skip: the gate did not run.
print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "checks": [
        {"id": i, "status": ("fail" if s == "missing" else s), "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --package) [[ $# -ge 2 ]] || die_misuse "--package needs a name"; ONLY_PACKAGE="$2"; shift 2 ;;
    --include-tests) INCLUDE_TESTS=true; shift ;;
    --list-targets) LIST_TARGETS=true; shift ;;
    --python-only) SCOPE="python"; shift ;;
    --ts-only) SCOPE="ts"; shift ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

[[ "$JSON_OUTPUT" != true ]] || command -v python3 >/dev/null 2>&1 \
  || die_env "python3 is required for --json"

VENV_DIR="${REPO_ROOT}/.venv"
VENV_PY="${VENV_DIR}/bin/python"

resolve_tool() {
  local name="$1"
  if [[ -x "${VENV_DIR}/bin/${name}" ]]; then
    printf '%s' "${VENV_DIR}/bin/${name}"
    return 0
  fi
  # Node tooling lives in node_modules/.bin and is NOT on PATH. Without this branch tsc was
  # never found even when installed, so the TypeScript projects went silently unchecked.
  if [[ -x "${REPO_ROOT}/node_modules/.bin/${name}" ]]; then
    printf '%s' "${REPO_ROOT}/node_modules/.bin/${name}"
    return 0
  fi
  if command -v "$name" >/dev/null 2>&1; then
    command -v "$name"
    return 0
  fi
  return 1
}

# Top-level directories of a package that hold Python, minus the excluded ones.
mypy_targets() {
  local pkg="$1" dir base
  while IFS= read -r dir; do
    base="$(basename "$dir")"
    local skip=false bad
    for bad in "${EXCLUDE_DIRS[@]}"; do
      if [[ "$base" == "$bad" ]]; then
        if [[ "$bad" == "tests" && "$INCLUDE_TESTS" == true ]]; then
          continue
        fi
        skip=true
      fi
    done
    [[ "$skip" == true ]] && continue
    # A directory with no .py in it is documentation, not a type-check target.
    if find "$dir" -name '*.py' -print -quit | grep -q .; then
      printf '%s\n' "$base"
    fi
  done < <(find "$pkg" -mindepth 1 -maxdepth 1 -type d | sort)
}

# MYPYPATH from the package's pytest pythonpath, so the import graph is declared once.
mypy_path_for() {
  local pkg="$1" raw entry out=""
  local -a entries=()
  raw="$(sed -n 's/^pythonpath[[:space:]]*=[[:space:]]*\[\(.*\)\].*/\1/p' \
    "${pkg}/pyproject.toml" 2>/dev/null | head -n 1)"
  [[ -z "$raw" ]] && { printf '.'; return 0; }
  raw="${raw//\"/}"
  raw="${raw//\'/}"
  IFS=',' read -r -a entries <<< "$raw"
  for entry in "${entries[@]}"; do
    entry="${entry#"${entry%%[![:space:]]*}"}"
    entry="${entry%"${entry##*[![:space:]]}"}"
    [[ -z "$entry" ]] && continue
    out="${out:+${out}:}${entry}"
  done
  printf '%s' "${out:-.}"
}

if [[ "$LIST_TARGETS" == true ]]; then
  while IFS= read -r pkg; do
    [[ -n "$pkg" ]] || continue
    mapfile -t TARGETS < <(mypy_targets "$pkg")
    printf '%s\ttargets=%s\tMYPYPATH=%s\n' \
      "$pkg" "${TARGETS[*]-<none>}" "$(mypy_path_for "$pkg")"
  done < <(find services -maxdepth 2 -name pyproject.toml -printf '%h\n' 2>/dev/null | sort)
  exit 0
fi

log ""
log "${SCRIPT_NAME} (${REPO_ROOT})"
log ""

# --- Python -----------------------------------------------------------------
if [[ "$SCOPE" == "ts" ]]; then
  record "python" skip "skipped on request (--ts-only)"
else
  log "python"
  mapfile -t PY_PACKAGES < <(find services -maxdepth 2 -name pyproject.toml -printf '%h\n' \
    2>/dev/null | sort)
  if [[ -n "$ONLY_PACKAGE" ]]; then
    SELECTED=()
    for pkg in "${PY_PACKAGES[@]+"${PY_PACKAGES[@]}"}"; do
      [[ "$(basename "$pkg")" == "$ONLY_PACKAGE" ]] && SELECTED+=("$pkg")
    done
    [[ ${#SELECTED[@]} -gt 0 ]] || die_misuse "no services/${ONLY_PACKAGE}/pyproject.toml"
    PY_PACKAGES=("${SELECTED[@]}")
  fi

  MYPY=""
  if [[ ${#PY_PACKAGES[@]} -eq 0 ]]; then
    record "python:packages" missing \
      "no services/*/pyproject.toml found - nothing to check, so nothing was verified"
  elif ! MYPY="$(resolve_tool mypy)"; then
    record "tool:mypy" missing \
      "mypy absent in .venv/bin and PATH; add it: uv pip install --python .venv/bin/python mypy"
    log ""
    log "the Python type gate did NOT run. this is exit 2, not a pass."
  elif [[ ! -x "$VENV_PY" ]]; then
    # The system interpreter here is 3.14 without pydantic; checking against it would produce
    # import errors that say nothing about the code.
    record "venv" missing \
      "${VENV_PY} absent; create it with scripts/bootstrap-local.sh (uv venv --python 3.12)"
  else
    record "tool:mypy" pass "$("$MYPY" --version 2>/dev/null) at ${MYPY}"
    for pkg in "${PY_PACKAGES[@]}"; do
      name="$(basename "$pkg")"
      mapfile -t TARGETS < <(mypy_targets "$pkg")
      if [[ ${#TARGETS[@]} -eq 0 ]]; then
        record "mypy:${name}" missing "no Python source directory found in ${pkg}"
        continue
      fi
      MP="$(mypy_path_for "$pkg")"
      log "  ${name}: targets ${TARGETS[*]} (MYPYPATH=${MP})"
      if (cd "$pkg" && MYPYPATH="$MP" "$MYPY" --python-executable "$VENV_PY" \
            "${TARGETS[@]}" >&2); then
        record "mypy:${name}" pass "no type error in ${pkg} (${TARGETS[*]})"
      else
        record "mypy:${name}" fail "type error(s) in ${pkg} (${TARGETS[*]})"
      fi
    done
  fi
fi

# --- TypeScript -------------------------------------------------------------
log ""
if [[ "$SCOPE" == "python" ]]; then
  record "typescript" skip "skipped on request (--python-only)"
else
  log "typescript"
  mapfile -t TSCONFIGS < <(find apps packages -maxdepth 2 -name tsconfig.json 2>/dev/null | sort)
  [[ -f tsconfig.json ]] && TSCONFIGS+=("tsconfig.json")
  if [[ ${#TSCONFIGS[@]} -eq 0 ]]; then
    # No TypeScript source exists yet, so there is nothing a type checker could have caught.
    record "ts:projects" skip "no tsconfig.json exists yet; apps/web holds a README only"
  else
    record "ts:projects" pass "projects: ${TSCONFIGS[*]}"
    if ! TSC="$(resolve_tool tsc)"; then
      record "tool:tsc" missing "tsc absent; install the workspace dev dependencies first"
    else
      for cfg in "${TSCONFIGS[@]}"; do
        name="$(dirname "$cfg")"
        name="${name//\//-}"
        if "$TSC" --noEmit --project "$cfg" >&2; then
          record "tsc:${name}" pass "no type error for ${cfg}"
        else
          record "tsc:${name}" fail "type error(s) for ${cfg}"
        fi
      done
    fi
  fi
fi

# --- result -----------------------------------------------------------------
log ""
if [[ "$MISSING" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${MISSING} checker/prerequisite missing, ${FAILURES} failing check(s)."
  log "exit 2 - a gate did not run. CI stays red until the tool is installed."
elif [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) reported type errors."
else
  log "${SCRIPT_NAME}: clean."
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

[[ "$MISSING" -gt 0 ]] && exit 2
[[ "$FAILURES" -gt 0 ]] && exit 1
exit 0
