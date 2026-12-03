#!/usr/bin/env bash
# Generate the TypeScript types and Pydantic models from packages/contracts.
# Default mode WRITES under packages/contracts/generated/. --check writes nothing.
#
# packages/contracts is the single source of truth: the schema changes first, the generated
# artefacts follow, and CI fails on any difference. Nothing under generated/ is ever edited
# by hand, so this script is the only thing allowed to produce it.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
CONTRACTS_DIR="packages/contracts"
JSON_OUTPUT=false
CHECK_ONLY=false
GEN_TIMEOUT="${CONTRACTS_GEN_TIMEOUT_SECONDS:-300}"

BANNER_LINE_1="Generated from packages/contracts by scripts/contracts-generate.sh."
BANNER_LINE_2="DO NOT EDIT. Change the schema, then regenerate."

usage() {
  cat <<'TXT'
contracts-generate.sh - generate TypeScript types and Pydantic models from the contracts

Usage:
  scripts/contracts-generate.sh [options]          # writes packages/contracts/generated/
  scripts/contracts-generate.sh --check            # drift gate; writes nothing

Options:
  --help              Show this help and exit 0. Touches nothing.
  --check             Regenerate into a temporary directory and compare with what is
                      committed. Any difference exits 1. Nothing is written.
  --json              Emit a machine-readable result on stdout (progress to stderr).
  --contracts-dir D   Contracts package (default: packages/contracts).
  --repo-root DIR     Repository root (default: the parent of scripts/).

Inputs (all required; a missing one is a prerequisite, not an empty success)
  packages/contracts/VERSION
  packages/contracts/openapi/api-v1.yaml
  packages/contracts/schemas/**/*.json
  packages/contracts/queues/*.json          (when the directory exists)

Outputs
  packages/contracts/generated/ts/           TypeScript, consumed by apps/web and the BFF
  packages/contracts/generated/python/       Pydantic v2 models, consumed by the services

Generators, by name. This script never installs anything and never fetches a generator
over the network at generation time - an unpinned fetch would make the output
irreproducible, which is exactly what the drift gate exists to detect.
  node_modules/.bin/openapi-typescript       bun add -D openapi-typescript
  node_modules/.bin/json2ts                  bun add -D json-schema-to-typescript
  .venv/bin/datamodel-codegen                .venv/bin/pip install datamodel-code-generator

Both invocations are supported by CI: the bare form writes and the workflow then runs
'git diff --exit-code', while --check proves the same property without touching the tree.

Exit codes
  0  generation succeeded (or --check found no drift)
  1  --check found drift, or a generator produced no output
  2  misuse, or a prerequisite is missing: no OpenAPI document, no schema, no VERSION, or a
     generator is not installed (named above)
  3  not used: generation is offline and contacts no service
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

SCRATCH=""
# Scratch is a mktemp -d path and nothing else; the delete is scoped to it by -mindepth and
# runs on every exit path, including a failure.
cleanup() {
  if [[ -n "$SCRATCH" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete 2>/dev/null || true
    rmdir "$SCRATCH" 2>/dev/null || true
  fi
  return 0
}
trap cleanup EXIT

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --check) CHECK_ONLY=true; shift ;;
    --json) JSON_OUTPUT=true; shift ;;
    --contracts-dir)
      [[ $# -ge 2 ]] || die_misuse "--contracts-dir needs a directory"
      CONTRACTS_DIR="$2"; shift 2 ;;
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

if [[ "$JSON_OUTPUT" == true ]]; then
  command -v python3 >/dev/null 2>&1 || die_env "python3 is required for --json"
fi
command -v timeout >/dev/null 2>&1 || die_env "coreutils 'timeout' is required to bound the
 generators"
command -v diff >/dev/null 2>&1 || die_env "'diff' is required to compare generated output"

# ------------------------------------------------------------------ inputs
[[ -d "$CONTRACTS_DIR" ]] || die_misuse "${CONTRACTS_DIR} does not exist"
VERSION_FILE="${CONTRACTS_DIR}/VERSION"
OPENAPI_DOC="${CONTRACTS_DIR}/openapi/api-v1.yaml"
SCHEMAS_DIR="${CONTRACTS_DIR}/schemas"
QUEUES_DIR="${CONTRACTS_DIR}/queues"
GENERATED_DIR="${CONTRACTS_DIR}/generated"

missing=()
[[ -f "$VERSION_FILE" ]] || missing+=("${VERSION_FILE}")
[[ -f "$OPENAPI_DOC" ]] || missing+=("${OPENAPI_DOC}")
[[ -d "$SCHEMAS_DIR" ]] || missing+=("${SCHEMAS_DIR}/")
if [[ ${#missing[@]} -gt 0 ]]; then
  log "error: the contracts package is not written yet; missing: ${missing[*]}"
  log "Contracts come first: write the OpenAPI document and the JSON Schemas, create"
  log "VERSION (start at 0.1.0), then generate. There is nothing to generate from, which"
  log "is a missing prerequisite (2) - generating an empty tree would let the drift gate"
  log "pass over a contract nobody wrote."
  exit 2
fi

mapfile -t SCHEMA_FILES < <(find "$SCHEMAS_DIR" -type f -name '*.json' | sort)
if [[ ${#SCHEMA_FILES[@]} -eq 0 ]]; then
  die_misuse "no *.json under ${SCHEMAS_DIR} - nothing to generate from"
fi

# ------------------------------------------------------------------ generators
OPENAPI_TS="node_modules/.bin/openapi-typescript"
JSON2TS="node_modules/.bin/json2ts"
DATAMODEL_CODEGEN=".venv/bin/datamodel-codegen"

absent=()
[[ -x "$OPENAPI_TS" ]] || absent+=("openapi-typescript (bun add -D openapi-typescript)")
[[ -x "$JSON2TS" ]] \
  || absent+=("json-schema-to-typescript (bun add -D json-schema-to-typescript)")
if [[ ! -x "$DATAMODEL_CODEGEN" ]]; then
  if command -v datamodel-codegen >/dev/null 2>&1; then
    DATAMODEL_CODEGEN="$(command -v datamodel-codegen)"
  else
    absent+=("datamodel-code-generator (.venv/bin/pip install datamodel-code-generator)")
  fi
fi
if [[ ${#absent[@]} -gt 0 ]]; then
  log "error: ${#absent[@]} generator(s) are not installed:"
  for item in "${absent[@]}"; do
    log "  - ${item}"
  done
  log "This script installs nothing and never fetches a generator over the network at"
  log "generation time: an unpinned fetch would make the output irreproducible. Install"
  log "them from the lockfile, then re-run."
  exit 2
fi

log "${SCRIPT_NAME}: ${#SCHEMA_FILES[@]} schema file(s), contract version $(cat "$VERSION_FILE")"

SCRATCH="$(mktemp -d)"
STAGE="${SCRATCH}/generated"
mkdir -p "${STAGE}/ts" "${STAGE}/python"

# Prepends the DO-NOT-EDIT banner. Deterministic on purpose: no timestamp, no host, no
# version - anything variable would make every run look like drift.
banner_file() {
  if [[ $# -lt 2 || -z "${1:-}" || ! -f "${1:-}" ]]; then
    # A generation step failed and produced no file. That is already recorded as a failure;
    # crashing here would hide which step actually broke.
    return 0
  fi
  # Separate statements: bash expands every word of a `local` before the builtin runs, so
  # referencing ${file} in the same statement that declares it is unbound under `set -u`.
  local file="$1"
  local comment="$2"
  local tmp="${file}.banner"
  {
    printf '%s %s\n' "$comment" "$BANNER_LINE_1"
    printf '%s %s\n' "$comment" "$BANNER_LINE_2"
    cat "$file"
  } > "$tmp"
  mv "$tmp" "$file"
}

run_generator() {
  local id="$1"
  shift
  local output
  if ! output="$(timeout "$GEN_TIMEOUT" "$@" 2>&1)"; then
    record "generate[${id}]" fail "generator exited non-zero: ${output}"
    return 1
  fi
  record "generate[${id}]" pass "produced output"
  return 0
}

gen_failed=false

run_generator "ts/api-v1" "$OPENAPI_TS" "$OPENAPI_DOC" \
  --output "${STAGE}/ts/api-v1.d.ts" || gen_failed=true

mkdir -p "${STAGE}/ts/schemas"
# One run per directory, each with its own --cwd. json2ts resolves every $ref against a single
# --cwd, so a recursive glob spanning subdirectories resolves refs from schemas/agents/ one
# level too high (../common/identity.json became contracts/common/identity.json and failed).
while IFS= read -r schema_dir; do
  rel="${schema_dir#"${SCHEMAS_DIR}"}"; rel="${rel#/}"
  out="${STAGE}/ts/schemas${rel:+/$rel}"
  mkdir -p "$out"
  label="ts/schemas${rel:+/$rel}"
  run_generator "$label" "$JSON2TS" --input "${schema_dir}/*.json" \
    --output "$out" --cwd "$schema_dir" || gen_failed=true
done < <(find "$SCHEMAS_DIR" -type d | sort)

run_generator "python/api_v1" "$DATAMODEL_CODEGEN" \
  --input "$OPENAPI_DOC" --input-file-type openapi \
  --output "${STAGE}/python/api_v1.py" \
  --output-model-type pydantic_v2.BaseModel --disable-timestamp \
  --use-double-quotes --target-python-version 3.12 || gen_failed=true

run_generator "python/schemas" "$DATAMODEL_CODEGEN" \
  --input "$SCHEMAS_DIR" --input-file-type jsonschema \
  --output "${STAGE}/python/schemas" \
  --output-model-type pydantic_v2.BaseModel --disable-timestamp \
  --use-double-quotes --target-python-version 3.12 || gen_failed=true

if [[ -d "$QUEUES_DIR" ]]; then
  mkdir -p "${STAGE}/ts/queues"
  run_generator "ts/queues" "$JSON2TS" --input "${QUEUES_DIR}/*.json" \
    --output "${STAGE}/ts/queues" --cwd "$QUEUES_DIR" || gen_failed=true
  run_generator "python/queues" "$DATAMODEL_CODEGEN" \
    --input "$QUEUES_DIR" --input-file-type jsonschema \
    --output "${STAGE}/python/queues" \
    --output-model-type pydantic_v2.BaseModel --disable-timestamp \
    --use-double-quotes --target-python-version 3.12 || gen_failed=true
else
  record "generate[queues]" skip "${QUEUES_DIR}/ does not exist yet"
fi

# datamodel-codegen writes an __init__.py for every directory of models it produces, but never
# for the package root, because api_v1.py is generated as a single file. Without this marker
# `docagent_contracts` is not an importable package at all, so pyproject's package-dir mapping
# resolves to nothing and a service cannot import a generated model. It is emitted here rather
# than committed by hand because the write step below unlinks any file under generated/ that
# the stage does not contain.
if [[ -d "${STAGE}/python" ]]; then
  printf '"""Generated Pydantic models for the DocAgent contracts."""\n' \
    > "${STAGE}/python/__init__.py"
  record "generate[python/__init__]" pass "package root marker emitted"
fi

mapfile -t STAGED_FILES < <(cd "$STAGE" && find . -type f | sed 's|^\./||' | sort)
if [[ ${#STAGED_FILES[@]} -eq 0 ]]; then
  record "generate.output" fail "the generators produced no file"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: nothing was generated"
  exit 1
fi
record "generate.output" pass "${#STAGED_FILES[@]} file(s) staged"

for relative in "${STAGED_FILES[@]}"; do
  case "$relative" in
    *.ts|*.d.ts) banner_file "${STAGE}/${relative}" "//" ;;
    *.py) banner_file "${STAGE}/${relative}" "#" ;;
  esac
done

if [[ "$gen_failed" == true ]]; then
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: a generator failed; nothing was written"
  exit 1
fi

# ------------------------------------------------------------------ drift gate / write
if [[ "$CHECK_ONLY" == true ]]; then
  if [[ ! -d "$GENERATED_DIR" ]]; then
    die_misuse "${GENERATED_DIR}/ does not exist: run '${SCRIPT_NAME}' once and commit the
 result. --check compares, it never writes."
  fi
  # Byte-compiled artefacts are not generated output. Importing a generated module once - a
  # single test run is enough - creates __pycache__ under generated/, and an unfiltered compare
  # then reports drift for each such directory. That is why this gate never protected the
  # Python side: it failed for a reason unrelated to the contracts.
  mapfile -t DRIFTED < <(diff -rq \
      --exclude='__pycache__' --exclude='*.pyc' --exclude='.mypy_cache' \
      "$GENERATED_DIR" "$STAGE" 2>&1 \
    | sed "s|${GENERATED_DIR}/||g; s|${STAGE}/||g" | sort)
  if [[ ${#DRIFTED[@]} -eq 0 ]]; then
    record "drift" pass "generated artefacts match the contracts"
  else
    # File names and the nature of the difference only; no content is reproduced.
    record "drift" fail "${#DRIFTED[@]} difference(s): ${DRIFTED[*]}"
  fi
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -gt 0 ]]; then
    log "${SCRIPT_NAME}: generated types drifted from packages/contracts - run"
    log "'${SCRIPT_NAME}' and commit the result. Nothing was written by --check."
    exit 1
  fi
  log "${SCRIPT_NAME}: no drift; nothing was written"
  exit 0
fi

mkdir -p "$GENERATED_DIR"
for relative in "${STAGED_FILES[@]}"; do
  mkdir -p "$(dirname "${GENERATED_DIR}/${relative}")"
  cp -- "${STAGE}/${relative}" "${GENERATED_DIR}/${relative}"
done
record "write" pass "${#STAGED_FILES[@]} file(s) written under ${GENERATED_DIR}"

# A schema that was deleted must not leave a generated artefact behind: a stale file is
# drift. Each one is unlinked individually, by name - never a recursive delete.
stale_count=0
while IFS= read -r relative; do
  if [[ ! -f "${STAGE}/${relative}" ]]; then
    unlink "${GENERATED_DIR}/${relative}"
    log "  removed stale ${relative}"
    stale_count=$((stale_count + 1))
  fi
done < <(cd "$GENERATED_DIR" && find . -type f | sed 's|^\./||' | sort)
record "stale" pass "${stale_count} stale artefact(s) removed"

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} step(s) failed"
  exit 1
fi
log "${SCRIPT_NAME}: generated artefacts are up to date under ${GENERATED_DIR}"
exit 0
