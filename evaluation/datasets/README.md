# evaluation/datasets — The annotated test corpus: French, Modern Standard Arabic and bilingual documents

> Deployment unit: n-a (developer and CI asset, never mixed with tenant storage)
> Spec sections: 03, 05, 08A, 13
> Phase: P0-P2 (OCR corpus in P0, task corpora in P1, retrieval corpus in P2)

## 1. Responsibility

Every metric in `../` needs documents whose correct answer is known. This folder holds that corpus:
French, Modern Standard Arabic and bilingual documents, built from **synthetic or genuinely
anonymised** material, with annotations that are precise enough to compute exact-match and
structural scores.

A corpus is only as trustworthy as its provenance. Each dataset records where its documents came
from, how they were produced or anonymised, who approved them, and under what legal basis — if any
is needed at all, which is only the case when real material is involved.

**Owns**
- The dataset layout, the annotation format and the annotation guidelines.
- Per-document-type coverage targets and the gap report against them.
- Dataset versioning and the provenance record per dataset.
- Storage and retention rules for the corpus itself.

**Does not own**
- Metric definitions — `../metrics/`.
- Execution and scoring — `../harness/`.
- Tenant data lifecycle — `../../docs/compliance/`.

## 2. Planned structure

```
evaluation/datasets/
  README.md                        # this file
  MANIFEST.schema.json             # BUILT - the provenance contract every dataset must satisfy
  validate_manifest.py             # BUILT - the CI check; no MANIFEST means FAIL, never skip
  harness-selftest-v1/             # BUILT - 9 OCR pages + 8 retrieval questions, fully synthetic
    README.md
    MANIFEST.json
    ocr/annotations.jsonl
    rag/questions.jsonl            # read by the system under test, never by the scoring suite
    rag/labels.jsonl               # relevance + citation labels; carries no question text
  GUIDELINES.md                    # NOT BUILT - how to annotate: conventions, edge cases, agreement
  COVERAGE.md                      # NOT BUILT - target vs actual per type, language, quality band
  fr-invoices-v1/                  # NOT BUILT
    MANIFEST.json                  # provenance, how produced, approver role, legal basis if applicable
    ocr/annotations.jsonl          # ground truth per page
    expected/                      # expected Document IR extracts and critical-field values
  ar-contracts-v1/                 # NOT BUILT - Modern Standard Arabic; RTL and mixed-direction
  bilingual-reports-v1/            # NOT BUILT - FR/AR in one document, including mixed tables
  degraded-scans-v1/               # NOT BUILT - skew, noise, low DPI; feeds the needs_review threshold
  retrieval-qa-v1/                 # NOT BUILT - questions, expected passages, citations, negatives
  synthetic-pii-probes/            # NOT BUILT - fake personal data used only by the log-leak test
```

Three deviations from the original plan, each for a stated reason:

- **JSON, not YAML.** `MANIFEST.json` and `*.jsonl` replace `MANIFEST.yaml` and per-document YAML.
  PyYAML is not in the project venv and the harness may not add a dependency, so a YAML manifest
  would be unreadable by the thing that has to refuse it. JSONL also gives the loader a file-and-
  line number to name when a record is malformed.
- **No `registry.yaml`.** `validate_manifest.py` discovers every direct child directory instead. A
  registry is a second list that can silently omit a dataset; directory discovery cannot, and the
  validator reports a missing manifest as a failure rather than skipping the directory.
- **One annotation file per dataset, not per document.** `ocr/annotations.jsonl` holds one record
  per page. Pairing is by `(document_id, page)`, and unpaired records on either side are counted
  and reported in `coverage` rather than silently dropped.

## 3. Interfaces & contracts

**Inbound**
- Document IR and Evidence Pack schemas from `../../packages/contracts/` — annotations are written
  against those shapes so the harness can compare without ad hoc adapters.
- A tenant's written instruction and legal basis, when and only when real material is contributed.

**Outbound**
- Datasets consumed by `../harness/` suites, addressed by dataset id and version.
- `COVERAGE.md` consumed by release reviews to show which document types are still unmeasured.
- `synthetic-pii-probes/` consumed exclusively by the log-leak suite.

**Events**
- None. Datasets change only through reviewed pull requests.

### The MANIFEST contract

`MANIFEST.schema.json` is the versioned contract. Every dataset directory must hold a
`MANIFEST.json` that satisfies it, and **a dataset without one fails loudly rather than being
used**: `validate_manifest.py` reports it as a failure (never a skip), and
`../harness/common/dataset.py` refuses to score it at run time with exit 3. Both checks exist so a
missing manifest cannot be discovered only at review time.

Required blocks, and what each is for:

| block | required fields | why it is required |
| --- | --- | --- |
| identity | `manifest_schema_version`, `dataset_id`, `version`, `purpose`, `immutable` | `dataset_id` must end in `-vN` and match the directory; `purpose` because a corpus with no stated purpose has no legal basis to rest on |
| `provenance` | `origin`, `produced_by_role`, `produced_on`, `method`, and `anonymisation` where relevant | `origin` is one of `synthetic`, `licensed`, `anonymised`, `client` — and **`client` is refused by name**, so naming it is an explicit rejection rather than an unrecognised value |
| `licence` | `name`, `redistribution` | SPDX id where one exists; `permitted` / `internal-only` / `forbidden` |
| `consent` | `real_material`; and when true, **all** of `tenant_written_instruction_ref`, `instruction_date`, `legal_basis`, `approver_role` | real material without a written instruction and a legal basis means the corpus is blocked, not "blocked later" |
| `privacy_review` | `reviewed_on`, `reviewer_role`, `personal_data_present` | `personal_data_present` may only be `false`; there is no acceptable `true` |
| `retention` | `clock`, `review_each_phase` | `none-fully-synthetic`, or the shortest retention inherited from the source, plus the reference into the retention and erasure tables |
| `storage` | `location`, `tenant_store`, `indexed_into_tenant_corpus` | the latter two may only be `false` |
| `layout` | relative path → what it holds | replaces a README in leaf data directories; the validator fails if a declared path is absent |
| `sample_counts` | per modality | the suites report the counts they actually paired, so a drift between declared and real is visible |

### Per-sample labels

**OCR** — `ocr/annotations.jsonl`, one record per page. Required: `document_id`, `page`,
`language` (`fr` | `ar` | `fr-ar`), `reference_text`. Optional: `document_type`,
`needs_review_expected`. Full contract: `../harness/ocr_quality/README.md` §3.

**Retrieval** — `rag/labels.jsonl`, one record per question. Required: `query_id`, `language`,
`corpus`, `answerable`. Optional: `relevant_chunk_ids`, `graded_relevance`, `expected_citations`,
`document_type`. **The question text is not in this file** — it lives in `rag/questions.jsonl`,
which the scoring suite never opens, because a question is a user question. Full contract:
`../harness/rag_quality/README.md` §3.

Still to be specified, when the suites that need them exist: critical fields, table structure,
block counts and read order, expected claims, findings and editor patches.

A label field holding prose **fails the run**. Labels are enum-like; a `document_type` of
"Contrat de bail signé" is rejected by the output privacy guard rather than published, and a test
asserts that.

## 4. Implementation plan

### P0
- [x] Create the `MANIFEST` contract: `MANIFEST.schema.json` plus `validate_manifest.py`, with
      `client` origin refused, real material blocked without a written instruction and a legal
      basis, and `personal_data_present: true` refused outright.
- [x] Build `harness-selftest-v1` as a fully synthetic worked example: 9 OCR pages across FR, MSA
      and bilingual, 8 retrieval questions including one unanswerable.
- [x] Add the CI check: `validate_manifest.py` reports an absent manifest as a **failure**, and
      34 tests in `../harness/tests/test_dataset_contract.py` cover both gates.
- [ ] Write `GUIDELINES.md`: block and read-order conventions, table boundaries, how to annotate
      illegible regions, RTL and mixed-direction rules, and the double-annotation rule for
      critical fields.
- [ ] Build `fr-invoices-v1` and `degraded-scans-v1` as fully synthetic datasets.
- [ ] Build `synthetic-pii-probes/` with clearly fictional names, addresses and identifiers.
- [ ] Write `COVERAGE.md` with the target counts per document type and the current gap.
- [ ] Extend the CI check to annotation-level validation once a real corpus exists.

### P1
- [ ] Build `ar-contracts-v1` with native MSA documents, reviewed by an Arabic-reading annotator.
- [ ] Add expected claims, findings and editor-patch expectations for the agent suites.
- [ ] Add an inter-annotator agreement measurement for the subjective fields.

### P2
- [ ] Build `bilingual-reports-v1` and `retrieval-qa-v1`, including hard negatives and
      insufficient-evidence questions that must not be answered.
- [ ] Add per-corpus and per-language coverage targets for the retrieval metrics.

### P3
- [ ] Add an NLI contradiction set once the multilingual benchmark exists.
- [ ] Review all datasets for drift against the current document types in use.

## 5. Rules & constraints

- **No client document, prompt or feedback is reused for evaluation without the tenant's written
  instruction and a legal basis.** The instruction is recorded in the dataset `MANIFEST.yaml` with
  its date and the authorising role; without it, the material does not enter this folder.
- **Published prompts contain no personal data.** Prompt fixtures stored here are reviewed for this
  specifically before they can be referenced in a published result.
- **User feedback is never reused outside its tenant.** Feedback never becomes a shared dataset.
- Prefer synthetic documents. Anonymisation must be genuine — removal, not masking that can be
  reversed, and not a reversible pseudonym held alongside the file.
- `synthetic-pii-probes/` contains only clearly fictional data, is never used as input to a real
  provider, and exists solely to make the log-leak test fail loudly when logging regresses.
- Datasets live in the repository or in a dedicated, access-controlled store — never in tenant
  buckets, never in a tenant's VersityGW prefix, never indexed into a tenant corpus in Qdrant.
- A dataset is immutable once released: corrections create a new version (`-v2`), never an in-place
  edit, so old scores stay interpretable.
- Retention: a dataset derived from real material inherits the shortest applicable retention and is
  listed in the retention and erasure tables in `../../docs/compliance/`; it is deleted when the
  instruction is withdrawn or the legal basis ends. Fully synthetic datasets have no such clock but
  are still reviewed for relevance each phase.
- Annotations carry no personal data of real people, including in notes.
- **No provenance, no use.** This is enforced twice, not documented once: `validate_manifest.py`
  fails on a missing `MANIFEST.json`, and the harness refuses the dataset at run time. A dataset
  directory that simply appears is not quietly scored.
- **`origin: client` is in the schema so that it can be refused by name.** Both gates reject it
  explicitly rather than treating it as an unrecognised value that might fall through.
- **The licence and consent position is recorded per dataset, not assumed per folder.**
  `harness-selftest-v1` is CC0-1.0, fully synthetic, `real_material: false` — so no tenant
  instruction is needed, and none is claimed. Any dataset declaring `real_material: true` without
  all four consent fields is blocked, which is the fail-closed direction.

## 6. Definition of Done

- [ ] `MANIFEST.yaml` present with provenance, production or anonymisation method, approver role,
      and the legal basis plus written instruction where real material is involved.
- [ ] Dataset registered in `registry.yaml` with id, version and owner role.
- [ ] Every document has a validating annotation file; CI check green.
- [ ] Annotation guidelines cover every field used, including RTL and bilingual cases.
- [ ] Coverage targets stated per document type and language; the gap is visible in `COVERAGE.md`.
- [ ] Immutability respected: corrections shipped as a new version.
- [ ] Storage location and access control documented; nothing in a tenant store.
- [ ] Retention entry added for any dataset derived from real material.
- [ ] A review confirms no personal data in documents, annotations, notes or prompt fixtures.

## 7. Related

- [MANIFEST.schema.json](./MANIFEST.schema.json) — the provenance contract
- [validate_manifest.py](./validate_manifest.py) — the CI check; absent manifest means FAIL
- [harness-selftest-v1/](./harness-selftest-v1/) — the one valid worked example
- [../harness/ocr_quality/README.md](../harness/ocr_quality/README.md) — the OCR label contract
- [../harness/rag_quality/README.md](../harness/rag_quality/README.md) — the retrieval label contract
- [../](../) — metric definitions and the reporting rule (spec 13)
- [../harness/](../harness/) — the runner that consumes these datasets
- [../../docs/compliance/](../../docs/compliance/) — legal basis, retention, erasure (spec 08A)
- [../../packages/contracts/](../../packages/contracts/) — Document IR and Evidence Pack shapes
- [../../docs/architecture/](../../docs/architecture/) — why FR / MSA / bilingual corpora matter here
