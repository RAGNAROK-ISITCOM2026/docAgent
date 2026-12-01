# worker-ocr — document ingestion, OCR and Document IR production

> Deployment unit: worker-ocr
> Spec sections: 03, 02A (service 6), 08, 08A-E/F/G, 09, 11, 13, 14
> Phase: P0

## 1. Responsibility

worker-ocr is the only component allowed to touch raw uploaded bytes. It consumes ingestion
jobs from RabbitMQ, reads the object from the VersityGW quarantine prefix, validates it,
extracts text and structure, and writes a **Document IR** plus a provenance and quality report.
It never calls an LLM, never performs retrieval, and never decides business permissions. It is
the CPU-heavy unit of the platform, so it runs with concurrency 1 at start and strict per-file
caps.

**Owns**
- Upload validation: real MIME sniffing, extension agreement, size, page count, checksum.
- Mandatory antivirus scan and the fail-closed quarantine decision.
- Native PDF text-layer extraction (preferred path) and the OCR fallback.
- LiteParse + OCRia-nano-1 invocation, reading order, table and layout extraction.
- Document IR construction, block identifiers, per-page confidence and `needs_review` state.
- Extraction report, provenance contract, page render artefacts written back to VersityGW.
- Temporary file lifecycle inside its own tmpfs; destruction at job end.

**Does not own**
- Document lifecycle, versions, ACL, tags, retention fields — `services/api/app/documents/`.
- Sensitivity level capture and legal-basis gating UI — `services/api/app/privacy/`.
- Chunking, embeddings, vectors — `services/worker-agent/rag/`.
- Any LLM call, plan or agent decision — `services/worker-agent/`.
- Signed download links and export rendering — `services/worker-agent/export/`.

## 2. Planned structure

```
worker-ocr/
  consumer.py              # RabbitMQ consumer, ack/nack, bounded retry, DLQ routing
  pipeline.py              # stage sequencer: validate -> extract -> IR -> quality
  validation/
    mime.py                # magic-byte sniffing vs declared extension
    limits.py              # size, page-count, per-file timeout caps
    checksum.py            # sha256 of original, stored with the version
    antivirus.py           # scanner client; unavailable => stay in quarantine
    decision.py            # fail-closed verdict object (accept | quarantine | reject)
  extraction/
    pdf_native.py          # text-layer extraction, tried first
    liteparse_client.py    # LiteParse driver, page-by-page, bounded
    ocria_runner.py        # OCRia-nano-1 CPU inference, single slot
    reading_order.py       # column/RTL-aware block ordering
    tables.py              # table detection and cell reconstruction
    language.py            # per-page language detection (fr, ar, bilingual)
  ir/
    schema.py              # Document IR model, versioned
    builder.py             # pages/blocks/headings/paragraphs/tables assembly
    provenance.py          # document/version/hash + page + block_id binding
    confidence.py          # per-block/page score -> needs_review threshold
  artifacts/
    renderer.py            # page images/thumbnails written to VersityGW
    writer.py              # IR + report upload, object refs returned to the API
  resume/
    progress.py            # per-page checkpoint so a restart does not redo pages
  observability/
    metrics.py             # pages/min, RSS peak, per-stage duration, failure codes
    logging.py             # structured logs, ids only, allowlisted fields
  profiles/
    document_profiles.yaml # per-profile DPI, page cap, timeout, OCR aggressiveness
  benchmark/
    runner.py              # on-VPS measurement harness for fr / ar / bilingual corpora
  tests/
    test_validation.py     # MIME spoofing, oversize, page bomb, bad checksum
    test_failclosed.py     # scanner down => quarantine, never accepted
    test_ir_contract.py    # IR schema + provenance completeness
    test_needs_review.py   # low confidence never reported as certain text
    test_resume.py         # restart mid-document resumes, no duplicate pages
```

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ queue `ocr.jobs` — payload carries references only:
  `tenant_id, document_id, version_id, object_ref, source_hash, ocr_profile, job_id,
  run_id, correlation_id`. Never document content, never a filename in a log.
- VersityGW read on the quarantine prefix for `object_ref`, scoped service credentials.
- Document profile configuration read at startup; no per-request remote config.

**Outbound**
- VersityGW write: `ir/<document_id>/<version_id>.json`, page renders, extraction report.
- REST callback to the API `PATCH /internal/v1/documents/{id}/versions/{version_id}/ocr`
  with status (`ready | needs_review | failed | quarantined`), object refs, page count,
  per-page confidence summary and the validation verdict. PostgreSQL stays the source of truth.

**Events**
- `ocr.events` publishes `ocr.started`, `ocr.page.done`, `ocr.needs_review`, `ocr.failed`,
  `ocr.completed`, each with `job_id/run_id/correlation_id`, forwarded to the client by the
  Realtime Gateway over WebSocket/AG-UI.
- Failures after bounded retry go to `ocr.jobs.dlq` with a 7-day expiry.

Document IR sketch (shape only, versioned in `packages/contracts`):

```
{ ir_version, document_id, version_id, source_hash, language,
  pages: [ { page_number, language, confidence, needs_review,
             blocks: [ { block_id, type, text, bbox?, heading_path?, table? } ] } ],
  source_ref: { object_ref, checksum } }
```

`bbox` is present only when the extractor actually produced coordinates; it is never invented.

## 4. Implementation plan

### P0
- [ ] Define and version the Document IR schema in `packages/contracts`; publish a JSON Schema.
- [ ] Implement the consumer with manual ack, bounded retry count and DLQ routing.
- [ ] Implement MIME sniffing, extension agreement, size cap, page-count cap, sha256 checksum.
- [ ] Integrate the antivirus scanner; make scanner unavailability keep the object in quarantine.
- [ ] Refuse to start extraction when the sensitivity level is absent — treated as Sensitive.
- [ ] Implement native PDF text-layer extraction and the decision rule that chooses OCR.
- [ ] Integrate LiteParse + OCRia-nano-1 with one inference slot and a per-file timeout.
- [ ] Implement reading order (including right-to-left) and table reconstruction.
- [ ] Build the IR with stable `block_id`s and the full provenance binding.
- [ ] Implement the confidence threshold and the `needs_review` page state.
- [ ] Write per-page progress checkpoints; verify resume after a worker restart.
- [ ] Run the worker non-root, read-only root filesystem, tmpfs scratch, CPU/RAM/PID limits,
      no outbound network beyond VersityGW, RabbitMQ and the internal API.
- [ ] Export metrics: pages/min, peak RSS, per-stage duration, quarantine and failure counters.
- [ ] Add the log-leak test: inject a fake personal datum, fail if it appears in logs or traces.
- [ ] Add the end-to-end erasure test: no IR, page render or temp file survives an erasure job.

### P1
- [ ] OCR review loop: surface `needs_review` pages to the Review Queue with page refs.
- [ ] Per-profile tuning (DPI, deskew, denoise) driven by `document_profiles.yaml`.
- [ ] Back-pressure signal to the API when `ocr.jobs` depth passes the operational threshold.

### P3
- [ ] Re-measure OCRia-nano-1 and LiteParse throughput on this VPS against representative
      French, Modern Standard Arabic and bilingual corpora; publish CER/WER per document type.
- [ ] Decide concurrency > 1 only if the measured peak RSS keeps ≥ 1 GB system RAM free.

## 5. Rules & constraints

- **Fail closed.** No antivirus verdict → quarantine. Unknown sensitivity → treated as Sensitive.
  No verified encryption at rest → no real documents processed.
- **Sensitivity is decided before anything reaches an LLM.** worker-ocr never calls an LLM, and
  it records the level so downstream units can enforce local-only models for Sensitive documents.
- **Uncertainty is never hidden.** Low-confidence OCR produces `needs_review`, not confident text.
- **Source content is untrusted data.** Nothing extracted from a document may alter the pipeline,
  select a tool, or widen a limit.
- **Logging.** Never log document content or excerpts, filenames, emails, prompts or keys. Only
  `tenant_id, document_id, version_id, job_id, run_id, correlation_id`, stage and error code.
  Not disableable in production.
- **Queues carry references.** RabbitMQ messages hold object refs and ids, never bytes or text.
- **VPS budget.** Concurrency 1 at start, CPU priority to the API, per-file page/size/time caps,
  tmpfs sized so a large document cannot fill the host volume.
- **Isolation.** Non-root user, no Docker socket, no host mounts beyond the storage path,
  dedicated service identity and secrets, outbound network closed by default.
- **Licensing is an open item.** OCRia-nano-1 and LiteParse licences must be validated separately
  for the intended use before any production corpus is processed.

## 6. Definition of Done

- [ ] Document IR and the OCR callback contract documented and versioned in `packages/contracts`.
- [ ] Unit, integration, security and edge-case tests: MIME spoofing, page bomb, corrupt PDF,
      scanner outage, mid-page restart, RTL and bilingual samples.
- [ ] Structured logs carry `correlation_id` and `run_id` and contain no personal data; the
      log-leak test passes.
- [ ] Time, memory, retry and per-file budget limits are configured and asserted in tests.
- [ ] Metrics (pages/min, P50/P95/P99 duration, peak RSS, quarantine rate) and acceptance
      evidence recorded for the reference corpora.
- [ ] Operator runbook and rollback documented in `docs/runbooks/`; DLQ drain procedure included.
- [ ] Retention and erasure tables updated for IR objects, page renders and temp scratch.
- [ ] OCRia-nano-1 / LiteParse licence review recorded as an ADR, with the vendor-benchmark
      re-measurement attached.

## 7. Related

- `../api/` — document lifecycle, sensitivity capture, ACL, job creation.
- `../worker-agent/` — consumes the Document IR; orchestration and agents.
- `../worker-agent/rag/` — chunks and indexes the Document IR.
- `../shared/` — common ids, logging allowlist, storage and queue clients.
- `../../packages/contracts/` — Document IR schema and internal callback payloads.
- `../../docs/runbooks/` — quarantine handling, DLQ drain, benchmark procedure.
- Spec sections: 03 (OCR & Document IR), 02A (service 6), 08 (worker isolation),
  08A-E/F/G (sensitivity, retention, erasure), 11 (VPS), 13 (OCR metrics), 14 (P0).
