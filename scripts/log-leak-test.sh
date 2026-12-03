#!/usr/bin/env bash
# Release gate: inject run-unique fictitious personal data through upload -> OCR -> agent run ->
# export, then assert none of it reaches logs, traces or metric labels. Mutates the TARGET
# environment (it uploads a synthetic document); it never writes to this repository and never
# prints a matched value. Not disableable: there is no flag that turns this gate off and no code
# path that reports a pass for a gate that did not execute.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
EXECUTE=false
TARGET=""
PROD_ACK=false
WINDOW="15m"
LIST_MODE=""

# ---------------------------------------------------------------------------------------------
# 1. Canary classes - the reviewable specification of what must never appear in a log line.
#
# Each record: class_id | field role of the datum | injection points | transforms to search for
# Values are generated at run time and all of them embed the run marker, so a hit can always be
# attributed to THIS run: a stale line from a previous run can neither pass nor fail this gate.
# ---------------------------------------------------------------------------------------------
CANARY_CLASSES=(
  "person_name|subject full name, latin|body, upload meta, subject|raw,lower,url,jsonu,b64"
  "person_name_ar|subject full name, arabic|body, run subject|raw,url,jsonu,b64"
  "email|subject email address|body, upload meta, export|raw,lower,url,jsonu,b64"
  "iban|IBAN shape, checksum invalid|body|raw,url,b64"
  "filename|uploaded file name|multipart filename, export|raw,lower,url,jsonu,b64"
  "question|end-user question text|run subject, QA request|raw,lower,url,jsonu,b64"
)

# ---------------------------------------------------------------------------------------------
# 2. Sinks scanned. A sink that cannot be read is UNATTEMPTED, never a pass.
#
# Each record: sink_id | what is pulled | env var NAME that locates it | tool needed
# Canaries are never sent to a query engine as a search term - lines are pulled and matched
# locally, so the probe itself cannot plant the token it is looking for.
# ---------------------------------------------------------------------------------------------
LOG_SINKS=(
  "stdout-api|container stdout of the api unit|COMPOSE_PROJECT_NAME|docker"
  "stdout-worker-ocr|container stdout of the worker-ocr unit|COMPOSE_PROJECT_NAME|docker"
  "stdout-worker-agent|container stdout of the worker-agent unit|COMPOSE_PROJECT_NAME|docker"
  "stdout-web|container stdout of the web unit|COMPOSE_PROJECT_NAME|docker"
  "stdout-edge-auth|container stdout of the edge-auth unit|COMPOSE_PROJECT_NAME|docker"
  "alloy-buffer|Alloy local write-ahead buffer before export|ALLOY_STORAGE_PATH|none"
  "loki|shipped log lines over the run window|OBS_EXTERNAL_LOKI_ENDPOINT|curl"
  "prometheus-labels|every label value of every series|DOCAGENT_PROM_BASE_URL|curl"
  "tempo-traces|span names and span attributes|DOCAGENT_TEMPO_BASE_URL|curl"
  "postgres-audit|audit_log and run_events rows|DATABASE_URL|psql"
  "rabbitmq-bodies|message bodies on the work and DLQ queues|RABBITMQ_URL|curl"
  "redis-keys|cache key names and progress payloads|REDIS_URL|redis-cli"
)

# Sinks where a canary is EXPECTED and therefore excluded from the scan, with the reason.
# Scanning them would turn a correct behaviour into a red gate.
ALLOWED_SINKS=(
  "object-storage-document|the uploaded bytes are the document itself"
  "object-storage-export|an export legitimately renders document content"
  "postgres-document-rows|document title and version metadata are content by design"
)

# ---------------------------------------------------------------------------------------------
# 3. Pipeline stages driven to produce the log lines under test.
# Each record: stage_id | method | path | what it must make the platform log about
# ---------------------------------------------------------------------------------------------
PIPELINE_STAGES=(
  "upload-init|POST|/api/v1/documents/uploads|upload accepted, quarantine entry"
  "upload-complete|POST|/api/v1/documents/uploads/{id}/complete|antivirus, sensitivity, OCR"
  "ocr|POLL|/api/v1/documents/{document_id}|OCR progress, page count, Document IR refs"
  "agent-run|POST|/api/v1/runs|run events, LLM trace records, tool broker audit"
  "run-events|GET|/api/v1/runs/{run_id}/events|streamed progress records"
  "export|POST|/api/v1/exports|export job, link issuance, link revocation"
)

usage() {
  cat <<'TXT'
log-leak-test.sh - release gate: fictitious personal data must never reach a log, a trace or a
                   metric label

Usage:
  scripts/log-leak-test.sh [--list-canaries|--list-sinks|--list-stages]
  scripts/log-leak-test.sh --target <env> [--json] [--window <dur>]
  scripts/log-leak-test.sh --target <env> --yes [--json] [--window <dur>]

Options:
  --help                      Show this help and exit 0. Touches nothing.
  --list-canaries             Print the canary classes and exit 0. Asserts nothing and emits no
                              gate result, so it can never be mistaken for a pass.
  --list-sinks                Print the scanned sinks and the allowed sinks, then exit 0.
  --list-stages               Print the pipeline stages driven by this gate, then exit 0.
  --self-test                 Prove the matcher goes red: plant every canary, in every
                              transform, in a synthetic record and assert each one is found and
                              that no finding quotes the value. Touches no service and emits no
                              gate result - a green self-test is not a green gate.
  --json                      Emit the machine-readable gate result on stdout; progress on stderr.
  --target <env>              Named environment to run against. Required to do anything real.
                              There is no default: this gate never guesses an environment.
  --yes                       Actually inject the canaries. Without it the script runs the
                              read-only preflight and prints the plan.
  --i-understand-production   Required in addition to --yes when --target looks like production.
  --window <dur>              Log look-back window for the scan (default 15m).
  --repo-root DIR             Repository root (default: the parent of scripts/).

How it works
  1. Generates a run marker and one canary per class above. Every canary embeds the marker, so a
     hit is always attributable to this run and a stale hit from an earlier run is ignored.
  2. Drives the pipeline stages, carrying the canaries in the document body, the multipart
     filename, the upload metadata and the run subject.
  3. Pulls log lines, trace attributes and metric label values from every sink and matches
     locally, in every listed transform (raw, lowercased, percent-encoded, \uXXXX-escaped,
     base64). A canary is never sent to a query engine as a search term.
  4. Reports class id, sink id, record locator and JSON field path. It never prints the matched
     value: a leak report that quotes the leak is itself a leak.

Not disableable
  There is no --skip, no --allow, no --soft-fail and no environment variable that relaxes this
  gate. PRIVACY_LOG_REDACTION set to anything other than an enforcing value is a FAILURE of this
  gate, not a reason to skip it. A gate that did not execute can never exit 0: every enumerated
  canary class, sink and stage must carry a pass verdict for that, and anything the script could
  not reach is recorded as unattempted and forces exit 3.

Exit codes
  0  the gate executed: every stage was driven and every sink was scanned clean
     (or, with --self-test, the matcher proved it detects a planted leak)
  1  a leak was found, log redaction is disabled on the target, or the matcher failed its
     own self-test
  2  misuse, missing prerequisite, or a fully reachable target without --yes (plan printed)
  3  environment unavailable: a sink, a stage or a tool was missing, so the gate did not execute

JSON result
  The shared shape plus "unattempted", "gate_executed" and "exit_code". "gate_executed" is false
  whenever a single enumerated item lacks a pass/fail verdict.
TXT
}

CHECK_IDS=()
CHECK_STATUSES=()
CHECK_DETAILS=()
FAILURES=0
UNATTEMPTED=0
EXPECTED_IDS=()
INJECTED_STAGES=0

log() { printf '%s\n' "$*" >&2; }

expect_item() { EXPECTED_IDS+=("$1"); }

record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}" ;;
    fail) FAILURES=$((FAILURES + 1)); log "  FAIL  ${id}: ${detail}" ;;
    *) UNATTEMPTED=$((UNATTEMPTED + 1)); log "  SKIP  ${id}: ${detail}" ;;
  esac
}

has_verdict() {
  local wanted="$1" id
  for id in ${CHECK_IDS[@]+"${CHECK_IDS[@]}"}; do
    [[ "$id" == "$wanted" ]] && return 0
  done
  return 1
}

die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }

join_unit() { local IFS=$'\x1f'; printf '%s' "$*"; }

emit_json() {
  local status="$1" executed="$2" code="$3"
  export _CHECK_IDS _CHECK_STATUSES _CHECK_DETAILS
  _CHECK_IDS="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")"
  _CHECK_STATUSES="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")"
  _CHECK_DETAILS="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")"
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" "$UNATTEMPTED" \
    "$executed" "$code" <<'PY'
import json, os, sys

name, version, status, failures, unattempted, executed, code = sys.argv[1:8]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "unattempted": int(unattempted),
    "gate_executed": executed == "true",
    "exit_code": int(code),
    "checks": [
        {"id": i, "status": s, "detail": d}
        for i, s, d in zip(split("_CHECK_IDS"), split("_CHECK_STATUSES"), split("_CHECK_DETAILS"))
    ],
}, indent=2))
PY
}

# Exit 0 is reachable only from here, and only when every enumerated item passed. Anything the
# run never reached is turned into an unattempted verdict first, so silence cannot become green.
conclude() {
  local id status executed code
  for id in ${EXPECTED_IDS[@]+"${EXPECTED_IDS[@]}"}; do
    has_verdict "$id" || record "$id" skip "no verdict produced - the gate never reached this item"
  done
  if [[ "$FAILURES" -gt 0 ]]; then
    status="fail"; code=1
  elif [[ "$UNATTEMPTED" -gt 0 || ${#CHECK_IDS[@]} -eq 0 ]]; then
    status="unavailable"; code=3
  else
    status="pass"; code=0
  fi
  executed=false
  [[ "$code" -eq 0 || "$code" -eq 1 ]] && executed=true
  [[ "$JSON_OUTPUT" == true ]] && emit_json "$status" "$executed" "$code"
  case "$code" in
    0) log "${SCRIPT_NAME}: gate executed, no canary reached any log sink" ;;
    1) log "${SCRIPT_NAME}: ${FAILURES} finding(s) - see the field paths above" ;;
    3) log "${SCRIPT_NAME}: GATE DID NOT EXECUTE - ${UNATTEMPTED} item(s) unattempted."
       log "${SCRIPT_NAME}: this is not a pass. The log-leak gate remains open." ;;
  esac
  exit "$code"
}

# ------------------------------------------------------------------------------- canary material

RUN_MARKER=""
declare -A CANARY_VALUE=()

random_token() {
  local raw
  raw="$(od -An -tx1 -N6 /dev/urandom | tr -d ' \n')"
  [[ -n "$raw" ]] || die_misuse "cannot read /dev/urandom - no run marker can be generated"
  printf '%s' "$raw" | tr 'a-f' 'A-F'
}

marker_digits() {
  printf '%s' "$RUN_MARKER" | tr -c '0-9' ' ' | tr -d ' '
}

generate_canaries() {
  RUN_MARKER="LLT$(date -u +%Y%m%dT%H%M%SZ)X$(random_token)"
  local lc dig
  lc="$(printf '%s' "$RUN_MARKER" | tr 'A-Z' 'a-z')"
  dig="$(marker_digits)0000000000000000000"
  CANARY_VALUE[person_name]="Amelie Dubreuil-${RUN_MARKER}"
  CANARY_VALUE[person_name_ar]="عبد الرحمن ${RUN_MARKER}"
  # .test is reserved (RFC 2606): a canary address can never route to a real mailbox.
  CANARY_VALUE[email]="canary.${lc}@exemple-fictif.test"
  # IBAN-shaped, FR length, checksum intentionally invalid so it cannot match a live account.
  CANARY_VALUE[iban]="FR76${dig:0:23}"
  CANARY_VALUE[filename]="dossier-${lc}.pdf"
  CANARY_VALUE[question]="Quelle est la situation de Dubreuil-${RUN_MARKER} au 12 mars ?"
}

# Writes the token list (class<TAB>transform<TAB>token) for the local matcher. It lands in the
# scratch directory only: never on stdout, never in a repository file.
write_token_file() {
  local class transforms rec
  : >"${SCRATCH}/tokens.tsv"
  for rec in "${CANARY_CLASSES[@]}"; do
    IFS='|' read -r class _ _ transforms <<<"$rec"
    CANARY_CLASS_VALUE="${CANARY_VALUE[$class]}" python3 - "$class" "$transforms" \
      >>"${SCRATCH}/tokens.tsv" <<'PY'
import base64, os, sys, urllib.parse

cls, transforms = sys.argv[1], sys.argv[2].split(",")
value = os.environ["CANARY_CLASS_VALUE"]
out = {}
for name in transforms:
    if name == "raw":
        out.setdefault(value, name)
    elif name == "lower":
        out.setdefault(value.lower(), name)
    elif name == "url":
        out.setdefault(urllib.parse.quote(value), name)
    elif name == "jsonu":
        escaped = "".join("\\u%04x" % ord(c) if ord(c) > 127 else c for c in value)
        out.setdefault(escaped, name)
    elif name == "b64":
        out.setdefault(base64.b64encode(value.encode()).decode(), name)
for token, name in out.items():
    print(f"{cls}\t{name}\t{token}")
PY
  done
}

# The matcher. Reads candidate records on stdin and reports class, transform, record locator and
# JSON field path - never the matched text and never the surrounding line.
write_matcher() {
  cat >"${SCRATCH}/match.py" <<'PY'
"""Locate canary tokens in log-like records and report WHERE, never WHAT.

stdin: one record per line (JSON object preferred, free text accepted).
argv:  token file (class<TAB>transform<TAB>token), sink id, locator prefix.
stdout: sink<TAB>locator<TAB>field_path<TAB>class<TAB>transform for every finding.
"""
import json
import sys

tokens = []
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle:
        parts = line.rstrip("\n").split("\t")
        if len(parts) == 3 and parts[2]:
            tokens.append((parts[0], parts[1], parts[2]))
sink, prefix = sys.argv[2], sys.argv[3]


def walk(node, path):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(value, f"{path}.{key}" if path else str(key))
            for cls, transform, token in tokens:
                if token in str(key):
                    yield (f"{path}.<key>" if path else "<key>", cls, transform)
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            yield from walk(value, f"{path}[{index}]")
    else:
        text = node if isinstance(node, str) else str(node)
        for cls, transform, token in tokens:
            if token in text:
                yield (path or "<record>", cls, transform)


findings = 0
for number, raw in enumerate(sys.stdin, start=1):
    raw = raw.rstrip("\n")
    if not raw:
        continue
    try:
        record = json.loads(raw)
    except ValueError:
        record = raw
    seen = set()
    for path, cls, transform in walk(record, ""):
        key = (path, cls, transform)
        if key in seen:
            continue
        seen.add(key)
        findings += 1
        print(f"{sink}\t{prefix}:line{number}\t{path}\t{cls}\t{transform}")
sys.exit(1 if findings else 0)
PY
}

# A matcher that misses a planted canary would make every scan below a false pass, so the
# matcher is itself tested. This runs entirely on synthetic records in the scratch directory.
self_test_matcher() {
  local record="${SCRATCH}/self-test.ndjson" report="${SCRATCH}/self-test.findings"
  python3 - "${SCRATCH}/tokens.tsv" >"$record" <<'PY'
import json, sys

rows = []
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle:
        parts = line.rstrip("\n").split("\t")
        if len(parts) == 3 and parts[2]:
            rows.append(parts)
# One record per token, each in a differently named field, plus one with the token as a KEY:
# a leak hidden in a field name is still a leak.
for cls, transform, token in rows:
    print(json.dumps({"event": "synthetic", f"field_{cls}_{transform}": token}))
    print(json.dumps({"event": "synthetic", "nested": [{"deep": {token: "x"}}]}))
PY
  local rc=0
  python3 "${SCRATCH}/match.py" "${SCRATCH}/tokens.tsv" self-test self-test \
    <"$record" >"$report" || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - the matcher found no planted canary"
    return 1
  fi
  local rec class missed=()
  for rec in "${CANARY_CLASSES[@]}"; do
    IFS='|' read -r class _ _ _ <<<"$rec"
    cut -f4 "$report" | grep -qx -- "$class" || missed+=("$class")
  done
  if [[ ${#missed[@]} -gt 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - undetected canary class(es): ${missed[*]}"
    return 1
  fi
  # The report must never quote the value. Checked against the tokens themselves rather than
  # trusting the matcher's intent.
  local token leaked=0
  while IFS=$'\t' read -r _ _ token; do
    [[ -n "$token" ]] || continue
    grep -qF -- "$token" "$report" && leaked=$((leaked + 1))
  done <"${SCRATCH}/tokens.tsv"
  if [[ "$leaked" -gt 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - ${leaked} finding(s) quoted the matched value"
    return 1
  fi
  log "${SCRIPT_NAME}: self-test passed - ${#CANARY_CLASSES[@]} class(es) detected by field path,"
  log "${SCRIPT_NAME}: in key position and nested, with no value echoed in any finding."
  log "${SCRIPT_NAME}: this proves the matcher, NOT the platform. The gate did not execute."
  return 0
}

# ------------------------------------------------------------------------------------- preflight

tool_present() { command -v "$1" >/dev/null 2>&1; }

env_set() { local name="$1"; [[ -n "${!name:-}" ]]; }

# Reports reachability without printing any part of a URL: a connection string may embed a
# credential, so only the variable NAME is ever shown.
probe_http() {
  local name="$1" url="${!1:-}"
  [[ -n "$url" ]] || return 2
  curl --silent --show-error --max-time 5 -o /dev/null "${url%/}/" >/dev/null 2>&1 || return 1
  return 0
}

preflight_sink() {
  local rec="$1" sink_id what var tool
  IFS='|' read -r sink_id what var tool <<<"$rec"
  local id="sink:${sink_id}"
  expect_item "$id"
  if [[ "$tool" != "none" ]] && ! tool_present "$tool"; then
    record "$id" skip "cannot scan ${what}: '${tool}' is not installed on this runner"
    return
  fi
  if ! env_set "$var"; then
    record "$id" skip "cannot scan ${what}: \$${var} is not set for target '${TARGET}'"
    return
  fi
  case "$tool" in
    curl)
      if ! probe_http "$var"; then
        record "$id" skip "cannot scan ${what}: the endpoint named by \$${var} did not answer"
        return
      fi
      ;;
    none)
      if [[ ! -d "${!var:-}" ]]; then
        record "$id" skip "cannot scan ${what}: path in \$${var} is not a readable directory"
        return
      fi
      ;;
  esac
  SCANNABLE_SINKS+=("$rec")
}

preflight_stage() {
  local rec="$1" stage_id method path purpose
  IFS='|' read -r stage_id method path purpose <<<"$rec"
  local id="stage:${stage_id}"
  expect_item "$id"
  if ! tool_present curl; then
    record "$id" skip "cannot drive ${method} ${path}: 'curl' is not installed on this runner"
    return
  fi
  if ! env_set DOCAGENT_API_BASE_URL; then
    record "$id" skip \
      "cannot drive ${method} ${path} (${purpose}): \$DOCAGENT_API_BASE_URL is not set"
    return
  fi
  if ! probe_http DOCAGENT_API_BASE_URL; then
    record "$id" skip "cannot drive ${method} ${path}: the api endpoint did not answer"
    return
  fi
  DRIVABLE_STAGES+=("$rec")
}

# The allowlist is the contract this gate enforces. Its absence does not soften the gate; it
# means the gate cannot know which fields are permitted, which is an unattempted item.
check_allowlist_source() {
  local id="enumeration:log-field-allowlist"
  expect_item "$id"
  local path="infra/observability/alloy/allowlist.md"
  if [[ ! -f "$path" ]]; then
    record "$id" skip "${path} is absent - the permitted log fields are declared nowhere"
    return
  fi
  local declared=() banned word
  banned=(content excerpt passage prompt completion response question filename file_name email)
  for word in "${banned[@]}"; do
    grep -qiE "(^|[|[:space:]\`])${word}([|[:space:]\`]|$)" "$path" && declared+=("$word")
  done
  if [[ ${#declared[@]} -gt 0 ]]; then
    record "$id" fail "allowlist mentions content-bearing field name(s): ${declared[*]}"
    return
  fi
  record "$id" pass "allowlist present and free of content-bearing field names"
}

# Redaction is not a toggle. A target that disables it fails the gate rather than skipping it.
check_redaction_enforced() {
  local id="config:log-redaction-enforced"
  expect_item "$id"
  local value="${PRIVACY_LOG_REDACTION:-}"
  if [[ -z "$value" ]]; then
    record "$id" skip "\$PRIVACY_LOG_REDACTION is not set for target '${TARGET}' - cannot confirm"
    return
  fi
  case "$value" in
    enforced|enforce|true|1|on)
      record "$id" pass "redaction declared enforced on target '${TARGET}'" ;;
    *)
      record "$id" fail \
        "\$PRIVACY_LOG_REDACTION holds a non-enforcing value on target '${TARGET}'" ;;
  esac
}

# ------------------------------------------------------------------------------------- injection

# A canary class is only covered once it was generated AND actually carried through at least one
# stage. Generating a token proves nothing on its own, so this verdict is separate from the
# sink scan: it is what stops "I made six canaries" from reading as "six canaries were tested".
verdict_canaries() {
  local rec class role
  for rec in "${CANARY_CLASSES[@]}"; do
    IFS='|' read -r class role _ _ <<<"$rec"
    local id="canary:${class}"
    expect_item "$id"
    if ! cut -f1 "${SCRATCH}/tokens.tsv" | grep -qx -- "$class"; then
      record "$id" fail "no search token was generated for ${role}"
      continue
    fi
    if [[ "$INJECTED_STAGES" -eq 0 ]]; then
      record "$id" skip "${role} generated but never injected: no pipeline stage was driven"
      continue
    fi
    record "$id" pass "${role} injected and searched in every reachable sink"
  done
}

inject_stage() {
  local rec="$1" stage_id method path purpose
  IFS='|' read -r stage_id method path purpose <<<"$rec"
  local id="stage:${stage_id}"
  # Deliberately not implemented against a guessed contract: packages/contracts is the single
  # source of truth. Inventing request bodies here would produce a gate that tests nothing while
  # looking like it ran.
  #
  # The document IS present, at packages/contracts/openapi/api-v1.yaml (20 paths). The previous
  # version of this check looked for packages/contracts/openapi.yaml, which has never existed,
  # and its comment asserted there was "no OpenAPI document yet" -- both wrong. The result was a
  # genuine skip reported for a false reason, which sends the reader to fix the wrong thing.
  if [[ ! -f packages/contracts/openapi/api-v1.yaml ]]; then
    # fail, not skip: the contract is a committed artefact, so its absence is a repository or
    # script defect, not an unavailable environment.
    record "$id" fail \
      "cannot drive ${method} ${path}: packages/contracts/openapi/api-v1.yaml is absent from the checkout"
    return
  fi
  # When the contract lands, the driver for this stage replaces the line below and must both
  # record a pass and increment INJECTED_STAGES; otherwise verdict_canaries keeps the canary
  # classes unattempted and the gate stays at exit 3, which is the intended safety net.
  record "$id" skip "driver for ${method} ${path} (${purpose}) is not bound to the contract yet"
}

scan_sink() {
  local rec="$1" sink_id what var tool
  IFS='|' read -r sink_id what var tool <<<"$rec"
  local id="sink:${sink_id}" out="${SCRATCH}/${sink_id}.out" rc=0
  : >"$out"
  case "$sink_id" in
    stdout-*)
      local unit="${sink_id#stdout-}"
      docker compose -p "${!var}" logs --no-color --no-log-prefix --since "$WINDOW" "$unit" \
        >"$out" 2>/dev/null || rc=$?
      ;;
    alloy-buffer)
      find "${!var}" -type f -size -64M -print0 2>/dev/null \
        | xargs -0 -r cat >"$out" 2>/dev/null || rc=$?
      ;;
    loki)
      # Pull the window and match locally: sending a canary as a Loki query term would plant the
      # very token this gate looks for.
      curl --silent --fail --max-time 20 --get "${!var%/}/loki/api/v1/query_range" \
        --data-urlencode 'query={service=~".+"}' --data-urlencode "since=${WINDOW}" \
        --data-urlencode 'limit=5000' >"$out" 2>/dev/null || rc=$?
      ;;
    prometheus-labels)
      curl --silent --fail --max-time 20 "${!var%/}/api/v1/labels" \
        >"${SCRATCH}/labels.json" 2>/dev/null || rc=$?
      if [[ "$rc" -eq 0 ]]; then
        local label
        while IFS= read -r label; do
          [[ -n "$label" ]] || continue
          curl --silent --fail --max-time 20 \
            "${!var%/}/api/v1/label/${label}/values" >>"$out" 2>/dev/null || rc=$?
        done < <(python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["data"]))' \
          <"${SCRATCH}/labels.json" 2>/dev/null)
      fi
      ;;
    tempo-traces)
      curl --silent --fail --max-time 20 "${!var%/}/api/search?limit=500" >"$out" 2>/dev/null \
        || rc=$?
      ;;
    postgres-audit)
      psql "${!var}" --no-psqlrc --tuples-only --no-align --quiet -c \
        'select row_to_json(t) from (select * from audit_log order by 1 desc limit 2000) t' \
        >"$out" 2>/dev/null || rc=$?
      if [[ "$rc" -eq 0 ]]; then
        psql "${!var}" --no-psqlrc --tuples-only --no-align --quiet -c \
          'select row_to_json(t) from (select * from run_events order by 1 desc limit 2000) t' \
          >>"$out" 2>/dev/null || rc=$?
      fi
      ;;
    rabbitmq-bodies)
      record "$id" skip "no non-destructive body reader: consuming a message would mutate ${what}"
      return
      ;;
    redis-keys)
      redis-cli -u "${!var}" --scan --count 1000 >"$out" 2>/dev/null || rc=$?
      ;;
    *)
      record "$id" skip "no reader is implemented for ${what}"
      return
      ;;
  esac
  if [[ "$rc" -ne 0 ]]; then
    record "$id" skip "the reader for ${what} failed (exit ${rc}) - this sink was not verified"
    return
  fi
  local findings=0 report="${SCRATCH}/${sink_id}.findings"
  if ! python3 "${SCRATCH}/match.py" "${SCRATCH}/tokens.tsv" "$sink_id" "$sink_id" \
    <"$out" >"$report"; then
    findings="$(wc -l <"$report" | tr -d ' ')"
  fi
  if [[ "$findings" -gt 0 ]]; then
    # Locator, field path, class and transform only - columns 1..5 of the report never hold the
    # matched text, because the matcher does not emit it.
    local summary
    summary="$(cut -f2,3,4,5 "$report" | sort -u | tr '\t' '/' | tr '\n' ' ')"
    record "$id" fail "${findings} canary occurrence(s) at: ${summary}"
    return
  fi
  record "$id" pass "scanned ${what}: no canary occurrence in any transform"
}

# ------------------------------------------------------------------------------------------ main

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --list-canaries) LIST_MODE="canaries"; shift ;;
    --list-sinks) LIST_MODE="sinks"; shift ;;
    --list-stages) LIST_MODE="stages"; shift ;;
    --self-test) LIST_MODE="self-test"; shift ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) EXECUTE=true; shift ;;
    --i-understand-production) PROD_ACK=true; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --window) [[ $# -ge 2 ]] || die_misuse "--window needs a duration"; WINDOW="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"
      REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

if [[ -z "$REPO_ROOT" ]]; then
  REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fi
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

# Listing modes are introspection, like --help: they emit no gate result object at all, so no
# consumer can read a "status":"pass" out of them.
case "$LIST_MODE" in
  canaries)
    printf 'canary classes (%d) - values are generated per run and embed the run marker\n' \
      "${#CANARY_CLASSES[@]}"
    printf '%s\n' "${CANARY_CLASSES[@]}"
    exit 0 ;;
  sinks)
    printf 'scanned sinks (%d)\n' "${#LOG_SINKS[@]}"
    printf '%s\n' "${LOG_SINKS[@]}"
    printf '\nallowed sinks (%d) - excluded on purpose\n' "${#ALLOWED_SINKS[@]}"
    printf '%s\n' "${ALLOWED_SINKS[@]}"
    exit 0 ;;
  stages)
    printf 'pipeline stages (%d)\n' "${#PIPELINE_STAGES[@]}"
    printf '%s\n' "${PIPELINE_STAGES[@]}"
    exit 0 ;;
esac

command -v python3 >/dev/null 2>&1 || die_misuse "python3 is required to match and to emit JSON"
if [[ "$LIST_MODE" != "self-test" ]]; then
  [[ -n "$TARGET" ]] || die_misuse "--target <env> is required; this gate never guesses a target"
  case "$TARGET" in
    *prod*|*production*|*live*)
      [[ "$PROD_ACK" == true ]] || die_misuse \
        "target '${TARGET}' looks like production; add --i-understand-production" ;;
  esac
fi

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

if [[ "$LIST_MODE" == "self-test" ]]; then
  generate_canaries
  write_token_file
  write_matcher
  # No gate result object is emitted here, so a self-test can never be read as a gate pass.
  self_test_matcher || exit 1
  exit 0
fi

log "${SCRIPT_NAME}: target='${TARGET}' window='${WINDOW}' execute=${EXECUTE}"

generate_canaries
write_token_file
write_matcher
# The marker is printed because a reviewer needs to correlate a finding with a run. The canary
# VALUES derived from it are never printed.
log "${SCRIPT_NAME}: run marker ${RUN_MARKER} (${#CANARY_CLASSES[@]} canary classes generated)"

check_allowlist_source
check_redaction_enforced

SCANNABLE_SINKS=()
DRIVABLE_STAGES=()
for sink_rec in "${LOG_SINKS[@]}"; do preflight_sink "$sink_rec"; done
for stage_rec in "${PIPELINE_STAGES[@]}"; do preflight_stage "$stage_rec"; done

if [[ "$EXECUTE" != true ]]; then
  log "${SCRIPT_NAME}: preflight only. Plan if re-run with --yes:"
  log "  inject ${#CANARY_CLASSES[@]} canary class(es) through ${#DRIVABLE_STAGES[@]} drivable"
  log "  stage(s), then scan ${#SCANNABLE_SINKS[@]} reachable sink(s) of ${#LOG_SINKS[@]}."
  if [[ "$UNATTEMPTED" -gt 0 || "$FAILURES" -gt 0 ]]; then
    verdict_canaries
    conclude
  fi
  log "${SCRIPT_NAME}: every sink and stage is reachable; re-run with --yes to execute the gate"
  exit 2
fi

for stage_rec in ${DRIVABLE_STAGES[@]+"${DRIVABLE_STAGES[@]}"}; do inject_stage "$stage_rec"; done
for sink_rec in ${SCANNABLE_SINKS[@]+"${SCANNABLE_SINKS[@]}"}; do scan_sink "$sink_rec"; done
verdict_canaries

conclude
