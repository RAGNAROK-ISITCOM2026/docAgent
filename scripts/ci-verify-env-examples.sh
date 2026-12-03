#!/usr/bin/env bash
# Assert that every infra/env/*.env.example carries variable NAMES only.
# An example file is documentation, not configuration: a value in one is either
# a leaked secret or an invitation to ship a default credential. Read-only.
#
# This script reports a file, a line number and a KEY name. It never prints the
# text to the right of the '=' - doing so would defeat its own purpose.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
ENV_DIR="infra/env"

# The one literal placeholder the conventions allow on the right-hand side.
ALLOWED_PLACEHOLDER="CHANGE_ME_SEE_SECRET_STORE"

# Shapes that are a secret no matter what the surrounding key is called.
LEAK_PATTERNS=(
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'
  'AKIA[0-9A-Z]{16}'
  'ghp_[A-Za-z0-9]{20,}'
  'github_pat_[A-Za-z0-9_]{20,}'
  'gho_[A-Za-z0-9]{20,}'
  'sk-[A-Za-z0-9]{20,}'
  'xox[baprs]-[A-Za-z0-9-]{10,}'
  'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.'
  '://[^/[:space:]]+:[^/@[:space:]]+@'
)

usage() {
  cat <<'TXT'
ci-verify-env-examples.sh - assert env example files carry names only

Usage:
  scripts/ci-verify-env-examples.sh [options]

Options:
  --help            Show this help and exit 0. Touches nothing.
  --json            Emit a machine-readable result on stdout (progress goes to stderr).
  --env-dir DIR     Directory holding *.env.example (default: infra/env).
  --repo-root DIR   Repository root (default: the parent of scripts/).

Rules enforced per file
  1. Every setting line is exactly `KEY=` - a name and nothing after the '='.
     The single exception is `KEY=CHANGE_ME_SEE_SECRET_STORE`, allowed only where
     a literal placeholder is unavoidable.
  2. KEY is UPPER_SNAKE_CASE: ^[A-Z][A-Z0-9_]*$.
  3. Every setting line is preceded by a comment line explaining the variable.
  4. No duplicate KEY within a file.
  5. No secret-shaped text anywhere in the file (private key header, cloud access
     key id, provider token prefix, JWT, or a URL carrying credentials).
  6. The file is not empty and ends with a newline.

Exit codes
  0  every example file carries names only
  1  an assertion failed (a value, a bad key, a duplicate, or a secret shape)
  2  misuse, or no *.env.example exists yet (prerequisite missing)
  3  the environment is unavailable (python3 missing, needed for --json)

This script never prints a value, only a location and a KEY name.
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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --env-dir) [[ $# -ge 2 ]] || die_misuse "--env-dir needs a directory"; ENV_DIR="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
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

[[ -d "$ENV_DIR" ]] || die_misuse "${ENV_DIR} does not exist - env examples are a prerequisite, not optional"

mapfile -t EXAMPLES < <(find "$ENV_DIR" -type f -name '*.env.example' | sort)
if [[ ${#EXAMPLES[@]} -eq 0 ]]; then
  die_misuse "no *.env.example under ${ENV_DIR} - prerequisite missing"
fi

log "${SCRIPT_NAME}: checking ${#EXAMPLES[@]} example file(s) under ${ENV_DIR}"

for example in "${EXAMPLES[@]}"; do
  problems=()
  seen_keys=()
  lineno=0
  previous_was_comment=false
  setting_count=0

  if [[ ! -s "$example" ]]; then
    record "env-example[${example}]" fail "file is empty"
    continue
  fi

  while IFS= read -r line || [[ -n "$line" ]]; do
    lineno=$((lineno + 1))

    if [[ -z "${line//[[:space:]]/}" ]]; then
      previous_was_comment=false
      continue
    fi
    if [[ "$line" =~ ^[[:space:]]*# ]]; then
      previous_was_comment=true
      continue
    fi

    setting_count=$((setting_count + 1))

    if [[ "$line" != *"="* ]]; then
      problems+=("line ${lineno}: not a KEY= line")
      previous_was_comment=false
      continue
    fi

    key="${line%%=*}"
    rest="${line#*=}"

    if [[ ! "$key" =~ ^[A-Z][A-Z0-9_]*$ ]]; then
      problems+=("line ${lineno}: key is not UPPER_SNAKE_CASE")
    fi
    # The value is never echoed; only its presence is reported.
    if [[ -n "$rest" && "$rest" != "$ALLOWED_PLACEHOLDER" ]]; then
      problems+=("line ${lineno}: ${key} carries a value (expected '${key}=' and nothing after the '=')")
    fi
    if [[ "$previous_was_comment" != true ]]; then
      problems+=("line ${lineno}: ${key} has no explanatory comment above it or in its block")
    fi
    for seen in "${seen_keys[@]+"${seen_keys[@]}"}"; do
      if [[ "$seen" == "$key" ]]; then
        problems+=("line ${lineno}: ${key} is a duplicate")
        break
      fi
    done
    seen_keys+=("$key")
    # Deliberately NOT reset here: one comment documents the contiguous block of
    # keys beneath it, so related settings that share an explanation
    # (S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY) need it written once. A blank line
    # closes the block, so a key dropped in afterwards is still reported.
  done < "$example"

  if [[ "$setting_count" -eq 0 ]]; then
    problems+=("file declares no variable")
  fi

  if [[ -n "$(tail -c 1 "$example")" ]]; then
    problems+=("file does not end with a newline")
  fi

  for pattern in "${LEAK_PATTERNS[@]}"; do
    # Count only: the matching text is never written to the output.
    if grep -Eq -- "$pattern" "$example"; then
      hits="$(grep -Ec -- "$pattern" "$example" || true)"
      problems+=("${hits} line(s) match a secret shape (the match is withheld on purpose)")
    fi
  done

  if [[ ${#problems[@]} -eq 0 ]]; then
    record "env-example[${example}]" pass "${setting_count} name(s), no value"
  else
    record "env-example[${example}]" fail "${problems[*]}"
  fi
done

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} example file(s) violate the names-only rule"
  exit 1
fi
log "${SCRIPT_NAME}: every example file carries names only"
exit 0
