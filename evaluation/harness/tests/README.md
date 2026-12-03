# harness/tests — The suite that proves the suites: arithmetic, refusals, and no leaked text

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 08A (privacy)
> Phase: P0. **175 tests, all passing in 0.20 s** — see §4.

## 1. Responsibility

An evaluation harness that is wrong is worse than no harness, because its numbers get believed.
This suite pins four things:

1. **Arithmetic** — every rate, mean, quantile and distance is checked against a hand-computed
   value, not against the implementation's own output.
2. **Refusals** — a dataset without provenance, a trace with a per-person identifier, an unknown
   status, a malformed line: each must fail loudly, and each has a test.
3. **`unmeasured`** — absent inputs, empty populations and thin slices must never produce a number.
4. **No free text in output** — a sentence planted in every input field, including fields the
   suites do not know about, must not appear anywhere in a result record.

**Owns**
- The test suite for `../common/`, `../ocr_quality/`, `../rag_quality/`, `../agent_quality/` and
  `../../datasets/validate_manifest.py`.
- `fixtures/` — the three **fabricated** run files used to exercise the suites end to end.

**Does not own**
- `../structure_selection/`, which is out of scope for this change and untouched.
- The three mandatory non-functional gates. Inter-tenant leak, log leak and injection inertness
  are **pytest suites under `services/worker-agent/tests/`**, not part of this harness. End-to-end
  erasure is implemented nowhere; see §5.

## 2. Planned structure

```
evaluation/harness/tests/
  README.md                        # this file
  conftest.py                      # sys.path, a valid manifest, the make_dataset builder
  test_records.py                  # 25 - loading, rates, quantiles, edit distance, normalisation
  test_privacy.py                  # 15 - the guard (11) and the canary tests (4)
  test_ocr_quality.py              # 22 - hand-checked CER/WER, confidence, needs_review, CLI
  test_rag_quality.py              # 23 - hand-computed MRR/NDCG, citations, abstention, CLI
  test_agent_quality.py            # 36 - outcomes, retries, broker, override, refusals, CLI
  test_dataset_contract.py         # 34 - the MANIFEST gate (19) and the schema check (12 + 3)
  test_constraints.py              # 20 - offline, dependency-free, deterministic, under budget
  fixtures/
    ocr_run_synthetic.jsonl        # 9 fabricated OCR pages with deliberate, known errors
    rag_run_synthetic.jsonl        # 8 fabricated retrieval runs
    agent_runs_synthetic.jsonl     # 12 fabricated agent traces
```

## 3. Interfaces & contracts

**How to run**

```
.venv/bin/python -m pytest evaluation/harness/tests -q
```

`evaluation/` carries **no `pyproject.toml` on purpose**: `scripts/test-unit.sh` discovers Python
packages by their `pyproject.toml` and applies a coverage floor per package, so adding one here
would silently change what that gate covers and what it demands. This suite is therefore run
directly, and `conftest.py` puts `evaluation/harness` and `evaluation/datasets` on `sys.path`.

**Inbound**
- The four suites under test, imported as modules.
- `../../datasets/harness-selftest-v1/` — the shipped synthetic dataset.
- `fixtures/` — fabricated run files.

**Outbound**
- A pass/fail verdict and a test count. Nothing else; the suite writes only into `tmp_path`.

**`conftest.py` contract**

| symbol | purpose |
| --- | --- |
| `HARNESS_ROOT`, `EVALUATION_ROOT`, `REPO_ROOT`, `FIXTURES`, `SELFTEST_DATASET` | paths |
| `VALID_MANIFEST` | a minimal valid, fully synthetic manifest; tests mutate a copy to build refusal cases |
| `make_dataset(...)` | builds a dataset directory in `tmp_path` with a manifest and optional OCR/RAG label files |
| `write_jsonl(path, rows)` | writes a JSONL file |

**Events** — none.

## 4. Implementation plan

- [x] Arithmetic pinned against hand-computed values in every suite.
- [x] `unmeasured` asserted for: no arguments, absent file, empty file, unpaired records, missing
      labels, and every thin slice under `--min-population`.
- [x] Refusals asserted: absent/invalid `MANIFEST.json`, each missing provenance field,
      `origin: client`, unknown origin, real material without a written instruction,
      `personal_data_present: true`, `user_id` and five other per-person fields, four content
      fields, unknown status, malformed tool call, malformed JSONL line.
- [x] CLI contract asserted per suite: `--json` parses, `--help` exits 0, exit 2 on absent inputs,
      exit 3 on invalid input, exit 1 on a breached gate, and exit 1 when the gated rate is
      `unmeasured`.
- [x] Constraint tests: no forbidden import in any suite source file, interpreter is 3.12,
      byte-identical records across runs, `config_hash` moves with the sample set, all three
      suites under 1 s.
- [ ] A mutation check that the arithmetic tests actually fail when the metrics are perturbed.
- [ ] Coverage measurement — blocked on `pytest-cov` (see `../../baselines/unit-coverage.md`).

### Measured

```
$ .venv/bin/python -m pytest evaluation/harness/tests -q
175 passed in 0.20s
```

Date 2026-12-03 · CPython 3.12.15 · pytest 9.2.0 · working tree, uncommitted.

| file | tests |
| --- | --- |
| `test_records.py` | 25 |
| `test_privacy.py` | 15 |
| `test_ocr_quality.py` | 22 |
| `test_rag_quality.py` | 23 |
| `test_agent_quality.py` | 36 |
| `test_dataset_contract.py` | 34 |
| `test_constraints.py` | 20 |
| **total** | **175** |

### Unmeasured — do not infer these

- **Coverage.** `pytest-cov` is not installed, so no coverage figure exists for this suite or any
  other. 175 passing tests is a count, not a coverage claim.
- **Test quality.** No mutation testing. A test can pass against a wrong implementation it was
  written from; the arithmetic tests mitigate this by using values computed by hand, but that is
  an argument, not a measurement.
- **The three mandatory gates.** Nothing here runs them. See §5.
- **Anything about OCR, retrieval or agent quality.** The fixtures are fabricated.

## 5. Rules & constraints

- **Fixtures are fabricated and say so, in the file.** Each fixture's first line states that it is
  hand-authored, that its errors are deliberate, and that it is not the output of any engine. No
  figure derived from them is a baseline.
- **No client material.** Every byte under `fixtures/` and in `harness-selftest-v1` is invented.
  Names, amounts and dates are made up; the dataset's `MANIFEST.json` records this and the
  privacy review that confirms it.
- **The canary tests are the real privacy guarantee.** `TestNoHarnessOutputFieldCanHoldDocumentText`
  plants a French sentence in `reference_text`, in an annotator `notes` field, in a prediction's
  `raw_engine_output`, in a label's `rationale`, in a run's `answer`, in a trace's `error_message`
  and in a tool call's `args` — then asserts the token appears nowhere in the serialised record.
  A fourth test asserts that prose in a *label* field (`document_type`) **fails the run** rather
  than being published.
- **Offline and dependency-free, enforced by test.** `test_constraints.py` parses every suite
  source file and fails on an import of `socket`, `urllib`, `requests`, `httpx`, `yaml`, `numpy`,
  `pydantic`, `ragas`, a provider SDK or a database driver.
- **The three mandatory release gates are elsewhere and two of them are not satisfied.**
  Inter-tenant leak and log leak live in `services/worker-agent/tests/`. **End-to-end erasure is
  implemented nowhere**: there is no active store to erase from yet. That gate is open and must
  not be reported as passing.
- Budget: the whole suite runs in 0.2 s with no network and no provider cost.

## 6. Definition of Done

- [x] Input/output contract of every suite covered by a test.
- [x] Unit, integration, security (refusal) and edge-case tests present.
- [x] Output asserted free of personal data, document text, prompts and questions.
- [x] Budget asserted in a test, not just documented.
- [x] Acceptance evidence recorded above with the exact command and counts.
- [x] Operator documentation: the run command in §3; rollback is `git checkout` of this directory.
- [x] No new store; the suite writes only into `tmp_path`.
- [ ] Coverage floor — deliberately unset, see `../../baselines/unit-coverage.md`.
- [ ] End-to-end erasure gate — open, and owned outside this folder.

## 7. Related

- [../README.md](../README.md) — the runner, gates, budgets, reproducibility rule
- [../common/README.md](../common/README.md) — the helpers under test
- [../../baselines/README.md](../../baselines/README.md) — why every system baseline is `unmeasured`
- [../../datasets/README.md](../../datasets/README.md) — the dataset contract and MANIFEST schema
- `services/worker-agent/tests/` — the inter-tenant, log-leak and injection-inertness gates
