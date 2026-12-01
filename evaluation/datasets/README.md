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
  GUIDELINES.md                    # how to annotate: conventions, edge cases, inter-annotator rules
  COVERAGE.md                      # target vs actual count per document type, language and quality band
  registry.yaml                    # one entry per dataset: id, version, provenance, licence, owner role
  fr-invoices-v1/
    MANIFEST.yaml                  # provenance, how produced, approver role, legal basis if applicable
    documents/                     # the source files, synthetic or anonymised
    annotations/                   # one annotation file per document, same base name
    expected/                      # expected Document IR extracts and critical-field values
  ar-contracts-v1/                 # Modern Standard Arabic; RTL and mixed-direction cases
  bilingual-reports-v1/            # FR/AR in one document, including mixed tables
  degraded-scans-v1/              # skew, noise, low DPI; feeds the needs_review threshold
  retrieval-qa-v1/                 # question, expected passages, expected citations, negatives
  synthetic-pii-probes/            # fake personal data used only by the log-leak test
```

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

### Annotation format (sketch)

```
# annotations/<document>.yaml
document_id: fr-invoice-0007        # dataset-local id, never a tenant document id
language: fr                        # fr | ar | fr-ar
pages: 2
critical_fields:                    # exact-match scored
  invoice_number: "A-2031"
  total_amount: "1240.50"
  currency: "EUR"
tables:                             # structure scored: rows, columns, header presence
  - page: 1
    rows: 7
    columns: 4
blocks_expected: 34                 # read-order and block-count sanity
needs_review_expected: false        # whether a correct pipeline should flag this page
notes: "stamp overlaps the total"   # annotator note, no personal data
```

## 4. Implementation plan

### P0
- [ ] Write `GUIDELINES.md`: block and read-order conventions, table boundaries, how to annotate
      illegible regions, RTL and mixed-direction rules, and the double-annotation rule for
      critical fields.
- [ ] Create `registry.yaml` and the `MANIFEST.yaml` template with the provenance fields.
- [ ] Build `fr-invoices-v1` and `degraded-scans-v1` as fully synthetic datasets.
- [ ] Build `synthetic-pii-probes/` with clearly fictional names, addresses and identifiers.
- [ ] Write `COVERAGE.md` with the target counts per document type and the current gap.
- [ ] Add a CI check that every document has an annotation file and every annotation validates.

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

- [../](../) — metric definitions and the reporting rule (spec 13)
- [../harness/](../harness/) — the runner that consumes these datasets
- [../../docs/compliance/](../../docs/compliance/) — legal basis, retention, erasure (spec 08A)
- [../../packages/contracts/](../../packages/contracts/) — Document IR and Evidence Pack shapes
- [../../docs/architecture/](../../docs/architecture/) — why FR / MSA / bilingual corpora matter here
