# baseline — rag-retrieval-hit-rate

| field | value |
| --- | --- |
| metric | `overall.hit_rate` (answerable questions only), per language and per corpus |
| suite | `rag-quality` — `evaluation/harness/rag_quality/run.py` |
| unit | fraction of answerable questions with at least one relevant chunk in the top k |
| direction | higher is better |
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

Answer correctness. A hit means a relevant passage was retrieved; the answer may still be wrong, unsupported, or correctly refused.

## What would make it measurable

A labelled retrieval corpus (`retrieval-qa-v1`: relevant chunks, hard negatives and unanswerable questions) and a recorded retrieval run with a pinned embedding profile and a declared k.
