# harness/structure_selection — Does the report structure follow the subject?

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 04/05 (agents), 06 (RAG)
> Phase: P2 library-only — the pipeline this measures is not deployed. See the phase note below.

## 1. Responsibility

One suite, one question: given a **subject** (the user's question), does the system classify its
intent and domain correctly, and does it reach the template a reviewer would have chosen?

The suite measures `analyse_subject()` and `select_structure()` on a fixture set of 45 synthetic
subjects in French, Modern Standard Arabic and English. It is deliberately small, deterministic
and standard-library only: no model, no network, no provider cost, under a second to run.

**Owns**
- The subject fixture set and its reviewer labels (`fixtures.py`).
- The five measured quantities, the per-language and per-intent breakdowns, the intent confusion
  pairs and the two baseline-fallback rates (`run.py`).
- The result record shape this suite emits with `--json`.

**Does not own**
- Metric definitions and the reporting rule — `../../README.md` and `../../reporting.md`.
- Retrieval quality, citation accuracy and Faithfulness — the `retrieval` suite
  (`../../metrics/rag.md`).
- The three mandatory non-functional gates. Those are **pytest suites**, not this harness:
  `services/worker-agent/tests/test_inter_tenant_isolation.py`, `test_log_leak.py`,
  `test_prompt_injection_inertness.py`.
- Baselines and the CI gate verdict — `../../baselines/` and `../gates/`, neither of which exists
  yet.

## 2. Planned structure

```
evaluation/harness/structure_selection/
  README.md        # this file
  __init__.py
  fixtures.py      # 45 synthetic subjects: id, language, text, expected intent, expected domain
  run.py           # the runner: evaluate -> summarise -> render / --json / --fail-under
```

## 3. Interfaces & contracts

**Inbound** — imported lazily, so an absent module is reported, never scored:
- `agents.structurer.subject.analyse_subject(text, *, language=None) -> Subject`
- `agents.structurer.selector.select_structure(subject, *, available, logger) -> ReportStructure`
  and its `LOW_CONFIDENCE_THRESHOLD`
- `agents.structurer.templates.registry.resolve_template(intent, domain) -> TemplateResolution`
- `docagent_shared.evidence.EvidenceProfile`, `docagent_shared.subject.SubjectIntent/SubjectDomain`

**Outbound** — one result record per run (`--json`):

```
suite               structure-selection
fixture_set         structure-selection-subjects-v1
config              {evidence_profile, low_confidence_threshold, config_hash}
overall             {n, language_accuracy, intent_accuracy, domain_accuracy,
                     template_accuracy, baseline_fallback_rate}
per_language        the same block per fr / ar / en
per_expected_intent the same block per expected intent
intent_confusion    {"expected>actual": count}      # mismatches only, sorted
baseline_fallback   {ambiguous_cases, ambiguous_cases_that_fell_back,
                     clear_cases, clear_cases_that_fell_back, unwanted_fallback_rate}
failures[]          case_id, language, expected/actual labels, confidence
```

Case ids, labels and numbers only. The subject text is a user question: it is never printed and
never written to the result record.

**Events** — none. Run by CI or an operator, never by tenant traffic.

### What each number means, and what it does not

| Measured | Definition | Must NOT be read as |
| --- | --- | --- |
| `language_accuracy` | detected language equals the fixture's language | script coverage of real documents |
| `intent_accuracy` | `subject.intent` equals the reviewer label | the report being useful |
| `domain_accuracy` | `subject.domain` equals the reviewer label | domain classification of a document |
| `template_accuracy` | selected `template_id` equals `resolve_template(expected labels)` | the outline being the best possible one |
| `baseline_fallback_rate` | share of cases whose `adapted` contains `low_confidence_baseline` | a defect: on an ambiguous subject the fallback is the **correct** behaviour |

`unwanted_fallback_rate` is the one to watch: a clear subject that lands on the baseline template
is a classification miss wearing a safe-looking disguise.

## 4. Implementation plan

- [x] Fixture set: 45 synthetic subjects, 3 languages, 8 intents + 6 deliberately ambiguous.
- [x] Runner with per-language and per-intent breakdowns, confusion pairs, fallback rates.
- [x] `--fail-under` so CI can gate on overall intent accuracy.
- [x] `config_hash` over fixture ids + evidence profile + confidence threshold.
- [ ] Record a baseline in `../../baselines/structure-selection.md` with its threshold and date.
- [ ] Wire into CI once `../gates/` exists.
- [ ] Second annotator on the fixture labels (see §7).
- [ ] Bilingual (FR+MSA in one subject) and dialectal-Arabic cases.

## 5. Rules & constraints

- **Corpus rule.** Every subject is synthetic and authored for this harness. No client document,
  prompt or feedback is used, so no tenant instruction is needed; equally, no result from this
  suite says anything about a real tenant's corpus.
- **No single global score.** The runner always prints the per-language and per-intent blocks.
  The overall line is context, not the verdict.
- **Labels are independent of the implementation.** The expected intent and domain were written
  from the question alone, before reading `analyse_subject`'s lexicons. They were not adjusted to
  make a number look better; the domain column in §6 is the proof.
- **No number without a run.** `run.py` exits 2 with `COULD NOT RUN` when a module is absent, and
  emits nothing. Everything in §6 was produced by the recorded command.
- **Deterministic.** Rule-based classifier, fixed evidence profile, no model, no seed needed.
- Budget: < 1 s wall clock, < 100 MB RSS, zero provider cost.

## 6. Measured results

Produced by actually running the suite:

```
.venv/bin/python evaluation/harness/structure_selection/run.py
```

- **Date:** 2026-12-02
- **Working tree:** uncommitted, on top of commit `926cca4`. The modules under test are not yet
  committed, so this is **not** a reproducible pin — see §7.
- **Suite / fixture set:** `structure-selection` / `structure-selection-subjects-v1`
- **config_hash:** `4cae6cc38f81f0fc`
- **Confidence gate:** `LOW_CONFIDENCE_THRESHOLD = 0.45`
- **Evidence profile (identical for every case):** `chunk_count=6, distinct_documents=3,
  chunks_with_dates=3, numeric_dense_chunks=1, max_score=0.9` — chosen so no degradation branch
  fires and the suite measures selection from the subject alone
- **Interpreter and libraries:** CPython **3.12.15** (the version the contract targets),
  pydantic 2.14.4, from the project-local `.venv`. An earlier run on CPython 3.13.16 produced
  figures identical to the digit, so these numbers are not interpreter-sensitive.
- **Model / prompt version:** n-a. `analyse_subject` is rule-based; there is no LLM in this path.

### Overall (n = 45)

| language | intent | domain | template | baseline fallback |
| --- | --- | --- | --- | --- |
| 100.00% | 93.33% | 73.33% | 93.33% | 20.00% |

### Per language (n = 15 each)

| Language | language | intent | domain | template | baseline fallback |
| --- | --- | --- | --- | --- | --- |
| fr | 100.00% | 100.00% | 86.67% | 100.00% | 13.33% |
| en | 100.00% | 93.33% | 80.00% | 93.33% | 20.00% |
| ar | 100.00% | 86.67% | 53.33% | 86.67% | 26.67% |

### Per expected intent

| Intent | n | intent | domain | template |
| --- | --- | --- | --- | --- |
| audit | 6 | 100.00% | 83.33% | 83.33% |
| compare | 6 | 100.00% | 66.67% | 100.00% |
| decision | 3 | 100.00% | 33.33% | 100.00% |
| extract | 5 | 60.00% | 80.00% | 60.00% |
| procedure | 3 | 100.00% | 100.00% | 100.00% |
| risk | 3 | 100.00% | 100.00% | 100.00% |
| summarize | 10 | 90.00% | 70.00% | 100.00% |
| timeline | 3 | 100.00% | 0.00% | 100.00% |
| unknown (ambiguous) | 6 | 100.00% | 100.00% | 100.00% |

### Intent confusion pairs

| expected > actual | count |
| --- | --- |
| extract > unknown | 2 |
| summarize > unknown | 1 |

No intent is ever confused for a *different specific* intent: every miss collapses to `unknown`,
which then takes the baseline template. That is the fail-closed direction.

### Baseline fallback

| | cases | fell back |
| --- | --- | --- |
| ambiguous subjects (should all fall back) | 6 | 6 |
| clear subjects (should never fall back) | 39 | 3 |

`unwanted_fallback_rate = 7.69%` — cases `ar-sum-02`, `ar-ext-01`, `en-ext-02`.

### What these numbers say

- Language detection: 45/45 across all three scripts.
- Intent: 15/15 in French, 13/15 in MSA. The three failing clear cases score confidence 0.000,
  0.000 and 0.250, so the confidence gate catches them and the report takes the baseline template
  instead of inventing a specialised outline.
- **Domain is the weak axis, and MSA domain is weakest (53.33%).** `timeline` scores 0/3 on
  domain: "chronology of the production incident" is labelled `technical` by the reviewer and
  `general` by the classifier in all three languages. MSA domain cues (`legal`, `finance`, `hr`,
  `technical`) appear largely absent from the lexicons. Domain selects the *specialised* template,
  so a domain miss yields a more generic report, not a wrong one.
- `audit` template accuracy (83.33%) sits below its intent accuracy (100%): one audit case with
  the right intent and the wrong domain resolved to a different audit template.

## 7. Unmeasured — do not infer these

- **Any aggregate as a quality verdict.** A correct template is not a useful report. Section
  usefulness, prose quality and reviewer acceptance are measured nowhere yet.
- **Retrieval and citation quality.** Nothing here touches recall, precision, MRR/NDCG, citation
  accuracy or Faithfulness. This suite hands `select_structure` a fixed synthetic profile.
- **Degradation correctness** (`COMPARISON→FINDINGS`, `TIMELINE→CONTEXT`, `FIGURES` dropped) is
  pinned by tests, not scored here: `services/worker-agent/tests/test_pipeline_degradation.py`.
- **The three mandatory gates.** Inter-tenant leak, log leak and injection inertness are pytest
  suites under `services/worker-agent/tests/`. **End-to-end erasure is implemented nowhere**:
  there is no active store to erase from yet (no PostgreSQL, no object store, no Qdrant). That
  gate remains open and must not be reported as passing.
- **Label reliability.** One annotator (the suite author). No second annotator and no
  inter-annotator agreement, so the domain figures carry unquantified label noise.
- **Reproducibility pin.** The modules under test are uncommitted working-tree files, so there is
  no commit to pin them to. By the harness's own rule (`../README.md` §5) a result with a missing
  pin is not a recordable baseline: the figures above are a measurement, not a baseline. No
  baseline file is written until the code is committed.
- **Domain labels for MEDICAL and HR.** The registry deliberately has no MEDICAL template and no
  RECOMMENDATIONS in `audit.hr.v1`, so `domain_accuracy` on a medical subject says nothing about
  the resulting report: the fixtures' medical cases resolve through the fallback chain by design.
- **Throughput and memory on the VPS.** Not measured; this suite is far too small to say anything
  about capacity.
- **Human review.** Nothing above removes it. A good score is not a reason to skip a reviewer.

### Phase note

This is **P2** work and P0 is not measurably done: there is no API, no OCR worker and no store.
The feature is built and measured as a self-contained library with every dependency behind a
port. It does not run in production, and no figure here describes a deployed system.

## 8. Related

- [../README.md](../README.md) — the runner, gates, budgets and the reproducibility rule
- [../../README.md](../../README.md) — the four metric families and the roles table
- [../../datasets/](../../datasets/) — where a larger corpus and the PII probes will live
- `services/worker-agent/tests/` — the integration suite and the three gate suites
- `services/worker-agent/agents/structurer/` — the modules measured here
