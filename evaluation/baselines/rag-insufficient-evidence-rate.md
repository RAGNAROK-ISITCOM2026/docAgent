# baseline — rag-insufficient-evidence-rate

| field | value |
| --- | --- |
| metric | `insufficient_evidence_rate`, split into `correct_abstention_rate`, `wrongful_abstention_rate`, `answered_when_unanswerable_rate` |
| suite | `rag-quality` — `evaluation/harness/rag_quality/run.py` |
| unit | fractions |
| direction | `answered_when_unanswerable_rate` must be 0; the overall rate has no good value |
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

Nothing retrieves yet. There is no embedding profile, no Qdrant instance, no index and no stored
retrieval run, so the suite has no `runs.jsonl` to score. RAG is P2 work and P0 is not
measurably done.

A number has not been invented to fill this table. `unmeasured` is the value, and the harness
emits the same literal rather than a default, so a gate reading this file cannot pass by accident.

## What this number must not be read as

A defect rate. Declining to answer a question the corpus cannot support is the correct behaviour, which is why the overall rate is never gated alone. The unsafe quantity is `answered_when_unanswerable_rate`; the costly one is `wrongful_abstention_rate`. An absence of evidence is never scored as evidence of falsehood.

## What would make it measurable

Unanswerable questions in the labelled corpus (`answerable: false`) and a recorded run that reports whether it abstained. Without negatives in the corpus this metric cannot exist at all.
