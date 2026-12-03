#!/usr/bin/env bash
# Summarise provider spend per tenant against its configured budget.
#
# The report carries identifiers, token counts, durations, costs and error
# codes. It never carries a prompt, a completion, a user question, a document
# excerpt, a filename or an email - and it refuses to run if the usage snapshot
# it is handed contains such a field, because a report cannot be made safe by
# dropping a column it should never have received.
#
# It also states plainly whether the budget is ENFORCED or merely reported. A
# budget enforced only in a report is not a budget.
#
# Read-only: no provider is called, no run is stopped, nothing is written
# outside the optional --out-dir.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
USAGE_FILE=""
FROM_DB=false
TENANT_FILTER=""
PERIOD_FROM=""
PERIOD_TO=""
JSON_OUTPUT=false
LIST_FIELDS=false
OUT_DIR=""
DB_TIMEOUT=30

# ---------------------------------------------------------------------------
# The ONLY fields this report may carry. Anything not on this list does not
# reach stdout, a file, or the JSON result.
# ---------------------------------------------------------------------------
REPORT_FIELDS=(
  tenant_id            # identifier, for billing and audit - never for scoring
  period_start
  period_end
  currency
  provider_id
  model_id
  call_count
  input_tokens
  output_tokens
  total_tokens
  duration_ms_p50
  duration_ms_p95
  cost
  error_codes          # code -> count, never an error message body
  budget_ceiling
  budget_source        # NAME of the configured ceiling, never its value
  budget_consumed_pct
  over_budget
  enforcement_mode     # live | reporting-only
  enforcement_source
)

# ---------------------------------------------------------------------------
# Fields that must never appear in a usage snapshot. Finding one is a privacy
# defect in the producer, reported by JSON path and field name only.
# A per-user breakdown is on this list on purpose: cost is accounted per
# tenant, and identifiers exist for security and audit, never to score people.
# ---------------------------------------------------------------------------
FORBIDDEN_FIELDS=(
  prompt prompts messages completion completions response responses
  question questions answer content text excerpt snippet passage chunk
  document_title title filename file_name path email user_email user_name
  user_id actor_email subject ip ip_address api_key key secret token
)

# A budget ceiling comes from configuration, by reference, not from a literal
# in this script.
BUDGET_CEILING_REF_VAR="PROVIDER_BUDGET_CEILING_REF"

usage() {
  cat <<'TXT'
cost-report.sh - provider spend per tenant against its configured budget

Usage:
  scripts/cost-report.sh --usage FILE [options]
  scripts/cost-report.sh --from-db --from <ISO> --to <ISO> [options]
  scripts/cost-report.sh --list-fields
  scripts/cost-report.sh --help

Options:
  --usage FILE      Usage snapshot to summarise (JSON, schema
                    docagent.provider-usage.v1). The offline path, used by CI.
  --from-db         Aggregate from PostgreSQL via psql using DATABASE_URL.
                    SELECTs only, and only the columns listed under --list-fields.
  --from ISO        Period start (UTC, ISO-8601). Required with --from-db.
  --to ISO          Period end (UTC, ISO-8601). Required with --from-db.
  --tenant ID       Restrict the report to one tenant_id.
  --out-dir DIR     Also write report.txt and result.json into DIR.
  --list-fields     Print the allowed and forbidden field lists; exit 0. Read-only.
  --json            Machine-readable result on stdout; the human table and progress
                    go to stderr.
  --repo-root DIR   Repository root (default: the parent of scripts/).

Snapshot shape (docagent.provider-usage.v1)
  {"schema":"docagent.provider-usage.v1","period_start":"<ISO>","period_end":"<ISO>",
   "currency":"EUR",
   "enforcement":{"mode":"live|reporting-only","source":"<policy object or flag>",
                  "verified_at":"<ISO>"},
   "tenants":[{"tenant_id":"...","budget_ceiling":250.0,
     "budget_source":"PROVIDER_BUDGET_CEILING_REF",
     "usage":[{"provider_id":"...","model_id":"...","call_count":12,
       "input_tokens":1000,"output_tokens":400,"duration_ms_p50":800,
       "duration_ms_p95":2400,"cost":1.23,"error_codes":{"429":2}}]}]}

Checks that make this report trustworthy, each able to fail the run
  snapshot-no-forbidden-field  the snapshot carries no prompt, completion, question,
                               excerpt, filename, email or per-user field. A hit is
                               reported as a JSON path and a field name; the value is
                               never printed, logged or written.
  budget-ceiling-configured    every tenant with spend has a ceiling. No ceiling means
                               unbounded provider spend, which is a failure, not a gap.
  budget-not-exceeded          no tenant is over its ceiling.
  budget-enforcement-live      enforcement.mode is "live". If it is "reporting-only",
                               this check FAILS and the report says so in its header:
                               a budget enforced only in a report is not enforced.

Exit codes
  0  the report was produced and every check above passed
  1  a check failed (forbidden field, missing ceiling, tenant over budget, or
     enforcement that is not live)
  2  misuse, or a missing prerequisite (no --usage and no --from-db, no psql,
     no python, unreadable or malformed snapshot)
  3  the environment is unavailable (--from-db and PostgreSQL unreachable)

This script never prints a prompt, a response, a user question or a document
excerpt, and never produces a per-user breakdown.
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
  "$PYTHON_BIN" - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" \
    "${SCRATCH}/summary.json" <<'PY'
import json, os, sys

name, version, status, failures, summary_path = sys.argv[1:6]


def split(key):
    raw = os.environ.get(key, "")
    return raw.split("\x1f") if raw else []


summary = {}
try:
    with open(summary_path, "r", encoding="utf-8") as handle:
        summary = json.load(handle)
except (OSError, json.JSONDecodeError):
    summary = {}

print(json.dumps({
    "script": name,
    "version": version,
    "status": status,
    "failures": int(failures),
    "summary": summary,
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
  printf '%s\n' "Fields this report may carry"
  for field in "${REPORT_FIELDS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Fields that must never appear in a usage snapshot"
  for field in "${FORBIDDEN_FIELDS[@]}"; do
    printf '  %s\n' "$field"
  done
  printf '\n%s\n' "Budget ceilings are configured by reference: ${BUDGET_CEILING_REF_VAR}"
  printf '%s\n' "Cost is accounted per tenant. There is no per-user breakdown."
}

write_aggregate_sql() {
  cat > "${SCRATCH}/aggregate.sql" <<'SQL'
-- Provider spend per tenant for a period. SELECT only, and only non-content
-- columns: llm_calls holds ids, model, token counts, duration, cost and error
-- code, so there is no prompt or completion to exclude here by accident.
select json_build_object(
  'schema', 'docagent.provider-usage.v1',
  'period_start', :'period_from',
  'period_end', :'period_to',
  'currency', coalesce(max(c.currency), 'EUR'),
  'enforcement', json_build_object(
    'mode', coalesce(max(e.enforcement_mode), 'unknown'),
    'source', coalesce(max(e.source), 'not recorded'),
    'verified_at', coalesce(max(e.verified_at)::text, 'never')),
  'tenants', coalesce((
    select json_agg(t) from (
      select json_build_object(
        'tenant_id', k.tenant_id,
        'budget_ceiling', q.budget_ceiling,
        'budget_source', q.budget_source,
        'usage', (
          select json_agg(json_build_object(
            'provider_id', u.provider_id,
            'model_id', u.model_id,
            'call_count', u.call_count,
            'input_tokens', u.input_tokens,
            'output_tokens', u.output_tokens,
            'duration_ms_p50', u.duration_ms_p50,
            'duration_ms_p95', u.duration_ms_p95,
            'cost', u.cost,
            'error_codes', u.error_codes))
          from llm_calls_usage_per_tenant u
          where u.tenant_id = k.tenant_id
            and u.period_start >= :'period_from'
            and u.period_end <= :'period_to')) as t
      from (select distinct tenant_id from llm_calls_usage_per_tenant
            where period_start >= :'period_from'
              and period_end <= :'period_to') k
      left join tenant_quotas q on q.tenant_id = k.tenant_id) t), '[]'::json))::text
from llm_calls_currency c, budget_enforcement_state e;
SQL
}

aggregate_from_db() {
  local out="$1"
  command -v psql >/dev/null 2>&1 || die_misuse "psql is required for --from-db"
  [[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is unset"
  [[ -n "$PERIOD_FROM" && -n "$PERIOD_TO" ]] || die_misuse "--from and --to are required"
  if ! timeout "$DB_TIMEOUT" psql "$DATABASE_URL" -Atqc 'select 1' >/dev/null 2>&1; then
    die_env "PostgreSQL unreachable via DATABASE_URL - no usage was read"
  fi
  write_aggregate_sql
  if ! timeout "$DB_TIMEOUT" psql "$DATABASE_URL" -Atq -v ON_ERROR_STOP=1 \
      -v "period_from=${PERIOD_FROM}" -v "period_to=${PERIOD_TO}" \
      -f "${SCRATCH}/aggregate.sql" > "$out" 2>"${SCRATCH}/aggregate.err"; then
    log "the usage aggregation query failed - that is schema drift, not zero spend"
    log "expected relations: llm_calls_usage_per_tenant, tenant_quotas,"
    log "budget_enforcement_state (see db/README.md and services/api/app/llm/)"
    exit 2
  fi
  [[ -s "$out" ]] || die_misuse "the usage aggregation returned nothing at all"
}

# --- argument parsing ------------------------------------------------------

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --list-fields) LIST_FIELDS=true; shift ;;
    --from-db) FROM_DB=true; shift ;;
    --usage) [[ $# -ge 2 ]] || die_misuse "--usage needs a file"; USAGE_FILE="$2"; shift 2 ;;
    --tenant)
      [[ $# -ge 2 ]] || die_misuse "--tenant needs an id"; TENANT_FILTER="$2"; shift 2 ;;
    --from) [[ $# -ge 2 ]] || die_misuse "--from needs a timestamp"; PERIOD_FROM="$2"; shift 2 ;;
    --to) [[ $# -ge 2 ]] || die_misuse "--to needs a timestamp"; PERIOD_TO="$2"; shift 2 ;;
    --out-dir) [[ $# -ge 2 ]] || die_misuse "--out-dir needs a directory"; OUT_DIR="$2"; shift 2 ;;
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

resolve_python || die_misuse \
  "python3 or .venv/bin/python is required to summarise the usage snapshot"

if [[ -n "$USAGE_FILE" && "$FROM_DB" == true ]]; then
  die_misuse "--usage and --from-db are mutually exclusive"
fi
if [[ -z "$USAGE_FILE" && "$FROM_DB" != true ]]; then
  log "error: no usage data to summarise"
  log "pass --usage FILE (a docagent.provider-usage.v1 snapshot), or --from-db"
  log "with DATABASE_URL, --from and --to."
  log "no provider has been called and no llm_calls table exists yet, so there"
  log "is no spend to report: this is exit 2, not a zero-cost report."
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

SNAPSHOT="${SCRATCH}/usage.json"
if [[ "$FROM_DB" == true ]]; then
  aggregate_from_db "$SNAPSHOT"
else
  [[ -f "$USAGE_FILE" ]] || die_misuse "usage snapshot not found: ${USAGE_FILE}"
  [[ -s "$USAGE_FILE" ]] || die_misuse "usage snapshot is empty: ${USAGE_FILE}"
  cp -- "$USAGE_FILE" "$SNAPSHOT"
fi

export _REPORT_FIELDS="$(join_unit "${REPORT_FIELDS[@]}")"
export _FORBIDDEN_FIELDS="$(join_unit "${FORBIDDEN_FIELDS[@]}")"

cat > "${SCRATCH}/summarise.py" <<'PY'
"""Summarise provider spend per tenant. Allowlist in, allowlist out.

Writes the human table to report.txt, the machine summary to summary.json, and
one TSV check line per gate on stdout. A forbidden field is reported as a JSON
path and a field name - its value is never read into the output.
"""
import json
import os
import sys

SCHEMA = "docagent.provider-usage.v1"


def envlist(key):
    raw = os.environ.get(key, "")
    return [x for x in raw.split("\x1f") if x] if raw else []


ALLOWED = set(envlist("_REPORT_FIELDS"))
FORBIDDEN = {f.lower() for f in envlist("_FORBIDDEN_FIELDS")}

checks = []


def emit(check_id, ok, detail=""):
    # On a pass the findings list is empty, so a detail ending in a colon would
    # read as a claim with nothing behind it.
    if ok and detail.rstrip().endswith(":"):
        detail = ""
    checks.append((check_id, "pass" if ok else "fail", detail))


def iter_keys(node, path="$"):
    if isinstance(node, dict):
        for key, value in node.items():
            yield path, key
            yield from iter_keys(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from iter_keys(value, f"{path}[{index}]")


def check_forbidden(snapshot):
    hits = []
    for path, key in iter_keys(snapshot):
        if key.lower() in FORBIDDEN:
            hits.append(f"{path}.{key}")
    emit("snapshot-no-forbidden-field", not hits,
         "the usage snapshot carries field(s) a cost report must never receive: "
         + ", ".join(sorted(set(hits))))
    return not hits


def number(value, default=0):
    return value if isinstance(value, (int, float)) and value >= 0 else default


def main():
    path, scratch, tenant_filter = sys.argv[1], sys.argv[2], sys.argv[3]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"snapshot-parse\tfail\tcould not read the snapshot: "
              f"{exc.__class__.__name__}")
        sys.exit(2)
    if not isinstance(snapshot, dict):
        print("snapshot-parse\tfail\tsnapshot root is not an object")
        sys.exit(2)

    emit("snapshot-schema", snapshot.get("schema") == SCHEMA,
         f"schema must be {SCHEMA}")
    clean = check_forbidden(snapshot)

    enforcement = snapshot.get("enforcement")
    enforcement = enforcement if isinstance(enforcement, dict) else {}
    mode = str(enforcement.get("mode") or "unknown")
    source = str(enforcement.get("source") or "not recorded")
    # The whole point of this check: a ceiling that only shows up in a report
    # does not stop a run, so it does not cap spend.
    emit("budget-enforcement-live", mode == "live",
         f"budget enforcement is '{mode}' (source: {source}) - a budget enforced "
         "only in reporting is not enforced")

    currency = str(snapshot.get("currency") or "unknown")
    rows, tenants_summary = [], []
    no_ceiling, over_budget = [], []

    tenants = snapshot.get("tenants")
    tenants = tenants if isinstance(tenants, list) else []
    for tenant in tenants:
        if not isinstance(tenant, dict):
            continue
        tid = str(tenant.get("tenant_id") or "<no tenant_id>")
        if tenant_filter and tid != tenant_filter:
            continue
        ceiling = tenant.get("budget_ceiling")
        ceiling_value = ceiling if isinstance(ceiling, (int, float)) else None
        spend = 0.0
        calls = tokens_in = tokens_out = 0
        error_codes = {}
        usage = tenant.get("usage")
        usage = usage if isinstance(usage, list) else []
        for row in usage:
            if not isinstance(row, dict):
                continue
            cost = float(number(row.get("cost")))
            spend += cost
            calls += int(number(row.get("call_count")))
            tokens_in += int(number(row.get("input_tokens")))
            tokens_out += int(number(row.get("output_tokens")))
            codes = row.get("error_codes")
            if isinstance(codes, dict):
                for code, count in codes.items():
                    if isinstance(count, int) and count >= 0:
                        error_codes[str(code)] = error_codes.get(str(code), 0) + count
            rows.append({
                "tenant_id": tid,
                "provider_id": str(row.get("provider_id") or "<none>"),
                "model_id": str(row.get("model_id") or "<none>"),
                "call_count": int(number(row.get("call_count"))),
                "input_tokens": int(number(row.get("input_tokens"))),
                "output_tokens": int(number(row.get("output_tokens"))),
                "duration_ms_p50": int(number(row.get("duration_ms_p50"))),
                "duration_ms_p95": int(number(row.get("duration_ms_p95"))),
                "cost": round(cost, 4),
            })
        if ceiling_value is None and (spend > 0 or calls > 0):
            no_ceiling.append(tid)
        pct = None
        if ceiling_value:
            pct = round(100.0 * spend / ceiling_value, 1)
            if spend > ceiling_value:
                over_budget.append(f"{tid} ({pct}%)")
        tenants_summary.append({
            "tenant_id": tid,
            "call_count": calls,
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "cost": round(spend, 4),
            "currency": currency,
            "budget_ceiling": ceiling_value,
            "budget_source": str(tenant.get("budget_source") or "not recorded"),
            "budget_consumed_pct": pct,
            "over_budget": bool(ceiling_value and spend > ceiling_value),
            "error_codes": error_codes,
        })

    emit("budget-ceiling-configured", not no_ceiling,
         "tenant(s) with spend and no configured ceiling (unbounded spend): "
         + ", ".join(no_ceiling))
    emit("budget-not-exceeded", not over_budget,
         "tenant(s) over budget: " + ", ".join(over_budget))

    header = (
        f"Provider spend per tenant  period {snapshot.get('period_start', '?')}"
        f" -> {snapshot.get('period_end', '?')}  currency {currency}\n"
        f"Budget enforcement: {mode.upper()}"
        + ("" if mode == "live" else "  <-- NOT ENFORCED: this report does not cap spend")
        + f"  (source: {source})\n"
    )
    lines = [header]
    lines.append(
        f"{'tenant_id':<20} {'provider':<18} {'model':<18} {'calls':>7} "
        f"{'in_tok':>10} {'out_tok':>10} {'p95_ms':>8} {'cost':>10}"
    )
    for row in rows:
        lines.append(
            f"{row['tenant_id']:<20} {row['provider_id']:<18} {row['model_id']:<18} "
            f"{row['call_count']:>7} {row['input_tokens']:>10} "
            f"{row['output_tokens']:>10} {row['duration_ms_p95']:>8} "
            f"{row['cost']:>10.4f}"
        )
    lines.append("")
    lines.append(
        f"{'tenant_id':<20} {'tokens':>12} {'cost':>10} {'ceiling':>10} "
        f"{'used%':>7}  state"
    )
    for item in tenants_summary:
        ceiling = "none" if item["budget_ceiling"] is None else f"{item['budget_ceiling']:.2f}"
        pct = "n/a" if item["budget_consumed_pct"] is None else f"{item['budget_consumed_pct']}"
        state = "OVER BUDGET" if item["over_budget"] else "within budget"
        if item["budget_ceiling"] is None:
            state = "NO CEILING - unbounded"
        lines.append(
            f"{item['tenant_id']:<20} {item['total_tokens']:>12} "
            f"{item['cost']:>10.4f} {ceiling:>10} {pct:>7}  {state}"
        )
    if not tenants_summary:
        lines.append("no tenant matched - no spend to report")
    lines.append("")
    lines.append("Identifiers, counts, durations and costs only. No prompt, no "
                 "response, no question, no excerpt. No per-user breakdown.")
    if not clean:
        lines.append("WARNING: the snapshot carried a forbidden field. Field "
                     "locations are listed in the checks; no value was copied here.")

    with open(os.path.join(scratch, "report.txt"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    summary = {
        "period_start": snapshot.get("period_start"),
        "period_end": snapshot.get("period_end"),
        "currency": currency,
        "enforcement_mode": mode,
        "enforcement_source": source,
        "tenants": tenants_summary,
    }
    # Only allowlisted keys may leave this script.
    for item in summary["tenants"]:
        for key in list(item):
            if key not in ALLOWED:
                del item[key]
    with open(os.path.join(scratch, "summary.json"), "w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2)
    for check_id, status, detail in checks:
        print(f"{check_id}\t{status}\t{detail}")


main()
PY

log "${SCRIPT_NAME}: summarising provider spend per tenant"
SUMMARISE_RC=0
"$PYTHON_BIN" "${SCRATCH}/summarise.py" "$SNAPSHOT" "$SCRATCH" "$TENANT_FILTER" \
  > "${SCRATCH}/checks.tsv" || SUMMARISE_RC=$?
if [[ "$SUMMARISE_RC" -eq 2 ]]; then
  log "error: the usage snapshot could not be parsed - no report was produced"
  while IFS=$'\t' read -r cid cstatus cdetail; do
    [[ -z "$cid" ]] && continue
    log "  ${cstatus}  ${cid}: ${cdetail}"
  done < "${SCRATCH}/checks.tsv"
  exit 2
fi
if [[ "$SUMMARISE_RC" -ne 0 ]]; then
  die_misuse "the summariser exited ${SUMMARISE_RC} - no report was produced"
fi

while IFS=$'\t' read -r cid cstatus cdetail; do
  [[ -z "$cid" ]] && continue
  record "$cid" "$cstatus" "$cdetail"
done < "${SCRATCH}/checks.tsv"

if [[ ${#CHECK_IDS[@]} -eq 0 ]]; then
  die_misuse "the summariser produced no check at all - nothing was verified"
fi

# The human table goes to stdout, or to stderr when --json owns stdout.
if [[ "$JSON_OUTPUT" == true ]]; then
  cat -- "${SCRATCH}/report.txt" >&2
else
  cat -- "${SCRATCH}/report.txt"
fi

if [[ -n "$OUT_DIR" ]]; then
  mkdir -p "$OUT_DIR"
  cp -- "${SCRATCH}/report.txt" "${OUT_DIR}/report.txt"
  cp -- "${SCRATCH}/summary.json" "${OUT_DIR}/summary.json"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json
if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed - read the report with that in mind"
  exit 1
fi
log "${SCRIPT_NAME}: report produced, every tenant within an enforced budget"
exit 0
