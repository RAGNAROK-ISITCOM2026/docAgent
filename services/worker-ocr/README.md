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
explaining it.

Dependencies are **pure Python only**: `docagent-shared`, `pydantic`, `pypdf` (the native text
layer), `httpx` (storage and the API callback) and `aio-pika` (the broker). Each transport is
constructed lazily *inside* its adapter, so importing the package still opens no socket and the
whole suite runs with **no model on disk and no network**. The OCR recogniser and the page
renderer are **system binaries** baked into the runtime image, deliberately not Python
dependencies: `engine.py` detects their absence and the composition root refuses to start rather
than attach an engine that would return empty pages.

```
worker-ocr/
  pyproject.toml           # docagent-worker-ocr; console script `docagent-worker-ocr`
  conftest.py              # fakes for every port: scanner, storage, queue, renderer, engine
  worker_ocr/
    jobs.py                # ocr.jobs message; content fields refused before pydantic sees them
    validation.py          # magic bytes, size/page caps, sha256, encrypted PDF, antivirus gate
    native.py              # PDF text layer first; per-page route to OCR only where it is needed
    pdftext.py             # NativeTextPort over pypdf: the author's own characters, exact
    pdfbbox.py             # block positions for the native layer: poppler `pdftotext
                           #   -bbox-layout`, aligned to pypdf's paragraphs (page fractions)
    ocr.py                 # OcrEnginePort and the LiteParse/OCRia adapter; lazy, local-only
    engine.py              # CPU recogniser + page renderer adapters; absence is detected
    ir.py                  # Document IR: pages, blocks, bbox, provenance, status, review reasons
    review.py              # needs_review rules and their thresholds
    pipeline.py            # sequencer: validate -> quarantine -> native/OCR -> IR -> quality
    worker.py              # consumer loop (concurrency 1), per-file caps, heartbeat, DLQ routing
    runtime.py             # composition root: env -> adapters, or exit 78 naming what is absent
    amqp.py                # ConsumerPort over RabbitMQ; passive declare, prefetch 1
    objectstore.py         # ObjectStorePort over VersityGW; SigV4; every key tenant-prefixed
    callback.py            # OcrCallbackPort: PATCH /internal/v1/.../ocr; names the tenant
    antivirus.py           # AntivirusPort over clamd; no verdict means quarantine
    textnorm.py            # script detection; Arabic folding for MATCHING ONLY, never for the IR
    ports.py               # ObjectStorePort, ConsumerPort, OcrCallbackPort, ObjectHead, StoredObject
    logs.py                # allowlisted structured logging
    errors.py              # typed errors with stable codes
  benchmark/
    runner.py              # the on-VPS measurement `scripts/ocr-benchmark.sh` is bound to
  tests/                   # 419 tests: caps, fail-closed, native-before-OCR, provenance,
                           # needs_review, Arabic normalisation, heartbeat, log hygiene,
                           # tenant key scoping, recogniser report parsing, startup refusal
```

`main()` now has a path that runs `OcrWorker.run`: it validates the configuration, proves the
heartbeat file is writable, binds every adapter through `runtime.build_runtime`, installs a
SIGTERM handler that stops the loop *after* the page in flight, then consumes. It still exits
`EX_CONFIG` (78) with `runtime_adapters_unavailable` when any required adapter is absent, naming
the absent environment **variables** and never their values — and `EX_TEMPFAIL` (75) when the
broker fails mid-run, which calls for a restart rather than a rebuild.

Still to build in this folder: LiteParse table reconstruction, per-page resume checkpoints,
`document_profiles.yaml`, and the metrics exporter.

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ queue `ocr.jobs` — payload carries references only:
  `tenant_id, document_id, version_id, object_ref, source_hash, ocr_profile, job_id,
  run_id, correlation_id`. Never document content, never a filename in a log.
  The queue is declared **passively**: this worker never creates it, because a queue created
  here would have no `x-dead-letter-exchange` and `nack(requeue=False)` would then silently
  discard every failed job instead of routing it to `ocr.jobs.dlq`.
- VersityGW read on the quarantine prefix for `object_ref`, scoped service credentials.
- Document profile configuration read at startup; no per-request remote config.

**Startup configuration** (names only; no value is ever logged)
- Storage: `S3_ENDPOINT`, `S3_BUCKET_QUARANTINE`, `S3_BUCKET_DOCUMENTS`, `S3_ACCESS_KEY_ID`,
  `S3_SECRET_ACCESS_KEY`, `S3_REGION?`, `S3_TIMEOUT_SECONDS?`
- Broker: `RABBITMQ_URL`, `RABBITMQ_PREFETCH` (must be 1), `OCR_QUEUE?`
- Scanner: `ANTIVIRUS_ENDPOINT` (`host:port` or `unix:/path`), `ANTIVIRUS_TIMEOUT_SECONDS?`
- Callback: `INTERNAL_API_BASE_URL`, `INTERNAL_SERVICE_ID?`, `INTERNAL_API_TIMEOUT_SECONDS?`
- Engine: `OCR_ENGINE_KIND` (`ocria-nano-1` default | `tesseract` | `none`), `OCR_MODEL_DIR`,
  `OCR_LANGUAGES`, `OCR_RECOGNISER_BIN?`, `OCR_RENDERER_BIN?`, `OCR_RENDER_DPI?`,
  `OCR_PAGE_TIMEOUT_SECONDS?`

All five groups are **required** to start (the engine group only when `OCR_ENGINE_KIND` is not
`none`). A worker with no scanner could process a document with no scanner at all; one with no
storage, broker or callback would consume nothing or report nothing; one with no recogniser
would turn every scanned page into `needs_review` and make a missing binary look like a quality
problem. None of those is a degraded mode worth having.

`OCR_ENGINE_KIND` is explicit on purpose. ADR 0003 decides OCRia-nano-1 via LiteParse; the
composition root will **not** quietly substitute another recogniser for it. The OCRia path is
the default and needs its baked artefact, any substitute must be named by the operator, and
switching OCR off must also be said out loud. Whichever engine is attached, the IR records it
per page, so a benchmark can always say what it measured.

**Storage key layout.** Every physical key is tenant-prefixed, unconditionally:
`{tenant_id}/quarantine/{upload_id}` for reads, `{tenant_id}/ir/{document_id}/{version_id}.json`
for writes. A job whose `object_ref` names another tenant's path therefore addresses
`{own_tenant}/{other_tenant}/...` — a key that does not exist, refused by the gateway rather
than served. The *logical* ref is what the callback reports and PostgreSQL stores; the prefix
never leaves the adapter.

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
- **Native PDF pages now carry positions (2026-12-08).** `pdfbbox.py` runs poppler's
  `pdftotext -bbox-layout` once per document (the binary ships with `poppler-utils`, already in
  the image for `pdftoppm`; no new Python dependency) and aligns its words to pypdf's
  paragraphs: the box is the union of the matched words as fractions of the page size poppler
  reports, kept only when at least 60% of the paragraph's words match. The text, its order and
  the block ids are unchanged. Any failure (binary missing, deadline, non-zero exit, a report
  over 32 MiB, a scratch area that cannot be created, an unmatched paragraph) leaves `bbox` null
  for that block — positions fail open, the text never does. Bounds: only pages `1..max_pages`
  are asked for (`-f 1 -l`); the deadline is min(30 s, 20% of the job's duration budget); output
  is read in chunks and the child KILLED at the cap or the deadline; the child runs under
  `RLIMIT_AS` 512 MiB and an `RLIMIT_CPU` matching the deadline (POSIX); alignment is capped per
  page (20 000 words, 512 paragraphs, 500 tokens each, a 2 000-word search window). Argv list,
  scrubbed environment, stdin closed, stderr discarded, private temp dir under the scratch tmpfs,
  removed afterwards; a failed cleanup logs `reason_code` only, never the path.
- **Known unit mismatch, not fixed here:** the Tesseract path writes `bbox` in render PIXELS
  (`engine.parse_tesseract_tsv`) with the render size as the page `width`/`height`, while the
  ONNX and native paths write page fractions as the contract requires. The API's `/text`
  projection converts pixel boxes with the page size; the producer should be fixed to write
  fractions.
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
      `worker.py` decides; `amqp.AmqpConsumer` carries it. A contract violation is never
      requeued, a scanner outage is acked and quarantined. Prefetch is pinned to 1 at the
      transport as well as in the loop, and a second delivery before the first is settled is
      refused rather than tolerated.
- [x] Implement MIME sniffing, extension agreement, size cap, page-count cap, sha256 checksum.
- [x] Integrate the antivirus scanner; make scanner unavailability keep the object in quarantine.
      `AntivirusPort` returning `None`, an `unavailable`/`error` state, or raising — all three
      quarantine. The scanner client itself is injected by the runtime image.
- [x] Refuse to start extraction when the sensitivity level is absent — treated as Sensitive.
- [x] Implement native PDF text-layer extraction and the decision rule that chooses OCR.
      Per page, with a garbled-encoding check; `pdftext.PypdfNativeSource` behind
      `NativeTextPort`. A PDF with a usable layer never reaches the OCR engine, and a mixed
      document pays only for the pages that need recognition.
- [ ] Integrate LiteParse + OCRia-nano-1 with one inference slot and a per-file timeout.
      The port, the adapter, the local-only model resolution, the per-page and per-file
      duration caps, the single inference slot (`OMP/OPENBLAS/MKL_NUM_THREADS=1` on a scrubbed
      subprocess environment) and a working CPU recogniser adapter are all built.
      **The OCRia-nano-1 artefact itself does not exist**: every digest in
      `infra/docker/models/ocria-nano-1.sha256` is the zero placeholder and there is no
      `vendor/models/ocria-nano-1/`, so the `weights` build stage cannot succeed and
      `OCR_ENGINE_KIND=ocria-nano-1` refuses to start. `OCR_ENGINE_KIND=tesseract` attaches the
      CPU recogniser that *is* available and records itself truthfully in the IR. Which engine
      ships is an ADR decision, not this folder's; see "Open items" in section 5.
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
      Per-stage durations and page counters are measured and returned, and `benchmark/runner.py`
      computes pages/min, P50/P95/P99, peak RSS (**including child processes**, where the
      recogniser's memory actually is), error rate, `needs_review` rate and CER/WER against a
      dataset's ground truth. Nothing exports them to Prometheus yet.
      No number has been recorded for this VPS, because the representative corpus does not
      exist: `evaluation/datasets/` holds only `harness-selftest-v1` (9 annotated pages, purpose
      `verify-harness-arithmetic`, **no `documents/`**). The runner refuses rather than measure
      something else — `--self-test` verifies its own arithmetic and says plainly that no
      French / Modern Standard Arabic / bilingual corpus exists yet.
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
- **A named language is never substituted.** If a job names languages and the image holds a model
  for none of them, the page fails with `ocr_language_unavailable` and reaches `needs_review`;
  it is never recognised with a different model. This is the antivirus `None` rule applied to
  language, and it matters most where it looks least necessary: Modern Standard Arabic read with
  a Latin model scores badly and would be caught, but **French read with an English model would
  not** — same script, fluent output, high confidence, every accent mangled, straight past the
  confidence floor into the IR as certain text. The operator's configured set
  (`OCR_LANGUAGES`) is used only when a job names no language at all, and every language in it
  is proved installed at startup.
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
- **Temporary files die with the job.** `engine.ScratchPageRenderer` keeps **one** page image on
  disk at a time (the previous render is deleted before the next starts) and `pipeline.py` closes
  it in a `finally`, including on every failure path. A 300-page document therefore occupies the
  source plus a single PNG, not 300 of them — the scratch tmpfs is 448m.
- **Subprocesses get a scrubbed environment.** The recogniser and the renderer are handed a fixed
  five-variable environment, never this process's: the worker holds the broker URI, the storage
  keys and the callback identity, and none of them belongs in the environment of a process being
  fed an untrusted document.

### 2026-12-03: the full loop ran, and the callback could never have worked

The engine was already proven on real files. What had never run was **consume → fetch → extract →
callback**, and running it found that the callback was structurally incapable of succeeding.

Measured against the live RabbitMQ 4.1 in `docagent-dev-mq`, the real `AmqpConsumer`, the real
validation → native-text → IR pipeline, the real `HttpOcrCallback` over httpx, and the real
`app.internal_v1` router on a real socket:

```
ocr.started -> ocr.validated decision=accept scanner_id=i4-probe-scanner
ocr.planned  page_count=1 pages_native=1 pages_ocr=0      <- text layer, model never called
ocr.quality  pages_needing_review=0
ocr.completed status=ready duration_ms=61
IR written: ir/doc-.../ver-....json   1 page, 1 block, status=ready
every block ties back to document + version + hash + page + block_id  -> True
```

**Three defects, all on the reporting side.**

1. **`_body` produced a body the route cannot parse at all.** It flattened the pipeline payload to
   the top level and forwarded three identifiers. `OcrCallback` is
   `{tenant_id, correlation_id, run_id, job_id, caller_kind, payload}` with `extra="forbid"`, so
   the flattened shape failed on **twelve** fields at once — three required ones missing and nine
   forbidden ones present. The suite could not see it because it asserted `_body`'s output against
   itself; nothing validated it against `internal_v1`'s own model. There is now a test that does,
   behind `pytest.importorskip` so this suite stays runnable with only the worker installed.
2. **`tenant_id` was dropped on purpose, on a premise that was wrong.** The old docstring — and §2
   of this file — said the worker "sends no tenant claim" because the API resolves the tenant
   server-side. That is the right argument for the *public* plane, where `Remote-Tenant` sits in
   `DROPPED_HEADERS`, and the wrong one here: `OcrCallback.tenant_id` is a **required** field, the
   route puts the value in the WHERE clause, and `_scoped` answers 404 when the row is not that
   tenant's. It selects a scope; it does not grant one. A tenant-less callback is a 404, not a
   permissive read.
3. **`OcrStatus.READY` is `"ready"`; the route's vocabulary wants `"succeeded"`** — so the
   callback of every *successful* extraction was refused. `_CALLBACK_STATUS` is now an explicit
   projection. **`QUARANTINED` is deliberately absent from it:** the route cannot express
   quarantine, and neither available answer is honest. `rejected` asserts a verdict on a document
   that may only have failed to be *scanned*, and `succeeded` is far worse, because
   `_document_state`'s fallback branch returns `READY` — a mapped-through quarantine could mark an
   unscanned document ready. `PipelineResult.wire_status` returns None and the worker logs
   `ocr.callback_refused` / `status_not_representable` rather than claim a status it has not got.
   That gap is real, and it is raised as I4-4.

**`ir_sha256` now exists, and the port was the thing that was wrong.** `composition.py:83` and
`:1459` were right that `record_ocr` cannot mark a version `ready` because
`document_versions_ready_needs_ir` requires `ir_storage_key` **and** `ir_sha256`. The fix belonged
here: `ObjectStorePort.put_json` returns a `StoredObject(object_ref, sha256)` instead of a bare
`str`. `S3ObjectStore` already computed that digest for SigV4's `x-amz-content-sha256` and threw
it away, so the number PostgreSQL will record is the same number the gateway verified, over the
same bytes — hashing a later re-serialisation of the IR would attest to a reconstruction instead.
`PipelineResult` pairs the ref and the digest in a validator, so half a reference is
unconstructable: catching it three services away is how this survived. No zero hash anywhere, and
a document that wrote no IR reports neither field.

**Where it still stops:** the callback 422s on exactly one field, `payload.ir_sha256`, because
`internal_v1.OcrResult` does not accept it yet. That half is `services/api`'s, and it is raised as
I4-1 in `scratchpad/handoff.md` with the four edits it needs.

**Two facts briefed as constraints were wrong.** Both re-checked by execution:

- **Tesseract has `fra` and `ara` installed**, not just `afr`/`eng`/`osd`.
  `TesseractRunner.detect({})` returns a runner, `available` is `{'ar', 'en', 'fr'}`, and
  `resolve_languages(('fr','ar'))` succeeds — so the worker does **not** refuse to boot on
  `DEFAULT_LANGUAGES = ('fr','ar')`, and no language refusal had to be worked around or weakened.
- **No object store is deployed.** There is no VersityGW/MinIO container on this host, so
  `S3ObjectStore` has nothing to talk to; the live run used a local directory behind the same
  port. The SigV4 path is unit-tested and has still never reached a gateway.

### Open items

- **Licensing.** OCRia-nano-1 and LiteParse licences must be validated separately for the
  intended use before any production corpus is processed.
- **The OCRia-nano-1 artefact does not exist in this repository**, so ADR 0003's chosen engine
  cannot currently be built or measured. Either the artefact and its reviewed digests are staged,
  or an ADR supersedes 0003 on the engine choice. `OCR_ENGINE_KIND` exists so that this is a
  recorded decision rather than something an adapter settles quietly.
- **No measured throughput for this VPS.** Vendor benchmarks do not transfer, and the
  representative French / Modern Standard Arabic / bilingual corpus has not been assembled.
  Concurrency stays at 1 until it is.

## 6. Definition of Done

- [ ] Document IR and the OCR callback contract documented and versioned in `packages/contracts`.
- [ ] Unit, integration, security and edge-case tests: MIME spoofing, page bomb, corrupt PDF,
      scanner outage, mid-page restart, RTL and bilingual samples.
      419 tests cover MIME spoofing, page and size bombs, unreadable PDFs, every scanner-outage
      branch, RTL reading-order preservation, inter-tenant key scoping and the startup refusal.
      **Mid-page restart is still not covered** — there are no per-page checkpoints to resume
      from — and the RTL/bilingual cases are exercised on synthetic strings, not on a real
      corpus, because none exists.
- [x] Structured logs carry `correlation_id` and `run_id` and contain no personal data; the
      log-leak test passes. The allowlist is unchanged by the adapters: every field they log is
      already on it, and `test_runtime.py` asserts that each key in a startup refusal is too.
- [x] Time, memory, retry and per-file budget limits are configured and asserted in tests.
      Per-page and per-file duration caps, page and size caps, a per-page render pixel cap,
      bounded callback and broker retries, prefetch 1, and one page image on disk at a time.
- [ ] Metrics (pages/min, P50/P95/P99 duration, peak RSS, quarantine rate) and acceptance
      evidence recorded for the reference corpora.
      The measurement exists (`benchmark/runner.py`, driven by `scripts/ocr-benchmark.sh`);
      **no evidence is recorded**, because the reference corpora have not been assembled. The
      runner exits 2 rather than publish a number for a corpus it does not have.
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
- `../../scripts/ocr-benchmark.sh` — drives `benchmark/runner.py`; the only benchmark that counts
  for this host.
- `../../evaluation/datasets/` — where the French / Modern Standard Arabic / bilingual corpora
  must be assembled before any throughput number can be recorded.
- `../../docs/adr/0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md` — the engine decision and its
  two open obligations (licences, and a measurement on this VPS).
- Spec sections: 03 (OCR & Document IR), 02A (service 6), 08 (worker isolation),
  08A-E/F/G (sensitivity, retention, erasure), 11 (VPS), 13 (OCR metrics), 14 (P0).
