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
- The erasure procedure across all ten stores, with per-store proof.
- Subject rights: access/portability, rectification, erasure, restriction/objection, art. 22 review.
- Breach register, 72-hour notification workflow, and the compliance dossier (processing register,
  DPIA screening, DPO / EU-representative assessment, sub-processor list).

**Does not own**
- Document storage and versioning — `../documents`. Role and ACL enforcement — `../policy`.
- Provider activation UI and key handling — `../llm` (privacy supplies the constraint).
- Physical deletion inside worker-owned stores — executed by `../../../worker-agent` and
  `../../../worker-ocr` on erasure jobs issued here.

## 2. Planned structure

```
privacy/
  __init__.py
  router.py                  # /api/v1/privacy/* : notice, my-data, requests, retention
  schemas.py                 # Pydantic models for every request and proof report
  models.py                  # privacy_requests, legal_bases, retention_policies, breaches
  roles.py                   # controller/processor/sub-processor map per situation
  legal_basis.py             # art. 6 basis + purpose per document type; consent lifecycle
  sensitivity_policy.py      # Standard/Personal/Sensitive rules consumed by ../llm
  retention.py               # retention table as data + resolver per store
  purge_job.py               # daily purge, per-store result, alert on failure
  erasure/
    orchestrator.py          # idempotent, re-runnable step machine with per-store proof
    steps_postgres.py        # delete rows; pseudonymise audit
    steps_objects.py         # VersityGW: versions, pages, OCR artefacts, exports, links
    steps_vectors.py         # Qdrant points by tenant_id + document_id + control search
    steps_cache.py           # Redis keys; TTL as backstop
    steps_queues.py          # RabbitMQ/DLQ expiry; workers refuse deleted documents
    steps_checkpoints.py     # LangGraph run states and checkpoints
    steps_workers.py         # worker temp files destroyed at end of job
    steps_logs.py            # pseudonymous identifiers expire; no content stored
    steps_identity.py        # Tinyauth account and sessions
    steps_backups.py         # expiry; erasure register replayed before any restore
    steps_providers.py       # provider-side deletion when the API allows it
    report.py                # per-store status, proof, open/blocked reasons
  rights/
    access.py                # art. 15/20 export, third parties protected
    rectification.py         # art. 16: new version; old value out of RAG and exports
    restriction.py           # art. 18/21: frozen - no LLM, no RAG, no export
    automated_decision.py    # art. 22: human review, explanation, contestation
    deadlines.py             # one month, +2 months if justified and announced
  breach.py                  # detect, contain, preserve evidence, 72h notification workflow
  dossier/
    register.py              # art. 30 register: operator + tenant template
    dpia.py                  # art. 35 screening; full DPIA if high risk
    dpo_assessment.py        # art. 37 DPO need + art. 27 EU representative
    subprocessors.py         # published list, DPA, region, transfer analysis
  tests/                     # end-to-end erasure, retention table, basis gate
```

## 3. Interfaces & contracts

**Inbound**
- `GET /api/v1/privacy/notice` (public, reachable before login) and `GET /api/v1/privacy/me`
  (my data, active AI provider, retention durations).
- `POST /api/v1/privacy/requests/{access|erasure|rectification|restriction|objection}`.
- `GET /api/v1/privacy/requests/{request_id}` — status, deadline, decision, proof.
- `GET/PUT /api/v1/privacy/retention` (no unlimited value accepted) and
  `GET/PUT /api/v1/privacy/legal-basis` (basis + purpose per document type).
- In-process gates: `assert_basis_present(document_type)`,
  `allowed_providers(sensitivity, tenant_id)`, `is_frozen(document_id)`.

**Outbound**
- PostgreSQL: `privacy_requests`, `legal_bases`, `retention_policies`, `erasure_steps`,
  `breach_register`, `subprocessors`, `dpia_screenings`, `consent_records`. Links are short-lived.
- RabbitMQ: `docagent.privacy.erasure.v1`, `docagent.privacy.export.v1` (references only).
- VersityGW: subject-access archives under `{tenant_id}/privacy/{request_id}/`.

**Events** — `privacy.request.opened`, `privacy.access.blocked`, `privacy.erasure.step.completed`,
`privacy.erasure.step.failed`, `privacy.erasure.completed`, `privacy.breach.opened`.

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

> **Status (this change)** — implemented: `schemas.py`, `retention.py` (retention table as data,
> no unlimited duration), `rights.py` (per-store proof; a request cannot complete without it),
> `service.py` (legal-basis and provider-scope gates), `router.py`.
> Not yet: the `erasure/` step modules, `breach.py`, `dossier/`, and the purge job.

### P0
- [ ] Encode the role map: tenant = controller for its documents, operator = processor (art. 28
      contract before any real document); operator = controller for accounts, security and
      operations; self-hosted = client is controller and operator, no publisher access, no
      telemetry; hosting/backup/observability vendors = operator sub-processors; LLM provider per
      mode A/B/C.
- [ ] Legal basis + purpose per document type with consent lifecycle (free, specific, proven,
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
- [ ] Breach procedure: detect, contain, preserve evidence, open the breach register; as processor
      notify the tenant without undue delay; as controller assess risk and notify the authority
      within 72 hours of becoming aware unless risk is unlikely; inform data subjects if risk is
      high; remediate, document, rehearse yearly.
- [ ] Compliance dossier: art. 30 register for the operator plus a tenant template; art. 35 DPIA
      screening before the first real document, full DPIA if high risk (large-scale sensitive data,
      evaluation of people); art. 37 DPO need and art. 27 EU representative assessment with a
      published confidentiality contact; versioned sub-processor list with DPA, region and transfer
      analysis; operator local law checked.
- [ ] End-to-end erasure test in CI: inject a test document, erase, assert no trace anywhere.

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
