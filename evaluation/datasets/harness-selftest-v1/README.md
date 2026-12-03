# datasets/harness-selftest-v1 — A tiny synthetic corpus whose only job is to prove the harness adds up

> Deployment unit: n-a (developer and CI asset; never mixed with tenant storage)
> Spec sections: 13 (metrics), 08A (privacy)
> Phase: P0. Built; 9 OCR pages and 8 retrieval questions — see §4.

## 1. Responsibility

This dataset exists so the three quality suites can be exercised end to end before any real
corpus exists, and so the dataset contract has one concrete, valid worked example.

It is **not** a benchmark. Nine pages and eight questions cannot measure OCR or retrieval quality;
they can only demonstrate that the suites compute what they claim and that the `MANIFEST.json`
gate accepts a properly provenanced corpus.

**Owns**
- `MANIFEST.json` — the provenance record, validated by `../validate_manifest.py`.
- `ocr/annotations.jsonl` — ground-truth page text with language and document type.
- `rag/questions.jsonl` — synthetic questions for the system under test.
- `rag/labels.jsonl` — relevance and citation labels, carrying no question text.

**Does not own**
- The recorded runs scored against it. Those are **fabricated** fixtures and live with the tests:
  `../../harness/tests/fixtures/`.
- Metric definitions, scoring, or any baseline.
- The real corpora (`fr-invoices-v1`, `ar-contracts-v1`, `bilingual-reports-v1`,
  `degraded-scans-v1`, `retrieval-qa-v1`, `synthetic-pii-probes`), none of which exist yet.

## 2. Planned structure

```
evaluation/datasets/harness-selftest-v1/
  README.md                # this file
  MANIFEST.json            # provenance, licence, consent, privacy review, retention, storage
  ocr/annotations.jsonl    # 9 pages: 3 fr, 3 ar (MSA), 3 fr-ar
  rag/questions.jsonl      # 8 questions, read by the system under test, never by the suites
  rag/labels.jsonl         # 8 label records: relevance, graded gains, expected citations
```

Leaf data directories carry no README of their own: their contents are declared in the manifest's
`layout` block, and `../validate_manifest.py` fails if a declared path is absent. One description,
checked by a test, beats two that can drift.

## 3. Interfaces & contracts

**Inbound**
- The `MANIFEST.schema.json` contract in `../`. Every field is required; `purpose`, `provenance`,
  `licence`, `consent`, `privacy_review`, `retention` and `storage` are all present.

**Outbound**
- `ocr/annotations.jsonl` → `../../harness/ocr_quality/run.py --dataset`
- `rag/labels.jsonl` → `../../harness/rag_quality/run.py --dataset`
- `rag/questions.jsonl` → whatever executes retrieval. **The scoring suite never opens it**, and
  the label file deliberately carries no text: a question is a user question.

**Record shapes** — see `../../harness/ocr_quality/README.md` §3 and
`../../harness/rag_quality/README.md` §3, which are the versioned contracts.

**Events** — none. This dataset changes only through a reviewed change, and only as a new version.

## 4. Implementation plan

- [x] `MANIFEST.json` with full provenance; validates against the schema.
- [x] 9 OCR pages across `fr`, `ar` and `fr-ar`, across `invoice`, `contract` and `report`.
- [x] 3 pages carrying `needs_review_expected: true`, so the review-miss rate is computable.
- [x] 8 retrieval questions, including **one labelled unanswerable**, with graded relevance on two
      questions so NDCG is exercised rather than collapsing to recall.
- [x] Declared sample counts asserted against the files by a test.
- [ ] Nothing further. This dataset is deliberately frozen at the size needed to exercise the
      suites; growing it would make it look like a benchmark. Real measurement needs the corpora
      listed in `../README.md` §2.

### Measured

| | count |
| --- | --- |
| OCR pages | 9 (fr 3, ar 3, fr-ar 3) |
| OCR pages expecting review | 3 |
| document types | 3 (invoice, contract, report) |
| retrieval questions | 8 (fr 3, ar 3, fr-ar 2) |
| unanswerable questions | 1 |
| questions with graded relevance | 8 (two with more than one graded chunk) |

Validated 2026-12-03: `.venv/bin/python evaluation/datasets/validate_manifest.py` →
`1/1 dataset(s) valid`. Three tests in `../../harness/tests/test_dataset_contract.py`
(`TestShippedSelftestDataset`) assert the declared counts match the files, that all three
languages are present, and that the manifest declares itself fully synthetic.

### Unmeasured — do not infer these

- **Any OCR or retrieval quality.** Nine pages and eight questions measure nothing about a system.
- **Statistical power of any kind.** Three pages per language; one unanswerable question.
- **Label reliability.** One author, no second annotator, no agreement figure.
- **Representativeness.** The pages are short, clean and invented. There is no skew, no noise, no
  low DPI, no real table, no stamp over a total. `degraded-scans-v1` would cover that; it does not
  exist.
- **MSA coverage.** Six short MSA lines say nothing about RTL layout, mixed direction, or
  diacritics.

## 5. Rules & constraints

- **Fully synthetic, and that is recorded, not assumed.** `provenance.origin: synthetic`,
  `method: hand-authored-for-this-harness`, `consent.real_material: false`,
  `privacy_review.personal_data_present: false`. Every party name, amount, date and reference is
  invented. No client document, prompt or feedback was used, so no tenant instruction and no legal
  basis are required — and none is claimed.
- **Licence CC0-1.0**, redistribution permitted, so nothing here constrains the repository.
- **Immutable.** A correction ships as `harness-selftest-v2`. `immutable: true` is enforced by the
  schema, and the dataset id must match the directory name — a test asserts it.
- **Never in a tenant store.** `storage.location: repository`, `tenant_store: false`,
  `indexed_into_tenant_corpus: false`. This corpus is never indexed into a tenant's Qdrant corpus
  and never written to a tenant's VersityGW prefix.
- **Retention: no clock**, because there is no personal data to age out; reviewed each phase for
  relevance. No entry in the retention and erasure tables is required, and the manifest says so
  explicitly rather than leaving it blank.
- **Annotations carry no personal data, including in notes.** There are no free-text notes here at
  all; the suites would reject prose in a label field anyway.
- **Not a PII probe set.** `synthetic-pii-probes/` is a separate dataset used only by the log-leak
  suite. Nothing here should ever be used for that purpose.
- **A dataset without a MANIFEST is refused, not skipped.** That is the whole point of the
  contract; this dataset is the positive case that proves the gate accepts a valid corpus.

## 6. Definition of Done

- [x] `MANIFEST.json` present with provenance, production method, approver role, licence, consent
      position, privacy review, retention and storage.
- [x] Validates against `../MANIFEST.schema.json` via `../validate_manifest.py`.
- [x] Every declared layout path exists; asserted by the validator and by a test.
- [x] Declared sample counts match the files; asserted by a test.
- [x] Languages and document types cover FR, MSA and bilingual.
- [x] Immutability respected: id carries its version and matches the directory.
- [x] Storage location documented; nothing in a tenant store.
- [x] No retention entry required, and the reason is recorded.
- [x] Review confirms no personal data in documents, annotations or notes.
- [ ] Registered in a dataset registry — `../registry.json` does not exist yet; the validator
      discovers datasets by directory, so nothing is silently skipped in the meantime.

## 7. Related

- [../README.md](../README.md) — the dataset contract, layout, labels and legal position
- [../MANIFEST.schema.json](../MANIFEST.schema.json) — the schema this manifest satisfies
- [../validate_manifest.py](../validate_manifest.py) — the CI check
- [../../harness/ocr_quality/README.md](../../harness/ocr_quality/README.md) — the OCR record contract
- [../../harness/rag_quality/README.md](../../harness/rag_quality/README.md) — the RAG record contract
- [../../harness/tests/fixtures/](../../harness/tests/fixtures/) — the fabricated runs scored against this dataset
