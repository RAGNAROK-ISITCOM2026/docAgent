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
```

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
- [x] `unit-coverage.md`, with the floor explicitly unset and the reason written down.
- [ ] Record an OCR baseline — blocked: no OCR run has been scored.
- [ ] Record a RAG baseline — blocked: nothing retrieves yet.
- [ ] Record agent baselines — blocked: no trace store.
- [ ] Record `structure-selection` — blocked: the modules under test are uncommitted, so there is
      no commit to pin.
- [ ] Set the coverage floor — blocked: `pytest-cov` is not installed and no coverage figure has
      ever been produced.
- [ ] Regression thresholds, once there are baselines to regress from.

### Measured

| file | current baseline |
| --- | --- |
| all 15 metric files | `unmeasured` |
| `unit-coverage.md` | floor deliberately unset |

The only figures produced anywhere in `evaluation/` are: the `structure-selection` measurement of
2026-12-02 (recorded in `../harness/structure_selection/README.md` §6, not a baseline because the
code under test is uncommitted), and the three harness self-test runs of 2026-12-02 over
**fabricated** fixture files, recorded in each suite's README §4 as evidence of the harness's own
arithmetic. Neither category is a baseline, and neither appears as a value in this folder.

### Unmeasured — do not infer these

- **Any quality claim about DocAgent.** Fifteen files reading `unmeasured` is the accurate state
  of the project, not a gap in this folder.
- **That a gate is protecting anything.** `../harness/gates/` does not exist; nothing in CI reads
  these files except `scripts/test-unit.sh`, which currently reports a missing prerequisite.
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
