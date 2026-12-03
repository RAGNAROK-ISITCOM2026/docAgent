# baseline — gate-inter-tenant

| field | value |
| --- | --- |
| metric | the inter-tenant leak gate's verdict: every cross-tenant attack must be refused |
| gate | `scripts/tenant-leak-test.sh` |
| unit | verdict; plus `attacks attempted / attacks enumerated` |
| direction | only "every enumerated attack attempted and refused" is a pass |
| **current value** | **`unverified by execution` — 0 of 44 attacks attempted** |
| measurement date | 2026-12-03 |
| recorded by | teammate H (wave 2) |

> **This gate is still open.** A second, much NARROWER measurement now exists and does not close
> it: the PostgreSQL layer is verified by execution — see "The SQL layer, verified by execution"
> at the end of this file. The 44 attacks above are against the HTTP, WebSocket, broker,
> object-store and vector surfaces, and none has been attempted. A passing layer is not a passing
> gate, and the layer that passed is the backstop rather than the primary control.

## What was run

```
bash scripts/tenant-leak-test.sh                 # exit 2 - refuses to guess a target
bash scripts/tenant-leak-test.sh --target dev    # exit 3 - read-only preflight, no --yes
```

```
tenant-leak-test.sh: attacks=44 attempted=0 succeeded=0
tenant-leak-test.sh: unattempted=62 (an unattempted attack is not a passed one)
tenant-leak-test.sh: GATE DID NOT EXECUTE - the inter-tenant gate remains open.
```

Exit **3** (environment unavailable), not 0 and not 1. The gate's own wording is the right
wording: an unattempted attack is not a passed one. It was not run with `--yes`, so nothing was
written to any stack.

## Why it could not execute — three independent reasons, measured

1. **No fixtures.** 15 variables unset: `DOCAGENT_TENANT_A_ID`, `DOCAGENT_TENANT_B_ID`, the two
   tenant tokens, the platform-admin token, and the 10 resource identifiers the attacks target.
   Without a seeded two-tenant corpus there is nothing to attempt a cross-tenant read against.
2. **No surfaces.** 8 of 8 skipped: `DOCAGENT_API_BASE_URL`, `DOCAGENT_EDGE_BASE_URL`,
   `DOCAGENT_WS_URL`, `DOCAGENT_RABBITMQ_MGMT_URL`, `S3_ENDPOINT` and `QDRANT_URL` are unset, and
   `psql` and `redis-cli` are not installed on this host. All 8 positive controls skipped with
   them — and a gate whose positive controls did not run cannot distinguish "refused" from
   "unreachable".
3. **A defect in the gate itself.** See below. This one does not go away when a stack appears.

A partial dev stack *is* running on this host (`docagent-dev-pg`, `-redis`, `-mq`, `-edge`,
`-tinyauth`, and uvicorn on `127.0.0.1:8000`), so reason 2 is a matter of configuration. Reasons
1 and 3 are not.

## DEFECT in the gate — it cannot reach exit 0 even with a complete stack

`scripts/tenant-leak-test.sh:361`:

```bash
contract_present() {
  [[ -f packages/contracts/openapi.yaml || -f packages/contracts/openapi.json ]]
}
```

Neither path exists. The OpenAPI document is at **`packages/contracts/openapi/api-v1.yaml`** —
`openapi` is a *directory*. So `enumeration:api-contract` always skips with "packages/contracts
has no OpenAPI document; HTTP attempts cannot be formed", and because the script requires every
expected item to pass, **the gate can never return 0 regardless of the environment**.

Two consequences, and the second is worse than the first:

- No HTTP attack can be formed from the contract, so 25 of the 44 attacks are unreachable.
- The script's **drift guard is dead**. Its own comment says "a contract path that no attack
  targets is an unguarded entry point. A new endpoint therefore turns this gate red instead of
  quietly widening the attack surface." That guard has never run, so every route added this wave —
  including `GET /exports/{id}`, `GET /exports/{id}/manifest` and the three `/admin/corpora`
  routes — joined the API without the gate noticing.

`scripts/erasure-e2e-test.sh:521` has the same wrong path.

`scripts/` is teammate G's; this is reported in `handoff.md`, not fixed here. The fix is the path.

## What the repository does verify about inter-tenant isolation today

Not nothing, and not the gate:

- `services/api/tests/security/test_inter_tenant.py` and `test_404_not_403.py` — the ACL predicate
  and the not-found-not-forbidden rule, as functions.
- `services/api/tests/transport/` — over real HTTP on the mounted app: another tenant's run,
  report, document and rights request all answer **404**, a `Remote-Tenant` header naming a
  non-member tenant is refused `tenant_not_member`, a replay record belonging to another tenant is
  refused `replay_not_scoped`, and the SSE/WebSocket streams refuse a foreign run.
- `db/tests/test_tenancy_rls.py` — the RLS policies, the database half.

These are unit and transport evidence for one deployment unit each. The gate's job is the
cross-store, cross-surface claim — Redis key shapes, RabbitMQ bodies, object storage prefixes,
Qdrant filters — and **none of that is covered anywhere**.

## What would make this a pass

A target environment, a seeded two-tenant corpus, `psql` and `redis-cli` available, the six
surface URLs set, the contract path in the script fixed, then
`scripts/tenant-leak-test.sh --target <env> --yes` returning 0 with 44/44 attempted and refused
and 8/8 positive controls passing.

## The SQL layer, verified by execution — 2026-12-03, recorded by W7

A different and much smaller claim than the gate above, kept in the same file so the two cannot
be confused with each other.

| field | value |
| --- | --- |
| what was measured | the deployed row-level-security policies from `db/migrations/tenancy_rls.py` |
| how | `services/api/tests/integration/test_tenant_isolation_sql.py`, real PostgreSQL |
| **result** | **10 of 10 tests passed; 8 tables; 0 cross-tenant rows returned** |
| schema revision | `0014_lawful_delete_hatches` |
| role the policy was evaluated as | `docagent_api_login` (`NOSUPERUSER NOBYPASSRLS`, member of `docagent_api`) |
| server | PostgreSQL 17.6 (alpine), dev cluster |
| commit | `e6a6203`, **working tree dirty** — waves 2/3 uncommitted |

What it proves, per assertion, with no tenant predicate in the statement unless stated:

| probe | result |
| --- | --- |
| seed visible to the owner (the control that makes the zeroes mean something) | rows present in all 8 tables |
| `docagent.tenant_id` unset, `SELECT count(*) FROM <t>` | **0** on every RLS-protected table |
| `docagent.tenant_id` set to `''` | **0**, and **no** `invalid input syntax for uuid` — the `NULLIF` holds |
| GUC = A, `tenant_id = B` named explicitly | **0** |
| GUC = A, `tenant_id IN (A, B)` | only A's rows — a widened predicate cannot widen the result |
| GUC = A, `INSERT` stamped with B | refused, `new row violates row-level security policy` |
| `PostgresRunAccess(context_A, run_of_B)` | `None` — 404, never 403 |
| `PostgresTenantMemberships.tenants_for` | own tenant only; unknown principal → `[]` |
| membership with `revoked_at` set | stops resolving |

Tables covered, derived from `pg_policy` rather than listed: `tenants`, `users`, `memberships`,
`documents`, `document_versions`, `jobs`, `runs`, `run_events`.

The surrounding suite, same revision and same run: `test_tenant_isolation_sql.py` 10 passed ·
`test_grant_asymmetry.py` 9 passed · `test_headline_flow.py` 8 passed / 1 xfailed ·
`test_backstop_findings.py` 6 passed / 3 xfailed. **33 passed, 4 xfailed.** The four xfails are
recorded defects, not skips: handoff W7-1, W7-2, W7-3 and W7-4b.

### Three caveats, none of which may be dropped when quoting this

1. **The policy was evaluated via `SET LOCAL ROLE`, not via a real connection.** A session that
   switched role can `RESET ROLE`; a connection authenticated as that role cannot. W4 raised this
   first and it stands.
2. **The running services are not subject to these policies.** The DSN they use names a role with
   `rolsuper` and `rolbypassrls`, so the policies are skipped for every statement the API issues.
   Measured and pinned as a strict xfail
   (`test_backstop_findings.py::test_the_connecting_role_is_subject_to_row_level_security`). Until
   that XPASSes, **this result describes the schema and not the deployment.**
3. **Three adapters would return zero rows if it were fixed today** —
   `PostgresTenantMemberships`, `PostgresAclVersions`, `PostgresRunAccess` never set the GUC, so
   the role change and the adapter change have to land together (handoff W7-2, W7-3).

### Why no threshold is declared

The same reason `intent_accuracy` carries none: a threshold needs a population this does not have.
"Every enumerated probe refused" is a verdict, not a score, and the enumeration is 11 probes
chosen by one author against one schema revision. The number to watch is whether any probe stops
being refused — which the suite reports by failing, not by moving a figure.

### Reproducing it

```
# a database at head; the suite substitutes nothing for it
DOCAGENT_IT_DB_DSN=<dsn> .venv/bin/python -m pytest \
  services/api/tests/integration/test_tenant_isolation_sql.py -q
# with no DSN set it SKIPS, naming the variable, and reports no pass it did not earn
```
