#!/usr/bin/env bash
# Prepare a DocAgent development machine: verify the toolchain, create the project venv,
# install LOCKED Python dependencies inside that venv only, and seed infra/env/<unit>.env from
# the committed templates.
#
# Mutates (and only this): ./.venv, packages installed into ./.venv, and infra/env/*.env files
# that do not exist yet. It never installs anything system-wide, never deletes a venv, never
# overwrites an existing env file, and never writes a VALUE into one - a template carries names.
#
# --dry-run changes nothing at all.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
DRY_RUN=false
PYTHON_SERIES="3.12"
EXTRAS="dev"
DO_VENV=true
DO_DEPS=true
DO_ENV=true

# Minimum versions. bash 5.0 is the scripting target; compose v2 is required because the stack
# files use the compose-spec `profiles` and `name` keys.
MIN_BASH="5.0"
MIN_DOCKER="24.0"
MIN_COMPOSE="2.20"
MIN_UV="0.4"
MIN_NODE="20"

# The one literal placeholder the env conventions allow on a right-hand side.
ALLOWED_PLACEHOLDER="CHANGE_ME_SEE_SECRET_STORE"

usage() {
  cat <<'TXT'
bootstrap-local.sh - prepare a DocAgent development machine

Usage:
  scripts/bootstrap-local.sh [--dry-run] [options]
  scripts/bootstrap-local.sh --help

What it does, in order
  1. toolchain  verify bash, docker, docker compose, uv (required) and node, pnpm/npm
                (only if a JS workspace manifest exists - none does yet).
  2. venv       create ./.venv with `uv venv --python <series>` if it is absent. If it exists
                with the wrong interpreter series this is a FAILURE, not a fix: the script
                never deletes or rebuilds a venv for you.
  3. deps       for each services/*/pyproject.toml, export the package's uv.lock to a
                requirements file and `uv pip install --python ./.venv/bin/python` it.
                One package per invocation, in dependency order. The lock is never updated.
  4. env        copy infra/env/<unit>.env.example -> infra/env/<unit>.env ONLY when the target
                does not exist. An existing file is left untouched: it holds operator values.

Options
  --help              Show this help and exit 0. Touches nothing.
  --json              Emit a machine-readable result on stdout (progress goes to stderr).
  --dry-run           Report what would happen and change nothing. Still runs every check.
  --python SERIES     Interpreter series for the venv (default: 3.12, from the pyprojects).
  --extras LIST       Comma-separated optional-dependency extras to install when a package
                      declares them (default: dev). `langgraph` is deliberately NOT in the
                      default: it is an optional extra and the VPS budget is 8 GB.
  --no-venv           Skip step 2.
  --no-deps           Skip step 3.
  --no-env            Skip step 4.
  --repo-root DIR     Repository root (default: the parent of scripts/).

Privacy and safety
  - It prints file paths, KEY names and line numbers. It never prints the text to the right of
    an '=' in any env file, and it never reads an existing infra/env/*.env.
  - If a *.env.example contains a value, the copy is REFUSED rather than performed: seeding a
    live env file with a default credential is worse than having no env file.
  - No sudo, no system package manager, no `docker` lifecycle command. `uv` may download a
    managed CPython into its own cache under $HOME; nothing is installed system-wide.

Exit codes
  0  everything verified (or, with --dry-run, everything planned)
  1  a gate failed (wrong venv interpreter, stale uv.lock, a value in a template)
  2  misuse, or a missing prerequisite (a required tool, a uv.lock, a pyproject)
  3  the environment is unavailable (python3 missing, needed for --json)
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

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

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


# "missing" is reported as a failed check: a prerequisite that is absent is not a pass.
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

# sort -V so "3.12" > "3.9" and "0.13.10" > "0.4".
version_ge() {
  local have="$1" min="$2"
  [[ "$(printf '%s\n%s\n' "$min" "$have" | sort -V | head -n 1)" == "$min" ]]
}

run() {
  log "  + $*"
  if [[ "$DRY_RUN" == true ]]; then
    return 0
  fi
  # Command output goes to stderr so --json stdout stays parseable.
  "$@" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --dry-run) DRY_RUN=true; shift ;;
    --python) [[ $# -ge 2 ]] || die_misuse "--python needs a series"; PYTHON_SERIES="$2"; shift 2 ;;
    --extras) [[ $# -ge 2 ]] || die_misuse "--extras needs a list"; EXTRAS="$2"; shift 2 ;;
    --no-venv) DO_VENV=false; shift ;;
    --no-deps) DO_DEPS=false; shift ;;
    --no-env) DO_ENV=false; shift ;;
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

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

VENV_DIR="${REPO_ROOT}/.venv"
VENV_PY="${VENV_DIR}/bin/python"

log ""
log "${SCRIPT_NAME} (${REPO_ROOT})"
[[ "$DRY_RUN" == true ]] && log "DRY RUN - nothing will be created, installed or copied"
log ""

# --- 1. toolchain -----------------------------------------------------------
log "toolchain"

if version_ge "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}" "$MIN_BASH"; then
  record "tool:bash" pass "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]} >= ${MIN_BASH}"
else
  record "tool:bash" missing "bash ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]} < ${MIN_BASH}"
fi

if command -v docker >/dev/null 2>&1; then
  DOCKER_VER="$(docker --version 2>/dev/null | sed -n 's/^Docker version \([0-9.]*\).*/\1/p')"
  if [[ -n "$DOCKER_VER" ]] && version_ge "$DOCKER_VER" "$MIN_DOCKER"; then
    record "tool:docker" pass "${DOCKER_VER} >= ${MIN_DOCKER}"
  else
    record "tool:docker" missing "docker ${DOCKER_VER:-unknown} < ${MIN_DOCKER}; upgrade Docker"
  fi
  if docker compose version --short >/dev/null 2>&1; then
    COMPOSE_VER="$(docker compose version --short 2>/dev/null)"
    if version_ge "$COMPOSE_VER" "$MIN_COMPOSE"; then
      record "tool:docker-compose" pass "${COMPOSE_VER} >= ${MIN_COMPOSE}"
    else
      record "tool:docker-compose" missing \
        "compose ${COMPOSE_VER} < ${MIN_COMPOSE}; the stack files need compose v2 profiles"
    fi
  else
    record "tool:docker-compose" missing \
      "docker compose v2 plugin absent; install docker-compose-plugin (stack-up.sh needs it)"
  fi
else
  record "tool:docker" missing "docker absent; scripts/stack-up.sh cannot run without it"
  record "tool:docker-compose" missing "docker absent, so the compose plugin cannot be checked"
fi

if command -v uv >/dev/null 2>&1; then
  UV_VER="$(uv --version 2>/dev/null | awk '{print $2}')"
  if [[ -n "$UV_VER" ]] && version_ge "$UV_VER" "$MIN_UV"; then
    record "tool:uv" pass "${UV_VER} >= ${MIN_UV}"
  else
    record "tool:uv" missing "uv ${UV_VER:-unknown} < ${MIN_UV}; see https://docs.astral.sh/uv/"
  fi
else
  record "tool:uv" missing "uv absent; it creates the venv and reads uv.lock (not installed here)"
fi

# The JS workspace does not exist yet: apps/web and packages/* hold a README only. node is
# therefore advisory, and a missing pnpm is not a prerequisite failure.
JS_MANIFESTS=()
for m in package.json pnpm-workspace.yaml apps/web/package.json packages/ui/package.json; do
  [[ -f "$m" ]] && JS_MANIFESTS+=("$m")
done

if [[ ${#JS_MANIFESTS[@]} -eq 0 ]]; then
  record "tool:js-workspace" skip \
    "no package.json or pnpm-workspace.yaml in the repo yet; node/pnpm not required"
  if command -v node >/dev/null 2>&1; then
    record "tool:node" skip "node $(node --version 2>/dev/null) present; unused until apps/web"
  fi
else
  record "tool:js-workspace" pass "manifests: ${JS_MANIFESTS[*]}"
  if command -v node >/dev/null 2>&1; then
    NODE_VER="$(node --version 2>/dev/null | sed 's/^v//')"
    if version_ge "$NODE_VER" "$MIN_NODE"; then
      record "tool:node" pass "${NODE_VER} >= ${MIN_NODE}"
    else
      record "tool:node" missing "node ${NODE_VER} < ${MIN_NODE}"
    fi
  else
    record "tool:node" missing "node absent but a JS workspace manifest exists"
  fi
  if command -v pnpm >/dev/null 2>&1; then
    record "tool:pnpm" pass "$(pnpm --version 2>/dev/null)"
  elif command -v npm >/dev/null 2>&1; then
    record "tool:pnpm" skip "pnpm absent; npm $(npm --version 2>/dev/null) present as a fallback"
  else
    record "tool:pnpm" missing "neither pnpm nor npm is installed"
  fi
fi

# --- 2. venv ----------------------------------------------------------------
log ""
log "python venv (${VENV_DIR})"

VENV_READY=false
if [[ "$DO_VENV" != true ]]; then
  record "venv" skip "skipped on request (--no-venv)"
  [[ -x "$VENV_PY" ]] && VENV_READY=true
elif [[ -x "$VENV_PY" ]]; then
  HAVE_PY="$("$VENV_PY" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null)"
  if [[ "$HAVE_PY" == "${PYTHON_SERIES}."* ]]; then
    record "venv" pass "exists with CPython ${HAVE_PY}"
    VENV_READY=true
  else
    # Deleting someone's venv is not this script's call: it may hold work in progress.
    record "venv" fail \
      "has CPython ${HAVE_PY}, expected ${PYTHON_SERIES}.x - remove .venv yourself, then re-run"
  fi
elif ! command -v uv >/dev/null 2>&1; then
  record "venv" missing "cannot create .venv: uv is absent"
else
  if run uv venv --python "$PYTHON_SERIES" "$VENV_DIR"; then
    if [[ "$DRY_RUN" == true ]]; then
      record "venv" skip "would create .venv with CPython ${PYTHON_SERIES}"
    else
      record "venv" pass "created with CPython ${PYTHON_SERIES}"
      VENV_READY=true
    fi
  else
    record "venv" fail "uv venv --python ${PYTHON_SERIES} failed"
  fi
fi

# --- 3. locked dependencies -------------------------------------------------
log ""
log "locked python dependencies"

mapfile -t PY_PACKAGES < <(find services -maxdepth 2 -name pyproject.toml -printf '%h\n' \
  2>/dev/null | sort)

if [[ "$DO_DEPS" != true ]]; then
  record "deps" skip "skipped on request (--no-deps)"
elif [[ ${#PY_PACKAGES[@]} -eq 0 ]]; then
  record "deps" missing "no services/*/pyproject.toml found - the repo is pre-code"
elif [[ "$VENV_READY" != true && "$DRY_RUN" != true ]]; then
  record "deps" missing "no usable ${VENV_PY}; fix the venv step first"
elif ! command -v uv >/dev/null 2>&1; then
  record "deps" missing "uv is absent; it is the only thing that reads uv.lock"
else
  # Alphabetical order happens to be dependency order here (shared before worker-agent). Each
  # package is exported and installed on its own invocation: separate distributions, separate
  # locks, and `pytest` must also be run one package at a time (shadowing conftest.py files).
  for pkg in "${PY_PACKAGES[@]}"; do
    name="$(basename "$pkg")"
    if [[ ! -f "${pkg}/uv.lock" ]]; then
      record "deps:${name}" missing "${pkg}/uv.lock absent; run 'uv lock' in ${pkg} and review it"
      continue
    fi
    req="${SCRATCH}/${name}.requirements.txt"
    # stdout -> the scratch file: uv also echoes the export, and the stack of a dependency
    # list belongs in a file, not in the run log.
    export_args=(export --directory "$pkg" --frozen --no-hashes --no-emit-project
      --format requirements-txt)
    # Only ask for an extra the package actually declares, or uv aborts.
    IFS=',' read -r -a wanted_extras <<< "$EXTRAS"
    for extra in "${wanted_extras[@]}"; do
      [[ -z "$extra" ]] && continue
      if grep -qE "^${extra} = \[" "${pkg}/pyproject.toml"; then
        export_args+=(--extra "$extra")
      fi
    done
    if ! uv "${export_args[@]}" > "$req"; then
      # --frozen means uv refuses to silently relock. A stale lock is a real failure.
      record "deps:${name}" fail \
        "uv export --frozen failed; uv.lock is stale or unusable - run 'uv lock' in ${pkg}"
      continue
    fi
    # awk, not grep -c: grep exits 1 on a zero count and that is not a failure here.
    locked="$(awk '/^[^#[:space:]-]/ {n++} END {print n + 0}' "$req")"
    if [[ "$DRY_RUN" == true ]]; then
      record "deps:${name}" skip \
        "would install ${locked} locked requirement(s) into .venv (extras: ${EXTRAS})"
      continue
    fi
    # --directory so a path requirement such as `../shared` resolves against the package,
    # and --python so the only environment touched is the project venv.
    if run uv pip install --directory "$pkg" --python "$VENV_PY" --requirement "$req"; then
      record "deps:${name}" pass "${locked} locked requirement(s) installed into .venv"
    else
      record "deps:${name}" fail "uv pip install into .venv failed for ${pkg}"
    fi
  done
fi

# --- 4. env files -----------------------------------------------------------
log ""
log "env files (infra/env)"

# A template line carrying a value. Reports KEY and line number only - never the value.
template_values() {
  local file="$1"
  awk -v ph="$ALLOWED_PLACEHOLDER" '
    /^[A-Z][A-Z0-9_]*=/ {
      key = substr($0, 1, index($0, "=") - 1)
      val = substr($0, index($0, "=") + 1)
      if (val != "" && val != ph) printf "%s(line %d) ", key, FNR
    }' "$file"
}

if [[ "$DO_ENV" != true ]]; then
  record "env" skip "skipped on request (--no-env)"
else
  mapfile -t TEMPLATES < <(find infra/env -maxdepth 1 -name '*.env.example' 2>/dev/null | sort)
  if [[ ${#TEMPLATES[@]} -eq 0 ]]; then
    record "env" missing "no infra/env/*.env.example found"
  fi
  for tpl in "${TEMPLATES[@]+"${TEMPLATES[@]}"}"; do
    unit="$(basename "$tpl" .env.example)"
    target="${tpl%.example}"
    if [[ -e "$target" ]]; then
      # Never read it, never diff it, never overwrite it: it holds operator values.
      record "env:${unit}" skip "${target} exists - left untouched (never overwritten)"
      continue
    fi
    offenders="$(template_values "$tpl")"
    if [[ -n "$offenders" ]]; then
      record "env:${unit}" fail \
        "${tpl} carries value(s) for ${offenders%% }- refusing to seed ${target}"
      continue
    fi
    if [[ "$DRY_RUN" == true ]]; then
      record "env:${unit}" skip "would copy ${tpl} -> ${target} (names only, mode 600)"
      continue
    fi
    if cp -- "$tpl" "$target" && chmod 600 "$target"; then
      record "env:${unit}" pass "created ${target} from the template (names only, mode 600)"
    else
      record "env:${unit}" fail "could not create ${target}"
    fi
  done
fi

# --- result -----------------------------------------------------------------
log ""
if [[ "$MISSING" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${MISSING} missing prerequisite(s), ${FAILURES} failure(s)."
  log "the machine is NOT bootstrapped. nothing was installed system-wide."
elif [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} failure(s). the machine is NOT bootstrapped."
elif [[ "$DRY_RUN" == true ]]; then
  log "${SCRIPT_NAME}: plan above is valid. nothing was changed (--dry-run)."
else
  log "${SCRIPT_NAME}: ready. values for infra/env/*.env come from the secret store, by hand."
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json

# A missing prerequisite outranks a failure: CI must not read "fix your code" when the
# toolchain never ran.
[[ "$MISSING" -gt 0 ]] && exit 2
[[ "$FAILURES" -gt 0 ]] && exit 1
exit 0
