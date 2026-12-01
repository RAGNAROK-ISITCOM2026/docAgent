# evaluation/harness — The runner: per-task suites, deterministic validators, regression gates, budgets

> Deployment unit: n-a (CI job and operator tool; never part of the request path)
> Spec sections: 03, 04, 05, 06, 08A, 10, 13, 14
> Phase: P0-P3 (OCR and non-functional suites in P0, agent suites in P1, RAG in P2)

## 1. Responsibility

The harness runs suites, not a benchmark. There is **one suite per task** — OCR extraction, field
extraction, analysis, audit, edit, verification, structuring, retrieval, end-to-end run — because a
single global score hides exactly the failures that matter. Every suite runs its deterministic
validators first, and only then the model-based metrics, so a schema break or a wrong amount fails
before anything expensive runs.

Suites are reproducible by construction: a result that cannot be tied to a pinned model version, a
prompt version, a configuration hash and, where applicable, a seed, is not a result.

**Owns**
- Suite definitions, the runner, validators, and the comparison against baselines.
- CI regression gates and the cost and latency budget enforced per suite.
- Result storage, the result record shape, and the Evaluation Dashboard feed.
- The three required non-functional suites: inter-tenant leak, log leak, end-to-end erasure.

**Does not own**
- Metric definitions and the reporting rule — `../metrics/` and `../reporting.md`.
- Datasets and annotations — `../datasets/`.
- Production alerting — `../../infra/observability/`.
- The dashboard UI — `../../apps/web/`.

## 2. Planned structure

```
evaluation/harness/
  README.md                       # this file
  suites/
    ocr-extraction.yaml           # dataset refs, validators, metrics, budget, baseline ref
    critical-fields.yaml          # exact-match fields per document type
    analyzer.yaml                 # claims, citations, extracted vs inferred vs missing
    auditor.yaml                  # findings, severity, no "absence of proof means false"
    editor.yaml                   # patch targeting, semantic impact, original never modified
    verifier.yaml                 # pass/fail/needs-review per patch
    structurer.yaml               # JSON schema conformance, explicit failure on schema conflict
    retrieval.yaml                # precision/recall, hit rate, MRR/NDCG, citation accuracy
    end-to-end-run.yaml           # upload -> IR -> plan -> agents -> review -> export
    nonfunctional/
      cross-tenant-leak.yaml      # required
      log-leak.yaml               # required, uses ../datasets/synthetic-pii-probes
      erasure-end-to-end.yaml     # required
  validators/                     # deterministic checks: schema, arithmetic, dates, exact match, diff
  runner/                         # suite loading, execution, retry policy, budget enforcement
  gates/                          # baseline comparison and the CI pass/fail decision
  results/                        # local result records, one per run, gitignored
  reproducibility.md              # what must be pinned and recorded for a run to count
```

## 3. Interfaces & contracts

**Inbound**
- Datasets by id and version from `../datasets/`.
- Baselines and thresholds from `../baselines/`.
- Schemas from `../../packages/contracts/` for deterministic validation.
- The system under test: either the API surface or the agent contracts directly, with a dedicated
  evaluation tenant and its own ACL.

**Outbound**
- A result record per suite run, stored and fed to the Evaluation Dashboard (spec 12): suite id,
  dataset id and version, model and model version, prompt version, config hash, seed, per-metric
  scores broken down by document type and language, latency P50/P95/P99, token usage, cost,
  pass/fail verdict against the baseline.
- OCR throughput and peak RSS fed back to `../../docs/architecture/09-capacity-model.md`.
- A gate verdict consumed by CI.

**Events**
- None in production. The harness is triggered by CI or by an operator and never by tenant traffic.

### Result record (sketch)

```
run_id: 2026-03-04T09:12Z-ocr-extraction   # unique, sortable
suite: ocr-extraction
dataset: fr-invoices-v1                     # id + version, immutable
model: ocria-nano-1                         # pinned version string
model_version: "1.0.3"
prompt_version: n-a                         # n-a for non-LLM suites
config_hash: 4f2c...                        # hash of the effective configuration
seed: 1234                                  # where applicable
metrics: {cer: 0.031, wer: 0.067}           # per document type in the full record
budget: {latency_s: 420, cost_eur: 0.00}
verdict: pass                               # against baselines/ocr-extraction
```

## 4. Implementation plan

### P0
- [ ] Build `runner/` with suite loading, per-suite time and memory budget enforcement, and a
      bounded retry policy that records every retry.
- [ ] Build `validators/` for JSON Schema conformance, exact match, arithmetic and date checks, and
      Document IR structural comparison.
- [ ] Implement `suites/ocr-extraction.yaml` and `suites/critical-fields.yaml`.
- [ ] Implement `nonfunctional/cross-tenant-leak.yaml`: two evaluation tenants, every read,
      retrieval, export and approval path attempted across the boundary; any success fails the run.
- [ ] Implement `nonfunctional/log-leak.yaml`: inject fake personal data from
      `../datasets/synthetic-pii-probes`, then fail if it appears anywhere in logs or traces.
- [ ] Implement `nonfunctional/erasure-end-to-end.yaml`: ingest a test document, run an erasure,
      then search PostgreSQL, VersityGW, Redis, RabbitMQ/DLQ, LangGraph checkpoints, Qdrant when
      enabled, and logs; the suite fails if any trace remains in an active store.
- [ ] Write `reproducibility.md` and make the runner refuse to record a result with a missing pin.
- [ ] Wire `gates/` into CI as a blocking job for the three non-functional suites.

### P1
- [ ] Implement the Analyzer, Auditor, Editor, Verifier and Structurer suites.
- [ ] Add cost and latency budgets per suite and fail the run when a budget is exceeded.
- [ ] Record fallback events; an unauthorised fallback fails the suite.
- [ ] Feed results to the Evaluation Dashboard.

### P2
- [ ] Implement `retrieval.yaml` with per-corpus, per-language and per-document-type breakdown.
- [ ] Add the insufficient-evidence cases: a correct run abstains rather than answering.
- [ ] Add a reindexing regression check after an embedding profile change.

### P3
- [ ] Add an optional NLI suite behind a flag, with its CPU and RAM profile recorded.
- [ ] Add a multi-tenant load suite and a periodic restore exercise hook.

## 5. Rules & constraints

- **Per-task suites, never one global score.** A suite reports its own metrics; the dashboard shows
  them side by side, with no composite figure that can mask a regression.
- **Deterministic validators run first.** Schema validity, exact match, arithmetic and date checks
  gate the model-based metrics; a deterministic failure short-circuits the suite.
- **Baselines and regression gates in CI.** Each suite has a baseline with a threshold and a date;
  a score below the threshold fails the build. Raising a baseline is a reviewed change with a
  recorded reason.
- **Budgets.** Each suite declares a wall-clock, memory and cost budget; exceeding it is a failure,
  not a warning. Suites respect the VPS budget when run against it: OCR concurrency 1, at least
  1 GB of system RAM free.
- **Reproducibility.** A result records the pinned model version, prompt version, configuration
  hash and seed where applicable. Any of these missing means the run is not recorded as a result.
- **The three non-functional suites are mandatory and non-skippable** in CI: inter-tenant leak, log
  leak with injected fake personal data, and end-to-end erasure with no trace in any active store.
- Never log or store document content, prompts, LLM responses, user questions, filenames or emails
  in result records; store identifiers, metrics and configuration only.
- Agentic metrics are aggregated; the harness has no notion of a named person and must never emit
  a per-user score.
- The harness runs against a dedicated evaluation tenant. It never reads a real tenant's documents,
  prompts or feedback.
- A failing non-functional suite is never worked around by weakening the check.

## 6. Definition of Done

- [ ] Suite definition versioned, with its dataset, validators, metrics, budget and baseline refs.
- [ ] Deterministic validators run before model-based metrics and short-circuit on failure.
- [ ] Baseline recorded with threshold, date, model version, prompt version and config hash.
- [ ] CI gate blocking; the three non-functional suites cannot be skipped.
- [ ] Budgets enforced for time, memory, retries and cost; violations fail the run.
- [ ] Result records complete, stored, and visible in the Evaluation Dashboard.
- [ ] Harness logs carry `correlation_id` and contain no personal data.
- [ ] Inter-tenant leak, log-leak and end-to-end erasure suites pass before a release.
- [ ] Operator documentation for running a suite manually, plus how to roll back a baseline change.

## 7. Related

- [../](../) — metric families, roles table, reporting rule (spec 13)
- [../datasets/](../datasets/) — corpora and the synthetic personal-data probes
- [../../docs/compliance/](../../docs/compliance/) — erasure obligations the erasure suite proves
- [../../docs/runbooks/](../../docs/runbooks/) — log-leak and leak-suspicion procedures
- [../../packages/contracts/](../../packages/contracts/) — schemas used by the validators
- [../../docs/architecture/](../../docs/architecture/) — capacity model fed by OCR measurements
