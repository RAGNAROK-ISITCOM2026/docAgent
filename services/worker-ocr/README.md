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

## 2. Structure

Built: `docagent-worker-ocr`, Python 3.12, path dependency on `../shared`. Flat modules rather
than a package per stage — the unit is small enough that nesting would hide the order instead of
explaining it. Pydantic and `docagent-shared` are the only dependencies: no OCR runtime, no PDF
library, no broker client, no HTTP client. The package therefore imports, and its whole suite
runs, with **no model on disk and no network**.

```
worker-ocr/
  pyproject.toml           # docagent-worker-ocr; console script `docagent-worker-ocr`
  conftest.py              # fakes for every port: scanner, storage, queue, renderer, engine
  worker_ocr/
    jobs.py                # ocr.jobs message; content fields refused before pydantic sees them
    validation.py          # magic bytes, size/page caps, sha256, encrypted PDF, antivirus gate
    native.py              # PDF text layer first; per-page route to OCR only where it is needed
    ocr.py                 # OCRia-nano-1 / LiteParse adapter behind OcrEnginePort; lazy, local
    ir.py                  # Document IR: pages, blocks, bbox, provenance, status, review reasons
    review.py              # needs_review rules and their thresholds
    pipeline.py            # sequencer: validate -> quarantine -> native/OCR -> IR -> quality
    worker.py              # consumer loop (concurrency 1), per-file caps, heartbeat, DLQ routing
    textnorm.py            # script detection; Arabic folding for MATCHING ONLY, never for the IR
    ports.py               # ObjectStorePort, ConsumerPort, OcrCallbackPort, ObjectHead
    logs.py                # allowlisted structured logging
    errors.py              # typed errors with stable codes
  tests/                   # 309 tests: caps, fail-closed, native-before-OCR, provenance,
                           # needs_review, Arabic normalisation, heartbeat, log hygiene
```

Still to build in this folder: the page renderer and artefact writer (`PageRendererPort` and
`ObjectStorePort` implementations), LiteParse table reconstruction, per-page resume checkpoints,
`document_profiles.yaml`, the metrics exporter, and the on-VPS benchmark harness. `main()`
returns `EX_CONFIG` (78) until those adapters exist, rather than starting a worker that would
consume nothing — or, worse, one with no scanner attached.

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

Document IR as built (`worker_ocr.ir`, `ir_version = "1.0"`; the JSON Schema in
`packages/contracts` remains the source of truth and CI fails on drift):

```
{ ir_version, tenant_id, document_id, version_id, source_hash, sensitivity, status,
  created_at, language, languages,
  pages: [ { page_number, status, source, language, confidence, needs_review,
             review_reasons, width?, height?, engine_id?, error_code?, duration_ms,
             blocks: [ { block_id, kind, text, provenance, confidence, reading_index,
                         source, bbox?, language?, script?, needs_review } ] } ],
  source_ref: { object_ref, checksum, size_bytes, media_type } }
```

- `provenance` is **required on every block** — `{document_id, version_id, content_hash, page,
  block_id}` from `docagent_shared.evidence.Provenance`. Constructing a block without it raises
  `ProvenanceMissingError`, and a block whose provenance points at another page, version or hash
  raises `ProvenanceMismatchError`. The field names follow the shared Python type;
  `schemas/common/provenance.json` spells the same two fields `source_hash` and `page_number`,
  and the mapping belongs in the generated models rather than in a second hand-written copy.
- `block_id` is `p<page:04d>-b<index:03d>`: stable within a version, and equal to
  `provenance.block_id` by construction.
- `bbox` is present only when the extractor produced coordinates; it is never invented, and an
  out-of-page box is kept and flagged as `suspicious_layout` rather than silently clamped.
- `text` is stored exactly as extracted — no normalisation, no reordering, no bidi rewriting.
  `reading_index` is the extractor's own order, which for right-to-left text is already logical.
  Arabic folding (tatweel, diacritics, alef/ya/ta-marbuta, Arabic-Indic digits) lives in
  `textnorm.py` and exists for **matching keys only**.
- `status` is `ready` only when every page is clean; one doubtful page makes the document
  `needs_review`, and `failed` means no page yielded anything.

The per-file caps are enforced twice: `validation.py` rejects a page count that the cheap
pre-flight can see (`page_cap_exceeded`), and `native.plan_extraction` fails the job when the
real count exceeds the cap (`page_budget_exceeded`). A job message may lower the operator's
caps; it can never raise them.

## 4. Implementation plan

### P0
- [ ] Define and version the Document IR schema in `packages/contracts`; publish a JSON Schema.
      (`packages/contracts/schemas/document-ir.json` exists and has its own tests, but it does
      not describe what this worker emits: it spells `type`/`page_number`/`reading_order` where
      `ir.py` has `kind`/`reading_index`, and its `bbox` is page fractions where `ir.py` keeps
      extractor units. No test validates a built IR against the schema, so CI cannot fail on
      drift. The OCR callback payload is not in `openapi/api-v1.yaml` at all.)
- [x] Implement the consumer with manual ack, bounded retry count and DLQ routing.
      `worker.py`; a contract violation is never requeued, a scanner outage is acked.
- [x] Implement MIME sniffing, extension agreement, size cap, page-count cap, sha256 checksum.
- [x] Integrate the antivirus scanner; make scanner unavailability keep the object in quarantine.
      `AntivirusPort` returning `None`, an `unavailable`/`error` state, or raising — all three
      quarantine. The scanner client itself is injected by the runtime image.
- [x] Refuse to start extraction when the sensitivity level is absent — treated as Sensitive.
- [x] Implement native PDF text-layer extraction and the decision rule that chooses OCR.
      Per page, with a garbled-encoding check; the PDF reader behind `NativeTextPort`.
- [ ] Integrate LiteParse + OCRia-nano-1 with one inference slot and a per-file timeout.
      The port, the adapter, the local-only model resolution and the duration cap are built;
      the runtime itself is baked into the image and is not installed here.
- [ ] Implement reading order (including right-to-left) and table reconstruction.
      Reading order is preserved verbatim from the extractor; table reconstruction is not built.
- [x] Build the IR with stable `block_id`s and the full provenance binding.
- [x] Implement the confidence threshold and the `needs_review` page state.
      `review.py`: low page confidence, a block under the floor, failed page, empty extraction,
      missing text layer, garbled text, mixed-script paragraph, suspicious layout.
- [ ] Write per-page progress checkpoints; verify resume after a worker restart.
- [ ] Run the worker non-root, read-only root filesystem, tmpfs scratch, CPU/RAM/PID limits,
      no outbound network beyond VersityGW, RabbitMQ and the internal API.
      (Container-side; `infra/compose/compose.yaml` sets all of it. Concurrency 1 is enforced
      here: `OCR_CONCURRENCY`/`RABBITMQ_PREFETCH` above 1 is a startup error, not a warning.
      `scripts/ci-verify-hardening.sh` asserts non-root, read-only rootfs, `cap_drop: ALL`,
      no-new-privileges and the memory/CPU/PID limits; it does not yet assert the tmpfs scratch
      mounts or that worker-ocr joins no egress network, so those two remain unverified.)
- [ ] Export metrics: pages/min, peak RSS, per-stage duration, quarantine and failure counters.
      Per-stage durations and page counters are measured and returned; nothing exports them yet.
- [x] Add the log-leak test: inject a fake personal datum, fail if it appears in logs or traces.
      `tests/test_log_hygiene.py` runs a document whose blocks are the canary, proves the canary
      reaches the stored IR, and proves it reaches no log field at any depth.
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
