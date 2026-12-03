# baseline — rag-citation-accuracy

| field | value |
| --- | --- |
| metric | `citation_precision`, `citation_recall`, `citation_exact_set_rate`, `ungrounded_citation_rate` |
| suite | `rag-quality` — `evaluation/harness/rag_quality/run.py` |
| unit | fractions |
| direction | precision/recall/exact higher is better; `ungrounded_citation_rate` must be 0 |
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

Faithfulness, and certainly not truth. These compare the citations a run emitted with the citations a reviewer labelled. A correctly cited passage can still be false, and Faithfulness measures support by the retrieved context, not reality (`../README.md` §5). `ungrounded_citation_rate` is the one with a hard target: a citation outside the retrieved set is a fabricated reference, not a ranking miss.

## What would make it measurable

`expected_citations` on every labelled question, and a recorded run that emits the citations it actually used. Faithfulness and any NLI check are separate metrics with their own files; they are not folded into this one.
