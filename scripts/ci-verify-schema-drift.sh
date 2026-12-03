#!/usr/bin/env bash
# Release gate: the live schema must be exactly what the migration chain produces on an empty
# database. Read-only against the target; it creates and drops its OWN scratch database and
# touches nothing else.
#
# WHY THIS EXISTS. On 2026-12-03 the dev database held `run_id uuid` while the chain declared
# `run_id text`, because migrations 0002-0006 were edited in place after being applied and the
# chain contains no `alter_column` anywhere. Every tool reported green: `alembic current` said
# `0006_audit_log`, which matched the files; `scripts/migrate-check.sh --offline` passed, because
# it parses the files and never looks at a database. The drift surfaced only when a later
# migration died on an incompatible foreign key. A stale database looked perfectly healthy.
#
# `alembic current` compares a VERSION STRING. This compares the SCHEMA. That is the whole point:
# a migration edited in place keeps its revision id, so the version string cannot express the
# change and no version check can ever catch it.
#
# Two failure modes, both real:
#   1. revision drift - the database is not at head (something was never applied)
#   2. schema drift   - the database IS at head, but its catalog differs from the chain's output
# The second is the dangerous one, and only this gate can see it.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
MIGRATIONS_DIR="packages/db/migrations"
JSON_OUTPUT=false
TARGET=""
SCRATCH_DB=""
KEEP_SCRATCH=false
SHOW_DIFF=true
PROBE_TIMEOUT="${SCHEMA_DRIFT_PROBE_TIMEOUT_SECONDS:-60}"
APPLY_TIMEOUT="${SCHEMA_DRIFT_APPLY_TIMEOUT_SECONDS:-600}"

# Named targets, allowlisted. production is absent on purpose: this gate CREATES a scratch
# database, which is not something to do on a production server by typing one flag. Run it
# against a restored copy instead, and say so in the record.
KNOWN_TARGETS=(dev test ci staging)

usage() {
  cat <<'TXT'
ci-verify-schema-drift.sh - assert the live schema equals what the migration chain produces

Usage:
  scripts/ci-verify-schema-drift.sh --target <env> [--json] [options]

Options:
  --help                 Show this help and exit 0. Touches nothing.
  --target <env>         dev | test | ci | staging. Required, never defaulted. production is
                         NOT on the allowlist: this gate creates a scratch database.
  --json                 Emit a machine-readable result on stdout (progress to stderr).
  --scratch-db NAME      Scratch database to create (default: docagent_drift_<pid>_<epoch>).
                         Refused if it already exists, so this gate can never overwrite a
                         database it did not create.
  --keep-scratch         Do not drop the scratch database. For debugging a reported drift.
  --no-diff              Report the counts but do not print the differing lines.
  --migrations-dir D     Migration root (default: packages/db/migrations).
  --repo-root DIR        Repository root (default: the parent of scripts/).

How it works
  1. Read DATABASE_URL by name. The value is never printed, logged or written to an artifact.
  2. Assert the chain has exactly one head, and that the live database is AT that head. Being
     behind head is reported as revision drift and is a failure, not a skip.
  3. Create a scratch database on the SAME server, apply the whole chain to it from empty, and
     fingerprint its catalog.
  4. Fingerprint the live database's catalog with the identical query set.
  5. Diff. Any difference at all is a failure.
  6. Drop the scratch database (unless --keep-scratch).

What the fingerprint covers
  Every column (table, name, type, nullability, generated), every constraint definition,
  row-level security enabled/forced per table, every policy predicate, every grant to a
  docagent_* role, every function and every non-internal trigger. It deliberately does NOT
  cover row data or sequence positions: a fingerprint line is a schema fact, never a tenant
  fact, so this gate's output is safe to attach to a CI run.

  Counts are reported but never compared. The drift that prompted this gate had the SAME fact
  count on both sides -- one constraint differing in its definition only -- so a count check
  would have passed it. The comparison is always line content.

Cluster role state, checked a different way
  Roles are cluster-level, not per-database, so the scratch database shares the live server's
  roles by construction and the live-vs-scratch diff is structurally blind to them. Table
  GRANTS are per-database and so they ARE in the diff above; roles, role attributes and role
  memberships are not, and cannot be.
  They are therefore checked against what the CHAIN DECLARES, by importing the declarations
  themselves (`tenancy_rls.ALL_ROLES` and `0013_app_role_login.CONNECTING_ROLES`) rather than
  restating them here, so this gate cannot drift from the migrations it checks. A docagent_*
  role, attribute or membership that no migration describes is a failure: on 2026-12-03 three
  login roles existed in the cluster that the chain did not yet describe, created by hand
  outside any migration, and nothing could see them.

  This also asserts that the CONNECTING role is not a superuser and does not hold BYPASSRLS.
  That check is the reason the rest matters: a superuser DSN bypasses every policy and grant
  verified above, so an inter-tenant leak test run as a superuser would pass against a database
  with no policies at all. Removing the attribute is an operator step with a written procedure
  (`packages/db/queries/pool.md` section 5a) and deliberately NOT something a migration can do, because
  the migration runs as that role and needs the attribute for its own DDL. Until the procedure
  is run, this gate is red, and that is the gate working.

Exit codes
  0  no drift: the live schema is exactly what the chain produces
  1  drift found - revision drift, schema drift, or a chain that cannot build from empty
  2  misuse or a missing prerequisite (no --target, no alembic, DATABASE_URL unset, no driver)
  3  the database named by DATABASE_URL is unreachable
TXT
}

CHECK_IDS=(); CHECK_STATUSES=(); CHECK_DETAILS=(); FAILURES=0

log() { printf '%s\n' "$*" >&2; }
record() {
  local id="$1" status="$2" detail="$3"
  CHECK_IDS+=("$id"); CHECK_STATUSES+=("$status"); CHECK_DETAILS+=("$detail")
  case "$status" in
    pass) log "  pass  ${id}" ;;
    fail) FAILURES=$((FAILURES + 1)); log "  FAIL  ${id}: ${detail}" ;;
    *) log "  ${status}  ${id}: ${detail}" ;;
  esac
}
die_misuse() { log "error: $*"; log "run '${SCRIPT_NAME} --help'"; exit 2; }
die_env() { log "error: $*"; exit 3; }

join_unit() { local IFS=$'\x1f'; printf '%s' "$*"; }
emit_json() {
  local status="pass"; [[ "$FAILURES" -gt 0 ]] && status="fail"
  _IDS="$(join_unit "${CHECK_IDS[@]+"${CHECK_IDS[@]}"}")" \
  _ST="$(join_unit "${CHECK_STATUSES[@]+"${CHECK_STATUSES[@]}"}")" \
  _DT="$(join_unit "${CHECK_DETAILS[@]+"${CHECK_DETAILS[@]}"}")" \
  python3 - "$SCRIPT_NAME" "$SCRIPT_VERSION" "$status" "$FAILURES" <<'PY'
import json, os, sys
name, version, status, failures = sys.argv[1:5]
def split(k):
    raw = os.environ.get(k, "")
    return raw.split("\x1f") if raw else []
print(json.dumps({
    "script": name, "version": version, "status": status, "failures": int(failures),
    "checks": [{"id": i, "status": s, "detail": d}
               for i, s, d in zip(split("_IDS"), split("_ST"), split("_DT"))],
}, indent=2))
PY
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --keep-scratch) KEEP_SCRATCH=true; shift ;;
    --no-diff) SHOW_DIFF=false; shift ;;
    --target) [[ $# -ge 2 ]] || die_misuse "--target needs an environment name"; TARGET="$2"; shift 2 ;;
    --scratch-db) [[ $# -ge 2 ]] || die_misuse "--scratch-db needs a name"; SCRATCH_DB="$2"; shift 2 ;;
    --migrations-dir) [[ $# -ge 2 ]] || die_misuse "--migrations-dir needs a directory"; MIGRATIONS_DIR="$2"; shift 2 ;;
    --repo-root) [[ $# -ge 2 ]] || die_misuse "--repo-root needs a directory"; REPO_ROOT="$2"; shift 2 ;;
    *) die_misuse "unknown argument: $1" ;;
  esac
done

[[ -n "$REPO_ROOT" ]] || REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[[ -d "$REPO_ROOT" ]] || die_misuse "repo root not found: ${REPO_ROOT}"
cd "$REPO_ROOT"

ALEMBIC_INI="${MIGRATIONS_DIR}/alembic.ini"
[[ -f "$ALEMBIC_INI" ]] || die_misuse "missing ${ALEMBIC_INI}"

[[ -n "$TARGET" ]] || die_misuse "no --target: this gate never picks an environment for you"
target_known=false
for k in "${KNOWN_TARGETS[@]}"; do [[ "$TARGET" == "$k" ]] && target_known=true; done
[[ "$target_known" == true ]] || die_misuse "unknown --target '${TARGET}'; allowed: ${KNOWN_TARGETS[*]} (production is deliberately absent: this gate creates a scratch database)"

[[ -n "${DATABASE_URL:-}" ]] || die_misuse "DATABASE_URL is not set (name only; the value is never printed by this gate)"

ALEMBIC=""
if [[ -x ".venv/bin/alembic" ]]; then ALEMBIC=".venv/bin/alembic"
elif command -v alembic >/dev/null 2>&1; then ALEMBIC="$(command -v alembic)"; fi
[[ -n "$ALEMBIC" ]] || die_misuse "no alembic executable (.venv/bin/alembic or alembic on PATH)"

PY_BIN=""
for cand in ".venv/bin/python" "$(command -v python3 || true)"; do
  [[ -n "$cand" && -x "$cand" ]] || continue
  if "$cand" -c 'import psycopg2' >/dev/null 2>&1; then PY_BIN="$cand"; break; fi
done
[[ -n "$PY_BIN" ]] || die_misuse "no python with psycopg2 available; this gate reads the catalog through it"

[[ -n "$SCRATCH_DB" ]] || SCRATCH_DB="docagent_drift_$$_$(date -u +%s)"
[[ "$SCRATCH_DB" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] \
  || die_misuse "--scratch-db must be a plain lowercase identifier; got '${SCRATCH_DB}'"

log "${SCRIPT_NAME}: target ${TARGET}, scratch database ${SCRATCH_DB}"

# ------------------------------------------------------------------ the fingerprint
# Defined once and used for BOTH databases, so the comparison cannot drift from itself.
FINGERPRINT_PY='
import os, re, sys, psycopg2
dsn = re.sub(r"^postgresql\+[a-z0-9_]+", "postgresql", os.environ["_FP_URL"])
out = []
c = psycopg2.connect(dsn)
cur = c.cursor()
cur.execute("""SELECT table_name, column_name, data_type, is_nullable, is_generated
  FROM information_schema.columns WHERE table_schema = %s AND table_name <> %s
  ORDER BY 1,2""", ("public", "alembic_version"))
for r in cur.fetchall(): out.append("COL %s.%s type=%s null=%s generated=%s" % r)
cur.execute("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
  FROM pg_constraint WHERE connamespace = to_regnamespace(%s) ORDER BY 1,2""", ("public",))
for r in cur.fetchall(): out.append("CON %s.%s %s" % r)
cur.execute("""SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = %s AND c.relkind = %s AND c.relname <> %s ORDER BY 1""",
  ("public", "r", "alembic_version"))
for r in cur.fetchall(): out.append("RLS %s enabled=%s forced=%s" % r)
cur.execute("""SELECT tablename, policyname, qual, with_check FROM pg_policies
  WHERE schemaname = %s ORDER BY 1,2""", ("public",))
for r in cur.fetchall(): out.append("POL %s.%s using=%s check=%s" % r)
cur.execute("""SELECT table_name, grantee, privilege_type
  FROM information_schema.role_table_grants WHERE table_schema = %s AND grantee LIKE %s
  ORDER BY 1,2,3""", ("public", "docagent%"))
for r in cur.fetchall(): out.append("GRANT %s %s %s" % r)
# Function BODIES, not just names. The body is the control: on 2026-12-03 the append-only
# trigger was rewritten to allow a lawful DELETE behind two GUCs, and a name-only fingerprint
# saw nothing change. Whitespace is collapsed so reindenting a migration is not reported as
# drift, while any change to a condition, a GUC name or an ERRCODE is.
cur.execute("""SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p
  JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s ORDER BY 1""", ("public",))
for name, body in cur.fetchall():
    out.append("FUNC %s %s" % (name, " ".join(body.split())))
cur.execute("""SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid) FROM pg_trigger t
  JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = %s AND NOT t.tgisinternal ORDER BY 1,2""", ("public",))
for tbl, tg, defn in cur.fetchall():
    out.append("TRIG %s.%s %s" % (tbl, tg, " ".join(defn.split())))
open(sys.argv[1], "w").write("\n".join(out) + "\n")
print(len(out))
'

fingerprint() { _FP_URL="$1" "$PY_BIN" -c "$FINGERPRINT_PY" "$2"; }

# Swap the database name in a URL without ever echoing the URL itself.
SWAP_PY='
import os
from urllib.parse import urlsplit, urlunsplit
u = urlsplit(os.environ["_SD_URL"])
print(urlunsplit((u.scheme, u.netloc, "/" + os.environ["_SD_DB"], u.query, u.fragment)))
'
swap_db() { _SD_URL="$1" _SD_DB="$2" "$PY_BIN" -c "$SWAP_PY"; }

WORK="$(mktemp -d)"
SCRATCH_CREATED=false
DROP_PY='
import os, re, psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
dsn = re.sub(r"^postgresql\+[a-z0-9_]+", "postgresql", os.environ["_AD_URL"])
c = psycopg2.connect(dsn); c.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
c.cursor().execute("DROP DATABASE IF EXISTS \"%s\"" % os.environ["_AD_DB"])
'
cleanup() {
  local rc=$?
  if [[ "$SCRATCH_CREATED" == true && "$KEEP_SCRATCH" != true ]]; then
    if _AD_URL="$DATABASE_URL" _AD_DB="$SCRATCH_DB" "$PY_BIN" -c "$DROP_PY" >/dev/null 2>&1; then
      log "  ..    scratch database ${SCRATCH_DB} dropped"
    else
      log "  WARN  could not drop scratch database ${SCRATCH_DB}; drop it by hand"
    fi
  elif [[ "$SCRATCH_CREATED" == true ]]; then
    log "  ..    scratch database ${SCRATCH_DB} KEPT (--keep-scratch)"
  fi
  rm -rf "$WORK"
  return $rc
}
trap cleanup EXIT

# ------------------------------------------------------------------ 1. revision drift
heads_raw="$(timeout "$PROBE_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" heads 2>&1)" \
  || die_env "could not read the revision heads through Alembic"
mapfile -t HEAD_LINES < <(grep -Eo '^[0-9a-z_]+' <<<"$heads_raw" | sort -u)
if [[ ${#HEAD_LINES[@]} -ne 1 ]]; then
  record "single_head" fail "${#HEAD_LINES[@]} heads: ${HEAD_LINES[*]-none}"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  exit 1
fi
HEAD_REVISION="${HEAD_LINES[0]}"
record "single_head" pass "head ${HEAD_REVISION}"

current_raw="$(timeout "$PROBE_TIMEOUT" "$ALEMBIC" -c "$ALEMBIC_INI" current 2>&1)" \
  || die_env "the database named by DATABASE_URL is unreachable"
CURRENT_REVISION="$(grep -Eo '^[0-9a-z_]+' <<<"$current_raw" | head -1 || true)"
if [[ "$CURRENT_REVISION" == "$HEAD_REVISION" ]]; then
  record "revision_drift" pass "database is at head ${HEAD_REVISION}"
else
  record "revision_drift" fail "database is at '${CURRENT_REVISION:-<none applied>}' but the chain's head is '${HEAD_REVISION}' - something was never applied; run scripts/migrate.sh"
fi

# ------------------------------------------------------------------ 2. build the expectation
SCRATCH_URL="$(swap_db "$DATABASE_URL" "$SCRATCH_DB")"
CREATE_PY='
import os, re, sys, psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
dsn = re.sub(r"^postgresql\+[a-z0-9_]+", "postgresql", os.environ["_CR_URL"])
db = os.environ["_CR_DB"]
c = psycopg2.connect(dsn); c.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
cur = c.cursor()
cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,))
if cur.fetchone():
    sys.stderr.write("refusing to reuse an existing database as scratch: %s\n" % db)
    sys.exit(1)
cur.execute("CREATE DATABASE \"%s\"" % db)
'
_CR_URL="$DATABASE_URL" _CR_DB="$SCRATCH_DB" "$PY_BIN" -c "$CREATE_PY" \
  || die_env "could not create the scratch database (the role needs CREATEDB, and the name must be free)"
SCRATCH_CREATED=true
record "scratch_created" pass "${SCRATCH_DB} created empty on the same server"

if ! DATABASE_URL="$SCRATCH_URL" timeout "$APPLY_TIMEOUT" \
     "$ALEMBIC" -c "$ALEMBIC_INI" upgrade head >"${WORK}/apply.log" 2>&1; then
  record "chain_applies_from_empty" fail "the chain FAILED to apply to an empty database; last line: $(tail -1 "${WORK}/apply.log")"
  [[ "$JSON_OUTPUT" == true ]] && emit_json
  log "${SCRIPT_NAME}: the chain cannot build a database from empty - fix that before drift"
  exit 1
fi
record "chain_applies_from_empty" pass "every revision applied to ${SCRATCH_DB} from empty"

# ------------------------------------------------------------------ 3. compare
EXPECTED_N="$(fingerprint "$SCRATCH_URL" "${WORK}/expected.txt")" \
  || die_env "could not fingerprint the scratch database"
LIVE_N="$(fingerprint "$DATABASE_URL" "${WORK}/live.txt")" \
  || die_env "could not fingerprint the live database"
log "  ..    expected ${EXPECTED_N} schema facts, live ${LIVE_N}"

if diff -q "${WORK}/expected.txt" "${WORK}/live.txt" >/dev/null 2>&1; then
  record "schema_drift" pass "live schema is identical to the chain's output (${LIVE_N} facts)"
else
  missing="$(comm -23 <(sort "${WORK}/expected.txt") <(sort "${WORK}/live.txt") | wc -l | tr -d ' ')"
  extra="$(comm -13 <(sort "${WORK}/expected.txt") <(sort "${WORK}/live.txt") | wc -l | tr -d ' ')"
  record "schema_drift" fail "${missing} fact(s) the chain declares are MISSING live; ${extra} fact(s) exist live that the chain does not declare"
  if [[ "$SHOW_DIFF" == true ]]; then
    log ""
    log "  --- declared by the chain, ABSENT live (first 40) ---"
    comm -23 <(sort "${WORK}/expected.txt") <(sort "${WORK}/live.txt") | head -40 \
      | while IFS= read -r l; do log "    - ${l}"; done
    log "  --- present live, NOT declared by the chain (first 40) ---"
    comm -13 <(sort "${WORK}/expected.txt") <(sort "${WORK}/live.txt") | head -40 \
      | while IFS= read -r l; do log "    + ${l}"; done
    log ""
  fi
fi

# ------------------------------------------------------------------ 4. cluster role state
# Not in the diff above, and it cannot be: roles are cluster-level, so both sides share them.
# Compared against the chain's OWN declarations, imported rather than restated.
ROLES_PY='
import importlib.util, json, os, re, sys, psycopg2

mig = os.path.join(os.environ["_RP_MIGRATIONS"], "")
sys.path.insert(0, mig)
import tenancy_rls  # noqa: E402  - resolved via the migrations dir, same as alembic env.py

groups = set(tenancy_rls.ALL_ROLES)
pairs = set()
v = os.path.join(mig, "versions", "0013_app_role_login.py")
if os.path.exists(v):
    spec = importlib.util.spec_from_file_location("m0013", v)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    pairs = {(a, b) for a, b in getattr(m, "CONNECTING_ROLES", ())}
logins = {a for a, _ in pairs}

dsn = re.sub(r"^postgresql\+[a-z0-9_]+", "postgresql", os.environ["_RP_URL"])
c = psycopg2.connect(dsn)
cur = c.cursor()
cur.execute("SELECT current_user")
me = cur.fetchone()[0]
cur.execute("""SELECT rolname, rolsuper, rolbypassrls, rolcanlogin, rolinherit,
  rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname LIKE %s ORDER BY 1""", ("docagent%",))
live = {r[0]: r[1:] for r in cur.fetchall()}
cur.execute("""SELECT r.rolname, g.rolname FROM pg_auth_members m
  JOIN pg_roles r ON r.oid = m.member JOIN pg_roles g ON g.oid = m.roleid
  WHERE g.rolname LIKE %s ORDER BY 1,2""", ("docagent%",))
live_pairs = {(a, b) for a, b in cur.fetchall()}

res = []
expected = groups | logins | {me}
extra = sorted(set(live) - expected)
missing = sorted((groups | logins) - set(live))
if extra or missing:
    res.append(["role_inventory", "fail",
                "undeclared role(s) in the cluster: %s; declared but absent: %s"
                % (extra or "none", missing or "none")])
else:
    res.append(["role_inventory", "pass",
                "%d docagent_* role(s), every one declared by the chain" % len(live)])

bad = []
for name in sorted(groups | logins):
    a = live.get(name)
    if a is None:
        continue
    sup, byp, login, inherit, cdb, crole = a
    if sup:
        bad.append("%s is SUPERUSER" % name)
    if byp:
        bad.append("%s has BYPASSRLS" % name)
    if cdb or crole:
        bad.append("%s holds CREATEDB/CREATEROLE" % name)
    if name in groups and login:
        bad.append("%s is a group role but can LOGIN" % name)
    if name in logins and not login:
        bad.append("%s is a connecting role but cannot LOGIN" % name)
    if name in logins and not inherit:
        bad.append("%s cannot inherit its group grants" % name)
res.append(["role_attributes", "fail" if bad else "pass",
            "; ".join(bad) if bad else "no app role holds superuser, BYPASSRLS or CREATE*"])

if pairs:
    p_extra = sorted(live_pairs - pairs)
    p_missing = sorted(pairs - live_pairs)
    if p_extra or p_missing:
        res.append(["role_memberships", "fail",
                    "undeclared membership(s): %s; declared but absent: %s"
                    % (p_extra or "none", p_missing or "none")])
    else:
        res.append(["role_memberships", "pass",
                    "%d membership(s), exactly as declared" % len(pairs)])

cur.execute("""SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s""", (me,))
row = cur.fetchone()
if row and (row[0] or row[1]):
    res.append(["connecting_role_least_privilege", "fail",
                "the connecting role is superuser=%s bypassrls=%s, so RLS and every grant "
                "verified above are BYPASSED at runtime. Follow packages/db/queries/pool.md section 5a; "
                "a migration cannot do this, it runs as this role." % (row[0], row[1])])
else:
    res.append(["connecting_role_least_privilege", "pass",
                "the connecting role is neither superuser nor BYPASSRLS"])
print(json.dumps(res))
'

if roles_json="$(_RP_URL="$DATABASE_URL" _RP_MIGRATIONS="$MIGRATIONS_DIR" "$PY_BIN" -c "$ROLES_PY" 2>"${WORK}/roles.err")"; then
  while IFS=$'\t' read -r rid rst rdt; do
    [[ -n "$rid" ]] && record "$rid" "$rst" "$rdt"
  done < <(printf '%s' "$roles_json" | python3 -c '
import json, sys
for i, s, d in json.load(sys.stdin):
    print("%s\t%s\t%s" % (i, s, d))
')
else
  record "cluster_roles" fail "could not read the cluster role state: $(tail -1 "${WORK}/roles.err")"
fi

[[ "$JSON_OUTPUT" == true ]] && emit_json
if [[ "$FAILURES" -gt 0 ]]; then
  log "${SCRIPT_NAME}: ${FAILURES} check(s) failed - the live database is NOT what the chain says"
  log "A migration edited in place keeps its revision id, so 'alembic current' cannot see this."
  exit 1
fi
log "${SCRIPT_NAME}: no drift - the live schema is exactly what the chain produces"
exit 0
