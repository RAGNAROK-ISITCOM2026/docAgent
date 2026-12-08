# documents — Document Service: lifecycle, versions, provenance and the quarantine gate

> Deployment unit: api
> Spec sections: 02A, 03, 08A, 09, 12
> Phase: P0

## 1. Responsibility

`documents` owns everything a document *is* before any intelligence touches it: upload sessions,
validation, the quarantine gate, metadata, versions, content hashes, classification, tags,
favourites, OCR status, retention attributes and S3 object pointers. It also owns the **provenance
contract**: the guarantee that any claim produced downstream can be traced back to
`document_id + version_id + content_hash + page_number + block_id`. A document that fails
validation, antivirus or sensitivity declaration never leaves quarantine.

**Owns**
- Upload sessions (initiate, part/complete, expiry) and object pointers in VersityGW.
- MIME/size/page validation, checksum, antivirus verdict, quarantine state machine.
- Document and version rows, immutable content hash per version, classification and sensitivity.
- Tags, favourites, OCR status projection, retention policy per document.
- The provenance contract and the page/block addressing scheme.

**Does not own**
- OCR execution, Document IR production, OCR quality review — `../../../worker-ocr`.
- ACL evaluation and quotas — `../policy`.
- Erasure execution across stores and retention enforcement job — `../privacy`.
- Export rendering — `../../../worker-agent/export`.
- IR and Evidence Pack type definitions — `../../../shared`.

## 2. Planned structure

```
documents/
  __init__.py
  router.py                # /api/v1/documents, /uploads, /versions, /tags, /favourites
  corpora.py               # /api/v1/admin/corpora: the corpus -> document-type mapping
                           #   the legal-basis gate resolves through (tenant_admin)
  schemas.py               # Pydantic request/response models, no bare dicts
  models.py                # SQLAlchemy mappings: documents, document_versions, tags
  uploads.py               # upload session lifecycle, expiry, resumable parts
  validation.py            # extension vs real MIME, size, page count, checksum
  antivirus.py             # Scanner + StreamScanner ports, ClamdScanner, scan_upload
                           #   no scanner / slow / unparseable => UNAVAILABLE => quarantine
  quarantine.py            # state machine: quarantined -> accepted | rejected | blocked
  sensitivity.py           # Standard | Personal | Sensitive; unknown => Sensitive
  classification.py        # document type, language, corpus assignment
  versions.py              # version creation, content hash, supersede rules
  provenance.py            # page/block addressing, citation reference builder
  objects.py               # VersityGW S3 pointers, key layout, lifecycle hints
  ocr_status.py            # projection of worker-ocr status onto the document row
  retention.py             # per-document retention attributes read by ../privacy
  events.py                # publishes document.* and the OCR job command
  tests/
    unit/                  # validation, sensitivity defaults, hash stability
    integration/           # upload -> quarantine -> accepted -> OCR job published
    security/              # MIME spoofing, zip/pdf bombs, path traversal in keys
```

## 3. Interfaces & contracts

**Inbound**
- `POST /api/v1/documents/uploads` → upload session with declared MIME, size, page estimate,
  **sensitivity level** and legal basis reference (both mandatory).
- `POST /api/v1/documents/uploads/{upload_id}/complete` → validation report + `document_id`.
- `GET /api/v1/documents`, `GET /api/v1/documents/{document_id}`,
  `GET /api/v1/documents/{document_id}/versions/{version_id}`.
- `GET /api/v1/documents/{document_id}/versions/{version_id}/text` — the extracted text; each
  block carries `confidence` and `bbox` (page fractions) when the stored IR has them. A malformed
  box is dropped to `null`; a pixel box (the Tesseract path) is converted with the page size.
- `GET /api/v1/documents/{document_id}/versions/{version_id}/original` (`original.py`, contract
  1.8.0) — the original PDF for the in-app viewer. `document:read` before the read and again
  after it; frozen (art. 18) → 409 `document_restricted`; erasure-blocked, quarantined, foreign
  → 404; not yet accepted → 404/409 `original_not_available`; not a PDF → 409
  `original_not_pdf`. Any sensitivity. `Content-Disposition: attachment` (no filename) and
  `Content-Security-Policy: sandbox; default-src 'none'` (the viewer fetch()es the bytes; a
  directly opened URL must not render on our origin), `Cache-Control: no-store`,
  `X-Content-Type-Options: nosniff`. The bytes are streamed from storage, abandoned past the
  cap, digest-checked against the version's content hash (`objectstore.read_original`), and
  never logged (the route logs `document_id`, `version_id`, `byte_count` only).
- `POST /api/v1/documents/{document_id}/tags`, `.../favourite`,
  `POST /api/v1/documents/{document_id}/rectifications` (called by `../privacy`).

**Outbound**
- PostgreSQL: `documents`, `document_versions`, `document_tags`, `document_favourites`,
  `upload_sessions`, `document_objects`, `document_retention`.
- VersityGW S3 keys: `{tenant_id}/quarantine/{upload_id}`,
  `{tenant_id}/{document_id}/{version_id}/original`, `.../pages/{page}.webp`,
  `.../ir/document_ir.json`, `.../snapshots/{snapshot_id}.json`.
- RabbitMQ: publishes `docagent.ocr.v1` with references only.

**Events** — `document.created`, `document.quarantined`, `document.accepted`,
`document.rejected`, `version.created`, `document.frozen`, `document.erased`.

Provenance reference, for illustration only:

```
{ "document_id": "...", "version_id": "...",   # which version the text came from
  "content_hash": "sha256:...",                # proves the bytes behind the claim
  "page_number": 7, "block_id": "p7-b12" }     # where on the page
```

## 4. Implementation plan

> **Status (verified 2026-12-03)** — implemented **and tested**: `schemas.py`, `validation.py`
> (caps + MIME sniffing), `quarantine.py` (fail-closed gate and state machine), `antivirus.py`
> (timeout => unavailable), `versions.py` (hash, version chain, provenance, object keys),
> `service.py` (404-not-403 read, tenant-scoped list post-filter).
>
> **Corrections to the previous status block (wave 1) — all three gaps it named are closed.**
>
> `POST /documents` now does the whole job. It scans the bytes, gates them, persists the document
> row and its first version through `DocumentRepository.insert`, creates a real job row through
> `../jobs`, publishes `ocr.extract`, and returns **that** job's id. The fabricated
> `job_id=f"job-{uuid4().hex}"` is gone. `GateResult.may_publish_ocr_job` is now read: when it is
> False the job row is still written (PostgreSQL is the source of truth and the row is the durable
> intent) but nothing is published, and `job.held` records the gate's reason code.
>
> `antivirus.py` had **zero callers** and the route hardcoded `verdict=AntivirusVerdict.PENDING`,
> so the fail-closed rule was a tested predicate nothing consulted. `scan_upload` is now called
> before the gate, and a `ClamdScanner` speaks clamd's `zINSTREAM` (the upload is in memory and
> already capped, so no partially stored document exists if the verdict refuses it) and `zSCAN`
> (for an object already in the bucket). **An absent scanner is `UNAVAILABLE`**, which quarantines
> and raises the operational alert — there is no configuration that makes an unscanned document
> acceptable.
>
> `legal_basis_present=bool(legal_basis_ref)` let a caller establish their own legal basis by
> sending any string. It now calls `../privacy/service.legal_basis_present`, so the answer comes
> from the register. One caveat worth stating: the register is keyed by *document type* and the
> upload form has no `document_type` field, so the corpus id stands in for it. A corpus with no
> registered basis answers False and the document stays quarantined — the fail-closed direction —
> but a `document_type` field (an OpenAPI change) or a corpus→type register is the real answer.
>
> Open art. 18/21 restrictions and art. 17 erasure blocks now reach the predicate through the
> composition-root shared SQL document `get`/`list` ACL records, before `evaluate` and the
> post-check; realtime run-access records use the same overlay. `read_document` also checks the
> rights repository directly, which keeps export-source checks covered. A register that cannot
> answer refuses the ACL assembly/read (`restriction_unavailable`). The current repository is
> provisional and in-memory, so the code path is tested but not durable across restarts.
>
> **The configuration path exists.** `corpora.py` is the `tenant_admin` surface over B's
> `CorpusDocumentTypeRepository`, and without it the legal-basis gate was unreachable in the
> other direction: an unmapped corpus blocks, nothing could map a corpus, so no document could
> be accepted at all. It grants nothing — a corpus with a document type still uploads nothing
> until a legal basis is registered for that type, is active and covers the purpose. Deactivating
> keeps the row, because "never configured" and "configured, then stopped" are different facts
> and only the second has an audit trail worth keeping.
>
> `assert_sources_readable` is also here, and belongs here: it is the download-time half of the
> export rule, and it is `read_document` applied to each source an artefact records rather than a
> second implementation of the ACL.

> The corpus admin route accepts the trusted forwarded subject, not a database UUID. The PostgreSQL
> repository resolves it to an active `tenant_admin` membership and writes that user UUID as the
> configuration author in the same tenant-scoped statement. The real-database route test covers this
> boundary; forwarded role headers are not used to establish the membership.
>
> Still not implemented: `models.py` and the PostgreSQL repository (blocked on migrations — the
> `documents` table has no `corpus_id`, no ACL relation, a `NOT NULL original_filename` this plane
> deliberately never keeps, and a `uuid` id column that cannot hold an ADR-0019 opaque id), the
> upload-session table with its TTL and cleanup (there is still no `POST /documents/uploads`
> route), and freeze support as a `DocumentState` — the *flag* now works through the ACL overlay,
> but the state machine still has no frozen state. `router.py` is still imported by no test.

### P0
- [ ] Upload session table with hard expiry (`DOCUMENTS_UPLOAD_SESSION_TTL`) and cleanup job.
- [x] Validate declared extension against sniffed MIME; reject on mismatch. Enforce
      `DOCUMENTS_MAX_FILE_BYTES` and `DOCUMENTS_MAX_PAGES` before accepting bytes where possible.
- [x] Compute SHA-256 on completion; store as the version's immutable content hash.
- [x] Antivirus scan is mandatory and fail-closed: scanner unavailable, timeout or error leaves the
      file in quarantine and raises an operational alert. No "scan skipped" path exists.
- [x] Sensitivity level is chosen at upload; an absent or unrecognised value is stored as
      `Sensitive` and triggers the Sensitive handling rules.
- [x] Block acceptance when `../privacy` reports no legal basis and purpose for the document type.
- [x] Quarantine state machine with explicit transitions, each written to the audit log.
      *(transitions proven; the per-transition audit row is not — `accept_upload` logs the gate
      outcome but never calls `../policy/audit.record` for a state change.)*
- [x] Version model: a new version never mutates an earlier one; originals are immutable except
      through an explicit, traced GDPR erasure or rectification.
- [x] Provenance contract implemented and asserted: every IR block has a stable `block_id`, and a
      citation that cannot be resolved to `(version, hash, page, block)` is a hard error.
- [x] S3 key layout with `tenant_id` as the first segment; reject any key the tenant scope cannot
      produce.
- [x] Publish the OCR job only after the document leaves quarantine. *(the job ROW is always
      written — it is the durable intent — and `create_job(publish=...)` is what decides whether
      the broker sees it. A held job logs `job.held` with the gate's reason code.)*
- [x] Persist the document and its first version on upload, then re-read the row under the
      caller's tenant filter: a write that is not visible to its own tenant fails the request
      (`write_not_scoped`) instead of returning an id nobody can read.
- [~] Freeze support: a frozen document refuses LLM, RAG and export (restriction/objection).
      *(the ACL overlay is wired and `FROZEN_DOCUMENT_FORBIDDEN` is enforced; `DocumentState` has
      no frozen state of its own, so the freeze is an ACL fact rather than a document state.)*

### P1
- [ ] OCR status projection including `needs_review` pages surfaced in the library.
- [ ] Snapshot objects used by Verifier/Editor, versioned and hash-addressed.

### P2
- [ ] Re-index trigger on version creation; old chunks and vectors deleted only after the new index
      is validated.

## 5. Rules & constraints

- Fail closed: no antivirus verdict → quarantine; unknown sensitivity → Sensitive; no legal basis →
  corpus blocked. None of these have an override flag.
- Sensitivity is decided **before** any text can be sent to an LLM or embedding provider.
- The original is never modified. Only an erasure or a rectification driven by `../privacy` may
  change or remove it, and that operation is explicit and traced.
- Every claim, finding, patch and export line must carry a resolvable provenance reference. If OCR
  confidence is low the page is `needs_review`; its text is never presented as certain.
- ACL and tenant scope are checked by `../policy` before any read and re-checked on the assembled
  list; `documents` never queries without a tenant scope.
- Filenames are personal data in this project: they are stored in PostgreSQL but never logged, never
  put in a RabbitMQ message, and never sent to a provider unless the tenant policy allows it.
- RabbitMQ messages carry object references and ids only — never document content or excerpts.

### Extraction path

Extracting `documents` into its own container would mean: moving `documents`/`document_versions`
and friends behind an internal REST API with its own PostgreSQL role and S3 credential; giving the
API plane a client that can no longer join document rows to runs and findings in one query (so
listing endpoints need either a composite read model or N+1 calls); and relocating the upload
session proxying, which is the only path that streams bytes. Worth doing when upload/OCR traffic
needs independent scaling or a separate storage credential boundary; until then the module plus a
dedicated DB role is sufficient.

## 6. Definition of Done

- [ ] Upload, version and provenance contracts documented and versioned in
      `../../../../packages/contracts`.
- [ ] Tests: unit (validation, sensitivity default, hash), integration (full quarantine path),
      security (MIME spoof, decompression bomb, key traversal, cross-tenant key access), edge
      (0-page PDF, 1-page scan, mixed-language document, resumed upload).
- [ ] Logs carry `correlation_id` and `document_id`, and contain no filename or content.
- [ ] Limits set: file size, page count, upload session TTL, scan timeout, retry bounds.
- [ ] Metrics: quarantine rate by reason, scan latency, validation rejection rate, versions/doc.
- [ ] Operator doc: releasing a quarantined file, reprocessing a version, rollback of a bad version.
- [ ] `documents`, `document_versions`, `upload_sessions`, `document_objects` present in the
      retention and erasure tables of `../privacy`.

## 7. Related

- [`../policy/`](../policy/README.md), [`../privacy/`](../privacy/README.md),
  [`../core/`](../core/README.md), [`../llm/`](../llm/README.md)
- [`../../../worker-ocr/`](../../../worker-ocr/README.md),
  [`../../../shared/`](../../../shared/README.md), [`../../../../db/migrations`](../../../../db/migrations)
- Spec: 03 (OCR, Document IR, provenance contract), 08A-E/F (sensitivity, retention),
  09 (storage roles), 12 (upload and delete contracts).
