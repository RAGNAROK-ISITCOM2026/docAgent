---
name: ocr-pipeline
description: Ingestion and extraction rules — validation, quarantine, native text before OCR, Document IR, provenance, needs_review. Use when touching services/worker-ocr or anything that produces or consumes Document IR.
---

# OCR pipeline

Read `services/worker-ocr/README.md`. The order below is not an implementation detail; it is the
contract.

## Fixed order
Validate → quarantine → native PDF text layer if present, else LiteParse + OCRia-nano-1 →
Document IR → quality and provenance.

## Validation
Real MIME type, not the extension. Size, page count, checksum. Antivirus is mandatory: if the
scanner is unavailable the file stays in quarantine. Sensitivity is chosen at upload; unknown
means Sensitive. Nothing reaches an LLM before this step is settled.

## Document IR
Pages, blocks, headings, paragraphs, tables, coordinates when available, language, source
reference. Reading order and table structure are part of the output, not a bonus.

## Provenance
Every block ties back to document, version, hash, page, and block id. Every downstream claim cites
those. A pipeline change that breaks this chain breaks audit, citation, and erasure at once.

## Honesty
Doubtful OCR sets the page to `needs_review`. Presenting uncertain text as certain is the failure
mode this product cannot afford.

## Budget
Concurrency 1 to start, with per-file page and size caps. Non-root worker, temporary filesystem,
CPU/RAM/PID limits, no outbound network. Re-measure throughput on this VPS against French, Modern
Standard Arabic and bilingual corpora — vendor benchmarks do not transfer.

## Open items
OCRia-nano-1 and LiteParse licences must be validated separately for this use.
