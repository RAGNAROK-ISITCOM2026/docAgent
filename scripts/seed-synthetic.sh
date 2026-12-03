#!/usr/bin/env bash
# Load synthetic development seeds. MUTATES data. Refuses any target that is not on the
# explicit non-production allowlist.
#
# The refusal is an allowlist, not a blocklist: a target is loaded only when its name AND the
# host inside DATABASE_URL are both listed as non-production. An unrecognised target is
# refused, so a new production host is safe by default instead of dangerous by default.
#
# Seeds are SYNTHETIC. They contain no real personal data: no client document, no real name,
# email, address or identifier. The purity gate below asserts that before anything is loaded,
# and it reports file, line and field name only - never a value.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
SEEDS_DIR="packages/db/migrations/seeds/dev"
JSON_OUTPUT=false
TARGET=""
CONFIRMED=false
GENERATE=false
CHECK_ONLY=false
OUT_DIR=""
PROBE_TIMEOUT="${SEED_PROBE_TIMEOUT_SECONDS:-30}"
LOAD_TIMEOUT="${SEED_LOAD_TIMEOUT_SECONDS:-300}"

# Non-production targets, allowlisted. 'staging' and 'production' are deliberately absent:
# seeds never touch an environment that holds real tenant data.
ALLOWED_TARGETS=(dev test ci local)

# Hosts considered non-production. Override with SEED_ALLOWED_DB_HOSTS (space separated).
DEFAULT_ALLOWED_HOSTS="localhost 127.0.0.1 ::1 db postgres docagent-db-dev docagent-db-test"

# RFC 2606 / RFC 6761 reserved names: the only domains a fixture may use.
RESERVED_DOMAINS='example\.com|example\.org|example\.net|example\.edu|example\.invalid'
RESERVED_DOMAINS="${RESERVED_DOMAINS}|example\.test|localhost|\.invalid|\.test|\.example"

PURITY_HEADER='SYNTHETIC-FIXTURE: generated, no real personal data'

# Identifier shapes refused in a fixture, with the label used when reporting a hit.
ID_SHAPE_PATTERNS=('[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}' '\+[0-9]{8,15}' '[0-9]{13,19}')
ID_SHAPE_LABELS=('IBAN-like' 'international-phone-like' 'long-digit-run')

usage() {
  cat <<'TXT'
seed-synthetic.sh - load synthetic dev seeds; refuses anything but an allowlisted target

Usage:
  scripts/seed-synthetic.sh --target <env> --yes [options]
  scripts/seed-synthetic.sh --check-only [--seeds-dir D]
  scripts/seed-synthetic.sh --generate [--out DIR]

Options:
  --help             Show this help and exit 0. Touches nothing.
  --target <env>     dev | test | ci | local. Required. This is an ALLOWLIST: staging and
                     production are not on it and cannot be forced by any flag.
  --yes              Confirm the mutation. Without it the plan is printed and the script
                     exits non-zero.
  --generate         Write a fresh, obviously fictitious seed file and exit. Loads nothing.
  --check-only       Run the seed purity gate and exit. No target, no database, no
                     mutation - this is the form CI calls.
  --out DIR          Destination for --generate (default: packages/db/migrations/seeds/dev).
  --json             Emit a machine-readable result on stdout (progress to stderr).
  --seeds-dir D      Seed directory to load (default: packages/db/migrations/seeds/dev).
  --repo-root DIR    Repository root (default: the parent of scripts/).

Fail-closed rules
  1. --target must be on the allowlist above. An unknown name is refused, never guessed.
  2. The host inside DATABASE_URL must be on the non-production host allowlist
     (SEED_ALLOWED_DB_HOSTS, default: localhost 127.0.0.1 ::1 db postgres
     docagent-db-dev docagent-db-test). The host is never printed.
  3. Every seed file must carry the line
       SYNTHETIC-FIXTURE: generated, no real personal data
     in its first five lines, and every address-shaped string in it must use an RFC 2606 /
     RFC 6761 reserved domain (example.com, example.invalid, .test, ...). A seed carrying
     anything that could be a real identifier fails the gate and nothing is loaded.
  4. The target database must already hold the schema, and every existing tenant row must
     carry the SYNTHETIC marker. Seeding over data that does not look synthetic is refused:
     production data is never copied into a development environment, and a development seed
     is never written over real rows.

DATABASE_URL is read by name. It is passed to psql through the environment, not on the
command line, so it never appears in the process list, and it is never printed or logged.

Inputs (names only; no value is ever printed)
  DATABASE_URL                  target database; required unless --generate
  SEED_ALLOWED_DB_HOSTS         non-production host allowlist
  SEED_PROBE_TIMEOUT_SECONDS    default 30
  SEED_LOAD_TIMEOUT_SECONDS     default 300

Exit codes
  0  seeds loaded, or --generate wrote a file
  1  a gate failed: impure seed, or the target holds non-synthetic data, or the load failed
  2  misuse or a missing prerequisite: target not allowlisted, no --yes, host not
     allowlisted, no seed file, no psql, DATABASE_URL unset, schema not migrated
  3  the database named by DATABASE_URL is unreachable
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
die_gate() { log "error: $*"; exit 1; }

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

# Extracts only the host from a connection URI. The result is used for comparison and is
# never printed: a hostname identifies a customer's deployment.
url_host() {
  local url="$1" rest
  rest="${url#*://}"
  rest="${rest##*@}"
  rest="${rest%%/*}"
  rest="${rest%%\?*}"
  if [[ "$rest" == \[*\]* ]]; then
    rest="${rest#\[}"
    rest="${rest%%\]*}"
  else
    rest="${rest%%:*}"
  fi
  printf '%s' "$rest"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --yes) CONFIRMED=true; shift ;;
    --generate) GENERATE=true; shift ;;
    --check-only) CHECK_ONLY=true; shift ;;
    --target)
      [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"
      TARGET="$2"; shift 2 ;;
    --out)
      [[ $# -ge 2 ]] || die_misuse "--out needs a directory"
      OUT_DIR="$2"; shift 2 ;;
    --seeds-dir)
      [[ $# -ge 2 ]] || die_misuse "--seeds-dir needs a directory"
      SEEDS_DIR="$2"; shift 2 ;;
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
command -v timeout >/dev/null 2>&1 || die_env "coreutils 'timeout' is required to bound the load"

# ------------------------------------------------------------------ generator
# Everything below is invented on the spot and visibly so: FICTIF/SYNTHETIC markers,
# sequential identifiers, and RFC 2606 reserved domains that cannot route anywhere.
write_generated_seed() {
  local out="$1" file="$1/0001_synthetic_tenants_users_documents.sql" i
  mkdir -p "$out"
  [[ -e "$file" ]] && die_misuse "${file} already exists - this script never overwrites a seed"
  {
    printf -- '-- %s\n' "$PURITY_HEADER"
    printf -- '-- Written by scripts/seed-synthetic.sh --generate. Fictitious by construction:\n'
    printf -- '-- every name carries a SYNTHETIC/FICTIF marker, every identifier is sequential,\n'
    printf -- '-- every address uses an RFC 2606 reserved domain that cannot route. Nothing here\n'
    printf -- '-- comes from a real tenant, a real person, or a real document.\n'
    printf -- '-- Column lists are indicative (db/README.md section 3): align them with the\n'
    printf -- '-- applied schema before loading. ON CONFLICT DO NOTHING keeps it re-runnable.\n'
    printf -- '\n'
    for i in 1 2; do
      printf -- "INSERT INTO tenants (id, name) VALUES\n"
      printf -- "  ('00000000-0000-4000-8000-00000000000%s', 'SYNTHETIC Tenant Fictif %s')\n" \
        "$i" "$i"
      printf -- "  ON CONFLICT DO NOTHING;\n\n"
    done
    for i in 1 2 3; do
      printf -- "INSERT INTO app_users (id, tenant_id, email, display_name) VALUES\n"
      printf -- "  ('00000000-0000-4000-8000-10000000000%s',\n" "$i"
      printf -- "   '00000000-0000-4000-8000-000000000001',\n"
      printf -- "   'synthetic-user-%04d@example.invalid',\n" "$i"
      printf -- "   'SYNTHETIC Utilisateur Fictif %04d')\n" "$i"
      printf -- "  ON CONFLICT DO NOTHING;\n\n"
    done
    printf -- "-- Documents are pointers only: no bytes, no excerpt, no filename of a real file.\n"
    for i in 1 2; do
      printf -- "INSERT INTO documents (id, tenant_id, title, sensitivity) VALUES\n"
      printf -- "  ('00000000-0000-4000-8000-20000000000%s',\n" "$i"
      printf -- "   '00000000-0000-4000-8000-000000000001',\n"
      printf -- "   'SYNTHETIC Document Fictif %04d / SYNTHETIC wathiqa %04d',\n" "$i" "$i"
      printf -- "   'sensitive')\n"
      printf -- "  ON CONFLICT DO NOTHING;\n\n"
    done
  } > "$file"
  log "${SCRIPT_NAME}: wrote ${file}"
  log "It is synthetic by construction and contains no real personal data."
  printf '%s\n' "$file"
}

if [[ "$GENERATE" == true ]]; then
  [[ -n "$TARGET" ]] && die_misuse "--generate writes a file and loads nothing; drop --target"
  write_generated_seed "${OUT_DIR:-$SEEDS_DIR}"
  exit 0
fi

# ------------------------------------------------------------------ seed discovery
[[ -d "$SEEDS_DIR" ]] || die_misuse "${SEEDS_DIR} does not exist; generate one with
 '${SCRIPT_NAME} --generate'"
mapfile -t SEED_FILES < <(find "$SEEDS_DIR" -maxdepth 1 -type f -name '*.sql' | sort)
if [[ ${#SEED_FILES[@]} -eq 0 ]]; then
  die_misuse "no *.sql under ${SEEDS_DIR} - nothing to load is a missing prerequisite, not a
 success. Generate one with '${SCRIPT_NAME} --generate'"
fi
log "${SCRIPT_NAME}: ${#SEED_FILES[@]} seed file(s) under ${SEEDS_DIR}"

# ------------------------------------------------------------------ allowlist, before anything
print_plan() {
  log ""
  log "PLAN"
  log "  target          : ${TARGET:-<none given>}"
  log "  seeds           : ${SEEDS_DIR}"
  log "  database        : the value of DATABASE_URL (withheld on purpose)"
  log "  action          : psql --single-transaction -f <each seed file>"
  log "  load timeout    : ${LOAD_TIMEOUT}s"
  log "  confirmed       : ${CONFIRMED}"
  log ""
}

if [[ "$CHECK_ONLY" != true && -z "$TARGET" ]]; then
  print_plan
  die_misuse "no --target. Allowed (allowlist, not a blocklist): ${ALLOWED_TARGETS[*]}"
fi
if [[ "$CHECK_ONLY" == true && -n "$TARGET" ]]; then
  die_misuse "--check-only loads nothing; drop --target"
fi

if [[ "$CHECK_ONLY" != true ]]; then
target_allowed=false
for allowed in "${ALLOWED_TARGETS[@]}"; do
  [[ "$TARGET" == "$allowed" ]] && target_allowed=true
done
if [[ "$target_allowed" != true ]]; then
  die_misuse "refusing --target '${TARGET}': it is not on the non-production allowlist
 (${ALLOWED_TARGETS[*]}). Seeds never touch staging or production, and no flag overrides this."
fi

if [[ "$CONFIRMED" != true ]]; then
  print_plan
  die_misuse "no --yes: nothing was loaded"
fi

[[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is not set (name only; the value is
 never printed by this script)"

HOST="$(url_host "${DATABASE_URL}")"
[[ -n "$HOST" ]] || die_misuse "could not read a host from DATABASE_URL; refusing (fail closed)"
read -r -a ALLOWED_HOSTS <<<"${SEED_ALLOWED_DB_HOSTS:-$DEFAULT_ALLOWED_HOSTS}"
host_allowed=false
for allowed in "${ALLOWED_HOSTS[@]}"; do
  [[ "$HOST" == "$allowed" ]] && host_allowed=true
done
if [[ "$host_allowed" != true ]]; then
  die_misuse "refusing: the host inside DATABASE_URL is not on the non-production allowlist
 (the host is withheld on purpose). If that host really is a development database, add its
 name to SEED_ALLOWED_DB_HOSTS; the default list is: ${DEFAULT_ALLOWED_HOSTS}"
fi
record "target.allowlist" pass "target '${TARGET}' and its host are both allowlisted"
fi

# ------------------------------------------------------------------ purity gate
# Static, tool-free, and run before anything touches a database: an impure fixture is a
# finding on its own, and CI asserts it with --check-only on a host that has no psql.
run_purity_gate() {
for seed in "${SEED_FILES[@]}"; do
  base="$(basename "$seed")"
  problems=()

  if ! head -5 "$seed" | grep -qF "$PURITY_HEADER"; then
    problems+=("missing the '${PURITY_HEADER}' header in the first five lines")
  fi

  # Address-shaped strings must use a reserved domain. Only line numbers are reported.
  mapfile -t addr_lines < <(grep -nEo '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' "$seed" \
    | grep -Ev "@([A-Za-z0-9.-]*)(${RESERVED_DOMAINS})" | cut -d: -f1 | sort -un || true)
  if [[ ${#addr_lines[@]} -gt 0 ]]; then
    problems+=("${#addr_lines[@]} line(s) carry an address outside the RFC 2606 reserved
 domains (lines ${addr_lines[*]}; the values are withheld on purpose)")
  fi

  # Shapes that are a real identifier whatever the surrounding column is called.
  for index in "${!ID_SHAPE_PATTERNS[@]}"; do
    pattern="${ID_SHAPE_PATTERNS[$index]}"
    if grep -Eq -- "$pattern" "$seed"; then
      hits="$(grep -Ec -- "$pattern" "$seed" || true)"
      problems+=("${hits} line(s) match a ${ID_SHAPE_LABELS[$index]} shape; the match is
 withheld. A fixture must not carry anything that could be a real identifier.")
    fi
  done

  if [[ ${#problems[@]} -eq 0 ]]; then
    record "seed.purity[${base}]" pass "synthetic header present, reserved domains only"
  else
    record "seed.purity[${base}]" fail "${problems[*]}"
  fi
done
}

run_purity_gate
if [[ "$FAILURES" -gt 0 ]]; then
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  die_gate "the seed purity gate failed; nothing was loaded"
fi

if [[ "$CHECK_ONLY" == true ]]; then
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: ${#SEED_FILES[@]} seed file(s) are synthetic; nothing was loaded"
  exit 0
fi

command -v psql >/dev/null 2>&1 || die_misuse "psql is not installed; install the PostgreSQL
 client package for this host (postgresql-client / postgresql-libs) and re-run"

# ------------------------------------------------------------------ target state
# DATABASE_URL travels in PGDATABASE, which libpq accepts as a conninfo/URI, so the
# credential never appears in the process list the way 'psql <url>' would.
psql_run() {
  PGDATABASE="${DATABASE_URL}" timeout "$1" psql --no-psqlrc -v ON_ERROR_STOP=1 \
    -At "${@:2}"
}

if ! probe="$(psql_run "$PROBE_TIMEOUT" -c 'SELECT 1' 2>&1)" || [[ "$probe" != "1" ]]; then
  die_env "the database named by DATABASE_URL is unreachable (host and credentials withheld)"
fi
record "database.reachable" pass "SELECT 1 answered"

if ! table_present="$(psql_run "$PROBE_TIMEOUT" -c \
  "SELECT to_regclass('public.tenants') IS NOT NULL" 2>&1)"; then
  die_env "could not inspect the target schema"
fi
if [[ "$table_present" != "t" ]]; then
  die_misuse "the target has no 'tenants' table: apply migrations first with
 'scripts/migrate.sh --target ${TARGET} --yes'. Seeding an unmigrated database is a missing
 prerequisite, not a pass."
fi

if ! foreign="$(psql_run "$PROBE_TIMEOUT" -c \
  "SELECT count(*) FROM tenants WHERE name NOT LIKE 'SYNTHETIC%'" 2>&1)"; then
  die_env "could not count existing tenant rows"
fi
if [[ "$foreign" != "0" ]]; then
  record "target.synthetic_only" fail "${foreign} tenant row(s) are not marked SYNTHETIC"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  die_gate "refusing to seed: this database holds rows that do not look synthetic. A
 development seed is never written over data that could be real."
fi
record "target.synthetic_only" pass "every existing tenant row is marked SYNTHETIC"

# ------------------------------------------------------------------ load
for seed in "${SEED_FILES[@]}"; do
  base="$(basename "$seed")"
  set +e
  load_out="$(PGDATABASE="${DATABASE_URL}" timeout "$LOAD_TIMEOUT" psql --no-psqlrc \
    -v ON_ERROR_STOP=1 --single-transaction -q -f "$seed" 2>&1)"
  load_status=$?
  set -e
  if [[ "$load_status" -eq 0 ]]; then
    record "seed.load[${base}]" pass "applied in a single transaction"
  else
    # psql's message can quote a row value, so it is summarised, not reproduced.
    record "seed.load[${base}]" fail "psql exited ${load_status}; $(wc -l <<<"$load_out") \
line(s) of output withheld because it can quote row values"
  fi
done

[[ "$JSON_OUTPUT" == true ]] && emit_json

if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed"
  exit 1
fi
log "${SCRIPT_NAME}: ${#SEED_FILES[@]} synthetic seed file(s) loaded into ${TARGET}"
exit 0
