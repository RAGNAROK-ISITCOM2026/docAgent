# baseline — ocr-needs-review-rate

| field | value |
| --- | --- |
| metric | `overall.needs_review_rate`, `needs_review_miss_rate`, `needs_review_over_flag_rate` |
| suite | `ocr-quality` — `evaluation/harness/ocr_quality/run.py` |
| unit | fraction of pages |
| direction | `miss_rate` must be near zero; the other two are trade-offs, not defects |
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

One number. Three rates are published on purpose: how often the pipeline asks for review, how often it failed to ask when it should have (`miss_rate`, the unsafe direction), and how often it asked needlessly. Driving the overall rate down by raising the threshold would make the miss rate worse and the dashboard greener.

## What would make it measurable

A recorded run plus `needs_review_expected` on every annotated page. Until both exist, the review threshold is a configuration choice with no evidence behind it.
