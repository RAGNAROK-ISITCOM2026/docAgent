# baseline — ocr-page-confidence

| field | value |
| --- | --- |
| metric | `overall.confidence_quantiles` (p1/p5/p50/p95/p99) and `confidence_histogram` |
| suite | `ocr-quality` — `evaluation/harness/ocr_quality/run.py` |
| unit | engine confidence in [0, 1], distribution not a mean |
| direction | a distribution; the low tail is what matters |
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

Probability of correctness. Engine confidence is a self-report; it is useful for routing a page to review, not as evidence the page was read correctly.

## What would make it measurable

A recorded run that carries a per-page `confidence`. The baseline is the shape of the distribution plus the low-tail quantiles, because a mean hides exactly the pages that need a reviewer.
