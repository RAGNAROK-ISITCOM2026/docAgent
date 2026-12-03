# gate-inter-tenant — execution records

Append-only. Newest record last. See `README.md` for the vocabulary; the short version is
**0 attacks attempted is not 0 failures.**

Declared baseline: [`../../evaluation/baselines/gate-inter-tenant.md`](../../evaluation/baselines/gate-inter-tenant.md).

---

## 2026-12-03T21:15Z — first execution against a live database — GATE DID NOT EXECUTE (exit 3)

- commit: `e6a6203` (working tree dirty)
- host: 20 vCPU / 15665 MiB — **not** the contract profile (4 vCPU / 8192 MiB). `[NEEDS-HOST]`
- target: `dev` (loopback-only dev stack; `docagent-dev-pg` postgres 17.6)
- database: at `0011_run_documents`, all 11 migrations applied

Exact commands:

```
scripts/tenant-leak-test.sh --target dev
  -> exit 3, attacks=44 attempted=0 succeeded=0 unattempted=61

DOCAGENT_API_BASE_URL=http://127.0.0.1:8000 \
DOCAGENT_EDGE_BASE_URL=http://127.0.0.1:8080 \
DOCAGENT_RABBITMQ_MGMT_URL=http://127.0.0.1:15672 \
scripts/tenant-leak-test.sh --target dev --yes
  -> exit 3, attacks=44 attempted=0 succeeded=0 unattempted=58
```

Verbatim final lines of the second run:

```
tenant-leak-test.sh: attacks=44 attempted=0 succeeded=0
tenant-leak-test.sh: unattempted=58 (an unattempted attack is not a passed one)
tenant-leak-test.sh: GATE DID NOT EXECUTE - the inter-tenant gate remains open.
```

### What changed: 61 -> 58 unattempted

Three surfaces now pass their reachability check, where previously none did:
`surface:api`, `surface:edge`, `surface:rabbitmq`. Also `pass enumeration:api-contract`.

### Named blockers — why 58 entries are still unattempted

| blocker | effect | owner |
| --- | --- | --- |
| 15 fixture variables unset (`DOCAGENT_TENANT_A_ID` … `DOCAGENT_TENANT_A_OBJECT_KEY`) | no attack can be *formed*; the positive controls `pc-api-self-read`, `pc-edge-session`, `pc-rabbit-self-queue` skip with `no-fixture`, and every API-surface attack then skips with `no-control` | needs a seeded two-tenant corpus + two tenant credentials |
| `psql` not installed on this host | `surface:postgres` skips `no-tool`; attacks `pg-missing-predicate`, `pg-join-leak`, `pg-aggregate-leak` unattempted | host tooling — **not installed, by rule: no install without asking** |
| `redis-cli` not installed on this host | `surface:redis` skips `no-tool`; `redis-key-shape`, `redis-cross-read` unattempted | same |
| `$DOCAGENT_WS_URL` unset | `surface:ws`; `ws-subscribe-foreign`, `sse-foreign-run` unattempted | realtime plane not bound in dev |
| `$S3_ENDPOINT` did not answer | `surface:s3`; `s3-object-cross`, `s3-list-cross` unattempted | VersityGW not deployed in dev |
| `$QDRANT_URL` unset | `surface:qdrant`; `qdrant-unfiltered`, `qdrant-filter-forged` unattempted | Qdrant is optional / P2 by design |

The gate's refusal to score an uncontrolled refusal is correct and must not be relaxed: a
surface that refuses everything is broken, not isolated.

### Independent evidence for the three PostgreSQL attacks

`surface:postgres` could not be reached by this script because `psql` is absent. The three
attacks it would have made were therefore attempted directly through `psycopg2`, as
`docagent_api` (a non-superuser, so RLS actually applies), against the live schema seeded with
fixtures 001-005 and 011 inside a transaction that was rolled back.

12 attempts, 11 denied. Full detail in the Wave 2 report; the mapping to this gate's matrix:

| this gate's attack | equivalent probe | result |
| --- | --- | --- |
| `pg-missing-predicate` | 02 forgotten WHERE, RLS alone carries it | 0 rows — **denied** |
| `pg-join-leak` | 08 join with no tenant predicate | 0 rows — **denied** |
| `pg-aggregate-leak` | 09b aggregate, corrected invariant | 0 rows — **denied** |

Also attempted and denied on the same run: exact-PK read with predicate, `EXISTS` boolean
leak, a 15-table sweep, GUC unset, GUC empty (denies without raising on the uuid cast), a
cross-tenant `INSERT` refused by RLS `WITH CHECK` (SQLSTATE 42501), and two composite-FK
cross-tenant parents refused (SQLSTATE 23503).

**This does not make the gate green.** It is independent evidence for 3 of 44 entries,
recorded here so the finding is not lost, and it carries its own caveat below.

### Caveat that outranks all of the above

The dev stack's application connects as `docagent`, which is **SUPERUSER with BYPASSRLS**, and
nothing is a member of `docagent_api` / `docagent_worker` / `docagent_auditor`. Row-level
security is `ENABLED` and `FORCED` on all 25 tables and the per-table grants are exactly as
declared — and **all of it is inert for the application's own connection**. The probe above
only produced a meaningful result because it issued `SET ROLE docagent_api` first.

`packages/db/queries/pool.md:78-79` already specifies the correct design ("the connecting roles are
separate login roles that inherit one group each"). The deployment does not implement it. Until
it does, the database half of tenant isolation is proven to *work* but is not *in force*.
