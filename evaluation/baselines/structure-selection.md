# baseline — structure-selection

| field | value |
| --- | --- |
| metric | `overall.intent_accuracy` (plus language, domain, template and fallback rates) |
| suite | `structure-selection` — `evaluation/harness/structure_selection/run.py` |
| unit | fractions |
| direction | higher is better for accuracy; `unwanted_fallback_rate` lower is better |
| **current baseline** | **`intent_accuracy = 0.9333`** (n = 45) |
| regression threshold | **not set** — see "Why no threshold yet" below |
| measurement date | 2026-12-03 |
| dataset id + version | `structure-selection-subjects-v1` (45 annotated subjects, 15 per language) |
| model + model version | `n-a` — `analyse_subject` is rule-based; there is no LLM in this path |
| prompt version | `n-a` |
| config hash | `4cae6cc38f81f0fc` |
| commit | `e6a6203` |
| interpreter | CPython 3.13.16 |
| recorded by | teammate H (wave 2) |

## The measurement

```
cd /home/abdelkarim/Desktop/docAgent
.venv/bin/python evaluation/harness/structure_selection/run.py
.venv/bin/python evaluation/harness/structure_selection/run.py --json <out>
```

### Overall (n = 45)

| language | intent | domain | template | baseline fallback |
| --- | --- | --- | --- | --- |
| 100.00% | **93.33%** | 73.33% | 93.33% | 20.00% |

### Per language (n = 15 each)

| language | language | intent | domain | template | baseline fallback |
| --- | --- | --- | --- | --- | --- |
| fr | 100.00% | 100.00% | 86.67% | 100.00% | 13.33% |
| en | 100.00% | 93.33% | 80.00% | 93.33% | 20.00% |
| ar (MSA) | 100.00% | 86.67% | **53.33%** | 86.67% | 26.67% |

### Per expected intent

| intent | n | intent | domain | template |
| --- | --- | --- | --- | --- |
| audit | 6 | 100.00% | 83.33% | 83.33% |
| compare | 6 | 100.00% | 66.67% | 100.00% |
| decision | 3 | 100.00% | 33.33% | 100.00% |
| extract | 5 | **60.00%** | 80.00% | 60.00% |
| procedure | 3 | 100.00% | 100.00% | 100.00% |
| risk | 3 | 100.00% | 100.00% | 100.00% |
| summarize | 10 | 90.00% | 70.00% | 100.00% |
| timeline | 3 | 100.00% | **0.00%** | 100.00% |
| unknown (ambiguous) | 6 | 100.00% | 100.00% | 100.00% |

### Intent confusion and fallback

| expected > actual | count |
| --- | --- |
| extract > unknown | 2 |
| summarize > unknown | 1 |

No intent is confused for a *different specific* intent: every miss collapses to `unknown`, which
then takes the baseline template. That is the fail-closed direction.

| | cases | fell back |
| --- | --- | --- |
| ambiguous subjects (should all fall back) | 6 | 6 |
| clear subjects (should never fall back) | 39 | 3 |

`unwanted_fallback_rate = 7.69%` — cases `ar-sum-02`, `ar-ext-01`, `en-ext-02`.

### Configuration that produced these figures

| field | value |
| --- | --- |
| `config_hash` | `4cae6cc38f81f0fc` |
| `LOW_CONFIDENCE_THRESHOLD` | 0.45 |
| evidence profile (identical for every case) | `chunk_count=6, distinct_documents=3, chunks_with_dates=3, numeric_dense_chunks=1, max_score=0.9, languages=[en, fr]` — chosen so no degradation branch fires and the suite measures selection from the subject alone |
| `fixtures.py` sha256 (first 16) | `7f45b8ceec8368d2` |
| `run.py` sha256 (first 16) | `81f51c5935470bb9` |
| pydantic | 2.14.4 |

## Why this is now recordable, when it was not

This file previously read `unmeasured`, for a stated reason: "the modules under test are
uncommitted working-tree files, so there is no commit to pin them to". **That reason is now
false**, and it was checked rather than assumed. Every module the suite imports is committed and
unmodified:

```
services/worker-agent/agents/structurer/selector.py            clean
services/worker-agent/agents/structurer/subject.py             clean
services/worker-agent/agents/structurer/templates/registry.py  clean
services/shared/docagent_shared/evidence.py                    clean
services/shared/docagent_shared/subject.py                     clean
evaluation/harness/structure_selection/run.py                  clean
evaluation/harness/structure_selection/fixtures.py             clean
```

(`git status --porcelain` on each: empty. The structurer landed in `0b286b4`.) The repository as a
whole has uncommitted work in other units, but **nothing on this suite's import path**, so the
result does pin to `e6a6203`.

Determinism was verified, not assumed: three consecutive runs produced byte-identical output
(`sha256 649d8b4b84607f8c…`). There is no LLM, no network and no clock in this path.

## This measurement reproduces `harness/structure_selection/README.md` §6 exactly

Every figure above matches the run recorded there on 2026-12-02 against an uncommitted tree atop
`926cca4` — same `config_hash`, same n, same per-language and per-intent breakdowns, to the digit,
on a different interpreter (3.13.16 here, 3.12.15 there). So that README's numbers were correct
and the suite is interpreter-insensitive.

### Numbers circulating elsewhere that this file does not reproduce

A project-status audit quoted "intent 100%, domain 93.33%, Arabic 86.67%" for this suite. Those do
not match any measurement. They appear to be a misreading of the table: 100% is the *French* intent
row (overall intent is 93.33%), and 93.33% is the overall *template* figure (overall domain is
73.33%). 86.67% is the Arabic intent/template figure, not an Arabic overall. The same audit's
"extract intent 60%" and "timeline domain 0%" **are** correct. Recorded because a half-correct
figure set is harder to catch than a wrong one, and three of those five numbers flatter the system.

## Why no threshold yet

A threshold without a trustworthy label set is a guess with authority. Two things block it, both
recorded in `../harness/structure_selection/README.md` §7 and neither fixed by this measurement:

1. **The domain labels have one annotator and no agreement figure.** Domain is the weak axis
   (73.33% overall, 53.33% MSA), so a threshold on it would encode one person's judgement as a
   release gate. `timeline` scores 0/3 on domain because "chronology of the production incident"
   is labelled `technical` by the reviewer and `general` by the classifier in all three languages —
   that is as likely to be a label question as a classifier bug.
2. **n = 45, 15 per language, 3–10 per intent.** At n = 3 a single case moves an intent's score by
   33 points, so per-intent figures cannot carry a gate.

What a threshold may be set on once a second annotator has passed over the labels:
`language_accuracy` (45/45, three scripts) and `unwanted_fallback_rate` (7.69%) are the two
defensible candidates; they do not depend on the domain taxonomy.

## What this number must not be read as

**Report quality.** A correct template is not a useful report. Section usefulness and reviewer
acceptance are measured nowhere, and `intent_accuracy = 93.33%` says nothing about either.

**Domain accuracy carries unquantified label noise** — one annotator, no agreement figure.

A domain miss yields a *more generic* report, not a wrong one: domain selects the specialised
template, so missing it falls back to the general one. That is why 73.33% domain sits under 93.33%
template rather than destroying it, and it is also why domain is the axis least suited to a gate.

**Fallback is not failure here.** The three clear cases that fell back scored confidence 0.000,
0.000 and 0.250, so the confidence gate caught them and the report took the baseline template
instead of inventing a specialised outline. That is the intended behaviour, and it is the reason
`unwanted_fallback_rate` (7.69%) is reported separately from the overall `baseline_fallback_rate`
(20%), which includes the 6 ambiguous subjects that are *supposed* to fall back.

## Related

- [`../harness/structure_selection/README.md`](../harness/structure_selection/README.md) — the suite, its fixtures and §7's unmeasured list
- [`../harness/README.md`](../harness/README.md) — the reporting rule and what a recordable result requires
- [`./README.md`](./README.md) — the baseline registry and why one file per metric
