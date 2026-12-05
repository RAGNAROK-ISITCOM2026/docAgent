#!/usr/bin/env bash
# Assert the container and workflow hardening baseline. Read-only: this script
# inspects files and renders compose, it never starts, stops or changes
# anything. It is the executable form of infra/docker/README.md section 5 and
# the shared deployment conventions.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
RENDER_ONLY=false
SYNTH_ENV=false
REQUIRE_RENDERED=false

# A placeholder pin is an unresolved TODO, never a passing control.
ZERO_SHA40="0000000000000000000000000000000000000000"
ZERO_SHA256="sha256:0000000000000000000000000000000000000000000000000000000000000000"

# Compose overlays required by infra/compose/README.md section 2. All must
# render; a missing one is a missing prerequisite, not a skipped check.
REQUIRED_COMPOSE_FILES=(
  compose.yaml
  compose.dev.yaml
  compose.prod.yaml
  compose.observability.yaml
  compose.qdrant.yaml
  compose.github-docs.yaml
  compose.obs-external.yaml
  compose.it.yaml
)

usage() {
  cat <<'TXT'
ci-verify-hardening.sh - assert the container and workflow hardening baseline

Usage:
  scripts/ci-verify-hardening.sh [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --json                 Emit a machine-readable result on stdout (progress goes to stderr).
  --render-only          Only validate that every compose overlay renders, so the
                         "docker compose config" gate can report as its own check.
  --synth-env            Build a throwaway env file from the KEY names in
                         infra/env/*.env.example so interpolation resolves. Values are
                         inert placeholders; no real env file is read and no secret is
                         written.
  --require-rendered     Treat an unavailable docker compose as exit 3 instead of
                         degrading to source-text assertions. CI always passes this.
  --repo-root DIR        Repository root (default: the parent of scripts/).

What is asserted
  Dockerfiles   every FROM pinned name:tag@sha256 and listed in infra/docker/pins.lock;
                final USER numeric and non-root
  Compose       only edge-auth publishes a port (443, and 80 for redirect); no Docker
                socket; no privileged / host pid / host network / host ipc / host userns;
                no sensitive host bind mount; in the prod overlay every service carries
                read_only, cap_drop ALL, no-new-privileges and explicit memory, CPU and
                PID limits, and every image is digest-pinned
  Workflows     no pull_request_target; every third-party action pinned to a 40-hex
                commit SHA; no unresolved placeholder pin; top-level permissions
                declared; every actions/checkout sets persist-credentials: false
  Env examples  delegated to scripts/ci-verify-env-examples.sh

Exit codes
  0  all assertions passed
  1  an assertion failed (a hardening gate was violated)
  2  misuse, or a prerequisite is missing (no Dockerfile, no compose overlay, no env example)
  3  the environment is unavailable (docker compose or python3 missing with --require-rendered)

Documented exceptions
  A service without read_only, or any cap_add, passes only if infra/docker/hardening.md
  carries the matching line:
    read_only-exception: <service> - <reason>
    cap_add-exception: <service> <CAP> - <reason>
  An absolute bind mount passes only when it is read-only and its source is under
  /var/lib/docagent, /etc/docagent, /etc/letsencrypt or /etc/ssl/certs.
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

finish() {
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  if [[ "$FAILURES" -gt 0 ]]; then
    log "${SCRIPT_NAME}: ${FAILURES} hardening assertion(s) failed"
    exit 1
  fi
  log "${SCRIPT_NAME}: all hardening assertions passed"
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --render-only) RENDER_ONLY=true; shift ;;
    --synth-env) SYNTH_ENV=true; shift ;;
    --require-rendered) REQUIRE_RENDERED=true; shift ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

command -v python3 >/dev/null 2>&1 || die_env "python3 is required"

SCRATCH="$(mktemp -d)"
# Env files materialised by --synth-env, removed on exit however we exit, so a
# failed run never leaves a file named like a real secret in the working tree.
SYNTH_ENV_FILES=()
cleanup() {
  local f
  for f in ${SYNTH_ENV_FILES+"${SYNTH_ENV_FILES[@]}"}; do
    [[ -f "$f" ]] && rm -f -- "$f"
  done
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

[[ -d infra/docker ]] || die_misuse "infra/docker is missing - nothing to assert"
[[ -d infra/compose ]] || die_misuse "infra/compose is missing - nothing to assert"

mapfile -t DOCKERFILES < <(find infra/docker -type f -name '*.Dockerfile' | sort)
if [[ ${#DOCKERFILES[@]} -eq 0 ]]; then
  die_misuse "no *.Dockerfile under infra/docker - prerequisite missing"
fi

MISSING_COMPOSE=()
for candidate in "${REQUIRED_COMPOSE_FILES[@]}"; do
  [[ -f "infra/compose/${candidate}" ]] || MISSING_COMPOSE+=("$candidate")
done
if [[ ${#MISSING_COMPOSE[@]} -gt 0 ]]; then
  die_misuse "missing compose overlay(s) required by infra/compose/README.md: ${MISSING_COMPOSE[*]}"
fi

ENV_FILE=""
synthesize_env() {
  local examples key lower unit example
  mapfile -t examples < <(find infra/env -type f -name '*.env.example' 2>/dev/null | sort)
  if [[ ${#examples[@]} -eq 0 ]]; then
    die_misuse "no infra/env/*.env.example found - compose interpolation cannot be resolved"
  fi
  ENV_FILE="${SCRATCH}/ci.env"
  : > "$ENV_FILE"
  for example in "${examples[@]}"; do
    while IFS= read -r key; do
      [[ -n "$key" ]] && printf '%s=ci-placeholder\n' "$key" >> "$ENV_FILE"
    done < <(sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*$/\1/p' "$example")
  done
  # The prod overlay reads the deployed digest set by these names; the contract
  # is documented in .github/README.md and honoured by scripts/deploy-stack.sh.
  for unit in WEB API WORKER_OCR WORKER_AGENT EDGE_AUTH; do
    lower="$(printf '%s' "$unit" | tr '[:upper:]_' '[:lower:]-')"
    printf 'IMAGE_%s=ghcr.io/example/docagent-%s@%s\n' "$unit" "$lower" "$ZERO_SHA256" >> "$ENV_FILE"
  done
  printf 'COMPOSE_PROJECT_NAME=docagent\n' >> "$ENV_FILE"

  # Images declared with the fail-closed ${VAR:?} form (tinyauth, versitygw) are
  # pinned in infra/docker/pins.lock, not in infra/env - the two sources never
  # meet, so seeding only from env examples leaves the render unresolvable and
  # silently skips every compose assertion. Resolve them from pins.lock so the
  # structural controls still run; an unresolved pin is caught separately by the
  # placeholder check, and deploy-stack.sh still refuses a placeholder digest.
  local required_var hint pin
  while IFS= read -r required_var; do
    grep -q "^${required_var}=" "$ENV_FILE" && continue
    pin=""
    if [[ "$required_var" == *_IMAGE ]]; then
      hint="$(printf '%s' "${required_var%_IMAGE}" | tr '[:upper:]_' '[:lower:]-')"
      pin="$(grep -vE '^[[:space:]]*(#|$)' "${REPO_ROOT}/infra/docker/pins.lock" 2>/dev/null \
             | grep -m1 -i -- "$hint" || true)"
    fi
    if [[ -z "$pin" ]]; then
      case "$required_var" in
        # A digest variable must look like a digest or compose-images-digest-pinned
        # fails on the placeholder rather than on a genuinely unpinned image.
        *IMAGE_DIGEST|*_DIGEST) pin="$ZERO_SHA256" ;;
        GHCR_OWNER|*_OWNER)     pin="example-owner" ;;
        # The per-commit tag of the locally built set. It must be a VALID tag, or the
        # render fails on an unparseable reference instead of on a hardening control.
        GIT_SHA)                pin="ci-verify-synthetic" ;;
        # The edge config mount path is apps/edge-auth/$EDGE_PROXY, so a placeholder
        # here renders a mount that does not exist.
        EDGE_PROXY)             pin="caddy" ;;
        *_IMAGE)
          pin="ghcr.io/example-owner/$(printf '%s' "${required_var%_IMAGE}" \
               | tr '[:upper:]_' '[:lower:]-')@${ZERO_SHA256}" ;;
        *)                      pin="docagent-synth-placeholder:unpinned" ;;
      esac
    fi
    printf '%s=%s\n' "$required_var" "$pin" >> "$ENV_FILE"
  done < <(grep -rhoE '\$\{[A-Z][A-Z0-9_]*:\?' "${REPO_ROOT}"/infra/compose/*.yaml 2>/dev/null \
           | sed -E 's/^\$\{([A-Z][A-Z0-9_]*):\?$/\1/' | sort -u)

  sort -u -o "$ENV_FILE" "$ENV_FILE"

  # Compose resolves env_file: ["../env/<unit>.env"] from disk, and those files are
  # deliberately absent from the repository (they hold real values and are
  # gitignored). Without them the render fails and every compose control below is
  # skipped rather than checked, so materialise inert copies for the render and
  # delete them in cleanup. Never copy a real env file: only KEY names are read.
  local declared target
  while IFS= read -r declared; do
    target="${REPO_ROOT}/infra/env/${declared}"
    [[ -f "$target" ]] && continue
    if [[ -f "${target}.example" ]]; then
      sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*$/\1=ci-placeholder/p' "${target}.example" > "$target"
    else
      : > "$target"
    fi
    SYNTH_ENV_FILES+=("$target")
  done < <(grep -rhoE '\.\./env/[a-z0-9-]+\.env' "${REPO_ROOT}"/infra/compose/*.yaml 2>/dev/null \
           | sed -E 's#^\.\./env/##' | sort -u)
}
[[ "$SYNTH_ENV" == true ]] && synthesize_env

COMPOSE_AVAILABLE=false
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  COMPOSE_AVAILABLE=true
fi
if [[ "$COMPOSE_AVAILABLE" == false && "$REQUIRE_RENDERED" == true ]]; then
  die_env "docker compose is unavailable and --require-rendered was given"
fi

compose_render() {
  local out="$1" profile="$2"
  shift 2
  local args=(compose --project-name docagent)
  [[ -n "$ENV_FILE" ]] && args+=(--env-file "$ENV_FILE")
  local file
  for file in "$@"; do args+=(--file "infra/compose/${file}"); done
  [[ -n "$profile" ]] && args+=(--profile "$profile")
  args+=(config --format json)
  docker "${args[@]}" > "$out" 2> "${out}.err"
}

render_all() {
  local combos=(
    "base::compose.yaml"
    "dev::compose.yaml compose.dev.yaml"
    # The Alloy collector is on-VPS *always* (infra/compose/README.md section 2), so
    # every production render includes the observability overlay. compose.prod.yaml
    # comes last so its required pins and hardening win the merge. Rendering prod
    # without observability is not a supported combination: it yields an alloy
    # service with an image and nothing else.
    "prod::compose.yaml compose.observability.yaml compose.prod.yaml"
    "prod_qdrant:qdrant:compose.yaml compose.observability.yaml compose.prod.yaml compose.qdrant.yaml"
    "prod_github_docs:github-docs:compose.yaml compose.observability.yaml compose.prod.yaml compose.github-docs.yaml"
    "prod_obs_external:obs-external:compose.yaml compose.observability.yaml compose.prod.yaml compose.obs-external.yaml"
    # The integration overlay runs as its own ephemeral project. It is asserted here so the
    # hardening controls it inherits cannot quietly regress - an overlay nobody renders is an
    # overlay nobody checks.
    "it::compose.yaml compose.it.yaml"
  )
  local combo label profile files out
  for combo in "${combos[@]}"; do
    label="${combo%%:*}"
    profile="$(printf '%s' "$combo" | cut -d: -f2)"
    files="${combo#*:*:}"
    out="${SCRATCH}/render-${label}.json"
    # shellcheck disable=SC2086  # files is a deliberate word list of overlay names
    if compose_render "$out" "$profile" $files; then
      record "compose-renders[${label}]" pass "rendered"
    else
      record "compose-renders[${label}]" fail "$(head -c 400 "${out}.err" | tr '\n' ' ')"
      : > "$out"
    fi
  done
}

log "${SCRIPT_NAME}: repo=${REPO_ROOT} render_only=${RENDER_ONLY} rendered=${COMPOSE_AVAILABLE}"

if [[ "$COMPOSE_AVAILABLE" == true ]]; then
  render_all
else
  record "compose-renders" warn "docker compose unavailable - rendered assertions skipped"
fi

if [[ "$RENDER_ONLY" == true ]]; then
  finish
fi

PINS_FILE=infra/docker/pins.lock
[[ -f "$PINS_FILE" ]] || die_misuse "${PINS_FILE} is missing - base image digests are not recorded"

from_refs() {
  grep -Ei '^[[:space:]]*FROM[[:space:]]' "$1" | awk '{print $2}'
}

BAD=()
for df in "${DOCKERFILES[@]}"; do
  while IFS= read -r ref; do
    [[ -z "$ref" || "$ref" == "scratch" ]] && continue
    # A bare word with no registry and no tag is an earlier build stage.
    [[ "$ref" != *"/"* && "$ref" != *":"* ]] && continue
    [[ "$ref" == *'$'* ]] && continue
    [[ "$ref" == *"@sha256:"* ]] || BAD+=("${df}: FROM ${ref} is not digest-pinned")
    [[ "$ref" == *":latest"* ]] && BAD+=("${df}: FROM ${ref} uses :latest")
  done < <(from_refs "$df")
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record dockerfile-from-pinned pass "every FROM is name:tag@sha256"
else
  record dockerfile-from-pinned fail "${BAD[*]}"
fi

BAD=()
for df in "${DOCKERFILES[@]}"; do
  while IFS= read -r ref; do
    [[ "$ref" == *"@sha256:"* ]] || continue
    grep -Fq -- "$ref" "$PINS_FILE" || BAD+=("${df}: FROM ${ref} is absent from ${PINS_FILE}")
  done < <(from_refs "$df")
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record dockerfile-from-in-pins pass "every base reference appears in pins.lock"
else
  record dockerfile-from-in-pins fail "${BAD[*]}"
fi

BAD=()
EXEMPT=()
for df in "${DOCKERFILES[@]}"; do
  # infra/docker/base/* are build substrates consumed by FROM, never run as a
  # container. Forcing a non-root USER there would break the derived build stages
  # that must install packages as root, so they are exempt - and the exemption is
  # reported, not hidden, so it cannot quietly grow to cover a real image.
  if [[ "$df" == */base/* ]]; then
    EXEMPT+=("$(basename "$df")")
    continue
  fi
  # grep exits 1 when a Dockerfile has no USER line at all. Under `set -e` with
  # pipefail that aborted the whole gate before this check could report, so the
  # remaining controls never ran. Tolerate the non-match and let the -z branch
  # below do its job: a missing USER is a finding, not a crash.
  last_user="$(grep -Ei '^[[:space:]]*USER[[:space:]]' "$df" 2>/dev/null | tail -n 1 | awk '{print $2}' || true)"
  if [[ -z "$last_user" ]]; then
    BAD+=("${df}: no USER instruction")
  elif [[ "$last_user" == "root" || "$last_user" == "0" || "$last_user" == 0:* ]]; then
    BAD+=("${df}: final USER is root")
  elif [[ ! "$last_user" =~ ^[0-9]+(:[0-9]+)?$ ]]; then
    BAD+=("${df}: final USER '${last_user}' is not a numeric uid[:gid]")
  fi
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record dockerfile-nonroot pass \
    "every unit image ends on a numeric non-root USER (base substrates exempt: ${EXEMPT[*]:-none})"
else
  record dockerfile-nonroot fail "${BAD[*]}"
fi

# These three controls scan source text, so they must look at the files that can
# actually carry the defect and ignore commented-out lines. Scanning whole trees
# made them fire on their own documentation (hardening.md describing the control,
# a hadolint rule comment naming DL3007) - a gate that cries wolf over its own
# docs teaches people to ignore it. drop_comment_matches removes any hit whose
# source line is a comment; the executable, enforced files are the ones scanned.
SCAN_FILES=()
mapfile -t SCAN_FILES < <(
  find infra/compose -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \) 2>/dev/null
  find infra/docker -type f -name '*.Dockerfile' 2>/dev/null
  find .github/workflows .github/actions -type f \( -name '*.yml' -o -name '*.yaml' \) 2>/dev/null
)
drop_comment_matches() { grep -vE '^[^:]+:[0-9]+:[[:space:]]*#' || true; }

if [[ ${#SCAN_FILES[@]} -eq 0 ]]; then
  die_misuse "no compose, Dockerfile or workflow file found to scan - prerequisite missing"
fi

HITS="$({ grep -In -e 'docker\.sock' "${SCAN_FILES[@]}" 2>/dev/null || true; } | drop_comment_matches)"
if [[ -z "$HITS" ]]; then
  record no-docker-socket pass "no Docker socket reference in any compose, Dockerfile or workflow"
else
  record no-docker-socket fail "$(printf '%s' "$HITS" | tr '\n' ' ')"
fi

HITS="$({ grep -In -E ':latest([[:space:]"'\''#]|$)' "${SCAN_FILES[@]}" 2>/dev/null || true; } | drop_comment_matches)"
if [[ -z "$HITS" ]]; then
  record no-latest-tag pass "no :latest reference in any compose, Dockerfile or workflow"
else
  record no-latest-tag fail "$(printf '%s' "$HITS" | tr '\n' ' ')"
fi

HITS="$(grep -RIn --exclude-dir=.git -E '^[[:space:]]*(privileged:[[:space:]]*true|pid:[[:space:]]*.?host|network_mode:[[:space:]]*.?host|ipc:[[:space:]]*.?host|userns_mode:[[:space:]]*.?host)' infra 2>/dev/null || true)"
if [[ -z "$HITS" ]]; then
  record no-privileged-or-host-namespace pass "no privileged container and no host namespace"
else
  record no-privileged-or-host-namespace fail "$(printf '%s' "$HITS" | tr '\n' ' ')"
fi

mapfile -t WORKFLOWS < <(find .github/workflows -type f \( -name '*.yml' -o -name '*.yaml' \) 2>/dev/null | sort)
mapfile -t ACTION_FILES < <(find .github/actions -type f \( -name 'action.yml' -o -name 'action.yaml' \) 2>/dev/null | sort)
[[ ${#WORKFLOWS[@]} -gt 0 ]] || die_misuse "no workflow under .github/workflows - prerequisite missing"

# Match the TRIGGER only: a `pull_request_target:` key or an `- pull_request_target`
# list item under `on:`. The workflows mention the string in defensive case arms
# that REJECT the event (`pull_request|pull_request_target)`), and flagging the
# defence as the vulnerability is exactly backwards.
HITS="$({ grep -In -E '(^|[[:space:]])pull_request_target[[:space:]]*:|^[[:space:]]*-[[:space:]]*pull_request_target[[:space:]]*$' \
  "${WORKFLOWS[@]}" ${ACTION_FILES[@]+"${ACTION_FILES[@]}"} 2>/dev/null || true; } | drop_comment_matches)"
if [[ -z "$HITS" ]]; then
  record no-pull-request-target pass "no workflow is triggered by pull_request_target"
else
  record no-pull-request-target fail "$(printf '%s' "$HITS" | tr '\n' ' ')"
fi

BAD=()
for wf in "${WORKFLOWS[@]+"${WORKFLOWS[@]}"}" "${ACTION_FILES[@]+"${ACTION_FILES[@]}"}"; do
  while IFS= read -r ref; do
    [[ -z "$ref" || "$ref" == ./* ]] && continue
    if [[ "$ref" != *"@"* ]]; then
      BAD+=("${wf}: uses '${ref}' carries no ref")
      continue
    fi
    sha="${ref##*@}"
    [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || BAD+=("${wf}: uses '${ref}' is not pinned to a 40-hex commit SHA")
  done < <(grep -Eh '^[[:space:]]*-?[[:space:]]*uses:[[:space:]]*' "$wf" | sed -E 's/.*uses:[[:space:]]*//; s/[[:space:]]*#.*$//; s/["'\'']//g')
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record workflow-actions-sha-pinned pass "every third-party action is pinned to a commit SHA"
else
  record workflow-actions-sha-pinned fail "${BAD[*]}"
fi

# An unresolved placeholder must never read as a real pin, so this fails
# rather than warns. See .github/README.md "pre-first-run blocking tasks".
# Exclude the self-check in security.yml that COMPARES against the zero digest: that line is
# the detector, not a pin, and counting it would make the control flag itself forever.
# The OCR model digest register (infra/docker/models/*.sha256) is reported separately below: it
# pins an artefact staged by hand, not an action or an image, and its zero placeholders are
# already enforced where they matter - worker-ocr.Dockerfile runs `sha256sum --check --strict`,
# so no OCR image can be built until a real digest lands. Counting it here blocked every gate
# run, although the worker can run with OCR_ENGINE_KIND=tesseract or none without that model.
HITS="$(grep -RIn -e "$ZERO_SHA40" -e "$ZERO_SHA256" .github infra 2>/dev/null \
  | grep -v 'security\.yml:[0-9]*: *if \[\[ "\$pinned" ==' \
  | grep -v '^infra/docker/models/[^:]*\.sha256:' || true)"
if [[ -z "$HITS" ]]; then
  record pins-resolved pass "no placeholder action SHA or image digest remains"
else
  COUNT="$(printf '%s\n' "$HITS" | wc -l | tr -d ' ')"
  record pins-resolved fail "${COUNT} unresolved placeholder pin(s) - resolve every TODO(pin) before the first run"
fi

# sha256sum check files carry bare hex (no `sha256:` prefix), so match the bare zero run.
MODEL_HITS="$(grep -RIl -e "${ZERO_SHA256#sha256:}" infra/docker/models 2>/dev/null || true)"
if [[ -z "$MODEL_HITS" ]]; then
  record ocr-model-artefact pass "every OCR model digest is resolved"
else
  record ocr-model-artefact warn "placeholder model digest(s) in $(printf '%s ' $MODEL_HITS)- the worker-ocr image will refuse to build until the artefact is staged and pinned"
fi

BAD=()
for wf in "${WORKFLOWS[@]}"; do
  grep -Eq '^permissions:' "$wf" || BAD+=("${wf}: no top-level permissions block")
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record workflow-permissions-declared pass "every workflow declares top-level permissions"
else
  record workflow-permissions-declared fail "${BAD[*]}"
fi

BAD=()
for wf in "${WORKFLOWS[@]+"${WORKFLOWS[@]}"}" "${ACTION_FILES[@]+"${ACTION_FILES[@]}"}"; do
  checkouts="$(grep -c 'uses:[[:space:]]*actions/checkout@' "$wf" || true)"
  persists="$(grep -c 'persist-credentials:[[:space:]]*false' "$wf" || true)"
  if [[ "${checkouts:-0}" -gt "${persists:-0}" ]]; then
    BAD+=("${wf}: ${checkouts} checkout step(s) but ${persists} persist-credentials: false")
  fi
done
if [[ ${#BAD[@]} -eq 0 ]]; then
  record workflow-persist-credentials-false pass "no checkout leaves a credential in the workspace"
else
  record workflow-persist-credentials-false fail "${BAD[*]}"
fi

if [[ -x scripts/ci-verify-env-examples.sh ]]; then
  if scripts/ci-verify-env-examples.sh >/dev/null 2>&1; then
    record env-examples-names-only pass "delegated to ci-verify-env-examples.sh"
  else
    record env-examples-names-only fail "ci-verify-env-examples.sh failed - run it directly for the detail"
  fi
else
  record env-examples-names-only fail "scripts/ci-verify-env-examples.sh is missing or not executable"
fi

# --- rendered-compose assertions -------------------------------------------
# Assertions run against `docker compose config --format json`, not the source
# text: an override that re-introduces a published port or drops a limit is
# only visible in the rendered result.
ASSERT_PY="${SCRATCH}/assert_rendered.py"
cat > "$ASSERT_PY" <<'PY'
"""Assert the runtime hardening baseline on a rendered compose document.

Reads the JSON produced by `docker compose config --format json` and prints one
`check_id<TAB>status<TAB>detail` line per assertion.
"""
import json
import os
import sys

EDGE_UNIT = "edge-auth"
ALLOWED_PUBLISHED = {"443", "80"}
ALLOWED_HOST_PREFIXES = (
    "/var/lib/docagent",
    "/etc/docagent",
    "/etc/letsencrypt",
    "/etc/ssl/certs",
)

# The script has already chdir'd to the repository root, so this is the prefix that
# marks a bind source as reviewed in-repo configuration rather than host state.
REPO_PREFIX = os.getcwd()

render_path, label, hardening_path = sys.argv[1:4]

with open(render_path, encoding="utf-8") as handle:
    doc = json.load(handle)

try:
    with open(hardening_path, encoding="utf-8") as handle:
        hardening = handle.read()
except OSError:
    hardening = ""

services = doc.get("services") or {}
is_prod = "prod" in label
results = []


def emit(check_id, ok, detail=""):
    results.append((check_id, "pass" if ok else "fail", detail))


def limits(spec):
    deploy = ((spec.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    return {
        "memory": spec.get("mem_limit") or deploy.get("memory"),
        "cpus": spec.get("cpus") or deploy.get("cpus"),
        "pids": spec.get("pids_limit") or deploy.get("pids"),
    }


emit("compose-has-services", bool(services), "rendered document declares no service")

if is_prod:
    alloy_healthcheck = ((services.get("alloy") or {}).get("healthcheck") or {})
    alloy_probe = alloy_healthcheck.get("test") or []
    probe_command = " ".join(str(part) for part in alloy_probe)
    alloy_probe_ok = (
        len(alloy_probe) == 4
        and alloy_probe[:3] == ["CMD", "/bin/bash", "-ec"]
        and "/dev/tcp/127.0.0.1/12345" in probe_command
        and "GET /-/ready" in probe_command
        and "$status ==" in probe_command
        and "HTTP/1.1 200" in probe_command
        and "HTTP/1.0 200" in probe_command
    )
    emit(
        "compose-alloy-readiness-probe",
        alloy_probe_ok,
        "Alloy must use Bash TCP and require HTTP 200 from /-/ready",
    )

# Only edge-auth is exposed, and only on 443 (plus 80 for the redirect).
offenders = []
for name, spec in services.items():
    for port in spec.get("ports") or []:
        published = str(port.get("published") or "") if isinstance(port, dict) else str(port)
        if name != EDGE_UNIT:
            offenders.append(f"{name} publishes {published or '?'}")
        elif published not in ALLOWED_PUBLISHED:
            offenders.append(f"{EDGE_UNIT} publishes unexpected port {published}")
emit("compose-ports-edge-only", not offenders, "; ".join(offenders))

# No Docker socket, no sensitive host bind mount, no host namespace.
socket_hits, mount_hits, ns_hits = [], [], []
for name, spec in services.items():
    for vol in spec.get("volumes") or []:
        if isinstance(vol, str):
            source, _, rest = vol.partition(":")
            read_only = rest.endswith(":ro")
            vtype = "bind" if source.startswith(("/", ".", "~")) else "volume"
        else:
            source = vol.get("source") or ""
            vtype = vol.get("type") or ""
            read_only = bool(vol.get("read_only"))
        if "docker.sock" in source:
            socket_hits.append(f"{name}:{source}")
        if vtype == "bind" and source.startswith("/"):
            # Reviewed, version-controlled configuration lives in this repository and is
            # mounted read-only (the Caddyfile / nginx.conf, the Tinyauth policy, the
            # Alloy river config). That is the intended pattern, not a sensitive host
            # mount: the risk this control exists to catch is reaching OUT of the repo
            # into host state, or mounting anything writable into a container.
            in_repo = source == REPO_PREFIX or source.startswith(REPO_PREFIX + "/")
            allowed = source.startswith(ALLOWED_HOST_PREFIXES) or in_repo
            # The dev overlay deliberately bind-mounts source trees writable for
            # hot reload. It is never deployed, and compose.prod.yaml is what production
            # renders, so a writable repo bind is accepted for the dev label only.
            writable_ok = read_only or (label == "dev" and in_repo)
            if not allowed or not writable_ok:
                mount_hits.append(f"{name}:{source}{'' if read_only else ' (writable)'}")
    if spec.get("privileged"):
        ns_hits.append(f"{name}: privileged")
    for key in ("pid", "ipc", "network_mode", "userns_mode"):
        value = spec.get(key)
        if isinstance(value, str) and "host" in value:
            ns_hits.append(f"{name}: {key}={value}")

emit("compose-no-docker-socket", not socket_hits, "; ".join(socket_hits))
emit("compose-no-sensitive-host-mount", not mount_hits, "; ".join(mount_hits))
emit("compose-no-host-namespace", not ns_hits, "; ".join(ns_hits))

# No :latest, and in production every image is pinned -- third-party by digest, DocAgent by
# the per-commit local tag.
#
# DocAgent images are never pushed to a registry: build and deploy run on the same VPS runner,
# so the deployable set exists only in that daemon and has no registry digest to pin to. The
# control that replaces digest-pinning for them is `pull_policy: never` plus a tag that is not
# floating: together those mean one name can only ever resolve to the bytes already on the
# machine, which is what digest-pinning exists to guarantee. A third-party image still has to
# carry a digest, because it IS fetched over the network.
latest_hits, digest_hits, local_hits = [], [], []
for name, spec in services.items():
    image = spec.get("image") or ""
    if not image:
        continue
    if image.endswith(":latest") or ":latest@" in image:
        latest_hits.append(f"{name}:{image}")
    if not is_prod:
        continue
    if image.startswith("docagent/"):
        # Locally built, never pulled. Refuse any pull_policy that would let compose look
        # outside this daemon -- the public Docker Hub namespace `docagent/...` is not ours.
        if spec.get("pull_policy") != "never":
            local_hits.append(f"{name}:{image} pull_policy={spec.get('pull_policy') or 'unset'}")
    elif "@sha256:" not in image:
        digest_hits.append(f"{name}:{image}")
emit("compose-no-latest", not latest_hits, "; ".join(latest_hits))
if is_prod:
    emit("compose-images-digest-pinned", not digest_hits, "; ".join(digest_hits))
    emit("compose-local-images-never-pulled", not local_hits, "; ".join(local_hits))

if is_prod:
    ro_hits, cap_hits, nnp_hits, limit_hits, capadd_hits = [], [], [], [], []
    for name, spec in services.items():
        if not spec.get("read_only") and f"read_only-exception: {name}" not in hardening:
            ro_hits.append(name)
        cap_drop = [str(c).upper() for c in (spec.get("cap_drop") or [])]
        if "ALL" not in cap_drop:
            cap_hits.append(name)
        for cap in spec.get("cap_add") or []:
            if f"cap_add-exception: {name} {cap}" not in hardening:
                capadd_hits.append(f"{name}:{cap}")
        sec = [str(o) for o in (spec.get("security_opt") or [])]
        if "no-new-privileges:true" not in sec:
            nnp_hits.append(name)
        missing = [key for key, value in limits(spec).items() if not value]
        if missing:
            limit_hits.append(f"{name} missing {'+'.join(missing)}")
    emit("compose-read-only-rootfs", not ro_hits, "without read_only: " + ", ".join(ro_hits))
    emit("compose-cap-drop-all", not cap_hits, "without cap_drop ALL: " + ", ".join(cap_hits))
    emit("compose-cap-add-documented", not capadd_hits, "undocumented cap_add: " + ", ".join(capadd_hits))
    emit("compose-no-new-privileges", not nnp_hits, "without no-new-privileges: " + ", ".join(nnp_hits))
    emit("compose-resource-limits", not limit_hits, "; ".join(limit_hits))

for check_id, status, detail in results:
    print(f"{check_id}\t{status}\t{detail}")
PY

if [[ "$COMPOSE_AVAILABLE" == true ]]; then
  for render in "${SCRATCH}"/render-*.json; do
    [[ -s "$render" ]] || continue
    label="$(basename "$render" .json)"
    label="${label#render-}"
    while IFS=$'\t' read -r cid cstatus cdetail; do
      [[ -z "$cid" ]] && continue
      record "${cid}[${label}]" "$cstatus" "$cdetail"
    done < <(python3 "$ASSERT_PY" "$render" "$label" infra/docker/hardening.md)
  done
fi

finish
