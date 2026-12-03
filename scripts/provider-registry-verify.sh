#!/usr/bin/env bash
# Verify every registered LLM / embedding provider: endpoint, region, retention,
# training use, legal basis and the tenant activation record.
#
# Fail closed. A provider with no recorded legal basis, no region, no retention,
# an unverified field or no tenant activation is a FAILURE, not a warning - an
# unverified provider is one that must not receive a document.
#
# Read-only, and deliberately offline: this script never calls a provider
# endpoint, never resolves a hostname and never reads a key. It verifies
# metadata and the URL shape, because the registry is exactly where an SSRF
# target would be introduced. DNS re-resolution and connection pinning are the
# gateway's job at call time (services/api/app/llm/endpoints/).
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
REGISTRY_FILE=""
FROM_DB=false
JSON_OUTPUT=false
LIST_FIELDS=false
MAX_VERIFICATION_AGE_DAYS="${PROVIDER_MAX_VERIFICATION_AGE_DAYS:-365}"
DB_TIMEOUT=30

# ---------------------------------------------------------------------------
# Provider metadata fields. Every one is required and every one must be
# verified: this list IS the registry contract, from
# services/api/app/llm/README.md P0 and .claude/skills/llm-gateway/SKILL.md.
# ---------------------------------------------------------------------------
REQUIRED_PROVIDER_FIELDS=(
  provider_id            # stable identifier, safe to log
  display_name           # shown at activation
  mode                   # A local | B tenant provider | C platform key
  endpoint_url           # https only, SSRF-checked below
  region                 # documented and validated processing region
  retention_period       # provider-side retention of submitted content
  retention_source       # where that retention was read from
  training_use           # none | opt-out-confirmed, nothing else passes
  legal_basis            # no legal basis => corpus blocked (fail closed)
  transfer_mechanism     # for any transfer outside the documented region
  dpa_reference          # required for a sub-processor and for mode C
  sub_processor          # true when the operator's key is used (mode C)
  key_ref                # NAME of the secret, never a key value
  enabled                # deactivation stops every new send
  verification_date      # when these fields were last verified
  verification_source    # what was verified against
)

# The activation record is the tenant's documented instruction. Without it the
# provider has no authorisation, whatever the rest of the row says.
REQUIRED_ACTIVATION_FIELDS=(
  tenant_id
  activated_by_role      # must be tenant_admin
  activated_at
  warning_text_sha256    # hash of the exact text displayed at activation
  activation_record_id
)

REQUIRED_MODEL_FIELDS=(
  model_id
  version
  capabilities           # chat, json_schema, tool_calling, streaming, vision,
                         # embeddings - detected, never assumed
  context_length
  price_input_per_1k
  price_output_per_1k
)

# A field carrying one of these reads as unverified, and unverified fails.
UNVERIFIED_MARKERS=(
  unverified
  "non verifiee"
  "non vérifiée"
  unknown
  tbd
  todo
  "n/a"
  "-"
  "?"
)

# Training use is the one field with a closed value set. "we think they do not
# train on it" is not a value.
ALLOWED_TRAINING_USE=(none opt-out-confirmed)

# Field names that must never hold a secret value - only the NAME of a secret.
SECRET_FIELD_NAMES=(
  api_key apikey key secret token password credential authorization bearer
)

# A key reference is an UPPER_SNAKE_CASE variable name and nothing else.
KEY_REF_PATTERN='^[A-Z][A-Z0-9_]{2,}$'

# Hostnames that are a cloud metadata service or a local alias. Refused in a
# registry endpoint, whatever the mode.
DENY_HOSTNAMES=(
  localhost
  localhost.localdomain
  metadata
  metadata.google.internal
  metadata.goog
  instance-data
  instance-data.ec2.internal
  kubernetes.default.svc
)

DENY_HOST_SUFFIXES=(
  .localhost
  .internal
  .local
  .cluster.local
  .svc
)

usage() {
  cat <<'TXT'
provider-registry-verify.sh - verify every registered provider, fail closed

Usage:
  scripts/provider-registry-verify.sh --registry FILE [--json]
  scripts/provider-registry-verify.sh --from-db [--json]
  scripts/provider-registry-verify.sh --list-fields
  scripts/provider-registry-verify.sh --help

Options:
  --registry FILE      Registry snapshot to verify (JSON, schema
                       docagent.provider-registry.v1). This is the offline path and
                       the one CI uses.
  --from-db            Export the snapshot from PostgreSQL via psql using
                       DATABASE_URL, then verify it. Read-only SELECTs.
  --list-fields        Print the required field catalogue and exit 0. Read-only.
  --max-verification-age-days N
                       Fail a provider whose verification_date is older than N days
                       (default: $PROVIDER_MAX_VERIFICATION_AGE_DAYS or 365).
  --json               Machine-readable result on stdout; progress goes to stderr.
  --repo-root DIR      Repository root (default: the parent of scripts/).

Snapshot shape (docagent.provider-registry.v1)
  {"schema":"docagent.provider-registry.v1","exported_at":"<ISO-8601 UTC>",
   "platform_key_enabled":false,
   "providers":[{"provider_id":"...","display_name":"...","mode":"A|B|C",
     "endpoint_url":"https://host/path","endpoint_approved_by":null,
     "region":"...","retention_period":"...","retention_source":"...",
     "training_use":"none|opt-out-confirmed","legal_basis":"...",
     "transfer_mechanism":"...","dpa_reference":"...","sub_processor":false,
     "key_ref":"TENANT_PROVIDER_KEY_REF","enabled":true,
     "verification_date":"<ISO-8601>","verification_source":"...",
     "fallback_to":null,"fallback_authorization_record":null,
     "activations":[{"tenant_id":"...","activated_by_role":"tenant_admin",
       "activated_at":"<ISO-8601>","warning_text_sha256":"<64 hex>",
       "activation_record_id":"...","revoked_at":null}],
     "models":[{"model_id":"...","version":"...","capabilities":["chat"],
       "context_length":8192,"price_input_per_1k":0.0,
       "price_output_per_1k":0.0,"dimension":null}]}]}

What fails (never a warning)
  metadata        any required field absent, empty, or reading as unverified
  region          no region, or a region that was never verified
  retention       no retention period, or no source for it
  legal basis     no legal basis recorded - fail closed, the corpus stays blocked
  training use    anything other than none or opt-out-confirmed
  activation      no activation record, no tenant_id, a role other than
                  tenant_admin, or no hash of the text the tenant was shown
  mode C          platform key without a DPA, without sub_processor set, or
                  enabled while platform_key_enabled is false
  deactivation    a disabled provider that still carries a live activation
  fallback        fallback_to set without an authorisation record - there is no
                  silent fallback across provider, region or retention policy
  endpoint SSRF   scheme other than https; credentials in the URL; a private,
                  loopback, link-local, CGNAT, reserved or multicast address; a
                  cloud metadata host; a .internal / .local / .svc suffix; an IP
                  literal without a recorded platform_admin approval
  models          a model with no capability list, no context length, or a
                  negative price; an embedding model with no dimension
  key material    a field holding anything but an UPPER_SNAKE_CASE secret NAME,
                  or any secret-shaped string anywhere in the snapshot. Reported
                  by JSON path and field name - the value is never printed.
  staleness       verification_date older than --max-verification-age-days

Not done here, on purpose
  No provider endpoint is contacted. No hostname is resolved. No key is read.
  Runtime DNS re-resolution and address pinning belong to the gateway.

Exit codes
  0  every registered provider passed every check
  1  at least one provider failed a check
  2  misuse, or a missing prerequisite (no --registry and no DATABASE_URL, no
     psql, no python, unreadable or malformed snapshot)
  3  the environment is unavailable (--from-db and PostgreSQL unreachable)

An empty registry is reported as "no provider registered" and exits 0 only when
the snapshot genuinely contains zero providers - that is a valid state, since no
external provider is active by default. A snapshot that could not be read is
exit 2, never 0.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
PYTHON_BIN=""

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

resolve_python() {
  if [[ -n "$REPO_ROOT" && -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
    return 0
  fi
  PYTHON_BIN="$(command -v python3 2>/dev/null || true)"
  [[ -n "$PYTHON_BIN" ]]
}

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
  "$PYTHON_BIN" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" <<'PY'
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
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"),
                           split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

print_field_catalogue() {
  local field
  printf '%s\n' "Required provider fields (all must be present AND verified)"
  for field in "${REQUIRED_PROVIDER_FIELDS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Required activation-record fields"
  for field in "${REQUIRED_ACTIVATION_FIELDS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Required model fields"
  for field in "${REQUIRED_MODEL_FIELDS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Values that read as unverified and therefore fail"
  for field in "${UNVERIFIED_MARKERS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Allowed training_use values"
  for field in "${ALLOWED_TRAINING_USE[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Refused endpoint hosts (exact)"
  for field in "${DENY_HOSTNAMES[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Refused endpoint host suffixes"
  for field in "${DENY_HOST_SUFFIXES[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Plus every private, loopback, link-local, CGNAT, reserved or"
  printf '%s\n' "multicast IP address, in v4 and v6, and any IP literal with no"
  printf '%s\n' "recorded platform_admin approval."
}

# Read-only export. Kept as one SELECT per table so a schema drift surfaces as a
# query error (exit 2) and not as an empty, silently passing registry.
export_from_db() {
  local out="$1"
  command -v psql >/dev/null 2>&1 || die_misuse "psql is required for --from-db"
  [[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is unset"
  if ! timeout "$DB_TIMEOUT" psql "$DATABASE_URL" -Atqc 'select 1' >/dev/null 2>&1; then
    die_env "PostgreSQL unreachable via DATABASE_URL - the registry was not read"
  fi
  if ! timeout "$DB_TIMEOUT" psql "$DATABASE_URL" -Atq -v ON_ERROR_STOP=1 \
      -f "${SCRATCH}/export.sql" > "$out" 2>"${SCRATCH}/export.err"; then
    log "registry export query failed - this is schema drift, not an empty registry"
    log "see db/README.md Providers domain for the expected columns"
    exit 2
  fi
  [[ -s "$out" ]] || die_misuse "the registry export returned nothing at all"
}

write_export_sql() {
  cat > "${SCRATCH}/export.sql" <<'SQL'
-- Registry snapshot, docagent.provider-registry.v1. SELECT only. No key
-- material is selected: provider_keys is not read, only the reference name.
select json_build_object(
  'schema', 'docagent.provider-registry.v1',
  'exported_at', to_char(now() at time zone 'utc', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
  'platform_key_enabled', coalesce(
    (select bool_or(platform_key_enabled) from provider_registry), false),
  'providers', coalesce((
    select json_agg(json_build_object(
      'provider_id', p.provider_id,
      'display_name', p.display_name,
      'mode', p.mode,
      'endpoint_url', p.endpoint_url,
      'endpoint_approved_by', p.endpoint_approved_by,
      'region', p.region,
      'retention_period', p.retention_period,
      'retention_source', p.retention_source,
      'training_use', p.training_use,
      'legal_basis', p.legal_basis,
      'transfer_mechanism', p.transfer_mechanism,
      'dpa_reference', p.dpa_reference,
      'sub_processor', p.sub_processor,
      'key_ref', p.key_ref,
      'enabled', p.enabled,
      'verification_date', p.verification_date,
      'verification_source', p.verification_source,
      'fallback_to', p.fallback_to,
      'fallback_authorization_record', p.fallback_authorization_record,
      'activations', coalesce((
        select json_agg(json_build_object(
          'tenant_id', a.tenant_id,
          'activated_by_role', a.activated_by_role,
          'activated_at', a.activated_at,
          'warning_text_sha256', a.warning_text_sha256,
          'activation_record_id', a.activation_record_id,
          'revoked_at', a.revoked_at))
        from provider_activation_log a
        where a.provider_id = p.provider_id), '[]'::json),
      'models', coalesce((
        select json_agg(json_build_object(
          'model_id', m.model_id,
          'version', m.version,
          'capabilities', m.capabilities,
          'context_length', m.context_length,
          'price_input_per_1k', m.price_input_per_1k,
          'price_output_per_1k', m.price_output_per_1k,
          'dimension', m.dimension))
        from provider_models m
        where m.provider_id = p.provider_id), '[]'::json)))
    from provider_registry p), '[]'::json))::text;
SQL
}

# --- argument parsing ------------------------------------------------------

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --list-fields) LIST_FIELDS=true; shift ;;
    --from-db) FROM_DB=true; shift ;;
    --registry)
      [[ $# -ge 2 ]] || die_misuse "--registry needs a file"; REGISTRY_FILE="$2"; shift 2 ;;
    --max-verification-age-days)
      [[ $# -ge 2 ]] || die_misuse "--max-verification-age-days needs a number"
      MAX_VERIFICATION_AGE_DAYS="$2"; shift 2 ;;
    --repo-root)
      [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

if [[ "$LIST_FIELDS" == true ]]; then
  print_field_catalogue
  exit 0
fi

case "$MAX_VERIFICATION_AGE_DAYS" in
  ''|*[!0-9]*) die_misuse "--max-verification-age-days must be a number" ;;
esac

resolve_python || die_misuse \
  "python3 or .venv/bin/python is required to parse the registry snapshot"

if [[ -n "$REGISTRY_FILE" && "$FROM_DB" == true ]]; then
  die_misuse "--registry and --from-db are mutually exclusive"
fi
if [[ -z "$REGISTRY_FILE" && "$FROM_DB" != true ]]; then
  log "error: no registry to verify"
  log "pass --registry FILE (a docagent.provider-registry.v1 snapshot), or"
  log "pass --from-db with DATABASE_URL set to export it from PostgreSQL."
  log "no provider registry exists in this repository yet, so there is nothing"
  log "to verify: this is exit 2, not a pass."
  exit 2
fi

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

SNAPSHOT="${SCRATCH}/registry.json"
if [[ "$FROM_DB" == true ]]; then
  write_export_sql
  export_from_db "$SNAPSHOT"
else
  [[ -f "$REGISTRY_FILE" ]] || die_misuse "registry snapshot not found: ${REGISTRY_FILE}"
  [[ -s "$REGISTRY_FILE" ]] || die_misuse "registry snapshot is empty: ${REGISTRY_FILE}"
  cp -- "$REGISTRY_FILE" "$SNAPSHOT"
fi

# The field catalogues above are the single source of truth; the validator reads
# them from the environment so the lists are not duplicated in two languages.
export _REQUIRED_PROVIDER_FIELDS="$(join_unit "${REQUIRED_PROVIDER_FIELDS[@]}")"
export _REQUIRED_ACTIVATION_FIELDS="$(join_unit "${REQUIRED_ACTIVATION_FIELDS[@]}")"
export _REQUIRED_MODEL_FIELDS="$(join_unit "${REQUIRED_MODEL_FIELDS[@]}")"
export _UNVERIFIED_MARKERS="$(join_unit "${UNVERIFIED_MARKERS[@]}")"
export _ALLOWED_TRAINING_USE="$(join_unit "${ALLOWED_TRAINING_USE[@]}")"
export _SECRET_FIELD_NAMES="$(join_unit "${SECRET_FIELD_NAMES[@]}")"
export _KEY_REF_PATTERN="$KEY_REF_PATTERN"
export _DENY_HOSTNAMES="$(join_unit "${DENY_HOSTNAMES[@]}")"
export _DENY_HOST_SUFFIXES="$(join_unit "${DENY_HOST_SUFFIXES[@]}")"

cat > "${SCRATCH}/validate.py" <<'PY'
"""Verify a provider registry snapshot. Offline: no network, no DNS, no key.

Prints one TSV line per check: id<TAB>status<TAB>detail. Never prints a field
value that could be a secret - a finding names the JSON path and the field.
"""
import datetime as dt
import ipaddress
import json
import os
import re
import sys
from urllib.parse import urlsplit

SNAPSHOT_SCHEMA = "docagent.provider-registry.v1"


def envlist(key):
    raw = os.environ.get(key, "")
    return [x for x in raw.split("\x1f") if x] if raw else []


REQUIRED_PROVIDER = envlist("_REQUIRED_PROVIDER_FIELDS")
REQUIRED_ACTIVATION = envlist("_REQUIRED_ACTIVATION_FIELDS")
REQUIRED_MODEL = envlist("_REQUIRED_MODEL_FIELDS")
UNVERIFIED = {m.strip().lower() for m in envlist("_UNVERIFIED_MARKERS")}
ALLOWED_TRAINING = set(envlist("_ALLOWED_TRAINING_USE"))
SECRET_FIELDS = {s.lower() for s in envlist("_SECRET_FIELD_NAMES")}
KEY_REF_RE = re.compile(os.environ.get("_KEY_REF_PATTERN", "^[A-Z][A-Z0-9_]{2,}$"))
DENY_HOSTS = {h.lower() for h in envlist("_DENY_HOSTNAMES")}
DENY_SUFFIXES = tuple(s.lower() for s in envlist("_DENY_HOST_SUFFIXES"))

# Shapes that are a credential whatever the field is called. The matched text is
# never printed.
SECRET_SHAPES = [
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"://[^/\s]+:[^/@\s]+@"),
]

results = []


def emit(check_id, ok, detail=""):
    # A detail that ends in a colon is the head of a findings list. On a pass
    # the list is empty, so the sentence would read as a claim with nothing
    # behind it: drop it rather than print "missing: ".
    if ok and detail.rstrip().endswith(":"):
        detail = ""
    results.append((check_id, "pass" if ok else "fail", detail))


def emit_status(check_id, status, detail=""):
    results.append((check_id, status, detail))


def missing_or_unverified(value):
    """A field is unusable when absent, empty, or reading as unverified."""
    if value is None:
        return "absent"
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None
    if isinstance(value, (list, dict)):
        return None if value else "empty"
    text = str(value).strip()
    if not text:
        return "empty"
    if text.lower() in UNVERIFIED:
        return "unverified"
    return None


def iter_strings(node, path="$"):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from iter_strings(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from iter_strings(value, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, node


def check_no_key_material(snapshot):
    """Report locations only. Printing the match would defeat the purpose."""
    shape_hits, field_hits = [], []
    for path, text in iter_strings(snapshot):
        field = path.rsplit(".", 1)[-1].split("[")[0].lower()
        if field in SECRET_FIELDS or field.endswith("_key") or field.endswith("_secret"):
            if not KEY_REF_RE.match(text):
                field_hits.append(path)
        for shape in SECRET_SHAPES:
            if shape.search(text):
                shape_hits.append(path)
                break
    emit("registry-no-secret-shaped-value", not shape_hits,
         "secret-shaped value at: " + ", ".join(sorted(set(shape_hits))))
    emit("registry-secret-fields-are-names", not field_hits,
         "field holds something other than a secret NAME at: "
         + ", ".join(sorted(set(field_hits))))


def parse_date(value):
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def check_endpoint(pid, provider):
    url = provider.get("endpoint_url")
    base = f"provider[{pid}]:endpoint"
    if missing_or_unverified(url):
        emit(f"{base}-present", False, "endpoint_url absent, empty or unverified")
        return
    parts = urlsplit(str(url))
    emit(f"{base}-https", parts.scheme == "https",
         f"scheme is {parts.scheme or 'absent'} - HTTPS only")
    emit(f"{base}-no-credentials", not (parts.username or parts.password),
         "endpoint URL carries userinfo - move the credential to the secret store")
    host = (parts.hostname or "").lower()
    if not host:
        emit(f"{base}-host", False, "endpoint URL has no host")
        return
    emit(f"{base}-host", True, "host present")
    denied = host in DENY_HOSTS or host.endswith(DENY_SUFFIXES)
    emit(f"{base}-not-local-alias", not denied,
         "host is a local alias or a cloud metadata host")
    literal = None
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is None:
        emit(f"{base}-not-ip-literal", True, "host is a name, resolved at call time")
        return
    bad = (literal.is_private or literal.is_loopback or literal.is_link_local
           or literal.is_reserved or literal.is_multicast or literal.is_unspecified)
    # 100.64.0.0/10 is CGNAT: routable-looking, reachable inside the host's
    # network. Python reports it as private only from 3.13, so check it here.
    if literal.version == 4 and literal in ipaddress.ip_network("100.64.0.0/10"):
        bad = True
    emit(f"{base}-not-private-address", not bad,
         "endpoint resolves to a private, loopback, link-local, CGNAT, reserved "
         "or multicast address")
    approver = provider.get("endpoint_approved_by")
    emit(f"{base}-ip-literal-approved", approver == "platform_admin",
         "an IP-literal endpoint needs a recorded platform_admin approval")


def check_activations(pid, provider):
    base = f"provider[{pid}]:activation"
    activations = provider.get("activations")
    if not isinstance(activations, list):
        emit(f"{base}-record", False, "activations is absent or not a list")
        return
    live = [a for a in activations if isinstance(a, dict) and not a.get("revoked_at")]
    enabled = bool(provider.get("enabled"))
    if enabled and not live:
        emit(f"{base}-record", False,
             "provider is enabled with no live tenant activation - no authorisation")
        return
    if not enabled and live:
        emit(f"{base}-deactivation-consistent", False,
             f"provider is disabled but {len(live)} activation(s) are still live")
        return
    emit(f"{base}-deactivation-consistent", True, "enabled flag matches activations")
    if not enabled:
        emit_status(f"{base}-record", "skip", "provider disabled, no sends allowed")
        return
    bad_fields, bad_roles, bad_hashes = [], [], []
    for activation in live:
        tenant = activation.get("tenant_id") or "<no tenant_id>"
        for field in REQUIRED_ACTIVATION:
            if missing_or_unverified(activation.get(field)):
                bad_fields.append(f"{tenant}:{field}")
        if activation.get("activated_by_role") != "tenant_admin":
            bad_roles.append(str(tenant))
        digest = str(activation.get("warning_text_sha256") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            bad_hashes.append(str(tenant))
    emit(f"{base}-record", not bad_fields,
         "incomplete activation record: " + ", ".join(bad_fields))
    emit(f"{base}-role-tenant-admin", not bad_roles,
         "activated by a role other than tenant_admin for tenant(s): "
         + ", ".join(bad_roles))
    emit(f"{base}-warning-text-recorded", not bad_hashes,
         "no sha256 of the text shown at activation for tenant(s): "
         + ", ".join(bad_hashes))


def check_models(pid, provider):
    base = f"provider[{pid}]:models"
    models = provider.get("models")
    if not isinstance(models, list) or not models:
        emit(f"{base}-present", False, "no model row - nothing can be selected")
        return
    emit(f"{base}-present", True, f"{len(models)} model row(s)")
    bad_fields, bad_caps, bad_price, bad_dim, bad_ctx = [], [], [], [], []
    for model in models:
        mid = str(model.get("model_id") or "<no model_id>")
        for field in REQUIRED_MODEL:
            if missing_or_unverified(model.get(field)):
                bad_fields.append(f"{mid}:{field}")
        caps = model.get("capabilities")
        if not isinstance(caps, list) or not caps:
            bad_caps.append(mid)
        for field in ("price_input_per_1k", "price_output_per_1k"):
            value = model.get(field)
            if not isinstance(value, (int, float)) or value < 0:
                bad_price.append(f"{mid}:{field}")
        ctx = model.get("context_length")
        if not isinstance(ctx, int) or ctx <= 0:
            bad_ctx.append(mid)
        if isinstance(caps, list) and "embeddings" in caps:
            dim = model.get("dimension")
            if not isinstance(dim, int) or dim <= 0:
                bad_dim.append(mid)
    emit(f"{base}-fields", not bad_fields, "missing: " + ", ".join(bad_fields))
    emit(f"{base}-capabilities", not bad_caps,
         "no capability list (detected, never assumed): " + ", ".join(bad_caps))
    emit(f"{base}-context-length", not bad_ctx, "bad context_length: " + ", ".join(bad_ctx))
    emit(f"{base}-price", not bad_price, "bad price: " + ", ".join(bad_price))
    emit(f"{base}-embedding-dimension", not bad_dim,
         "embedding model without a pinned dimension: " + ", ".join(bad_dim))


def check_provider(provider, platform_key_enabled, max_age_days):
    pid = str(provider.get("provider_id") or "<no provider_id>")
    base = f"provider[{pid}]"
    problems = []
    for field in REQUIRED_PROVIDER:
        reason = missing_or_unverified(provider.get(field))
        if reason:
            problems.append(f"{field} ({reason})")
    emit(f"{base}:required-fields", not problems, "; ".join(problems))

    training = provider.get("training_use")
    emit(f"{base}:training-use", training in ALLOWED_TRAINING,
         f"training_use must be one of {sorted(ALLOWED_TRAINING)}")

    mode = provider.get("mode")
    emit(f"{base}:mode-known", mode in ("A", "B", "C"),
         "mode must be A (local), B (tenant provider) or C (platform key)")

    if mode == "C":
        emit(f"{base}:mode-c-platform-key-enabled", bool(platform_key_enabled),
             "mode C is active while platform_key_enabled is false - off by default")
        emit(f"{base}:mode-c-sub-processor", provider.get("sub_processor") is True,
             "mode C makes the provider the operator's sub-processor; flag it")
    if provider.get("sub_processor") is True or mode == "C":
        emit(f"{base}:dpa-recorded", not missing_or_unverified(provider.get("dpa_reference")),
             "a sub-processor needs a recorded DPA reference")

    fallback = provider.get("fallback_to")
    if fallback:
        emit(f"{base}:fallback-authorised",
             not missing_or_unverified(provider.get("fallback_authorization_record")),
             "fallback configured without an authorisation record - no silent fallback")
    else:
        emit(f"{base}:fallback-authorised", True, "no fallback configured")

    verified = parse_date(provider.get("verification_date"))
    if verified is None:
        emit(f"{base}:verification-date", False,
             "verification_date absent or not ISO-8601")
    else:
        age = (dt.datetime.now(dt.timezone.utc) - verified).days
        emit(f"{base}:verification-date", age <= max_age_days,
             f"verified {age} days ago, limit {max_age_days}")

    check_endpoint(pid, provider)
    check_activations(pid, provider)
    check_models(pid, provider)


def main():
    path, max_age = sys.argv[1], int(sys.argv[2])
    try:
        with open(path, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"snapshot-parse\tfail\tcould not read the snapshot: {exc.__class__.__name__}")
        sys.exit(2)
    if not isinstance(snapshot, dict):
        print("snapshot-parse\tfail\tsnapshot root is not an object")
        sys.exit(2)
    emit("snapshot-schema", snapshot.get("schema") == SNAPSHOT_SCHEMA,
         f"schema must be {SNAPSHOT_SCHEMA}")
    emit("snapshot-exported-at", not missing_or_unverified(snapshot.get("exported_at")),
         "exported_at absent - the snapshot has no age")
    check_no_key_material(snapshot)
    providers = snapshot.get("providers")
    if not isinstance(providers, list):
        emit("snapshot-providers", False, "providers is absent or not a list")
    elif not providers:
        emit_status("snapshot-providers", "pass",
                    "no provider registered - valid, none is active by default")
    else:
        emit("snapshot-providers", True, f"{len(providers)} provider(s) registered")
        platform_key = bool(snapshot.get("platform_key_enabled"))
        for provider in providers:
            if not isinstance(provider, dict):
                emit("snapshot-providers-shape", False, "a provider row is not an object")
                continue
            check_provider(provider, platform_key, max_age)
    for check_id, status, detail in results:
        print(f"{check_id}\t{status}\t{detail}")


main()
PY

log "${SCRIPT_NAME}: verifying the provider registry (offline, no endpoint contacted)"
VALIDATOR_RC=0
"$PYTHON_BIN" "${SCRATCH}/validate.py" "$SNAPSHOT" "$MAX_VERIFICATION_AGE_DAYS" \
  > "${SCRATCH}/checks.tsv" || VALIDATOR_RC=$?
if [[ "$VALIDATOR_RC" -eq 2 ]]; then
  log "error: the snapshot could not be parsed - nothing was verified"
  while IFS=$'\t' read -r cid cstatus cdetail; do
    [[ -z "$cid" ]] && continue
    log "  ${cstatus}  ${cid}: ${cdetail}"
  done < "${SCRATCH}/checks.tsv"
  exit 2
fi
if [[ "$VALIDATOR_RC" -ne 0 ]]; then
  die_misuse "the registry validator exited ${VALIDATOR_RC} - nothing was verified"
fi

while IFS=$'\t' read -r cid cstatus cdetail; do
  [[ -z "$cid" ]] && continue
  record "$cid" "$cstatus" "$cdetail"
done < "${SCRATCH}/checks.tsv"

if [[ ${#CHECK_IDS[@]} -eq 0 ]]; then
  die_misuse "the validator produced no check at all - nothing was verified"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json
if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} provider check(s) failed - those providers must not"
  log "receive a document until the registry is corrected"
  exit 1
fi
log "${SCRIPT_NAME}: every registered provider passed every check"
exit 0
