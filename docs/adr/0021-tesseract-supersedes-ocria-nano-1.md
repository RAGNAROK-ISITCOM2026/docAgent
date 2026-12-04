# 0021 - Tesseract + pdftoppm supersede OCRia-nano-1 + LiteParse

Status: accepted
Date: 2026-12-04
Supersedes: [0003 - OCRia-nano-1 via LiteParse for CPU OCR](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md), [0020 - OCRia-nano-1 artefact provenance](0020-ocria-nano-1-artefact-provenance.md)
Numbering: written as 0020 on the `new-mod` branch; renumbered 0021 at merge because main had already taken 0020.
Deciders: architecture owner, OCR engineer, infra-ops
Spec sections: 00, 03, 11, 13, 14
Phase: P0

## Context

ADR 0003 chose OCRia-nano-1 driven by LiteParse, and left two obligations open in its own text:

> *"Les licences d'OCRia-nano-1 et de LiteParse doivent être validées séparément pour l'usage
> envisagé."*

> *"Le benchmark publié par le fournisseur ne garantit pas le même débit sur ce VPS."*

Neither was discharged, and the consequence is concrete rather than theoretical:

* `vendor/models/ocria-nano-1/` has never existed in this repository.
  `infra/docker/worker-ocr.Dockerfile` copies it in a `weights` stage, so **the image cannot be
  built at all** — not degraded, not slower:
  `failed to compute cache key: "/vendor/models/ocria-nano-1": not found`. The stage's own comment
  says as much: *"Until the real digests are recorded, this stage cannot succeed -- that is
  intended, not a defect."* Intended, and still the state.
* Because the image cannot build, no OCR worker has ever run. Verified 2026-12-04: a deposit now
  clears the antivirus gate and its job is published to `ocr.extract`, where **the message sits
  with no consumer**.
* The artefact is operator-staged by design, so nobody but the deployer can unblock it. A decision
  only someone outside the repository can act on is not one the repository can rely on.

Meanwhile the thing ADR 0003 got right — *"behind an injected port"* — was built, and built well.
`worker_ocr/engine.py` already contains a complete CPU recogniser: `TesseractRunner`,
`parse_tesseract_tsv`, a `pdftoppm`-backed `ScratchPageRenderer`, `OCR_LANGUAGES` defaulting to
`("fr", "ar")`, and a `detect()` returning `None` when the binary is absent so the composition root
attaches no OCR path rather than a silent one. Its module docstring already calls itself *"the two
system binaries this worker drives"*.

The engine was never the missing piece. The **image** was: it bakes a model that does not exist and
never installs the binaries the implemented runner calls.

## Decision

Document extraction uses native PDF text when a text layer is present, and falls back to
**Tesseract OCR over its CLI, with page rasterisation by `pdftoppm` (poppler-utils)**, on CPU,
behind the same injected port ADR 0003 established.

`OCR_MODEL_DIR` and the `weights` stage are removed. The recogniser and the renderer are Debian
packages installed into the runtime image, not artefacts an operator stages.

### What this changes, and what it does not

Unchanged, because ADR 0003 was right about them and they are already implemented:

* native-text-first, for the reason 0003 gives — a text layer costs no inference at all and has no
  character error rate to measure;
* the injected port, which is exactly why this costs a Dockerfile and not a rewrite;
* concurrency 1, the per-file page cap and the duration cap (spec 11, `CLAUDE.md` section 6);
* zero egress at run time. Language data is installed at build time and read from disk; `detect()`
  still refuses rather than fetching anything.

Changed:

* the recogniser identity: `RUNNER_ID = "tesseract-cli"`, `RENDERER_ID = "pdftoppm-cli"` — already
  the values `engine.py` reports in `OcrPageResult.engine_id`;
* the licence position. Tesseract is Apache-2.0 and poppler-utils GPL-2.0-or-later, both invoked as
  **separate processes over a CLI**, not linked. This discharges ADR 0003's first open obligation
  rather than deferring it again. It does not discharge the second.

### Language packs

`tesseract-ocr-fra`, `tesseract-ocr-ara`, `tesseract-ocr-eng`, matching
`engine.py:DEFAULT_LANGUAGES = ("fr", "ar")` plus English. Arabic is installed because the corpus is
bilingual by specification, not because its quality is known — see below.

## Consequences

**Quality is now unknown in a different way, and that is not an improvement.** ADR 0003's
throughput obligation is not discharged here; it is inherited, and a second joins it. OCRia-nano-1
had a published benchmark that did not apply to this VPS. Tesseract has a public reputation that
does not apply to this corpus either — in particular its Arabic accuracy on scanned,
diacritic-bearing documents is materially weaker than its Latin-script accuracy, and nothing in
this repository has measured either.

So `evaluation/baselines/ocr-cer.md`, `ocr-wer.md`, `ocr-page-confidence.md` and
`ocr-needs-review-rate.md` stay **`non mesurée`** after this change, and `/evaluation` will keep
saying so. `scripts/ocr-benchmark.sh` and `evaluation/harness/ocr_quality/` exist; the fr / ar /
bilingual corpora they need do not. Shipping an engine is not knowing what it produces, and
`review.py` sending a low-confidence page to `needs_review` remains the only quality control
actually in force.

**Reversible by construction.** The port ADR 0003 insisted on is what makes this cheap to undo:
staging `vendor/models/ocria-nano-1/`, restoring the `weights` stage and setting `OCR_MODEL_DIR`
puts `LiteParseOcriaEngine` back with no change to `pipeline.py`, `ir.py`, `review.py` or any
caller. Should the licences be validated and a benchmark recorded on this hardware, 0003 can
supersede this ADR in turn.

**Image size rises** by roughly 60 MB installed for `tesseract-ocr` and three language packs. That
is paid once in the image rather than per deployment by an operator staging an artefact, which is
the trade this ADR makes deliberately.

**A page that cannot be read still fails.** Unchanged and load-bearing: `engine.py`'s second
honesty rule is that a non-zero exit, a timeout, an unparsable report or a page with no recognised
word all raise, and `pipeline._extract_page` turns that into a failed page with zero blocks. An
empty string is never presented as a page's text. Swapping the engine does not soften that.
