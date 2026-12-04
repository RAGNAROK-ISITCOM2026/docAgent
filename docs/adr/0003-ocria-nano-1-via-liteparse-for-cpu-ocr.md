# 0003 - OCRia-nano-1 via LiteParse for CPU OCR
Status: superseded by [0021 - Tesseract + pdftoppm](0021-tesseract-supersedes-ocria-nano-1.md)
Date: 2026-12-03
Deciders: architecture owner, OCR engineer, infra-ops, privacy officer
Spec sections: 00, 03, 11, 13, 14
Phase: P0

## Context

Spec section 03 fixes the extraction stack: OCRia-nano-1 driven by LiteParse, running on CPU, with
*"extraction native prioritaire pour les PDF qui possèdent déjà une couche texte"*. Section 11 sizes
the worker at concurrency 1 to start, with a per-file cap, because the host has 4 vCPU shared with
the API and the capacity policy gives the API priority.

Native-text-first is not a micro-optimisation on this host. A PDF that already carries a text layer
can be parsed with no model inference at all, which on a 0-GPU VPS is the difference between
milliseconds and seconds per page. It is also better for quality: native text has no character error
rate to measure.

Two things the source refuses to settle, and this ADR must carry rather than smooth over:

1. **Licences.** Section 03 states plainly that *"Les licences d'OCRia-nano-1 et de LiteParse
   doivent être validées séparément pour l'usage envisagé."* Choosing the components does not
   validate their licences for a commercial, multi-tenant, hosted use.
2. **Throughput.** *"Le benchmark publié par le fournisseur ne garantit pas le même débit sur ce
   VPS : mesurer des corpus français, arabe et bilingues représentatifs."* No published number is
   evidence for this machine.

What is *implemented* in the repository is the pipeline and its ports, not the model: the OCR unit
[`../../services/worker-ocr/worker_ocr/`](../../services/worker-ocr/worker_ocr/) separates
`native.py` (text-layer extraction), `ocr.py` (the model path), `ir.py` (Document IR),
`validation.py`, `review.py` (the `needs_review` state) and `textnorm.py`, and
[`../../services/worker-ocr/worker_ocr/ports.py`](../../services/worker-ocr/worker_ocr/ports.py)
keeps the OCR engine behind an injected protocol, so the unit imports and tests with no model
present. The measurement harness exists too:
[`../../evaluation/harness/ocr_quality/`](../../evaluation/harness/ocr_quality/) and
[`../../scripts/ocr-benchmark.sh`](../../scripts/ocr-benchmark.sh). The quality thresholds it
measures against are *specified*; the numbers for this VPS are not yet recorded.

## Decision

Document extraction uses native PDF text when a text layer is present and falls back to
OCRia-nano-1 driven by LiteParse on CPU otherwise, behind an injected port, with the licences of both
components treated as an open validation obligation rather than as settled by this choice.

## Options rejected

- **OCR for every document, including text-layer PDFs** — spends model inference on pages whose
  text is already exact, on the one resource (CPU) the capacity policy is rationing, and introduces a
  character error rate where there was none.
- **A cloud OCR API** — would send document content to a provider for every upload, making a
  sub-processor and a transfer analysis a precondition of basic ingestion rather than an opt-in
  choice. The source keeps the provider decision at the LLM boundary, tenant by tenant
  ([`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md)); extraction stays local.
  It also conflicts with section 08A-E, which requires local models by default for Sensitive
  documents — and unknown sensitivity is treated as Sensitive.
- **A heavier local OCR stack with GPU-class models** — there is no GPU, and section 11 forbids
  running an unmeasured large model locally. The same prohibition is recorded for retrieval models in
  [`0015-hybrid-search-and-reranking-deferred.md`](0015-hybrid-search-and-reranking-deferred.md).
- **Concurrency above 1 at launch** — section 11 sets 1 deliberately. OCR is the peak RAM and CPU
  consumer; two concurrent jobs is the fastest way to breach the 1 GB free-RAM floor and starve the
  API.
- **Treating low-confidence OCR as good text** — refused by section 03: the page goes to
  `needs_review` *"au lieu de présenter le texte comme certain"*. Rendering uncertain text as
  certain would be a quality control removed to make a pipeline look successful.

## Consequences

**Easier.** Document content never leaves the VPS during extraction, so ingestion needs no provider
activation, no DPA and no transfer analysis. Keeping the engine behind a port means the model can be
replaced, or its licence conclusion can force a replacement, without touching the pipeline, the
Document IR or anything downstream.

**Harder.** Throughput is now the pipeline's defining constraint. At concurrency 1 a large scanned
document occupies the only OCR slot for its whole duration, so per-file page and duration caps and
tenant quotas are not optional extras — they are what keeps the queue from becoming unbounded.
Back-pressure above the queue threshold, per section 11, is part of the same mechanism.

**Must now be watched.**
- Pages per minute, peak RSS and per-page duration on this VPS, for French, Modern Standard Arabic
  and bilingual corpora — section 03 asks for all three.
  [`../../scripts/ocr-benchmark.sh`](../../scripts/ocr-benchmark.sh),
  [`../../infra/capacity/probe-log.md`](../../infra/capacity/probe-log.md).
- CER/WER, critical-field exact match, table structure, and the proportion of pages reaching
  `needs_review` — [`../../evaluation/harness/ocr_quality/README.md`](../../evaluation/harness/ocr_quality/README.md).
- Queue depth and back-pressure, with
  [`../runbooks/03-ocr-queue-saturation.md`](../runbooks/03-ocr-queue-saturation.md) as the response.
- **The licence conclusion for both components.** Until it is recorded, this is an open blocker for
  commercial use, not a formality.

## Compliance impact

Extraction is local, so this decision adds **no sub-processor, no international transfer and no DPIA
screening change** — which is precisely why it is the right default for documents whose sensitivity
level is unknown and therefore treated as Sensitive under section 08A-E.

The stores this decision writes to are already covered: OCR artefacts and rendered pages in
VersityGW and Document IR in PostgreSQL both follow the document's retention period and are listed in
the erasure table, including the rule that worker temporary files are destroyed at the end of a job
(*"Workers — fichiers temporaires détruits en fin de job"*). See
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

Two fail-closed rules from section 03 are compliance controls, not quality controls, and this ADR
depends on both: a document whose antivirus scan cannot be performed **stays in quarantine**, and a
document's sensitivity level is decided before anything may be sent to any model. Section 08A-B adds
the third: without a legal basis and purpose recorded, the corpus stays blocked.

The evaluation corpora are themselves a compliance surface. Section 13 requires synthetic or
genuinely anonymised documents, and forbids reusing a tenant's documents for evaluation without a
written instruction and a legal basis; the datasets live under
[`../../evaluation/datasets/`](../../evaluation/datasets/) and the synthetic fixtures under
[`../../packages/db/fixtures/synthetic/`](../../packages/db/fixtures/synthetic/).

## Verification

- [`../../services/worker-ocr/tests/test_native.py`](../../services/worker-ocr/tests/test_native.py)
  — the native-text-first path.
- [`../../services/worker-ocr/tests/test_review.py`](../../services/worker-ocr/tests/test_review.py)
  — low confidence becomes `needs_review` rather than confident text.
- [`../../services/worker-ocr/tests/test_ocr_port.py`](../../services/worker-ocr/tests/test_ocr_port.py)
  — the engine stays behind the port, so the unit is testable with no model.
- [`../../services/worker-ocr/tests/test_validation.py`](../../services/worker-ocr/tests/test_validation.py)
  — MIME, size and page caps, and the quarantine fail-closed path.
- [`../../services/worker-ocr/tests/test_log_hygiene.py`](../../services/worker-ocr/tests/test_log_hygiene.py)
  — no document content, excerpt or filename in a log line.
- [`../../scripts/ocr-benchmark.sh`](../../scripts/ocr-benchmark.sh) — throughput and memory on this
  host, which is the only benchmark that counts here.

## Related

- [`0014-chunking-and-embedding-profile-versioning.md`](0014-chunking-and-embedding-profile-versioning.md)
  — Document IR is what chunking consumes
- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  the companion rule for generative models
- [`../../services/worker-ocr/README.md`](../../services/worker-ocr/README.md) — the OCR unit
- [`../../evaluation/harness/ocr_quality/README.md`](../../evaluation/harness/ocr_quality/README.md)
  — OCR metrics (spec 13)
