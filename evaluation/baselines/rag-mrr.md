# baseline — rag-mrr

| field | value |
| --- | --- |
| metric | `overall.mrr` (mean reciprocal rank at k, answerable questions only) |
| suite | `rag-quality` — `evaluation/harness/rag_quality/run.py` |
| unit | reciprocal rank in (0, 1]; 0 when nothing relevant was retrieved |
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

A ranking quality verdict for a reader. MRR only looks at the first relevant hit; a question needing three passages is not described by it at all — read `ndcg` beside it.

## What would make it measurable

As for `rag-retrieval-hit-rate`, plus a fixed k recorded with the baseline: an MRR compared across different k is not a comparison.
