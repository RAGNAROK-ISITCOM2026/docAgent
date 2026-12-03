# baseline — unit-coverage

The Python unit-test coverage floor read by `scripts/test-unit.sh`.

unit-coverage-min: 91

| field | value |
| --- | --- |
| metric | line coverage, per Python package, as reported by `pytest-cov` |
| gate | `scripts/test-unit.sh` (key `unit-coverage-min`, read from this file) |
| unit | percent |
| direction | higher is better |
| **current baseline** | **91.99% — the lowest measured package (`db`)** |
| **declared floor** | **91** |
| measurement date | 2026-12-03 |
| recorded by | teammate H (wave 2) |

## Provenance of the floor

The floor was previously unset, and the reason recorded here was that `pytest-cov` was not
installed. **That reason is gone**: the project venv now carries pytest-cov 7.1.0 and
coverage 7.18.0, the gate reaches this file, and coverage has been measured for every package.

Measured by the gate itself, so the numbers are the ones it will compare against:

```
cd /home/abdelkarim/Desktop/docAgent
bash scripts/test-unit.sh --coverage-min 0 --json
```

| package | line coverage | tests |
| --- | --- | --- |
| `services/shared` | 99.67% | 281 |
| `packages/contracts` | 99.40% | 360 |
| `services/worker-agent` | 97.41% | 2102 |
| `services/api` | 94.91% | 993 (988 passed, 5 declared defects as strict xfail) |
| **`db`** | **91.99%** | **54** |
| `services/worker-ocr` | 92.94% | 406 |

4196 tests collected, 0 failed, 0 errors.

| fact | value |
| --- | --- |
| date | 2026-12-03 |
| commit | `e6a6203` |
| working tree | **dirty** — wave 1 and wave 2 are uncommitted; see the caveat below |
| interpreter | CPython 3.13.16 (`.venv/bin/python`) |
| pytest | 9.2.0 |
| pytest-cov / coverage | 7.1.0 / 7.18.0 |
| host | single Linux VPS target profile, 8 GB / 4 vCPU / 0 GPU |

**91, and not a rounder number.** The floor is enforced **per package**, so the lowest package
sets it: `db` at 91.99%, floored to the integer below. Verified in both directions rather than
assumed:

- `scripts/test-unit.sh --coverage-min 91` → **exit 0**, "every suite passed and met the 91%
  coverage floor".
- `scripts/test-unit.sh --coverage-min 92` → **exit 1**, `FAIL coverage[db]: 91.99% is below the
  92% floor`.

So the gate passes honestly and it genuinely bites. A floor nothing can fail is not a gate.

### Why not the numbers recorded in the wave-1 handoff

Teammate G measured and proposed `86`, from `services/api` at 86.13%. That measurement was
correct when taken and is now stale: `services/api` has since gained the transport suite (182
tests) and is at 94.91%, and the lowest package is `db`, which was never the binding constraint
in G's table. Declaring 86 today would set a floor five points below the weakest package — a
number that could never go red, which is the failure mode this file was created to avoid.

## Caveat an auditor must read: what `--cov=.` includes

`scripts/test-unit.sh:370` runs `pytest --cov=.` — the **whole package directory, including the
test files themselves**. Test modules are naturally near 100% covered, so every figure in the
table above is higher than the coverage of the shipped code, and the gap is proportional to how
much test code a package carries.

Measured the same day, same commit, with coverage scoped to the source package only:

| package | gate figure (`--cov=.`) | source only | source scope |
| --- | --- | --- | --- |
| `services/shared` | 99.67% | 99% | `docagent_shared` |
| `services/worker-agent` | 97.41% | 97% | `agents`, `export`, `orchestrator`, `rag` |
| `services/api` | 94.91% | **91%** | `app` |
| `db` | 91.99% | 92% | package root |
| `services/worker-ocr` | 92.94% | **88%** | `worker_ocr` |
| `packages/contracts` | 99.40% | not meaningful | its tests validate the JSON Schemas **as data**; the generated Python models are not imported by them, so a source-scoped run reports 0% and measures nothing |

So the honest statement is: **the declared floor of 91 is a floor on the gate's own metric, which
is not application coverage.** On application code the weakest package is `services/worker-ocr` at
88%. The floor is still a real regression gate — it compares like with like over time — but it must
not be quoted as "91% of the shipped code is covered".

Changing `--cov=.` to a per-package source scope is a change to `scripts/`, which teammate G owns,
and it would move every number in the first table. Recorded here rather than done unilaterally,
because silently redefining the metric under a declared floor is worse than a metric with a
documented caveat.

## 2026-12-03, later the same day: a SKIPPED suite moved the gate's metric by 4.75 points

Recorded by W7 (wave 2) when the first integration suite landed in
`services/api/tests/integration/`. **The floor was not changed. The gate is red and the number
below is why.**

The new suite does not substitute the database: with no DSN configured it skips, with an explicit
reason per test. `scripts/test-unit.sh` runs no database, so in the gate it always skips — and
`--cov=.` counts its own ~1,100 lines as uncovered source.

Measured on the same working tree, `services/api`, the only variable being whether the
integration directory is collected:

| what was measured | gate metric (`--cov=.`) | source only (`app/`) |
| --- | --- | --- |
| with `tests/integration` (14 tests skipping) | **90.16%** | **89%** |
| `--ignore=tests/integration` | **94%** | **89%** |

```
cd services/api
../../.venv/bin/python -m pytest -q --cov=. --cov-report=                  # 90
../../.venv/bin/python -m pytest -q --ignore=tests/integration --cov=.     # 94
../../.venv/bin/python -m coverage report --include='app/*' --format=total # 89, both times
```

Three things follow, and the third is the one that matters:

1. **Shipped-code coverage did not move.** Source-scoped `app/` is 89% with and without the new
   suite. Adding tests cannot lower the coverage of the code under test, and it did not.
2. **`services/api` source coverage is 89%, not the 91% recorded above.** That figure is stale by
   two points — not because of this suite, but because other wave-2 work added application code
   the same day. On source scope the weakest package is still `services/worker-ocr` at 88%.
3. **`scripts/test-unit.sh` now exits 1**, reporting `coverage[services/api]: 90.16% is below the
   91% floor`. The floor is doing exactly what a floor should do — it noticed a 4.75-point drop —
   but it noticed a drop that **did not happen to any shipped code**. This is the caveat in the
   section above becoming load-bearing rather than theoretical.

**Not done, deliberately:** lowering the floor. The measurement that would justify 90 is a
measurement of test files, and moving a gate to accommodate a metric artefact is how floors stop
meaning anything. The two honest resolutions both live outside `services/api/tests/**`:

* **Preferred, one line:** scope the gate to source — `--cov=app` for `services/api`, or
  per-package `[tool.coverage.run] omit = ["tests/*"]`. That is `scripts/test-unit.sh:370` plus
  the package `pyproject.toml` files. It also makes the floor mean what everyone already reads it
  as meaning, and it would set the real floor from `worker-ocr` at 88.
* **Available but worse:** add `-m "not integration"` to the unit gate. It keeps the metric stable
  but hides from the unit report that an integration suite exists and was not run.

**Rejected outright:** making the suite skip *collection* when no database is configured. It would
restore 94% and it is precisely the quiet-pass failure mode the suite was built to prevent — an
integration gate that disappears when its dependency is absent reports success over nothing. The
visible skips, with their reasons, are the deliverable.

Requested from the owner of `scripts/` in `handoff.md` as **W7-5**. Until it lands, the gate's red
is a true statement about the gate's metric and a false statement about the code.

## How the floor was set, and how to raise it

The procedure this file prescribes, followed in order:

1. `pytest-cov` installed in the project venv — done (7.1.0).
2. `scripts/test-unit.sh --coverage-min 0 --json`, per-package figures recorded above with the
   date, the commit and the interpreter version.
3. Floor set at the integer **at or just below the lowest** measured package (91.99 → 91), so the
   gate protects against regression rather than demanding work nobody has scheduled.
4. The key is declared as the single line `unit-coverage-min: 91` near the top of this file.
5. Raising it is a reviewed change with the new measurement written down beside it. **Ratchet up,
   never down.** The next rung is 92, available as soon as `db` moves off 91.99.

## Scope note

This floor covers the Python packages holding a `pyproject.toml`: `db`, `packages/contracts`,
`services/api`, `services/shared`, `services/worker-agent`, `services/worker-ocr`. The evaluation
harness is deliberately not one of them — `evaluation/` carries no `pyproject.toml`, so adding
suites there does not silently change what `scripts/test-unit.sh` discovers. The harness suite is
run directly (`.venv/bin/python -m pytest evaluation/harness/tests`) and its count is recorded in
`../harness/README.md`.

## Reproducing this measurement

```
cd /home/abdelkarim/Desktop/docAgent
bash scripts/test-unit.sh --coverage-min 0 --json     # the per-package table
bash scripts/test-unit.sh                             # the gate, now exit 0 at the declared floor
```

The tree was **not clean** at measurement time: wave 1 and wave 2 are uncommitted working-tree
changes on top of `e6a6203`. The figures are therefore reproducible only against that working
tree, not against the commit alone. This is recorded rather than smoothed over — it is the same
objection that kept `structure-selection.md` from recording a result, and the right response is to
state the condition, not to omit the number.
