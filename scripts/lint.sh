#!/usr/bin/env bash
# Run the formatters and linters in CHECK mode across the Python packages and any JS workspace
# that exists. It never rewrites a file: `ruff format --check`, `ruff check --no-fix`.
#
# If a linter is absent the gate did not run, so this script exits 2 and says which tool is
# missing. It never exits 0 on an unexecuted gate - a green CI over a gate that never ran is
# worse than a red one.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ONLY_PACKAGE=""
SCOPE="all"

usage() {
  cat <<'TXT'
lint.sh - run formatters and linters in check mode; writes nothing

Usage:
  scripts/lint.sh [options]
  scripts/lint.sh --help

What it runs
  Python  per package (services/*/pyproject.toml), one package per invocation:
            ruff format --check .      formatting, no rewrite
            ruff check --no-fix .      lint rules, no autofix
          ruff is taken from ./.venv/bin/ruff first, then from PATH, so the version that
          lints is the version the project pinned. Line length and target version come from
          each package's own [tool.ruff] table - this script sets no rule of its own.
          Packages are iterated one at a time for the same reason pytest is: they are
          separate distributions with their own config and shadowing tests/conftest.py.

  JS      only if a workspace manifest exists (package.json or bun.lock). None
          exists in this repo yet - apps/web and packages/* hold a README only - so the JS
          checks report "skip" with that reason. When a manifest lands, its lint script is
          required: a manifest without one is a missing prerequisite, not a pass.

Options
  --help             Show this help and exit 0. Touches nothing.
  --json             Emit a machine-readable result on stdout (progress goes to stderr).
  --package NAME     Lint only this Python package (basename under services/, e.g. shared).
  --python-only      Skip the JS checks.
  --js-only          Skip the Python checks.
  --repo-root DIR    Repository root (default: the parent of scripts/).

Exit codes
  0  every linter that was supposed to run, ran, and reported no finding
  1  a linter ran and reported a finding
  2  misuse, or a linter is not installed (ruff today) - the gate did NOT run
  3  the environment is unavailable (python3 missing, needed for --json)

Today ruff is NOT installed, so this script exits 2. That is the correct result: CI will stay
red until ruff is added to the project venv. Do not paper over it with `|| true`.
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


# A missing linter is reported as a failed check, never as a skip: the gate did not run.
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
    --python-only) SCOPE="python"; shift ;;
    --js-only) SCOPE="js"; shift ;;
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

# Prefer the project venv so the version that lints is the version the project pinned.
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

log ""
log "${SCRIPT_NAME} (${REPO_ROOT})"
log ""

# --- Python -----------------------------------------------------------------
if [[ "$SCOPE" == "js" ]]; then
  record "python" skip "skipped on request (--js-only)"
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

  if [[ ${#PY_PACKAGES[@]} -eq 0 ]]; then
    record "python:packages" missing \
      "no services/*/pyproject.toml found - nothing to lint, so nothing was verified"
  elif ! RUFF="$(resolve_tool ruff)"; then
    record "tool:ruff" missing \
      "ruff absent in .venv/bin and PATH; add it: uv pip install --python .venv/bin/python ruff"
    log ""
    log "the Python lint gate did NOT run. this is exit 2, not a pass."
  else
    record "tool:ruff" pass "$("$RUFF" --version 2>/dev/null) at ${RUFF}"
    for pkg in "${PY_PACKAGES[@]}"; do
      name="$(basename "$pkg")"
      # One package per invocation, with the package as cwd, so its own [tool.ruff] applies.
      if (cd "$pkg" && "$RUFF" format --check . >&2); then
        record "ruff-format:${name}" pass "formatting matches in ${pkg}"
      else
        record "ruff-format:${name}" fail "formatting differs in ${pkg} (run ruff format there)"
      fi
      if (cd "$pkg" && "$RUFF" check --no-fix . >&2); then
        record "ruff-check:${name}" pass "no lint finding in ${pkg}"
      else
        record "ruff-check:${name}" fail "lint finding(s) in ${pkg}"
      fi
    done
  fi
fi

# --- JS ---------------------------------------------------------------------
log ""
if [[ "$SCOPE" == "python" ]]; then
  record "js" skip "skipped on request (--python-only)"
else
  log "javascript / typescript"
  JS_MANIFESTS=()
  for m in package.json bun.lock apps/web/package.json packages/ui/package.json; do
    [[ -f "$m" ]] && JS_MANIFESTS+=("$m")
  done
  if [[ ${#JS_MANIFESTS[@]} -eq 0 ]]; then
    # Not a hidden gate: there is no JS source in this repo yet, so there is nothing a JS
    # linter could have caught. The check reappears the moment a manifest lands.
    record "js:workspace" skip \
      "no package.json or bun.lock yet; apps/web and packages/* hold a README only"
  else
    record "js:workspace" pass "manifests: ${JS_MANIFESTS[*]}"
    for manifest in "${JS_MANIFESTS[@]}"; do
      [[ "$manifest" == *package.json ]] || continue
      dir="$(dirname "$manifest")"
      name="${dir//\//-}"
      if ! grep -qE '"lint"[[:space:]]*:' "$manifest"; then
        record "js-lint:${name}" missing \
          "${manifest} declares no \"lint\" script; a manifest without a lint gate is not a pass"
        continue
      fi
      # A lint script that itself shells out to bun cannot run without bun, even when npm
      # is available to start it. That is a missing prerequisite (exit 2), not a lint finding
      # (exit 1) - reporting it as a finding would send someone hunting for code to fix.
      if grep -qE '"lint"[[:space:]]*:[^"]*"[^"]*\bbun\b' "$manifest" \
         && ! resolve_tool bun >/dev/null; then
        record "js-lint:${name}" missing \
          "${manifest}'s lint script invokes bun, which is not installed; the gate did not run"
        continue
      fi
      if RUNNER="$(resolve_tool bun)"; then
        # `--cwd`, not `--dir`: bun has no `--dir` flag, so it read the value as an entry point
        # and answered `Module not found "."` / `Script not found "apps/web"`. The gate therefore
        # reported FAIL for every JS manifest on a clean tree and had never once run the linter.
        # A gate that cannot pass teaches people to ignore it, which is worse than no gate.
        RUN_ARGS=(run --cwd "$dir" lint)
      elif RUNNER="$(resolve_tool npm)"; then
        RUN_ARGS=(--prefix "$dir" run lint)
      else
        record "js-lint:${name}" missing "neither bun nor npm installed; cannot run lint"
        continue
      fi
      if "$RUNNER" "${RUN_ARGS[@]}" >&2; then
        record "js-lint:${name}" pass "lint script clean in ${dir}"
      else
        record "js-lint:${name}" fail "lint script reported finding(s) in ${dir}"
      fi
    done
  fi
fi

# --- result -----------------------------------------------------------------
log ""
if [[ "$MISSING" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${MISSING} linter/prerequisite missing, ${FAILURES} finding(s)."
  log "exit 2 - a gate did not run. CI stays red until the tool is installed."
elif [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) reported findings."
else
  log "${SCRIPT_NAME}: clean."
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

[[ "$MISSING" -gt 0 ]] && exit 2
[[ "$FAILURES" -gt 0 ]] && exit 1
exit 0
