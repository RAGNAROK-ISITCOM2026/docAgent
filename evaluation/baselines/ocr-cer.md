# baseline — ocr-cer

| field | value |
| --- | --- |
| metric | `overall.cer_micro`, and `per_language.{fr,ar,fr-ar}.cer_micro` |
| suite | `ocr-quality` — `evaluation/harness/ocr_quality/run.py` |
| unit | fraction of reference characters (0 is perfect) |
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

Readability. A low CER on a clean synthetic page says nothing about a skewed scan, and nothing about whether a critical field was read correctly — that is `critical-fields`.

## What would make it measurable

A recorded OCR run over a dataset with a valid `MANIFEST.json`, produced by a pinned engine version on a pinned commit. Then one baseline per language, never one global CER: FR, MSA and bilingual degrade for different reasons.
