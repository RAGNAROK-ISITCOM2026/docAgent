# docs/compliance — GDPR dossier: requirements to implement, roles, legal bases, retention, rights, breach

> Deployment unit: n-a
> Spec sections: 08, 08A, 09, 10, 12, 14
> Phase: P0 (the whole privacy groundwork belongs to P0)

## 1. Responsibility

**Status: these are requirements to implement. This folder is NOT a proof of compliance and never
states that DocAgent is GDPR-compliant.** The roles, the legal bases and the retention periods
must be validated by the operator and by each tenant, with legal advice where needed. A document
here describes what must exist, who must sign it, and what blocks a real document from being
processed until it does.

The operator's own national law must also be checked — for example Tunisian data-protection law if
the operator is established in Tunisia — in addition to the GDPR where it applies.

**Owns**
- Records of processing, role matrix, processing-agreement checklist.
- The legal-basis and purpose register per document type.
- Privacy notice, the art.14 template for people named inside documents.
- Sub-processor list with DPAs and transfer analyses.
- The data-sensitivity policy and its consequences for provider choice.
- Retention and erasure tables, the subject-rights runbook, DPIA screening, DPO and EU
  representative assessment, breach register and the 72-hour procedure.

**Does not own**
- The Privacy Service implementation — `../../services/api/app/privacy/`.
- The erasure job mechanics per store — `../runbooks/` and the service code.
- Security controls themselves — `../architecture/` and `../../infra/`.
- Evaluation corpus rules — `../../evaluation/datasets/`.

## 2. Planned structure

```
docs/compliance/
  README.md                        # this file; status statement is mandatory in every document
  01-records-of-processing.md      # art.30 register for the operator + a template for the tenant
  02-role-matrix.md                # controller / processor / sub-processor per situation
  03-art28-agreement-checklist.md  # what the processing agreement must contain, signed before real data
  04-legal-basis-register.md       # art.6 basis + purpose per document type, chosen by the tenant
  05-privacy-notice.md             # notice before login and in the Privacy Center
  06-art14-template.md             # template the tenant uses to inform people named in documents
  07-subprocessors.md              # list, region, DPA status, transfer analysis, change notice
  08-data-sensitivity-policy.md    # Standard / Personal / Sensitive, art.9-10, local LLM by default
  09-retention.md                  # per-data retention table, no unlimited duration
  10-erasure.md                    # per-store erasure actions, idempotency, verification, report
  11-subject-rights-runbook.md     # access, portability, rectification, erasure, restriction, art.22
  12-dpia-screening.md             # art.35 screening before the first real document
  13-dpo-and-eu-representative.md  # art.37 and art.27 assessment, confidentiality contact
  14-breach-register.md            # register, 72-hour procedure, annual test
  15-national-law.md               # operator's national law, e.g. Tunisian law, and its additions
```

## 3. Interfaces & contracts

**Inbound**
- Spec 08A sections A..K, plus 09 (encryption), 10 (no content in logs), 12 (privacy endpoints).
- Each tenant's documented choices: legal basis per document type, retention periods, activated
  provider, sensitivity level at upload.
- ADRs that add a store, a provider, or a transfer — each triggers a review here.

**Outbound**
- `09-retention.md` and `10-erasure.md` are the authority for the Privacy Service jobs and for the
  daily purge job; every new store must appear in both before it holds real data.
- `05-privacy-notice.md` and `08-data-sensitivity-policy.md` supply the Privacy Center and the
  provider-activation screen wording.
- `07-subprocessors.md` is the published list tenants are informed from before any change.

**Events**
- No runtime events. The Privacy Service emits rights-request and erasure job events; their
  contracts live in `../contracts/`.

## 4. Implementation plan

> **Status — 2026-12-03. All fifteen planned documents are now written. None is signed, and no
> decision in any of them has been taken.** A ticked item below means *the requirements document
> exists and covers what the item lists* — never that the obligation is satisfied.
>
> The five dangling citations are resolved: `docs/runbooks/11-data-breach-response.md:9` and `:113`
> now reach `14-breach-register.md` and `15-national-law.md`;
> `docs/runbooks/14-move-qdrant-or-observability.md:83`, `:90`, `:91` now reach
> `07-subprocessors.md` and `12-dpia-screening.md`; `.github/SECURITY.md:30` reaches
> `14-breach-register.md`.
>
> **What is still open, and cannot be closed by writing anything:**
> - **Every decision in every document.** Roles, art. 6 bases, purposes, retention periods, the
>   DPIA conclusion, the DPO and art. 27 assessments, the supervisory authority, the national-law
>   determination, and every DPA, region and transfer analysis are `<to be completed>` and marked
>   `[NEEDS-SIGNOFF]` in place. They belong to the operator, each tenant, and a DPO or lawyer.
> - `12-dpia-screening.md` is **written but not completed** — its item stays unticked, because the
>   item requires completion before the first real document.
> - `15-national-law.md` is **written as a question frame**; the operator's establishment is not
>   determined, so its item stays unticked.
> - The art. 30 records, the role matrix, the art. 28 agreement, the sub-processor register and the
>   breach register are **empty templates**. An empty register is not an absence of risk.
> - The annual breach rehearsal has never been run. **[NEEDS-HOST]**
>
> **Engineering gaps these documents record rather than fix — updated 2026-12-03 after the privacy
> implementation wave.** Each remains an open item in `services/api/app/privacy/README.md` §4 and
> is stated plainly in the document it affects.
>
> Four gaps recorded here are now closed *in code*, with tests, and the affected documents have
> been rewritten to say exactly what changed and what did not:
> - The retention purge job exists and writes `retention_purge_runs` (`09-retention.md` §4).
> - Erasure execution across stores exists, with a per-store proof rule and a queue consumer, and
>   an open erasure or restriction **does** now reach the ACL (`10-erasure.md` §8).
> - The legal-basis gate is a real register lookup, no longer a client-supplied string
>   (`04-legal-basis-register.md` §5).
> - Access, portability and objection requests have real checklists, so their statutory deadline
>   is tracked for all six rights (`11-subject-rights-runbook.md` §8).
>
> **None of that means any of it is in force in a deployed system, and this folder does not claim
> it is.** What is still missing is precisely the part that touches real data:
> - PostgreSQL erasure and purge adapters exist for a subset of registered stores, but the full
>   cross-store path is not proven. Stores without a wired adapter report `unverifiable`
>   (erasure) or `skipped` (purge); partial execution cannot be reported as complete.
> - **No repository persists** `rights_requests`, `rights_request_steps` or `erasure_register`.
> - The upload route calls the legal-basis gate and records the resolved basis and purpose. The
>   corpus configuration route now resolves the trusted forwarded subject to a tenant-scoped UUID
>   user key in PostgreSQL; a real-database integration test covers that path. Tenant-specific
>   legal-basis decisions and all deployment sign-offs remain outstanding. The composition-root
>   ACL wiring for open restriction/erasure flags is implemented and covered by focused tests, but
>   it uses a provisional, in-memory rights repository and is not persisted across restarts.
> - No art. 15 / art. 20 **export assembler** — the checklist is tracked, nothing produces the copy.
> - Still absent entirely: art. 19 recipient notification; a legal hold on a *subject erasure
>   request* (the purge has one); art. 22 review linkage; running-job cancellation; the breach
>   register implementation; the art. 30 dossier code.
> - `scripts/erasure-e2e-test.sh` is still in no workflow and has still never run. **[NEEDS-HOST]**
>
> `packages/db/schema/retention.md` and `packages/db/schema/erasure.md` remain the per-column engineering registers.
> They are cited by, not replaced by, `09-retention.md` and `10-erasure.md`. The duration
> disagreement between `packages/db/schema/retention.md` and `services/api/app/privacy/retention.py` is
> recorded in `09-retention.md` §1 and is unresolved.
>
> **Register work, 2026-12-03 (second pass). Four changes, two of which correct things this folder
> previously asserted.**
>
> - **The export artefact sink is registered before any sink is wired.** The artefact
>   (`exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{ext}`) and its
>   `manifest.json` sidecar each have a retention row and an erasure row, added in the same change.
>   `ExportManifest.expires_at` now has a decided clock (`exported_at` + 7 days) and a named
>   populator (the caller of `build_manifest()` in the export consumer). The erasure is a **prefix
>   LIST**, not a HEAD per stored key: `export_version` is never overwritten and no table records
>   the keys, so the previous row was unimplementable. **Nothing is written to an object store yet
>   — this registers the obligation, it does not discharge it.**
> - **A second duration disagreement, found and closed.** Exports were 7 days in four registers
>   and 30 in `packages/db/schema/retention.md`. Recorded in `09-retention.md` §1 beside the
>   `postgres.documents` one, which remains open and still needs a policy decision, not a code
>   fix. One of the seventeen rows is now covered by a cross-register test; the other sixteen are
>   not.
> - **Correction: `scripts/erasure-e2e-test.sh` does not execute the register's verification
>   queries.** `packages/db/schema/README.md` claimed it ran each one. It never did — it reads the
>   registers' `Store` column only, and has itself never been executed. So those queries were
>   executed by nothing until `packages/db/tests/test_erasure_register_queries.py` landed, and that is an
>   **identifier check, not an erasure proof**: it shows a query can run, never that it returns 0
>   after a real erasure. Nothing demonstrates the latter, and §6's end-to-end erasure item below
>   stays unticked for that reason.
> - **`10-erasure.md` row 11 (LangGraph) lost its proof rather than gaining one.** Its
>   verification query counted `run_checkpoint_refs`, a table no migration creates. It now states
>   that it fails closed. Combined with the separate finding that nothing writes a checkpoint at
>   all, that store is **registered, unprovisioned and unprovable** — the honest position, not a
>   resolved item.
>
> `Governance.verification` is decided and recorded in `07-subprocessors.md` §3a: the verification
> trail is **tenant-facing**, because §3 of that document already requires the tenant to be shown
> the source and the date of every provider governance claim. The contract declares no such field,
> so that disclosure is currently **unrenderable**; the change is requested of the contract owner
> and is not made here. None of the above makes any provider activatable, and none of it is a
> claim that DocAgent is GDPR-compliant.
>
> Under this project's own fail-closed rule, **no real document may be processed** until the
> art. 28 agreement is signed, a legal basis and purpose are registered per document type, and the
> DPIA screening is completed — whatever the state of the code.

### P0
- [x] Write `02-role-matrix.md`: tenant controller / operator processor for tenant documents;
      operator controller for accounts, security and service operation; self-hosted client both
      controller and operator with no editor access and no telemetry; host, backup and external
      observability as sub-processors of the operator; LLM provider per mode A, B or C.
- [x] Write `01-records-of-processing.md` for the operator and a tenant template.
- [x] Write `03-art28-agreement-checklist.md`; no real document before it is signed.
- [x] Write `04-legal-basis-register.md`: art.6 basis and purpose per document type; consent from
      the uploader does not cover people named inside the document; no basis means the corpus stays
      blocked in quarantine.
- [x] Write `05-privacy-notice.md` and `06-art14-template.md`.
- [x] Write `07-subprocessors.md` with region, DPA status and transfer analysis per entry.
- [x] Write `08-data-sensitivity-policy.md`: Standard / Personal / Sensitive; art.9-10 condition and
      national law documented for Sensitive; local LLM and local embedding by default for Sensitive;
      external provider only on an explicit, logged tenant_admin decision, with human review;
      unknown level is treated as Sensitive.
- [x] Write `09-retention.md` with a row per data category and no unlimited duration; a daily job
      purges, logs and alerts on failure.
- [x] Write `10-erasure.md` covering PostgreSQL, VersityGW, Qdrant, Redis, RabbitMQ/DLQ, LangGraph
      checkpoints, worker temporary files, logs and traces, Tinyauth, backups, the LLM/embedding
      provider, and already-exported files (art.19 recipients informed).
- [x] Write `11-subject-rights-runbook.md` with the one-month deadline and the justified, announced
      two-month extension; identity verified without excessive collection.
- [ ] Write `12-dpia-screening.md` and complete it before the first real document.
- [x] Write `13-dpo-and-eu-representative.md` and `14-breach-register.md` with the 72-hour procedure.
- [ ] Write `15-national-law.md` for the operator's establishment.

### P1
- [ ] Add the LLM provider activation record: date, author, provider, and the exact text displayed.
- [x] Document the art.22 rule: no legally or significantly affecting decision without a real human
      review that can change the outcome, plus explanation and contestation.

### P2
- [ ] Extend retention and erasure to chunks and vectors; vectors are personal data with the same
      ACL, retention and erasure as their document.

### P3
- [ ] Add transfer analyses for externalised Grafana/Loki/Qdrant/backups before activation.
- [ ] Run the annual breach-procedure test and record the result.

## 5. Rules & constraints

- Fail closed: no legal basis and purpose means the corpus stays in quarantine; unknown sensitivity
  is treated as Sensitive; no verified encryption at rest means no real documents; no antivirus
  means the file stays in quarantine.
- Purposes are limited to the requested analysis, search, correction and export. No training, no
  advertising, no reuse between tenants.
- Never log API keys, cookies, document content or excerpts, prompts, LLM responses, user questions,
  filenames, or emails. Not disableable in production.
- User activity logs serve security, audit and evidence only — never employee evaluation or ranking.
  Metrics are aggregated with a minimum population threshold; nominative log access is limited to
  the `auditor` role and is itself logged.
- No new storage, provider, or region without an entry in the retention table, the erasure table,
  the sub-processor list, and an updated DPIA screening.
- Erasure steps are idempotent and replayable. If one store fails, the request stays open, access
  stays blocked and an alert is raised: never "erased" without evidence. A legal retention
  obligation suspends erasure, with the reason and the date recorded.
- `platform_admin` has no access to tenant content by default; exceptional access is authorised by
  the tenant, time-limited and logged.

## 6. Definition of Done

- [ ] Every document opens with the status statement: requirements, not proof of compliance.
- [ ] Role matrix, art.30 records and art.28 checklist exist and are versioned.
- [ ] Legal basis and purpose recorded per document type, per tenant, before any real document.
- [ ] Retention table complete, no unlimited duration, purge job tested and alerting on failure.
- [ ] Erasure table covers every active store; end-to-end erasure test finds no trace of the test
      document in any active store.
- [ ] Rights runbook tested, with the one-month deadline tracked per request.
- [ ] DPIA screening done before the first real document; full DPIA where risk is high.
- [ ] DPO and EU representative assessed; confidentiality contact published.
- [ ] Breach register in place, 72-hour procedure written and tested annually.
- [ ] Sub-processor list published with DPAs, regions and transfer analyses.
- [ ] Operator's national law reviewed and documented.
- [ ] Log-leak test with injected fake personal data passes.

## 7. Related

- [../runbooks/](../runbooks/) — breach response, erasure failures, provider activation
- [../architecture/](../architecture/) — stores, trust boundaries, encryption (spec 09)
- [../contracts/](../contracts/) — privacy endpoints and their expected results (spec 12)
- [../adr/](../adr/) — provider modes, optional components, storage decisions
- [../../evaluation/datasets/](../../evaluation/datasets/) — corpus rules for personal data
