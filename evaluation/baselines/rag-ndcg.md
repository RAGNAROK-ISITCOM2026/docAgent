# baseline — rag-ndcg

| field | value |
| --- | --- |
| metric | `overall.ndcg` (normalised discounted cumulative gain at k) |
| suite | `rag-quality` — `evaluation/harness/rag_quality/run.py` |
| unit | normalised gain in [0, 1] |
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

Model-free. NDCG depends entirely on the graded relevance labels; with one annotator, it carries unquantified label noise. Binary labels are graded 1, which flattens the metric into something close to recall.

## What would make it measurable

Graded relevance (`graded_relevance`) on a labelled corpus, double-annotated on the subjective grades, plus an inter-annotator agreement figure recorded alongside.
