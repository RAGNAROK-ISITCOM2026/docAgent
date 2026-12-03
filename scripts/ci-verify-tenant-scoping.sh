#!/usr/bin/env bash
# CI gate: a repository, store or journal call must carry a tenant scope.
#
# services/api/app/policy/tenant.py makes the rule structural at RUNTIME -
# require_scoped() raises on a query with no tenant in its filters. This script is the other
# half the policy plan asks for: the same rule asserted STATICALLY, so an unscoped query is
# caught in review instead of in production. Read-only; parses source with Python's own ast
# module, imports nothing from the project, opens no socket and writes only to a scratch dir.
set -Eeuo pipefail

SCRIPT_NAME="$(basename "$0")"
SCRIPT_VERSION="1"

REPO_ROOT=""
JSON_OUTPUT=false
SELF_TEST=false
ROOTS=()

# Default scan roots. Tenant scoping is a property of the code that queries tenant data, so the
# application packages are scanned and test trees are not: a fake repository in a test is not a
# query against a tenant's rows. Add a root with --root when a new package gains one.
DEFAULT_ROOTS=(
  services/api/app
  services/shared/docagent_shared
  services/worker-agent
  services/worker-ocr
)

usage() {
  cat <<'TXT'
ci-verify-tenant-scoping.sh - assert statically that no repository call is built unscoped

Usage:
  scripts/ci-verify-tenant-scoping.sh [options]

Options:
  --help            Show this help and exit 0. Touches nothing.
  --json            Emit a machine-readable result on stdout (progress goes to stderr).
  --self-test       Plant known violations and known-good calls in a synthetic module in the
                    scratch directory, then assert the checker flags every violation and none
                    of the good calls. Scans no project file and emits no gate result - a green
                    self-test is not a green gate.
  --root DIR        Scan this directory instead of the defaults. Repeatable.
  --repo-root DIR   Repository root (default: the parent of scripts/).

What counts as a repository call
  A call on a receiver whose last name part is one of:
    repository repositories repo store stores journal journals backend dao table queryset
  Reading an attribute is not a call and is not checked.

What counts as a tenant scope (any one of these, found in a scope-bearing argument)
  1. require_scoped(...) - the preferred form, because it also asserts at runtime
  2. a tenant_id= / scope= / tenant_scope= keyword argument
  3. a filters= mapping with a literal "tenant_id" key whose value comes from the request
     context (str(context.tenant_id)), never from submitted input
  4. a call to a scope-enforcing helper, each of which puts the tenant in the filter itself:
     require_scoped (asserts it at runtime), scope_of, scoped_key (refuses a cache key without
     tenant + user + ACL version + corpus), derive_key, journal_row, build_filters (emits
     tenant_id + corpus_id + acl_any_of and re-asserts retrieval access)
  5. a local name bound, within the same function, to any of the above (up to 4 hops), which
     covers `filters = require_scoped(...)` and `record = JobRecord(tenant_id=...)`

  Scope-bearing arguments are every positional argument plus the keywords
  filters / tenant_id / scope / tenant_scope / record / row / key. A keyword that cannot be a
  scope (limit, cursor, note, ...) is ignored, so a tenant id smuggled into an unrelated
  argument does not satisfy this gate.

Findings
  unscoped_query          the call carries no tenant scope at all
  unscoped_filters        filters= was given without a "tenant_id" key and without require_scoped
  client_supplied_tenant  the "tenant_id" filter value does not come from the request context
  no_arguments            the call takes no argument that could carry a scope

  A finding reports file, line, receiver and method name only. Source text is never printed:
  a filter value can embed a document id or a user identifier.

Exit codes
  0  every repository call carries a tenant scope
  1  at least one unscoped call was found (the gate was violated)
  2  misuse, or a prerequisite is missing (no scan root exists)
  3  the environment is unavailable (python3 missing)

Not weakenable
  There is no --skip, no --allow and no environment variable that silences a finding. The only
  way to make this gate green is to scope the query.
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
    log "${SCRIPT_NAME}: ${FAILURES} unscoped repository call(s)"
    log "${SCRIPT_NAME}: scope the query with require_scoped() before it is executed"
    exit 1
  fi
  log "${SCRIPT_NAME}: every repository call carries a tenant scope"
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --json) JSON_OUTPUT=true; shift ;;
    --self-test) SELF_TEST=true; shift ;;
    --root) [[ $# -ge 2 ]] || die_misuse "--root needs a directory"; ROOTS+=("$2"); shift 2 ;;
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

command -v python3 >/dev/null 2>&1 || die_env "python3 is required to parse the source tree"

SCRATCH="$(mktemp -d)"
cleanup() {
  if [[ -n "${SCRATCH:-}" && -d "$SCRATCH" ]]; then
    find "$SCRATCH" -mindepth 1 -delete
    rmdir "$SCRATCH"
  fi
}
trap cleanup EXIT

CHECK_PY="${SCRATCH}/tenant_scope_check.py"
cat > "$CHECK_PY" <<'PY'
"""Flag repository/store/journal calls built without a tenant scope.

Prints one `file<TAB>line<TAB>receiver.method<TAB>finding` record per violation and exits 1 when
there is at least one. Source text is never printed: a filter value can embed a document id.
"""

import ast
import os
import sys

# The last name part of a receiver that performs a query. `self._backend` -> "backend".
RECEIVER_TOKENS = frozenset(
    {
        "repository",
        "repositories",
        "repo",
        "store",
        "stores",
        "journal",
        "journals",
        "backend",
        "dao",
        "table",
        "queryset",
    }
)

# Keywords that can carry a scope. Anything else (limit, cursor, note, ...) is ignored on
# purpose: a tenant id passed as an unrelated argument does not scope the query.
SCOPE_KEYWORDS = frozenset(
    {"filters", "tenant_id", "scope", "tenant_scope", "record", "row", "key"}
)

# Helpers that enforce the scope themselves, so a call to one IS a scope. Each entry is a
# reviewed decision: require_scoped asserts the tenant at runtime, scoped_key refuses a cache key
# without tenant + user + ACL version + corpus, and build_filters emits tenant_id + corpus_id +
# acl_any_of and re-asserts retrieval access before returning. Adding a name here means proving
# the helper cannot return an unscoped filter set.
SCOPE_HELPERS = frozenset(
    {
        "require_scoped",
        "scope_of",
        "scoped_key",
        "derive_key",
        "journal_row",
        "build_filters",
    }
)

# Names that ARE the scope. `context` is deliberately absent: handing a repository the whole
# request context is not the same as putting the tenant in the WHERE clause.
SCOPE_NAMES = frozenset({"tenant_id", "scope", "tenant_scope"})

MAX_HOPS = 4


def receiver_name(node):
    """The receiver of `a.b.method(...)`, normalised to its last name part."""
    if not isinstance(node, ast.Attribute):
        return None
    value = node.value
    if isinstance(value, ast.Name):
        raw = value.id
    elif isinstance(value, ast.Attribute):
        raw = value.attr
    else:
        return None
    token = raw.strip("_").lower().split("_")[-1]
    return raw if token in RECEIVER_TOKENS else None


def called_name(node):
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def from_context(node):
    """True when the expression reads the tenant off a server-side scope object."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == "tenant_id":
            return True
        if isinstance(sub, ast.Call) and called_name(sub) in SCOPE_HELPERS:
            return True
        if isinstance(sub, ast.Name) and sub.id in SCOPE_NAMES:
            return True
    return False


def bears_scope(node, env, hops=0):
    if hops > MAX_HOPS:
        return False
    if from_context(node):
        return True
    for sub in ast.walk(node):
        if isinstance(sub, ast.keyword) and sub.arg in SCOPE_NAMES:
            return True
        if isinstance(sub, ast.Constant) and sub.value == "tenant_id":
            return True
    # Resolve local names: `filters = require_scoped(...)`, `record = JobRecord(tenant_id=...)`.
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in env and bears_scope(env[sub.id], env, hops + 1):
            return True
    return False


def filters_finding(value, env):
    """A filters= mapping is where the tenant actually reaches the WHERE clause."""
    if not bears_scope(value, env, 0):
        return "unscoped_filters"
    resolved = value
    hops = 0
    while isinstance(resolved, ast.Name) and resolved.id in env and hops <= MAX_HOPS:
        resolved = env[resolved.id]
        hops += 1
    if isinstance(resolved, ast.Dict):
        for key, item in zip(resolved.keys, resolved.values):
            if isinstance(key, ast.Constant) and key.value == "tenant_id":
                # The value must come from the request context, never from submitted input:
                # a client-chosen tenant_id in a WHERE clause is a cross-tenant read.
                return None if from_context(item) else "client_supplied_tenant"
        return "unscoped_filters"
    return None


class Scope:
    """Local name -> bound expression, per function body. Nested functions inherit the outer map."""

    def __init__(self, parent=None):
        self.env = dict(parent.env) if parent else {}

    def bind(self, node):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            return
        if node.value is None:
            return
        for target in targets:
            if isinstance(target, ast.Name):
                self.env[target.id] = node.value


class Checker(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.findings = []
        self.scopes = [Scope()]

    @property
    def env(self):
        return self.scopes[-1].env

    def _enter(self, node):
        scope = Scope(self.scopes[-1])
        # A parameter named for the scope IS the scope: `async def current(self, tenant_id)`.
        args = node.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
            if arg.arg in SCOPE_NAMES:
                scope.env[arg.arg] = ast.Name(id=arg.arg, ctx=ast.Load())
        self.scopes.append(scope)
        for stmt in ast.walk(node):
            scope.bind(stmt)
        self.generic_visit(node)
        self.scopes.pop()

    def visit_FunctionDef(self, node):
        self._enter(node)

    def visit_AsyncFunctionDef(self, node):
        self._enter(node)

    def visit_Module(self, node):
        for stmt in node.body:
            self.scopes[-1].bind(stmt)
        self.generic_visit(node)

    def visit_Call(self, node):
        receiver = receiver_name(node.func)
        if receiver is not None:
            self._check(node, receiver)
        self.generic_visit(node)

    def _check(self, node, receiver):
        method = node.func.attr
        where = f"{receiver}.{method}"
        keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        candidates = list(node.args) + [
            value for name, value in keywords.items() if name in SCOPE_KEYWORDS
        ]
        if not candidates:
            self.findings.append((node.lineno, where, "no_arguments"))
            return
        if "filters" in keywords:
            finding = filters_finding(keywords["filters"], self.env)
            if finding:
                self.findings.append((node.lineno, where, finding))
            return
        if not any(bears_scope(candidate, self.env, 0) for candidate in candidates):
            self.findings.append((node.lineno, where, "unscoped_query"))


def check_file(path):
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source, filename=path)
    checker = Checker(path)
    checker.visit(tree)
    return checker.findings


def python_files(roots):
    for root in roots:
        if os.path.isfile(root) and root.endswith(".py"):
            yield root
            continue
        for base, dirs, names in os.walk(root):
            dirs[:] = [
                d
                for d in sorted(dirs)
                if d not in {"__pycache__", "tests", ".venv", "node_modules"}
                and not d.endswith(".egg-info")
            ]
            for name in sorted(names):
                if name.endswith(".py"):
                    yield os.path.join(base, name)


def main(argv):
    roots = argv[1:]
    if not roots:
        print("no scan root given", file=sys.stderr)
        return 2
    total = 0
    scanned = 0
    for path in python_files(roots):
        scanned += 1
        for lineno, where, finding in check_file(path):
            total += 1
            print(f"{path}\t{lineno}\t{where}\t{finding}")
    print(f"#scanned\t{scanned}", file=sys.stderr)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
PY

# A checker that misses a planted violation would make every scan below a false pass, so the
# checker is itself tested. Runs entirely on a synthetic module in the scratch directory.
self_test() {
  local fixture="${SCRATCH}/planted_violations.py" report="${SCRATCH}/self-test.findings"
  cat > "$fixture" <<'PY'
"""Synthetic fixture. Every call the checker must flag is marked with a trailing comment."""


async def violation_no_tenant_in_filters(context, repository, document_id):
    return await repository.get(filters={"document_id": document_id})  # BAD unscoped_filters


async def violation_no_filters_at_all(context, repository):
    return await repository.list()  # BAD no_arguments


async def violation_other_tenant_from_input(repository, body):
    return await repository.get(filters={"tenant_id": body.chosen})  # BAD client_supplied


async def violation_scope_in_an_unrelated_argument(context, repository, document_id):
    return await repository.get(note=str(context.tenant_id), key=document_id)  # BAD unscoped


async def violation_filters_name_bound_unscoped(context, repository, document_id):
    filters = {"document_id": document_id}
    return await repository.get(filters=filters)  # BAD unscoped_filters


async def violation_journal_without_tenant(journal, run_id):
    return await journal.since(run_id=run_id, after=0)  # BAD no scope keyword


async def good_require_scoped_inline(context, repository, require_scoped, document_id):
    return await repository.get(
        filters=require_scoped(
            {"tenant_id": str(context.tenant_id), "document_id": document_id}, context=context
        )
    )


async def good_require_scoped_via_name(context, repository, require_scoped):
    filters = require_scoped({"tenant_id": str(context.tenant_id)}, context=context)
    return await repository.list(filters=filters, limit=25, cursor=None)


async def good_tenant_keyword(context, store, key):
    return await store.get(tenant_id=str(context.tenant_id), key=key)


async def good_record_carrying_the_tenant(context, repository, build, job_id):
    record = build(job_id=job_id, tenant_id=str(context.tenant_id))
    return await repository.insert(record)


async def good_dict_literal_from_context(context, repository, run_id):
    return await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})


def good_attribute_read_is_not_a_call(store):
    return store.proven
PY

  local rc=0
  python3 "$CHECK_PY" "$fixture" >"$report" 2>/dev/null || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - the checker found none of the planted violations"
    return 1
  fi

  local expected found
  expected="$(grep -c '# BAD' "$fixture")"
  found="$(wc -l < "$report" | tr -d ' ')"
  if [[ "$found" -ne "$expected" ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - expected ${expected} finding(s), got ${found}"
    cut -f2,3,4 "$report" >&2
    return 1
  fi

  # Each planted violation carries a `# BAD` marker; no correctly scoped call may be reported.
  local missed=() wrong=()
  while IFS= read -r lineno; do
    cut -f2 "$report" | grep -qx -- "$lineno" || missed+=("$lineno")
  done < <(grep -n '# BAD' "$fixture" | cut -d: -f1)
  while IFS=$'\t' read -r _ lineno _ _; do
    sed -n "${lineno}p" "$fixture" | grep -q '# BAD' || wrong+=("$lineno")
  done <"$report"

  if [[ ${#missed[@]} -gt 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - planted violation(s) missed at line(s): ${missed[*]}"
    return 1
  fi
  if [[ ${#wrong[@]} -gt 0 ]]; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - a scoped call was flagged at line(s): ${wrong[*]}"
    return 1
  fi

  # A finding must locate the defect, never quote the query.
  if grep -qE 'document_id"|body\.chosen' "$report"; then
    log "${SCRIPT_NAME}: SELF-TEST FAILED - a finding quoted the query it flagged"
    return 1
  fi

  log "${SCRIPT_NAME}: self-test passed - ${expected} planted violation(s) detected by line and"
  log "${SCRIPT_NAME}: finding code, every correctly scoped call left alone, no query text echoed."
  log "${SCRIPT_NAME}: this proves the CHECKER, NOT the tree. The gate did not execute."
  return 0
}

log "${SCRIPT_NAME}: repo=${REPO_ROOT} self_test=${SELF_TEST}"

if [[ "$SELF_TEST" == true ]]; then
  # No gate result object is emitted here, so a self-test can never be read as a gate pass.
  self_test || exit 1
  exit 0
fi

if [[ ${#ROOTS[@]} -eq 0 ]]; then
  for candidate in "${DEFAULT_ROOTS[@]}"; do
    [[ -d "$candidate" ]] && ROOTS+=("$candidate")
  done
fi
if [[ ${#ROOTS[@]} -eq 0 ]]; then
  die_misuse "none of the default scan roots exists (${DEFAULT_ROOTS[*]}) - nothing to assert"
fi

# The checker must prove itself before its verdict on the tree is worth anything.
if self_test >/dev/null 2>&1; then
  record checker-self-test pass "the checker detects a planted unscoped query"
else
  record checker-self-test fail "the checker failed its own self-test - run with --self-test"
  finish
fi

REPORT="${SCRATCH}/findings.tsv"
RC=0
python3 "$CHECK_PY" "${ROOTS[@]}" >"$REPORT" 2>"${REPORT}.err" || RC=$?
if [[ "$RC" -gt 1 ]]; then
  die_misuse "the checker could not parse the tree: $(head -c 300 "${REPORT}.err" | tr '\n' ' ')"
fi

SCANNED="$(sed -n 's/^#scanned\t//p' "${REPORT}.err" | tail -n 1)"
record files-scanned pass "${SCANNED:-0} source file(s) under: ${ROOTS[*]}"

if [[ ! -s "$REPORT" ]]; then
  record repository-calls-scoped pass "no repository call lacks a tenant scope"
  finish
fi

while IFS=$'\t' read -r path lineno where finding; do
  [[ -z "$path" ]] && continue
  record "repository-calls-scoped[${path}:${lineno}]" fail "${where} -> ${finding}"
done <"$REPORT"

log ""
log "${SCRIPT_NAME}: fix by putting the tenant in the query itself, e.g."
log "${SCRIPT_NAME}:   scope = {\"tenant_id\": str(context.tenant_id)}"
log "${SCRIPT_NAME}:   filters = require_scoped(scope, context=context)"
log "${SCRIPT_NAME}:   row = await repository.get(filters=filters)"
finish
