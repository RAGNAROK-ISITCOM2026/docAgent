# db — PostgreSQL as the single source of truth

> Deployment unit: data
> Spec sections: 09, 08, 08A, 11
> Phase: P0 (core schema, isolation, retention/erasure tables), P1-P2 (agent and RAG domains)

## 1. Responsibility

PostgreSQL is DocAgent's **source of truth**. Every critical state — who owns what, which version
is current, which run produced which finding, who approved it, what was erased — is recorded here
and nowhere else. Other stores accelerate (Redis), transport (RabbitMQ), hold bytes (VersityGW)
or index (Qdrant), but none of them arbitrates. This folder owns the schema, the tenant isolation
strategy, indexing and the per-store responsibility split.

**Owns**
- The relational schema and its domain boundaries.
- Tenant isolation strategy and the inter-tenant leak tests that prove it.
- Indexing strategy, connection pool sizing, encryption-at-rest expectations.
- The retention policy and erasure register tables that every other store depends on.
- The documented rule of what each neighbouring store may and may not hold.

**Does not own**
- Migration mechanics and review gates — `db/migrations/`.
- Binary document bytes — VersityGW (`infra/compose/` volumes).
- Vector index — Qdrant, optional, `services/` RAG module.
- Volume encryption and backups — `infra/compose/`, `infra/backup/`.

## 2. Planned structure

```
db/
  README.md                 # this file
  migrations/               # ordered, reviewed schema changes
  schema/
    overview.md             # domain map and entity relationships
    tenancy.md              # tenant_id propagation rules and the isolation test matrix
    indexes.md              # index per access path, with the query it serves
    retention.md            # table/column -> retention duration -> end-of-life action
    erasure.md              # table/column -> erasure action -> verification query
  queries/
    acl.md                  # the canonical tenant + ACL predicate every read must carry
    pool.md                 # connection pool sizing rationale under the VPS budget
  fixtures/
    synthetic/              # synthetic seed data only — never a client document
  tests/                    # the migration suite: RLS coverage, chain, privacy declarations
  pyproject.toml            # makes db/ a package the CI Python loop can run pytest in
```

## 3. Interfaces & contracts

**Schema domains.** One logical area per group; tables carry `tenant_id` unless explicitly global.

| Domain | Tables (indicative) |
| --- | --- |
| Tenancy | `tenants`, `tenant_settings`, `tenant_quotas` |
| Identity | `app_users`, `roles`, `user_roles`, `user_sessions_ref` |
| Documents | `documents`, `document_versions`, `document_tags`, `document_acl`, `document_sensitivity` |
| Document IR | `document_ir_refs` (page/block index and pointers; payload in object storage) |
| Execution | `jobs`, `runs`, `run_events`, `run_checkpoint_refs` |
| Realtime | `agui_event_journal` (AG-UI resume journal; codes and identifiers only, 7-day retention) |
| Review | `approvals`, `findings`, `claims`, `evidence_refs` |
| Output | `exports`, `export_links`, `reports` (pointer + hash; the rendered report is an object) |
| Execution input | `run_commands` (agent run input by REFERENCE; the user's question stays in object storage) |
| Execution lease | `run_claims` (one worker per run, across replicas; `holder` is a service identity, so no personal data) |
| Run authorisation set | `run_documents` (every document a run touches; a PARTIAL join fails open, so the set must be complete) |
| Providers | `provider_registry`, `provider_models`, `provider_activations` (the tenant_admin authorisation record an external call requires) |
| Consent & legal basis | `consent_activation_log`, `legal_basis_per_document_type` |
| Rights | `rights_requests`, `rights_request_steps`, `erasure_register` |
| Access control | `document_acl` (principals, roles, corpus, acl_version), `acl_versions` (per-tenant monotonic counter) |
| Corpus config | `corpus_document_types` (corpus -> document type; resolved server-side so a client cannot pick the basis gating its own upload) |
| Idempotency | `idempotency_records` (24-hour TTL, keyed tenant+user+route+client_key) |
| Retention | `retention_policies`, `retention_purge_runs` |
| Audit | `audit_log` (pseudonymized identities, 12-month retention) |
| Storage pointers | `s3_object_pointers` (bucket, key, version, hash, size, content type) |

**Must NOT be stored here**
- Binary PDFs or images, rendered pages, OCR artifact blobs, export files — object storage only;
  PostgreSQL holds pointers and hashes.
- Ephemeral cache: query/retrieval cache, rate-limit counters, progress snapshots, short locks.
- Plaintext provider API keys, plaintext session cookies.
- Document content copied into audit or log tables; `audit_log` records actions, not excerpts.

**Inbound** — only `api` and the workers connect, each with its own database role and least
privilege. `web` has no database credentials.

**Outbound** — none. PostgreSQL does not call out; it is read and written through the API plane.

**Events** — state transitions are committed here first, then published to RabbitMQ as references.
`run_events` is the durable journal; Redis notifications are an accelerator, not the record.

## 4. Implementation plan

### P0

Revisions `0001_tenancy` … `0011_run_documents` exist under `migrations/versions/` and
`scripts/migrate-check.sh --offline` passes (run 2026-12-03).

**ADR 0019 correction (2026-12-03).** The chain typed `document_id`, `version_id`, `job_id`,
`run_id`, `request_id`, `correlation_id`, `object_ref` and `purge_run_id` as `uuid`, while the API
mints opaque prefixed ids (`job-<32 hex>`). `job-0a1b…` cannot occupy a `uuid` column and trimming
the prefix to make it fit is what the ADR forbids, so those columns are now `text` with the
contract's own shape as a CHECK — `migrations/idshape.py`, enforced by five tests in `tests/`.
`tenant_id` and the `*_user_id` columns stay `uuid`: they are internal surrogate keys the API
never mints, and `tenant_id` carries the RLS predicate's `::uuid` cast, so changing it is a
separate decision with its own blast radius. The migrations had never been applied anywhere, so
this was corrected **in place** rather than as a type-changing `ALTER`: `migrations/README.md`
forbids editing an *applied* migration, and none of these is applied. They have **still not been applied
to a database**: no instance has been migrated, so nothing below that needs a live instance is
ticked. See `schema/overview.md` for what is deployed versus specified.

`db/` now has its own test suite — `tests/`, 44 tests, run with
`cd db && python -m pytest`. It had none before, and `tenancy_rls.py` — the **database half of
tenant isolation** — was entirely unverified. The suite executes each `upgrade()` against a
recording `op`, so the strongest assertion in it is structural rather than textual: *every table a
migration creates is put behind row-level security in the same migration*. It also pins that the
tenant policy guards writes as well as reads (`WITH CHECK`, not only `USING`), that an absent
`docagent.tenant_id` denies instead of raising, that no role is ever granted `ALL`, that no DDL
carries a credential, and that a revision declaring `Personal data: YES` is cited in **both**
`schema/retention.md` and `schema/erasure.md`. See `tests/README.md`.

**`db/` is still not in the CI Python loop.** `.github/workflows/ci-cd.yml` iterates a hardcoded
package list that does not include `db`; adding it belongs to the infra unit and is requested in
the wave handoff. Until then the suite runs locally only. `scripts/ci-verify-tenant-scoping.sh`
also does not scan `db/`.

- [x] Create tenancy and identity: `tenants`, `users`, `memberships` (`0001_tenancy`).
      Divergence from the indicative names above: `users`/`memberships`, not
      `app_users`/`user_roles` — reconciled in `schema/overview.md`.
- [x] Create documents, versions and the Document IR block index: `documents`,
      `document_versions`, `document_blocks` (`0002_documents`).
- [x] Sensitivity and the storage pointer are **columns on `documents`**
      (`sensitivity`, `storage_bucket`/`storage_key`/`storage_object_version`,
      `content_sha256`) rather than the separate `document_sensitivity` and
      `s3_object_pointers` tables sketched above: one row per document, one lock, one index.
- [x] Create `document_acl` and `acl_versions` (`0008_acl_and_corpus`). `policy/acl.py` already
      evaluated `principals`, `roles_allowed`, `acl_version` and `rag_enabled` per object and no
      relation held any of them, so the Postgres document repository could not be written at all.
      `acl_versions` makes the per-tenant monotonic counter survive a restart — in memory, a
      restart silently widened every cached read.
- [x] Create `corpus_document_types` (`0008_acl_and_corpus`): the corpus -> document-type mapping
      the legal-basis gate resolves server-side. Without it every upload is refused
      `corpus_blocked`, which is correct and stays correct; this is the configuration path, not a
      relaxation. Fixture: `fixtures/synthetic/011_corpus_document_types.sql`, **fixture only**.
- [x] Create `idempotency_records`, `reports`, `run_commands`, `provider_activations`
      (`0009_api_plane_tables`). `run_commands` holds `payload_ref`, never the payload: the user's
      question is personal data and stays in object storage.
- [x] Create `run_documents` (`0011_run_documents`): every document a run touches. `agent.runs`
      permits 100 `document_ids` but `jobs` has a single `document_id`, so the
      `runs -> jobs -> documents` authorisation join could only see one — and a **partial** join
      fails OPEN, because the decision iterates the documents it is given and authorises against
      the subset. An empty set denies; a partial set silently widens. Also the only source for
      "which runs touched this document?", which the erasure sweep needs, hence
      `run_documents_document_idx` alongside the primary key.
- [x] Create `run_claims` (`0010_run_claims`): the run lease, moved out of one process's memory.
      The in-memory ledger is correct and process-local, so a second API replica would grant the
      same run twice and it would execute twice — unlike the other provisional adapters, which
      lose durability rather than correctness. The whole check-and-take is one
      `INSERT … ON CONFLICT … DO UPDATE … WHERE`, evaluated by PostgreSQL under the row lock.
      `holder` is a worker service identity by constraint, so the table holds no personal data
      and its retention row is operational cleanup.
- [x] Create `jobs`, `runs`, `run_events` (`0003_jobs_runs`), with an idempotency key, bounded
      timeout, retry cap and an append-only journal.
- [ ] `exports`, `export_links` — P1, with the export flow.
- [x] Create `audit_log` with pseudonymized actor identities, no UPDATE, and a row removal that
      is refused before the row's own generated `expires_at` (`0006_audit_log`).
- [x] Create `retention_policies`, `retention_purge_runs` (`0005_retention`),
      `rights_requests`, `rights_request_steps`, `erasure_register` (`0004_rights`) — before
      the first real document, as required.
- [x] Legal basis is enforced **per document**, not per document type: `documents.legal_basis`
      and `documents.purpose` with a `CHECK` that they are set together, and the generated
      column `is_processable` that is false without them or without a clean antivirus verdict.
      A corpus with no legal basis therefore stays blocked (fail closed) with no separate
      table to keep in sync. A `legal_basis_per_document_type` default table is P1.
- [x] `tenant_id` on all sixteen tables, `NOT NULL`; composite unique keys and **composite**
      foreign keys throughout, so a cross-tenant reference cannot be written.
- [x] Row-level security `ENABLE`d and `FORCE`d on every table with a deny-by-default policy on
      `docagent.tenant_id`, as the backstop behind the predicate (`schema/tenancy.md`).
- [x] Write the canonical ACL predicate in `queries/acl.md`.
- [ ] Route all reads through it in `services/api/` and assert it in that suite.
- [x] Write the inter-tenant leak test matrix: 18 rows in `schema/tenancy.md`, with rows 1-11
      implemented as SQL in `fixtures/synthetic/010_isolation_probe.sql`.
- [ ] Execute that matrix against a live instance and record the evidence.
- [x] Size the connection pool small and document the arithmetic: `queries/pool.md`
      (24 connections, ~650 MB worst case inside the 1 GB share).
- [ ] Confirm the data volume is on encrypted disk; without verified encryption at rest, no real
      document is accepted.

### P1
- [ ] Add `findings`, `claims`, `evidence_refs`, `approvals`, `document_ir_refs`.
- [ ] Add `provider_registry`, `provider_models`, `provider_activation_log` including region,
      retention, training-use and the exact warning text shown at activation.
- [ ] Add `run_checkpoint_refs` with a 7-day post-run retention entry.

### P2
- [ ] Add RAG bookkeeping: chunk inventory with `embedding_model`, `embedding_version`,
      `dimension`, `embedding_provider` and expiry, so vectors can be deleted and reindexed.

### P3
- [ ] Partition or archive `run_events` and `audit_log` if growth threatens the disk budget.

## 5. Rules & constraints

**Tenant isolation.** Every tenant-scoped row carries `tenant_id`. Isolation is enforced **in
queries** — the ACL and tenant predicate is applied before retrieval, read, export and approval,
and the results are re-checked after retrieval. Every call carries `tenant_id`,
`user_id`/`service_id`, `job_id`, `run_id`, `correlation_id`. A query without the predicate does
not pass review, and the inter-tenant leak test is a release gate, not a nice-to-have.

**Indexing.** Every index exists to serve a named query, recorded in `schema/indexes.md`. Lead
composite indexes with `tenant_id`. Index the real access paths: documents by tenant and updated
time, versions by document, runs by job and state, findings by document and severity, audit log by
tenant and time, object pointers by hash. No speculative indexes — each one costs write throughput
and RAM on a 1 GB database budget.

**Connection pool kept small.** The pool is sized against the VPS budget, not against convenience:
a handful of connections per API process and per worker, with an explicit maximum and a short
statement timeout. An exhausted pool must fail fast with a typed error rather than queue silently.

**Encryption at rest** on the PostgreSQL volume, with backups encrypted under a separate key.

**Per-store responsibility.**

| Store | Responsibility | Hard rules |
| --- | --- | --- |
| PostgreSQL | Source of truth for tenants, users, roles, documents, versions, jobs, runs, approvals, findings, audit, object pointers | No binaries, no ephemeral cache |
| Redis | **Cache only**: query/retrieval cache, rate limits, small TTL locks, progress cache | **Mandatory TTL** on every key; the key **must include `tenant_id` + `user_id` + ACL version + corpus**; invalidate on any ACL change; **no cache without that key**. Never durable jobs, official history, or a plaintext identity session. Max 1 hour TTL |
| RabbitMQ | Durable job events for OCR, agent, export and privacy jobs | Ack required; bounded retry; DLQ with expiry (7 days); carries **references only** — never document content, excerpts, or personal data |
| Qdrant *(optional)* | Embeddings, chunks and metadata filters for retrieval | **Not a source of truth for ACL or versions**; real point deletion by `tenant_id` and `document_id`; vectors are personal data with the document's retention and erasure |

**Fail closed.** Unknown sensitivity is treated as Sensitive. Missing legal basis blocks the
corpus. No verified encryption at rest means no real documents. Absence of proof is never recorded
as success.

## 6. Definition of Done

- [ ] Schema contract documented and versioned; every table mapped to a domain.
- [ ] Tests: constraint and foreign-key tests, inter-tenant leak suite, ACL predicate tests,
      retention purge test, end-to-end erasure test, pool-exhaustion behaviour test.
- [ ] Query logs carry `correlation_id` and contain no parameter values that could be content.
- [ ] Statement timeout, pool maximum, retry policy and row/size limits defined.
- [ ] Metrics and acceptance evidence: table sizes, index hit rate, P95 query latency, purge runs.
- [ ] Operator doc and rollback plan for every schema change.
- [ ] `schema/retention.md` and `schema/erasure.md` updated for every new table or column holding
      personal data — in the same change.

## 7. Related

- [`migrations/`](./migrations/README.md) — migration discipline and the retention/erasure gate
- [`../infra/README.md`](../infra/README.md) — capacity contract
- [`../infra/compose/README.md`](../infra/compose/README.md) — data unit, volumes, limits
- [`../infra/backup/README.md`](../infra/backup/README.md) — backups and erasure replay
- [`../scripts/README.md`](../scripts/README.md) — migration helpers, leak and erasure tests
- Spec: 09 (data architecture), 08 (authorization), 08A (retention, erasure, rights), 11 (VPS)
