# evaluation/baselines — One file per metric, each holding a measured value or the word `unmeasured`

> Deployment unit: n-a (developer and CI asset)
> Spec sections: 13 (metrics, baselines, regression gates)
> Phase: P0-P3. **Every system baseline currently reads `unmeasured`** — see §4.

## 1. Responsibility

A baseline is the number a release is compared against. This folder holds exactly one file per
metric, and each file holds either a value that was actually produced on this project, or the
literal `unmeasured`.

There is no third option. A plausible-looking number with no measurement behind it is worse than
no number: it turns a regression gate into a ritual, and the first person to trip it will raise
the threshold rather than investigate.

**Owns**
- One file per metric: the current baseline, its regression threshold, the date, the dataset id
  and version, the model and model version, the prompt version, the config hash and the
  interpreter.
- The record of **why** a metric is unmeasured and what would make it measurable.
- `unit-coverage.md`, read by `scripts/test-unit.sh` as the unit-test coverage floor.

**Does not own**
- Metric definitions and the reporting rule — `../README.md`, `../metrics/`.
- Measurement — `../harness/`.
- The pass/fail decision — `../harness/gates/`, which does not exist yet.

## 2. Planned structure

```
evaluation/baselines/
  README.md                            # this file
  ocr-cer.md                           # OCR family
  ocr-wer.md
  ocr-page-confidence.md
  ocr-needs-review-rate.md
  rag-retrieval-hit-rate.md            # RAG family
  rag-mrr.md
  rag-ndcg.md
  rag-citation-accuracy.md
  rag-insufficient-evidence-rate.md
  agent-run-success-rate.md            # Agentic family
  agent-retry-rate.md
  agent-timeout-rate.md
  agent-tool-call-rejection-rate.md
  agent-human-override-rate.md
  structure-selection.md               # the one suite that has produced figures
  unit-coverage.md                     # read by scripts/test-unit.sh
  gate-inter-tenant.md                 # the three non-functional release gates
  gate-log-leak.md
  gate-erasure-e2e.md
```

The three `gate-*.md` files record a **verdict**, not a number, and they carry one extra value the
metric files do not need: `unverified by execution`. That is deliberately distinct from both
"passes" and "fails" — a gate that could not run has told you nothing, and the three states must
never collapse into two.

Still to come, one file each when the metric exists: critical-field exact match, table structure,
schema validity, task completion, latency, token usage, provider errors, fallback rate, cost per
task, goal accuracy, tool-call accuracy, route accuracy, Faithfulness, context precision/recall.

## 3. Interfaces & contracts

**Inbound**
- Result records from `../harness/`, which carry the dataset id and version, the config hash and
  the interpreter — the fields a baseline must quote to be reproducible.

**Outbound**
- `unit-coverage.md` → `scripts/test-unit.sh`, which reads a line of the form
  `unit-coverage-min: <N>`. **No such line exists today, deliberately**, so that gate reports a
  missing prerequisite instead of enforcing an invented floor.
- Every other file → human review today, and `../harness/gates/` once it exists.

**Events** — none. A baseline changes only through a reviewed change.

### Required fields in a baseline file

| field | rule |
| --- | --- |
| metric | the exact field name in the suite's result record |
| suite | the suite id and the path that produces it |
| unit, direction | so a reader knows which way is better |
| current baseline | a measured value, or `unmeasured` |
| regression threshold | never set without a baseline |
| measurement date | the date the figure was produced |
| dataset id + version | immutable; a new version is a new baseline |
| model + model version | pinned strings; `n-a` for non-model suites |
| prompt version | pinned, or `n-a` |
| config hash | from the result record |
| interpreter | a score from another interpreter is not comparable |
| recorded by | the role that produced and reviewed it |

Each file also carries two prose sections that are not optional: **what the number must not be
read as**, and **what would make it measurable**.

## 4. Implementation plan

- [x] One file per metric for the OCR, RAG and agentic families built in this change.
- [x] `structure-selection.md`, recording that figures exist but are not a baseline.
- [x] `unit-coverage.md` — **floor now DECLARED at 91**, measured per package 2026-12-03, with
      the provenance and the `--cov=.` caveat written down. `scripts/test-unit.sh` exits 0.
- [ ] Record an OCR baseline — blocked: no OCR run has been scored. Also blocked upstream: this
      host has no `fra` or `ara` Tesseract language pack and no OCRia-nano-1 artefact.
- [ ] Record a RAG baseline — blocked: nothing retrieves yet.
- [ ] Record agent baselines — blocked: no trace store.
- [x] Record `structure-selection` — **recorded 2026-12-03**. The previous blocker ("the modules
      under test are uncommitted") was checked and is false: all seven files on the suite's import
      path are committed and unmodified at `e6a6203`.
- [x] Record the three non-functional gates — recorded as verdicts, and two of the three are
      `unverified by execution`. See the three `gate-*.md` files.
- [ ] Regression thresholds, once there are baselines to regress from. `structure-selection` has
      a baseline and still has **no threshold**, on purpose: its domain labels have one annotator
      and no agreement figure, and n = 3 for some intents.

### Measured

| file | current baseline |
| --- | --- |
| all 14 OCR / RAG / agent metric files | `unmeasured` |
| `structure-selection.md` | **`intent_accuracy = 0.9333`** (n = 45), config `4cae6cc38f81f0fc`, commit `e6a6203` |
| `unit-coverage.md` | **floor 91**, lowest package `db` at 91.99% |
| `gate-log-leak.md` | matcher verified (6 canary classes); **platform unverified by execution** |
| `gate-inter-tenant.md` | **unverified by execution** — 0 of 44 attacks attempted |
| `gate-erasure-e2e.md` | **unverified by execution** — 0 of 15 stores proven |

Measured on 2026-12-03 by teammate H: the `structure-selection` figures (re-run against the
current code, reproducing `../harness/structure_selection/README.md` §6 to the digit on a
different interpreter), the per-package coverage table, and the three gate verdicts.

The 14 remaining `unmeasured` values are the accurate state of the project. The three harness
self-test runs recorded in each suite's README §4 describe **fabricated** fixture files and are
evidence of the harness's own arithmetic, not of DocAgent — they are not baselines and do not
appear as a value here.

### Unmeasured — do not infer these

- **Any quality claim about DocAgent.** Fifteen files reading `unmeasured` is the accurate state
  of the project, not a gap in this folder.
- **That a gate is protecting anything.** `../harness/gates/` does not exist. `scripts/test-unit.sh`
  is the ONLY consumer of this folder, and it now reads a declared floor and passes. No CI job
  reads any other file here, so a regression in `structure-selection` would be noticed by a human
  or not at all.
- **That the two `unverified by execution` gates are close to passing.** Both are blocked by a
  defect in the gate scripts themselves (they look for `packages/contracts/openapi.yaml`; the
  document is at `packages/contracts/openapi/api-v1.yaml`), so neither can return 0 even against a
  complete environment. The inter-tenant gate's contract drift guard has therefore never run.
- **That the coverage floor is a statement about shipped code.** It is a floor on
  `pytest --cov=.`, which includes the test files. Source-scoped, the weakest package is
  `services/worker-ocr` at 88%. See `unit-coverage.md`.
- **That the harness self-test figures are performance numbers.** They describe hand-written
  fixture files.

## 5. Rules & constraints

- **Record no number you did not produce.** Not a vendor benchmark, not a figure from a paper,
  not a value from another project, not a round number that "feels about right". A vendor
  benchmark is never evidence of throughput on this VPS.
- **`unmeasured` is a legitimate, final answer** until a measurement exists. The harness emits the
  same literal, so a gate reading it cannot pass by accident.
- **No threshold without a baseline.** A threshold is a comparison; with nothing to compare to it
  is a guess with authority.
- **A result with a missing pin is not a baseline.** Model version, prompt version, dataset
  version, config hash and interpreter must all be recorded, per `../harness/README.md` §5. The
  `structure-selection` case is the worked example: real figures, no commit to pin them to, so the
  baseline stays `unmeasured`.
- **One file per metric, never a composite.** A single aggregate would let one metric's
  improvement mask another's regression — the failure mode this whole folder exists to prevent.
- **Per document type and per language, not one global number.** Where a metric has a breakdown
  axis, the baseline is recorded per slice; FR, MSA and bilingual degrade for different reasons.
- **Raising a baseline is a reviewed change** with the new measurement and the reason recorded in
  the file, in the same change.
- **Aggregates only.** No baseline describes a person. Agentic metrics carry a minimum population
  threshold before publication.

## 6. Definition of Done

- [x] One file per metric, with every required field present.
- [x] Every value is either measured on this project or the literal `unmeasured`.
- [x] Each file states what its number must not be read as.
- [x] Each file states what would make it measurable.
- [x] `unit-coverage.md` explains why the floor is unset and what the consequence is.
- [x] No invented number anywhere in this folder.
- [ ] Regression thresholds recorded — blocked on baselines existing.
- [ ] CI gate reading these files — blocked on `../harness/gates/`.

## 7. Related

- [../README.md](../README.md) — the four metric families, the roles table, the reporting rule
- [../harness/README.md](../harness/README.md) — the reproducibility rule these files enforce
- [../harness/ocr_quality/](../harness/ocr_quality/) ·
  [../harness/rag_quality/](../harness/rag_quality/) ·
  [../harness/agent_quality/](../harness/agent_quality/) — the suites that would fill these in
- [../harness/structure_selection/README.md](../harness/structure_selection/README.md) — figures
  that exist but are not a baseline, and why
- `scripts/test-unit.sh` — the one consumer of this folder today
