# baseline — ocr-wer

| field | value |
| --- | --- |
| metric | `overall.wer_micro`, and the same per language and per document type |
| suite | `ocr-quality` — `evaluation/harness/ocr_quality/run.py` |
| unit | fraction of reference words (0 is perfect) |
| direction | lower is better |
| **current baseline** | **`unmeasured`** |
| regression threshold | `unmeasured` — there is no baseline, so there is no threshold |
| measurement date | — |
| dataset id + version | — |
| model + model version | — |
| prompt version | `n-a` |
| config hash | — |
| interpreter | — |
| recorded by | — |

## Why `unmeasured`

No OCR run has ever been recorded in this repository. `services/worker-ocr/` landed in the
working tree during this session as uncommitted code under active change; it exposes no stored
run output, and an uncommitted module cannot be pinned, so by the harness reproducibility rule
(`../harness/README.md` §5) nothing here is recordable as a baseline.

A number has not been invented to fill this table. `unmeasured` is the value, and the harness
emits the same literal rather than a default, so a gate reading this file cannot pass by accident.

## What this number must not be read as

A tokenisation-neutral score. Words are whitespace-separated after NFKC normalisation; for MSA that is a crude unit and the figure must be read beside CER, not instead of it.

## What would make it measurable

As for `ocr-cer`. Record FR and MSA separately — a shared WER floor across scripts would be a threshold nobody can defend.
