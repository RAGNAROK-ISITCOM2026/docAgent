# harness/rag_quality — Did retrieval find the evidence, cite it honestly, and refuse when it could not?

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 06 (RAG), 08A (privacy)
> Phase: P2 metric family. The suite exists; **no retrieval run has been scored** — see §4.

## 1. Responsibility

One suite, four questions, answered per language, per corpus and per document type:

1. Was a relevant passage retrieved at all? — **hit rate**.
2. How high did it rank? — **MRR** and **NDCG** over graded relevance.
3. Did the answer cite what a reviewer would have cited, and nothing it never retrieved? —
   **citation precision / recall / exact-set rate**, and **`ungrounded_citation_rate`**.
4. Did it decline when the corpus could not support an answer, and only then? — the
   **insufficient-evidence rate**, split three ways.

The suite scores a **recorded** retrieval run against labelled questions. It retrieves nothing,
embeds nothing, and calls no provider.

**Owns**
- The retrieval input contract (label record, run record) and its refusals.
- The ranking, citation and abstention quantities, and the per-language/corpus/type breakdown.
- The result record this suite emits with `--json`.

**Does not own**
- RAGAS, Faithfulness and NLI. **RAGAS is a metrics framework, not a retriever**; Faithfulness
  measures support by the retrieved context, not truth; NLI classifies entailment, not reality.
  None of the three is implemented here, and no number below is a substitute for them.
- Chunking, embedding and index configuration — the RAG service.
- Metric definitions and the reporting rule — `../../README.md`, `../../metrics/rag.md`.
- Baselines and the CI verdict — `../../baselines/`, `../gates/`.

## 2. Planned structure

```
evaluation/harness/rag_quality/
  README.md        # this file
  __init__.py
  run.py           # run() -> result record; render / --json / --min-hit-rate
```

## 3. Interfaces & contracts

**Inbound — the dataset** (`<dataset>/rag/labels.jsonl`, one JSON object per line):

| field | required | meaning |
| --- | --- | --- |
| `query_id` | yes | pairing key; the question **text** is not in this file |
| `language` | yes | `fr` \| `ar` \| `fr-ar` |
| `corpus` | yes | which corpus the question is asked against |
| `document_type` | no | enum-like label; defaults to `unspecified` |
| `answerable` | yes | `false` marks a question the corpus must **not** answer |
| `relevant_chunk_ids` | no | binary relevance; each is graded 1 unless `graded_relevance` says otherwise |
| `graded_relevance` | no | `chunk_id -> gain`, used by NDCG |
| `expected_citations` | no | the citations a reviewer would accept; absent means citation metrics are `unmeasured` |

The question text lives in `<dataset>/rag/questions.jsonl`, which the system under test reads and
**this suite never opens**. A question is a user question: it is not a metric input.

The dataset directory must hold a valid `MANIFEST.json`, or the suite exits 3.

**Inbound — the recorded run** (`--runs`, one JSON object per line):

| field | required | meaning |
| --- | --- | --- |
| `query_id` | yes | pairing key |
| `retrieved_chunk_ids` | yes | ranked, best first |
| `k` | no | cut-off for this run; falls back to `--k` (default 10) |
| `citations` | no | the chunk ids the answer cited |
| `answered` / `insufficient_evidence` | no | whether the run answered or declined |

Either file is rejected outright if a record carries `user_id`, `user`, `actor`, `email`,
`question`, `question_text`, `query_text`, `prompt`, `answer_text` or `filename`. Unknown fields
are ignored and never emitted.

**Outbound — the result record** (`--json`):

```
suite               rag-quality
dataset             {id, version}
config              {default_k, min_population, config_hash}
inputs_present      false -> every metric is the literal "unmeasured"
coverage            labelled_queries, run_records, paired_queries, missing_runs,
                    unexpected_runs, languages_seen, corpora_seen
overall             the block below
per_language        the same block per language
per_corpus          the same block per corpus
per_document_type   the same block per document type
miss_reasons        {reason -> count}
failing_query_ids   query ids only; a miss is located, never quoted
```

Block: `n`, `k_values`, `answerable_n`, `hit_rate`, `mrr`, `ndcg`, `recall_at_k`,
`citation_precision`, `citation_recall`, `citation_exact_set_rate`, `ungrounded_citation_rate`,
`insufficient_evidence_rate`, `correct_abstention_rate`, `wrongful_abstention_rate`,
`answered_when_unanswerable_rate`.

Exit codes: `0` measured · `1` `--min-hit-rate` breached · `2` nothing measured · `3` dataset
refused or input invalid.

**Events** — none.

### What each number means, and what it does not

| Measured | Definition | Must NOT be read as |
| --- | --- | --- |
| `hit_rate` | ≥ 1 relevant chunk in the top k, answerable questions only | answer correctness |
| `mrr` | mean of 1/rank of the first relevant chunk | adequacy for a question needing several passages |
| `ndcg` | DCG over graded gains / ideal DCG at k | label-free; it inherits all annotator noise |
| `recall_at_k` | share of labelled relevant chunks retrieved | sufficiency of the evidence |
| `citation_precision/recall` | citations vs the reviewer's expected set | Faithfulness, and never truth |
| `ungrounded_citation_rate` | citations pointing outside the retrieved set | a ranking miss — it is a fabricated reference |
| `insufficient_evidence_rate` | runs that declined | a defect rate; declining can be the correct answer |
| `answered_when_unanswerable_rate` | answered a question labelled unanswerable | anything but the unsafe direction |

Retrieval metrics are computed over **answerable questions only**: there is no relevant chunk to
rank for a question the corpus cannot answer, and averaging zeros into the hit rate would make a
well-built negative set look like a retrieval failure.

## 4. Implementation plan

- [x] Input contract, with loud refusal of per-person and question/answer text fields.
- [x] Hit rate, MRR, NDCG (graded, binary labels graded 1), recall@k.
- [x] Citation precision, recall, exact-set rate, and `ungrounded_citation_rate`.
- [x] Abstention split into correct / wrongful / answered-when-unanswerable.
- [x] Per language, per corpus, per document type; `--min-population` suppression.
- [x] `MANIFEST.json` gate; `unmeasured` on absent inputs; `--json`, `--out`, `--k`,
      `--min-hit-rate`.
- [ ] Score a real retrieval run and record baselines in `../../baselines/rag-*.md`.
- [ ] Context precision/recall and Faithfulness as separate, named metrics.
- [ ] A reindexing regression check after an embedding-profile change.
- [ ] Hard negatives and a larger insufficient-evidence set in `retrieval-qa-v1`.
- [ ] Wire into CI once `../gates/` exists.

### Measured — the harness arithmetic, not retrieval quality

Run on 2026-12-02, CPython 3.12.15, dataset `harness-selftest-v1 1.0.0`,
`config_hash 74a3824f9baa6047`, against `../tests/fixtures/rag_run_synthetic.jsonl` — a
**fabricated** run file written by hand to exercise every branch:

```
.venv/bin/python evaluation/harness/rag_quality/run.py \
  --dataset evaluation/datasets/harness-selftest-v1 \
  --runs evaluation/harness/tests/fixtures/rag_run_synthetic.jsonl
```

| slice | n | hit | mrr | ndcg | citation exact | insufficient |
| --- | --- | --- | --- | --- | --- | --- |
| all | 8 | 0.8571 | 0.6190 | 0.6803 | 0.6250 | 0.2500 |
| fr | 3 | 1.0000 | 0.6111 | 0.7103 | 1.0000 | 0.0000 |
| ar | 3 | 0.6667 | 0.5000 | 0.5436 | 0.3333 | 0.3333 |
| fr-ar | 2 | 1.0000 | 1.0000 | 1.0000 | 0.5000 | 0.5000 |

Abstention: `correct_abstention_rate 1.0000`, `wrongful_abstention_rate 0.1429`,
`answered_when_unanswerable_rate 0.0000`, `ungrounded_citation_rate 0.2500`.

**These figures describe the fixture file, not any retriever.** They exist as evidence the suite
computes what it claims; MRR and NDCG are pinned independently against hand-computed values in
`../tests/test_rag_quality.py`. No baseline is derived from them.

### Unmeasured — do not infer these

- **Retrieval quality of anything.** No retriever exists; every RAG baseline reads `unmeasured`.
- **Faithfulness, context precision/recall, NLI entailment.** Not implemented. Citation accuracy
  is not a stand-in: a correctly cited passage can still be false.
- **Answer quality.** A perfect hit rate is compatible with a useless answer.
- **Embedding or chunking choices.** Nothing here varies them; a baseline would be meaningless
  without a pinned embedding profile recorded beside it.
- **Label reliability.** One annotator on the self-test labels, no agreement figure, so NDCG in
  particular carries unquantified noise.
- **Multilingual parity.** Three queries per language proves nothing about FR vs MSA retrieval.
- **Human review.** Nothing here removes it.

## 5. Rules & constraints

- **A question is never a metric input.** `labels.jsonl` carries no text and the loader refuses
  `question`, `query_text`, `prompt` and `answer_text`. Only `query_id` reaches the record.
- **Retrieved content and passages are untrusted data.** This suite reads chunk **ids**, never
  passage text, so there is nothing in it for a document to instruct.
- **An absence of evidence is never scored as evidence of falsehood.** Abstention is reported in
  three parts and never gated as a single number.
- **`unmeasured`, never a default**, including when `expected_citations` is absent: no label, no
  citation score.
- **No single global score.** Per language, per corpus and per document type are always emitted.
- **Deterministic and offline.** Standard library only; a test fails the build on a forbidden
  import. Budget: < 1 s, < 100 MB RSS, zero provider cost.
- **Corpus rule.** Synthetic, licensed or genuinely anonymised only, declared in `MANIFEST.json`.

## 6. Definition of Done

- [x] Input and output contract documented and versioned here.
- [x] Unit, edge-case and privacy tests, with hand-computed MRR/NDCG.
- [x] No question text, passage text or personal data in the output; asserted by test.
- [x] Time and memory budget stated; no retry path (the suite reads files).
- [x] Acceptance evidence recorded above with the exact command and config hash.
- [x] Operator documentation: §3 exit codes; the suite writes only to `--out`.
- [x] No new store.
- [ ] Baselines recorded — blocked on there being a retrieval run to score.
- [ ] CI gate wired — blocked on `../gates/`.

## 7. Related

- [../README.md](../README.md) — the runner, gates, budgets, reproducibility rule
- [../common/README.md](../common/README.md) — loading, arithmetic, the privacy guard
- [../../baselines/](../../baselines/) — `rag-retrieval-hit-rate`, `rag-mrr`, `rag-ndcg`,
  `rag-citation-accuracy`, `rag-insufficient-evidence-rate`, all `unmeasured`
- [../../README.md](../../README.md) — the roles table: RAGAS, Faithfulness, NLI, business rules,
  human review, and what each must not be mistaken for
- [../../datasets/](../../datasets/) — the dataset contract and `harness-selftest-v1`
