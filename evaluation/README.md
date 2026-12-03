# evaluation — Quality engineering: how we measure that OCR, LLM, RAG and the agents actually work

> Deployment unit: n-a (developer and CI tooling, never deployed with tenant data)
> Spec sections: 03, 04, 05, 06, 08A, 10, 13, 14
> Phase: P0-P3 (OCR metrics in P0, LLM in P1, RAG in P2, NLI in P3)

## 1. Responsibility

Spec 13 asks a single question: how do we know the architecture works? The answer is four metric
families, measured per task and per document type, never collapsed into one global score, and
always published with the exact model, version, prompt and configuration that produced them.

This folder owns the definitions and the reporting rules. The corpus lives in `datasets/`, the
runner in `harness/`.

**Owns**
- The four metric families and the definition, unit and acceptable range of every metric.
- The "different roles" table that keeps RAGAS, Faithfulness, NLI, business rules and human review
  from being mistaken for one another.
- The reporting rule and the shape of a published result.
- The baseline registry and the regression thresholds the gates enforce.

**Does not own**
- The corpus and its annotations — `datasets/`.
- Execution, CI gates and result storage — `harness/`.
- The Evaluation Dashboard UI — `../apps/web/`.
- Production metrics and alerting — `../infra/observability/`.

## 2. Planned structure

```
evaluation/
  README.md                  # this file
  metrics/                   # NOT BUILT
    ocr.md                   # CER, WER, read quality, critical-field exact match, tables, needs_review
    llm.md                   # schema validity, task completion, latency, tokens, errors, fallback, cost
    rag.md                   # context precision/recall, hit rate, MRR/NDCG, citation accuracy, Faithfulness
    agentic.md               # goal accuracy, tool-call accuracy, route accuracy, retries, abandon, override
  roles.md                   # NOT BUILT - the roles table currently lives in section 5 below
  reporting.md               # NOT BUILT - the reporting rule currently lives in section 5 below
  baselines/                 # BUILT - one file per METRIC, not per suite (see its own README)
  datasets/                  # BUILT (contract + one synthetic dataset; see its own README)
  harness/                   # BUILT in part (see its own README)
```

Baselines are one file per **metric**, not per suite: a suite file would hold several numbers with
different directions and different thresholds, and the first one to be relaxed would take the
others with it.

Machine-read files under `evaluation/` are **JSON or JSONL, not YAML**. PyYAML is not in the
project venv and the harness may not add a dependency, so the planned `registry.yaml` and
`MANIFEST.yaml` became `MANIFEST.schema.json` and `MANIFEST.json`. Suite definitions are still
planned as YAML in `harness/README.md`; whichever lands, it must be parseable with the standard
library.

## 3. Interfaces & contracts

**Inbound**
- Document IR, claims, findings, Evidence Packs, execution plans and export manifests, read through
  the schemas in `../packages/contracts/`.
- Run traces: model, version, prompt version, token counts, latency, cost, error codes — identifiers
  and numbers only, never content.

**Outbound**
- Result records consumed by `harness/` storage and surfaced in the Evaluation Dashboard (spec 12).
- Baselines consumed by the CI regression gates.
- OCR throughput and memory figures fed back to `../docs/architecture/09-capacity-model.md`.

**Events**
- None at runtime. Evaluation runs are triggered by CI or by an operator, never by tenant traffic.

## 4. Implementation plan

### P0
- [ ] Write `metrics/ocr.md`: CER, WER, read quality, exact match on critical fields, table
      structure score, and the share of pages set to `needs_review`. CER, WER, the page-confidence
      distribution and the three `needs_review` rates are now **defined in code and in
      `harness/ocr_quality/README.md` §3**; this file still needs the prose definitions for read
      quality, critical-field exact match and table structure.
- [ ] Write `reporting.md`: every score carries model, version, prompt, configuration and document
      type; a score without them is not publishable. The required fields are enumerated in
      `baselines/README.md` §3 in the meantime.
- [ ] Write `roles.md` with the table in section 5.
- [x] Create `baselines/` — **15 metric files, every one reading `unmeasured`**, plus
      `unit-coverage.md` with the floor deliberately unset. No regression threshold is recorded,
      because a threshold without a baseline is a guess with authority.
- [ ] Define the three non-functional suites that `harness/` must run: inter-tenant leak, log leak
      with injected fake personal data, end-to-end erasure. Two exist as pytest suites under
      `../services/worker-agent/tests/`; **end-to-end erasure is implemented nowhere** and must
      not be reported as passing.

### P1
- [ ] Write `metrics/llm.md`: schema validity rate, task completion, latency P50/P95/P99, token
      usage, provider error rate, fallback rate (expected to be zero unless explicitly authorised),
      and cost per task.
- [ ] Write `metrics/agentic.md`: agent goal accuracy, tool-call accuracy, route accuracy, retry
      count, abandon rate, human override rate — aggregated only.
- [ ] Add baselines for the Analyzer, Auditor, Editor, Verifier and Structurer suites.

### P2
- [ ] Write `metrics/rag.md`: context precision and recall, hit rate, MRR/NDCG, citation accuracy,
      Faithfulness; break results down by corpus, language and document type.
- [ ] Add the retrieval baselines and the minimum relevance threshold that triggers an
      "insufficient evidence" answer.

### P3
- [ ] Add an NLI suite, kept optional until a multilingual benchmark and a CPU/RAM profile exist.
- [ ] Add cost and latency trend reporting per suite over releases.

## 5. Rules & constraints

### The four metric families

| Family | Metrics |
| --- | --- |
| OCR | CER, WER, read quality, exact match on critical fields, table structure, pages needing review |
| LLM | schema validity, task completion, latency, token usage, provider errors, fallback rate, cost |
| RAG | context precision and recall, hit rate, MRR/NDCG, citation accuracy, Faithfulness |
| Agentic AI | goal accuracy, tool-call accuracy, route accuracy, retries, abandon rate, human override rate |

### Different roles — and what each must NOT be mistaken for

| Component | Role | Must NOT be mistaken for |
| --- | --- | --- |
| RAGAS | A metrics framework for evaluating retrieval and RAG answers | A generative model or a retriever |
| Faithfulness | Measures whether answer claims are supported by the retrieved context | Absolute proof that the document is true |
| NLI | Classifies premise/hypothesis as entailment, contradiction or neutral | A universal truth detector |
| Business rules | Check formats, fields, amounts, dates and known constraints | Full semantic understanding |
| Human review | Arbitrates sensitive, ambiguous or high-impact cases | A step an automatic score may remove |

### Reporting rule

Publish every score with the exact model, model version, prompt version and configuration that
produced it, broken down by document type. A single aggregate number never replaces the per-task
metrics, and a vendor benchmark is never evidence of throughput on this VPS: measure representative
French, Modern Standard Arabic and bilingual corpora here.

### Hard constraints

- Agentic and activity metrics are **aggregated, never per person**. No metric ranks or evaluates
  an individual user or employee; a minimum population threshold applies before publication.
- No client document, prompt or feedback is reused for evaluation without the tenant's written
  instruction and a legal basis. User feedback is never reused outside its tenant.
- Evaluation artefacts never contain document content from a real tenant, API keys, prompts tied to
  real data, filenames, or emails.
- A fallback that was not explicitly authorised counts as a failure, not as resilience.
- An absence of evidence is never scored as evidence of falsehood.
- Human review is never removed because a score is good.

## 6. Definition of Done

- [ ] Each metric has a written definition, a unit, a computation method and an acceptable range.
- [ ] Baseline recorded per suite with its date, model version, prompt version and config hash.
- [ ] Results broken down by document type and language; no single global score reported alone.
- [ ] The roles table is referenced wherever RAGAS, Faithfulness or NLI are used.
- [ ] Logs from evaluation runs carry `correlation_id` and contain no personal data.
- [ ] Time, memory, retry and cost budgets defined per suite.
- [ ] Acceptance evidence stored and linked from the release notes.
- [ ] Corpus provenance and legal basis documented for every dataset used.
- [ ] Non-functional suites (inter-tenant leak, log leak, end-to-end erasure) run and pass.

## 7. Related

- [datasets/](./datasets/) — the annotated FR / MSA / bilingual corpus and its rules
- [baselines/](./baselines/) — one file per metric; every system baseline is `unmeasured`
- [harness/](./harness/) — the runner, validators, gates and result storage
- [harness/ocr_quality/](./harness/ocr_quality/) — CER/WER, confidence, `needs_review`
- [harness/rag_quality/](./harness/rag_quality/) — hit rate, MRR/NDCG, citations, abstention
- [harness/agent_quality/](./harness/agent_quality/) — outcomes, retries, broker, override
- [../docs/contracts/](../docs/contracts/) — the contracts whose validity is measured (spec 12)
- [../docs/compliance/](../docs/compliance/) — legal basis for any corpus derived from real data
- [../docs/architecture/](../docs/architecture/) — the capacity model these measurements feed
- [../packages/contracts/](../packages/contracts/) — schemas used to validate outputs
