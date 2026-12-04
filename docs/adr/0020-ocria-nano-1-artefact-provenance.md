# 0020 - OCRia-nano-1 artefact provenance
Status: superseded by [0021 - Tesseract + pdftoppm](0021-tesseract-supersedes-ocria-nano-1.md)
Date: 2026-12-04
Deciders: maintainer, infra-ops, OCR engineer
Spec sections: 03, 11, 14
Phase: P0

## Context

[`0003`](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md) chose OCRia-nano-1 and left two things
open: the artefact itself, and the licence conclusion for the intended use. The `worker-ocr` image
cannot build without the first. Its `weights` stage
([`../../infra/docker/worker-ocr.Dockerfile`](../../infra/docker/worker-ocr.Dockerfile)) copies
`vendor/models/ocria-nano-1/` and runs `sha256sum --check --strict` against
[`../../infra/docker/models/ocria-nano-1.sha256`](../../infra/docker/models/ocria-nano-1.sha256).
That file held zero placeholders for `model.onnx`, `config.json`, `tokenizer.json` and `LICENSE`,
so the build failed, as it was designed to. The placeholder list was also wrong: the published
artefact has no `model.onnx` and no `tokenizer.json`.

*Implemented:* the worker does not open any model file by name. `LiteParseOcriaEngine.from_environment`
([`../../services/worker-ocr/worker_ocr/ocr.py`](../../services/worker-ocr/worker_ocr/ocr.py))
only requires the directory named by `OCR_MODEL_DIR` to exist, and reads an optional `REVISION`
file. The OCR runtime that would load the ONNX files is not in the image yet.

### Provenance

| Field | Value |
|---|---|
| Source | `https://huggingface.co/llamaindex/OCRia-nano-1` |
| Publisher | LlamaIndex, Inc. |
| Revision | `fcc83535ef41d3d67684cec5878c29a3d880e976` (immutable commit, not a branch) |
| Licence | OCRia-nano-1 Model License, a modified OpenRAIL-M; the text ships in the artefact as `LICENSE` |
| Files | 17, about 47 MB; one digest line each in the `.sha256` file |
| Resolved | 2026-12-04 |
| Verified by | maintainer `17med` (git handle, named at the maintainer's request) |
| How verified | SHA-256 computed over every downloaded file; the 9 Git LFS files also match the LFS object ids the Hub publishes for that revision |

### Licence terms that constrain this repository

- Attachment A §2(c): no use *"to provide, or as part of, a Competing Service"*, meaning any document
  parsing, OCR or extraction product or service that competes with the licensor's (LlamaParse,
  LlamaCloud), *"except for Research Purposes"*. DocAgent is such a service.
- Attachment A §2(a)/(b): an entity over USD 2,000,000 in prior-year revenue or in total funding may
  use the model only for personal use or Research Purposes.
- §1(n) "Research Purposes" covers non-commercial research, teaching and study; evaluation and
  benchmarking; and internal R&D that does **not** use the model or its output in a product,
  service or production workflow offered to or used for third parties or for business operations.
- §8: every copy of the model carries this licence. The artefact keeps its `LICENSE` file.

## Decision

The `worker-ocr` image bakes exactly the 17 files of revision `fcc83535…`, verified by digest at
build time, and the project uses them under the Research Purposes exception only (hackathon
development, evaluation and benchmarking).

## Options rejected

- **Download at build time inside the Dockerfile** — puts an uncontrolled third party in the build
  of the only unit that reads raw documents, and makes the image non-reproducible; 0003 forbids it.
- **Commit the weights to git** — 47 MB of binaries in history, and `vendor/models/` is ignored on
  purpose.
- **Pin a branch (`main`) instead of a commit** — the bytes could change under the same name; the
  digest check would then fail on an unrelated rebuild.
- **Treat the licence as settled for production** — it is not. See Consequences.

## Consequences

- The build is reproducible and fail-closed: a missing, partial or altered artefact fails the
  `weights` stage. The CI build job stages the artefact from the runner host
  ([`../runbooks/15-ci-cd-and-self-hosted-runner.md`](../runbooks/15-ci-cd-and-self-hosted-runner.md),
  step 2a).
- **Serving real tenants is not covered.** Using the model in a hosted service offered to third
  parties falls outside Research Purposes. Before any production use, the licence conclusion 0003
  carries stays an open blocker: obtain a commercial licence from the licensor, or replace the
  engine behind `OcrEnginePort` with a new ADR.
- The `worker-ocr` image contains the model, so it must not be pushed to a public registry. Today
  images stay in the runner's local daemon; there is no registry.
- A new revision is a new digest list and a new ADR, never an edit of the digests to match.

## Compliance impact

None. The artefact is static model weights: no personal data, no new store, no sub-processor and
no transfer. Inference stays local on the VPS, as 0003 requires.

## Verification

- `sha256sum --check --strict` in the `weights` stage of
  [`../../infra/docker/worker-ocr.Dockerfile`](../../infra/docker/worker-ocr.Dockerfile), on every build.
- Runbook 15, step 2a, verifies the staged copy on the runner host.
- Not verifiable here: whether a given deployment stays within Research Purposes. That is an
  operator obligation, listed in [`index.md`](index.md).

## Related

- [`0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md`](0003-ocria-nano-1-via-liteparse-for-cpu-ocr.md)
- [`README.md`](README.md) — the ADR rules and lifecycle
- [`index.md`](index.md) — the decision index
