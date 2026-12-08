# privacy — Privacy Service: GDPR controls, retention, erasure and subject rights (P0)

> Deployment unit: api
> Spec sections: 02A, 08A, 09, 12, 14
> Phase: P0

## 1. Responsibility

`privacy` is a **P0 module, not a deferred one**: without it no real document may be processed. It
holds the controller/processor role map, the legal basis and purpose register per document type,
the retention table and its purge job, the cross-store erasure procedure, the subject-rights
workflows, the breach procedure, and the compliance dossier artefacts. It is also a gate: it is the
module that tells `../documents` whether a corpus may leave quarantine, and `../llm` whether a
given sensitivity level may reach a given provider.

**Owns**
- Role map per situation (controller, processor, sub-processor) and the legal basis + purpose per
  document type, with the block that applies when either is missing.
- The retention table, the daily purge job and its failure alerting.
- The erasure procedure across all seventeen stores, with per-store proof.
- Subject rights: access/portability, rectification, erasure, restriction/objection, art. 22 review.
- Breach register, 72-hour notification workflow, and the compliance dossier (processing register,
  DPIA screening, DPO / EU-representative assessment, sub-processor list).

**Does not own**
- Document storage and versioning — `../documents`. Role and ACL enforcement — `../policy`.
- Provider activation UI and key handling — `../llm` (privacy supplies the constraint).
- Physical deletion inside worker-owned stores — executed by `../../../worker-agent` and
  `../../../worker-ocr` on erasure jobs issued here.

### Operator procedure — provisioning the provider-key KEK

Until a key-encryption key exists, `select_key_custody` returns `RefusingKeyCustody` and no
provider key can be stored at all. That is the intended default, not an outage. The primary
mechanism — `tenant_key_ref`, a key that lives in the secret manager and is never at rest here —
needs no KEK and is still preferred; this procedure is only for the sealed-at-rest fallback.

1. **Generate it where it will live.** `openssl rand -base64 48` gives 64 characters, over the
   32-character floor (`MIN_MASTER_KEY_CHARS`). Write it straight into the secret manager. Never
   `echo` it, never paste it into a ticket, a chat, a prompt or a commit, and never put it in
   `infra/env/*.env` — a KEK in a file beside the database DSN defeats the envelope.
2. **Name it `DOCAGENT_PROVIDER_KEY_MASTER`** (`key_custody.MASTER_KEY_REF_NAME`). The API process
   receives it as an environment variable; `SecretRef` resolves it at the moment of use.
3. **Verify by code, not by value.** The startup log and the readiness report show
   `reason_code=sealing_available`. `master_key_too_short` means it was truncated in transit —
   generate a new one rather than padding it. `master_key_unavailable` means it is not set.
4. **Rotation is a new version, never an overwrite** (`next_key_version`): seal under
   `key_version + 1`, leave the old blob openable until every row is re-sealed, then retire it.
   Rotating the KEK itself re-derives every data key and invalidates every sealed blob at once, so
   it is a migration with its own plan, not a config change.
5. **Rollback**: unset the variable. Sealing returns to refusing and sealed blobs stop opening.
   Nothing is ever stored in the clear as a fallback.

A verified-at-rest claim for provider keys needs the operator to confirm steps 1–3 on the host.
**[NEEDS-HOST]**

## 2. Structure

Files marked `[built]` exist today; the rest is still planned. The tree is flatter than the
original plan: `checklists.py` replaced the `rights/` package's per-right modules, because the only
thing that genuinely differs between the six rights is *which stores each one owes a result for*,
and that is data rather than code. The `erasure/` package of twelve `steps_*.py` modules collapsed
the same way: the orchestrator walks the checklist and calls one `StoreEraser` port per store, so
each store needs an adapter, not a module in this tree.

```
privacy/
  __init__.py                # [built]
  router.py                  # [built] /api/v1/privacy/rights-requests
  schemas.py                 # [built] request and proof models, mirroring openapi/api-v1.yaml
  service.py                 # [built] the public interface and the gates other modules call
  retention.py               # [built] the retention table as data + resolver per store
  stores.py                  # [built] the canonical store registry: policy id / family / runtime id
  rights.py                  # [built] the proof-gated request state machine and deadlines
  checklists.py              # [built] the per-right store list (art. 15/16/17/18/20/21)
  legal_basis.py             # [built] art. 6 basis + purpose register, consent lifecycle, gate
  corpus_types.py            # [built] corpus -> document type repository (0008_acl_and_corpus)
  erasure.py                 # [built] the executor: per-store action, per-store proof, limits
  erasure_queue.py           # [built] the docagent.privacy.erasure.v1 consumer
  erasure_stores.py          # [built] StoreEraser adapters: PostgreSQL specs, Redis, the queue
  erasure_vectors.py         # [built] StoreEraser for qdrant.chunks over the VectorPoints port
  purge_job.py               # [built] the daily retention purge and its run record
  purge_stores.py            # [built] StorePurger adapters: bounded PostgreSQL + Redis sweeps
  rights_repository.py       # [built] PostgreSQL intake; work blocked until identity verification exists
  key_custody.py             # [built] provider-key custody rules (the constraint; ../llm handles)
  key_provisioning.py        # [built] KEK state -> backend selection + operator procedure
  models.py                  # privacy_requests, legal_bases, retention_policies, breaches
  roles.py                   # controller/processor/sub-processor map per situation
  sensitivity_policy.py      # Standard/Personal/Sensitive rules consumed by ../llm
  rights/
    access_export.py         # art. 15/20: assemble the export, third parties protected
    automated_decision.py    # art. 22: human review, explanation, contestation
  breach.py                  # detect, contain, preserve evidence, 72h notification workflow
  dossier/
    register.py              # art. 30 register: operator + tenant template
    dpia.py                  # art. 35 screening; full DPIA if high risk
    dpo_assessment.py        # art. 37 DPO need + art. 27 EU representative
    subprocessors.py         # published list, DPA, region, transfer analysis
```

Erasure and purge adapters (`StoreEraser`, `StorePurger`, `ErasureRegister`) are **ports here and
implementations elsewhere**, in the unit that holds each store's credentials. That is the boundary
that keeps all seventeen stores' credentials out of one module.

`erasure_stores.py` and `purge_stores.py` are the exception that proves the rule: PostgreSQL, Redis
and the queue are the api unit's own stores, so their adapters live here and take a **narrow
injected port** (`Connection`, `RedisKeyspace`, `QueueReferences`) rather than a driver or a
credential. No DSN, no client and no pool is constructed in this package — the composition root
supplies the connection source. The other eight stores stay ports, and `unwired_stores()` names
them so their absence is a reported fact rather than a silent pass.

## 3. Interfaces & contracts

**Inbound**
- `GET /api/v1/privacy/notice` (public, reachable before login) and `GET /api/v1/privacy/me`
  (my data, active AI provider, retention durations).
- `POST /api/v1/privacy/requests/{access|erasure|rectification|restriction|objection}`.
- `GET /api/v1/privacy/requests/{request_id}` — status, deadline, decision, proof.
- `GET/PUT /api/v1/privacy/retention` (no unlimited value accepted) and
  `GET/PUT/DELETE /api/v1/privacy/legal-basis/{document_type}/{basis_ref}` (tenant-admin
  registration, readback and monotonic withdrawal; records the tenant's decision, not its legal
  validity).
- In-process gates: `assert_basis_present(document_type)`,
  `allowed_providers(sensitivity, tenant_id)`, `is_frozen(document_id)`.

**Outbound**
- PostgreSQL: `rights_requests`, `legal_basis_per_document_type`, `retention_policies`, `erasure_steps`,
  `breach_register`, `subprocessors`, `dpia_screenings`, `consent_records`. Links are short-lived.
- RabbitMQ: `docagent.privacy.erasure.v1`, `docagent.privacy.export.v1` (references only).
- VersityGW: subject-access archives under `{tenant_id}/privacy/{request_id}/`.

**Events** — `privacy.request.opened`, `privacy.access.blocked`, `privacy.legal_basis.registered`,
`privacy.legal_basis.withdrawn`, `privacy.erasure.step.completed`, `privacy.erasure.step.failed`,
`privacy.erasure.completed`, `privacy.breach.opened`.

### Retention table (proposed durations, tenant-adjustable, never unlimited)

| Data | Duration | End of life |
|---|---|---|
| Documents, versions, Document IR, findings | Tenant-defined, mandatory; contract end + 30 days max | Full deletion |
| Quarantine and incomplete uploads | 7 days | Deletion |
| Exports | File 7 days; link 15 minutes | Deletion + link revocation |
| Chunks and vectors | Same as the document | Point deletion |
| LangGraph checkpoints | 7 days after run end | Deletion |
| Redis cache | 1 hour maximum | TTL |
| RabbitMQ / DLQ | 7 days | Expiry |
| Technical logs and traces | 30 days | Deletion |
| Audit and security journal | 12 months | Deletion |
| Accounts | Usage period + 30 days | Deletion; identity pseudonymised in audit |
| Backups | 30 days rolling | Expiry |

## 4. Implementation plan

> **Status — re-audited against code and tests on 2026-12-03, after the privacy implementation
> wave. Items stay unticked: every one is multi-clause, and each still has at least one clause
> with no implementation — in every case the clause that touches a real store.**
>
> **This section describes requirements and their implementation state. It is not, and must not be
> read as, a statement that DocAgent is GDPR-compliant.**
>
> ### Now implemented and tested (in-process; no live store involved)
>
> | Capability | Module | Tests |
> |---|---|---|
> | Retention table as data, no unlimited and no over-maximum duration | `retention.py` | `test_privacy_erasure.py` |
| **The three store vocabularies converge, totally and in both directions** | `stores.py` | `test_store_vocabulary.py` (23) |
> | Proof-gated request state machine (17 stores) | `rights.py` | `test_privacy_erasure.py` |
> | **All six rights have a real checklist and a deadline that can fire** | `checklists.py` | `test_privacy_rights_checklists.py` (58) |
> | **Art. 6 basis + purpose register, consent lifecycle, withdrawal, purpose limitation** | `legal_basis.py` | `test_privacy_legal_basis.py` (25) |
| **Corpus -> document-type configuration, tenant-scoped in the statement** | `corpus_types.py` | `test_corpus_document_types.py` (14) |
> | **Erasure executor: per-store action, per-store proof, per-store persistence, timeout, budget, bounded retry** | `erasure.py` | `test_privacy_erasure_executor.py` (16) |
> | **`docagent.privacy.erasure.v1` consumer; never acks an unproven erasure** | `erasure_queue.py` | `test_privacy_erasure_queue.py` (33) |
> | **Retention purge: walks the table, verifies, writes `retention_purge_runs`, alerts, legal hold** | `purge_job.py` | `test_retention_purge_job.py` (20) |
> | **Art. 18/21 restriction and art. 17 block reach the live API ACL assembly** | `rights.restriction_effects` + `composition._apply_privacy_flags` + `../policy/acl.with_privacy_flags` | `test_privacy_restriction_acl.py` (17) |
> | **Per-tenant provider-key custody, with real AES-256-GCM sealing**: one key name per tenant per provider, per-tenant/per-version derived data key, fresh nonce, AAD-bound so the cipher refuses a cross-tenant blob, rotation | `key_custody.py` | `test_provider_key_custody.py` (43) |
> | Cross-tenant refusal of a rights request | `service.py` | `tests/security/test_inter_tenant.py` |
>
> The open-rights overlay is wired into the shared SQL document `get`/`list` records and the
> realtime run-access records, before their ACL evaluation or post-check. Restriction and erasure
> flags are added monotonically; a failed rights-register lookup refuses assembly with
> `restriction_unavailable`. Under `sql_repositories`, `rights_repository.py` now persists request
> intake and pending per-store steps in PostgreSQL. Document-scoped requests retain their document
> reference; subject/corpus requests without one preserve the existing tenant-wide fail-closed
> overlay. The adapter refuses every work/proof update until identity verification exists, so it
> cannot report an erasure complete. The in-memory adapter remains for non-SQL tests only.
>
> Three defects named in the previous audit are fixed: an access, portability or objection request
> no longer completes on the spot (`recompute` leaves an empty checklist **open**, so the statutory
> deadline is now trackable for all six kinds); the legal-basis gate is no longer
> `bool(legal_basis_ref)`; and `AclRecord.access_blocked` / `.frozen` now have a setter, so
> `../policy/acl.py` steps 3a and 3b are reachable.
>
> ### Legal-basis configuration — implemented in source; host deployment not verified
>
> `GET`, `PUT` and `DELETE /api/v1/privacy/legal-basis/{document_type}/{basis_ref}` are
> tenant-admin only (`ACL_ADMIN`). The API and PostgreSQL adapter resolve the active
> tenant-admin membership in the same tenant-scoped SQL statement as each read or write.
> Registrations are immutable and idempotent for an exact repeat; a conflicting repeat is
> refused, and a withdrawn reference cannot be reactivated. Withdrawal is a timestamp update,
> never a delete, and the upload gate reads the register on every upload.
>
> Evidence: `tests/unit/test_postgres_legal_basis_registry.py` exercises SQL scoping and
> registration/withdrawal semantics with a fake connection;
> `tests/transport/test_privacy_legal_basis_routes.py` exercises authorization, cross-tenant
> refusal, immutable writes, consent proof validation and the upload gate after withdrawal.
> These are code-level tests, **not** evidence that the migration or API is deployed against the
> live database. The endpoint records a tenant decision; it does not supply legal advice, verify
> the specific purpose or balancing test, or constitute tenant/DPO/operator sign-off.
>
> ### Store adapters — written this wave, not yet wired into a deployment
>
> `erasure_stores.py`, `purge_stores.py` and `key_provisioning.py` close the code gap. They do
> **not** close the deployment gap, and the distinction is the whole point:
>
> | Capability | Module | Tests |
> |---|---|---|
> | `StoreEraser` for 7 PostgreSQL policy ids, Redis and the queue; per-store proof, SQLSTATE→code, named refusals | `erasure_stores.py` | `test_privacy_store_adapters.py` (47) |
> | `StoreEraser` for `qdrant.chunks`: delete by `tenant_id` + `document_id`, exact count as proof; subject/corpus scope `scope_not_supported`; missing collection `qdrant_collection_missing` (unverifiable, never a zero) | `erasure_vectors.py` + `core/qdrant_points.py` | `test_qdrant_erasure.py` (21) |
> | `StorePurger` for 6 PostgreSQL policy ids and Redis; bounded batches, post-sweep count, no cursor | `purge_stores.py` | same |
> | KEK state → backend selection; `RefusingKeyCustody` kept as the default and kept refusing | `key_provisioning.py` | same |
>
> **Measured against the live database at `0011_run_documents` — committed, not rolled back.**
> The SQL was generated from `POSTGRES_SPECS` itself, so a wrong spec would produce a wrong proof.
> One isolated tenant was created, erased and removed; no fixture data was touched and no mass
> sweep was issued.
>
> | Store | scope | statements | `proof_count` measured after |
> |---|---|---|---|
> | `postgres.documents` | document | `UPDATE 1` (erased marker), `DELETE 1` | **0** |
> | `postgres.document_versions` | document | `DELETE 0` (already gone by cascade) | **0** versions, **0** blocks |
> | `postgres.audit_journal` | subject | `UPDATE 1` (`users` anonymised), `DELETE 0` | **0** identifying, **0** memberships |
>
> Rows before: 1 document, 1 version, 1 block, 1 identifying `users` row. After cleanup every
> global count was 0. `DELETE 0` on `document_versions` is the idempotence property, not a miss:
> the cascade had already removed the rows and the verification still proves zero, so a re-run
> after a crash changes nothing and still proves.
>
> All 29 generated statements also `PREPARE` cleanly, so every table, column, join and cast in
> both spec tables exists and type-checks.
>
> **What this is not.** It is a measured per-store proof for three policy ids on one document and
> one subject. It is not the end-to-end gate (`scripts/erasure-e2e-test.sh`, still never run and
> which W4 established does not execute the register's SQL at all), it does not cover the nine
> stores with no adapter, and it is **not a statement that DocAgent is GDPR-compliant.**
>
> **Still not demonstrable, and why:**
>
> - **Only a subset is wired.** `composition.py` registers PostgreSQL erasers and purgers for the
>   stores with supported SQL proofs, plus an explicit not-provisioned result where no store
>   exists. Other stores remain `unverifiable` / `skipped`; a partial run cannot be reported as
>   complete, and the purge-run repository and schedule are still absent.
> - **No adapter exists for 7 of the 17 stores** — object storage (documents and exports),
>   worker temp, logs, Tinyauth, backups, the provider and already-exported copies. Each
>   needs a credential or a client this unit does not hold. `unwired_stores()` names them and they
>   keep reporting `unverifiable`: an absent adapter must never read as a clean sweep.
> - **`qdrant.chunks` is wired only when `QDRANT_URL` is set** (with `API_QDRANT_API_KEY_REF`,
>   refused at boot without it). Unset, it stays unwired and `unverifiable`. Wired, it serves
>   document-scoped requests only; a subject or corpus request keeps it `unverifiable`. It has
>   not been run against a live Qdrant.
> - **Art. 5(1)(e) is still not demonstrable.** `retention_purge_runs` has a writer now, but until
>   a purger is wired and a scheduler runs it nightly, no row is ever written.
> - **Two schema defects make two declared erasure actions impossible**, both proven by execution
>   and both owned by `db/**` — see "Schema defects found by execution" below.
> - **Request intake is now durable, but rights execution is not.** `rights_requests` and initial
>   pending `rights_request_steps` are persisted by `PostgresRightsRepository`; updates that would
>   start work or record proofs are refused until an identity-verification path is implemented.
>   No repository writes `erasure_register`, and no request proof survives because processing is
>   intentionally blocked.
> - **No KEK is provisioned.** `select_key_custody` makes one provisionable and the operator
>   procedure is written (`key_provisioning.py` docstring), but until a KEK exists under
>   `DOCAGENT_PROVIDER_KEY_MASTER` the selection returns `RefusingKeyCustody` with
>   `master_key_unavailable`, so **no provider key is stored or sealed in a deployed system
>   today**. A KEK under 32 characters returns `master_key_too_short`. Neither falls back. The
>   reference path (`tenant_key_ref`) needs no sealing and remains the one to use.
>
> ### Schema defects found by execution — owned by `db/**`, not fixed here
>
> Both were measured against the live dev schema and both are reported rather than worked around.
> The erasers set `docagent.retention_purge` before their statements regardless, so each begins
> working the moment the DDL allows it, with no change in this unit.
>
> 1. **`run_events` and `agui_event_journal` are append-only with no purge exit.**
>    `tenancy_rls.append_only()` raises on every `UPDATE`/`DELETE` for every role including the
>    owner and — unlike `audit_log_immutable` — has no `docagent.retention_purge` escape hatch,
>    although `0007_agui_event_journal`'s own docstring states erasure "runs with
>    docagent.retention_purge set, the same lawful exit audit_log uses". Both stores declare
>    `StoreAction.DELETE` in `retention.py`. **Measured consequence: `DELETE FROM documents` fails**
>    with `run_events is append-only: DELETE is refused`, because `jobs → documents`,
>    `runs → jobs` and `run_events → runs` are all `ON DELETE CASCADE`. **A document that has ever
>    been processed cannot be erased in this schema**, so `db/schema/erasure.md`'s "row delete by
>    cascade from the document" cannot hold for `jobs`, `runs` or `run_events`.
> 2. **`postgres.upload_sessions` has no table.** It is a policy id in `RETENTION_TABLE` and a
>    store on every mutating checklist, and no migration creates an `upload_sessions` relation. Its
>    eraser reports `relation_absent` so the gap stays visible.
>
> Two further register rows cannot be implemented as written, and need an owner decision rather
> than code: `db/schema/erasure.md` prescribes reassigning `documents.owner_user_id` and
> `document_versions.created_by_user_id` to "the tenant's service user", and **no migration defines
> a service user** — `users` has no column or status marking one. Those scopes refuse with
> `service_user_undefined` rather than inventing an owner. **[NEEDS-SIGNOFF]**
>
> ### Still absent — and this is the part that touches real data
>
> - The upload path calls the legal-basis gate and persists the resolved basis and purpose.
>   Corpus configuration resolves the forwarded subject to a tenant-scoped UUID author in the
>   same PostgreSQL statement; the real-database route test covers this fix. Tenant sign-off and
>   deployment evidence remain separate requirements.
> - `models.py`, `roles.py`, `sensitivity_policy.py`, `rights/access_export.py`,
>   `rights/automated_decision.py`, `breach.py`, `dossier/` — all still absent. There is no art. 15
>   or art. 20 **export assembler**, no art. 19 recipient notification, no running-job
>   cancellation, no legal hold on a subject erasure request (only on the purge), and no art. 22
>   review linkage.
> - `scripts/erasure-e2e-test.sh` is still referenced by no workflow and has still never executed
>   against a live stack. It requires `--target <env>` and refuses to guess one, so it is
>   **unverified by execution** — which is a different statement from "it fails", and must not
>   be read as either a pass or a failure. **[NEEDS-HOST]** No test in any suite touches a real
>   store.
>
> ### Known inconsistency, still unresolved
>
> `retention.py` and `db/schema/retention.md` disagree on the document duration (30 days here,
> 36 months there), so `validate_duration("postgres.documents", …)` still rejects the documented
> policy. Nothing checks that the two agree. One of the two is wrong and it is a tenant/operator
> decision which — recorded in `docs/compliance/09-retention.md` §1. **[NEEDS-SIGNOFF]**
>
> The new store added in this change, `postgres.agui_event_journal` (`0007_agui_event_journal`), is
> consistent across all four places in the same change: the migration (7 days, enforced in-row),
> `retention.py`, `db/schema/retention.md` and `db/schema/erasure.md` — and `db/tests` asserts the
> first two agree.
>
> ### The store counts, settled
>
> Three vocabularies, three counts, all correct for what they count — `stores.py` holds all three
> and the mapping is total in both directions:
>
> | Count | What it counts | Where |
> |---|---|---|
> | **17** | retention policy ids — one duration and one erasure action each | `retention.py`, the rights checklists |
> | **10** | store families — the `Store` column; decides credential and query shape | `db/schema/{retention,erasure}.md` |
> | **14** | runtime store ids — what the release gate proves against a live stack | `scripts/erasure-e2e-test.sh` |
>
> It was 18 / 11 / 15 until `langgraph.checkpoints` was removed. **That removal is why two
> `test_store_vocabulary.py` cross-checks are red:** `db/schema/{retention,erasure}.md` still
> carry the `LangGraph` family row and `scripts/erasure-e2e-test.sh` still lists the `checkpoints`
> runtime id, and both files belong to other units. The exact lines are in `handoff.md` W5-9.
> Neither test is wrong — they are the cross-vocabulary gate correctly detecting that one of three
> owners has moved.
>
> **Why the store was removed rather than marked unprovisioned.** No migration creates a
> checkpoint relation, nothing writes one, and the erasure proof counted `run_checkpoint_refs`,
> a table that does not exist. While the row sat on the checklists **no subject request of any
> kind could reach `completed`**, because nothing could report a timed, counted result for it — so
> the arts. 15 and 16 one-month deadlines were unmeetable by construction. A false completion and
> a permanent incompletion are both failures.
>
> The mechanism that caught it survives for the next one: `stores.NOT_PROVISIONED` (now empty) and
> `checklists._assert_unprovisioned_stays_unprovable()`, which raises at import if a declared-but-
> absent store is ever marked `not-applicable` on a mutating right. That matters because
> `rights.store_proven` returns True for `not-applicable` on `state=done` **alone** — no timestamp,
> no residual count — so `not-applicable` is the one action that would let a phantom store report
> itself handled. The registry is validated against `RETENTION_TABLE` at import, so a future
> off-by-one raises rather than waiting to be found in an audit.

### P0
- [ ] **[NEEDS-SIGNOFF]** Encode the role map: tenant = controller for its documents, operator = processor (art. 28
      contract before any real document); operator = controller for accounts, security and
      operations; self-hosted = client is controller and operator, no publisher access, no
      telemetry; hosting/backup/observability vendors = operator sub-processors; LLM provider per
      mode A/B/C.
- [ ] **[NEEDS-SIGNOFF for the register contents]** Legal basis + purpose per document type with consent lifecycle (free, specific, proven,
      withdrawable as easily as given; withdrawal stops processing); a depositor's consent does not
      cover people named inside the document.
- [ ] Purposes limited to the requested analysis, search, correction and export: no training, no
      advertising, no cross-tenant reuse. Without basis and purpose the corpus stays blocked in
      quarantine (fail closed).
- [ ] Retention table above as data; reject any policy with an unlimited duration; daily purge job
      that logs per-store results and alerts on failure.
- [ ] Erasure orchestrator: verified request → access blocked → running jobs cancelled → per-store
      erasure → verification → report. Every step idempotent and re-runnable.
- [ ] Per-store steps for all ten stores plus provider and already-exported files (art. 19).
- [ ] Never report "erased" without proof: a failed store leaves the request open, access blocked
      and an alert raised; a legal retention obligation suspends erasure with reason and date.
- [ ] Subject rights: access/portability export (readable + JSON/CSV: account, documents, findings,
      decisions, providers used; third-party data protected); rectification (new version, old value
      excluded from RAG and exports); erasure (procedure above); restriction/objection (document
      frozen: no LLM, no RAG, no export); art. 22 (no legally or significantly affecting decision
      without real human review, with explanation and contestation).
- [ ] Deadlines: one month, +2 if justified and announced; identity verified without excessive
      collection; a request received by the operator is forwarded to the controller tenant.
- [ ] **[NEEDS-SIGNOFF]** Breach procedure: detect, contain, preserve evidence, open the breach register; as processor
      notify the tenant without undue delay; as controller assess risk and notify the authority
      within 72 hours of becoming aware unless risk is unlikely; inform data subjects if risk is
      high; remediate, document, rehearse yearly.
- [ ] **[NEEDS-SIGNOFF — DPO/legal; see `../../../../docs/compliance/`, which holds none of these documents yet]** Compliance dossier: art. 30 register for the operator plus a tenant template; art. 35 DPIA
      screening before the first real document, full DPIA if high risk (large-scale sensitive data,
      evaluation of people); art. 37 DPO need and art. 27 EU representative assessment with a
      published confidentiality contact; versioned sub-processor list with DPA, region and transfer
      analysis; operator local law checked.
- [ ] **[NEEDS-HOST]** End-to-end erasure test in CI: inject a test document, erase, assert no trace anywhere.
      `scripts/erasure-e2e-test.sh` is written but runs in no workflow and has never executed
      against a live stack; it needs the ten real stores, not a mock.

### P1
- [ ] Provider-side deletion requests for mode C; mode B informs the tenant with the provider's
      stated retention in the report.
- [ ] Art. 22 review queue linked to `../policy` mandatory-review flags.

### P2
- [ ] Vector erasure proof: control search after point deletion, per tenant and document.

## 5. Rules & constraints

- Status is "requirements to implement", never "proof of compliance". Durations, bases and roles
  are validated by the operator and each tenant.
- Fail closed: no legal basis → blocked corpus; unknown sensitivity → Sensitive; Sensitive data uses
  local LLM and embeddings by default, external provider only on an explicit, logged `tenant_admin`
  decision plus human review.
- Never report an erasure as complete without per-store proof. Partial success keeps the request
  open and access blocked.
- Logs and traces store no content; pseudonymous identifiers are deleted at their deadline. Any new
  store added anywhere in the project must appear in both the retention and the erasure tables
  before it may hold real data.

### Extraction path

Extracting `privacy` into its own container would mean: an internal REST API for the gates that
`../documents` and `../llm` call on every upload and every provider call (so the gate decisions
must be cacheable with an explicit version, or latency suffers); credentials for **all ten** stores
in one service, which concentrates risk and needs its own secret boundary and audit; and a
transactional outbox so erasure steps are not lost between the API and the worker. Worth doing if
erasure must run on a separate schedule or with separately-held credentials; the current module
boundary already keeps a distinct DB role and its own queues.

## 6. Definition of Done

- [ ] Request, report and retention contracts versioned in `../../../../packages/contracts`.
- [ ] Tests: unit (basis gate, retention resolver, deadlines), integration (full cross-store
      erasure), security (no cross-tenant request), edge (erasure mid-run, legal hold, failed
      store, repeated erasure).
- [ ] Logs carry `correlation_id` and `request_id`, no personal data; proofs stored, not logged.
- [ ] Limits: step timeout, bounded retries, purge window, export file 7 days / link 15 minutes.
- [ ] Metrics: open/overdue requests by type, erasure step failure rate, purge failures.
- [ ] Operator doc: failed erasure step, breach declaration, replaying the erasure register after a
      restore; rollback for a bad retention policy change.
- [ ] Retention and erasure tables updated for every store introduced since the last release.

## 7. Related

- [`../documents/`](../documents/README.md) — quarantine gate and version model.
- [`../policy/`](../policy/README.md) — roles, break-glass, mandatory review flags.
- [`../llm/`](../llm/README.md) — provider modes, region, retention, training flags.
- [`../core/`](../core/README.md) — log redaction and the fake-personal-data test.
- [`../../../../docs/compliance`](../../../../docs/compliance) — dossier artefacts. Spec: 08A-A..K
  (full privacy chapter), 09 (store roles), 12 (rights endpoints), 14 (P0 scope).
