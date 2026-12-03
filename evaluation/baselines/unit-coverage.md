# baseline — unit-coverage

The Python unit-test coverage floor read by `scripts/test-unit.sh`.

| field | value |
| --- | --- |
| metric | line coverage, per Python package, as reported by `pytest-cov` |
| gate | `scripts/test-unit.sh` (key `unit-coverage-min`, read from this file) |
| unit | percent |
| direction | higher is better |
| **current baseline** | **`unmeasured`** |
| **declared floor** | **deliberately not set — see below** |
| measurement date | — |
| recorded by | — |

## The floor is deliberately unset

There is no `unit-coverage-min:` line in this file, and that is the intended state, not an
oversight.

A coverage floor is only meaningful once coverage has actually been measured across the packages
the gate covers. It has not been: `pytest-cov` is not installed in `.venv`, `scripts/test-unit.sh`
therefore reports `coverage-plugin` as a missing prerequisite and exits 2 before it ever reaches
this file, and no coverage figure for `services/shared`, `services/worker-agent` or
`services/worker-ocr` has been produced and recorded anywhere in this repository.

Writing a number here would mean inventing a threshold — picking 80 because it is a common number,
in the one place nobody re-reads — and from then on the gate would be enforcing a figure with no
measurement behind it. The script's own help says the floor is never defaulted; this file keeps
that promise from the other side.

**The consequence is intended:** with no floor declared, `scripts/test-unit.sh` exits **2**
(missing prerequisite), not 0. A gate that cannot run must not report success. CI stays red on
this check until the prerequisite is met. Do not paper over it with `--coverage-min`, with
`DOCAGENT_UNIT_COVERAGE_MIN`, or by adding a guessed line here.

## How to set it, once

1. Install the coverage plugin in the project venv (`uv add --dev pytest-cov`).
2. Run `scripts/test-unit.sh --coverage-min 0 --json` and record the measured percentage per
   package, with the date, the commit and the interpreter version.
3. Set the floor at or just below the **lowest** measured package figure, so the gate protects
   against regression rather than demanding work nobody has scheduled.
4. Add the key as a single line of this file, in the form `# unit-coverage-min: <N>` without the
   leading `#`, and record in this section what was measured and when.
5. Raising it later is a reviewed change with the new measurement written down beside it.

## Scope note

This floor covers the Python packages under `services/`. The evaluation harness itself is not one
of them: `evaluation/` carries no `pyproject.toml`, deliberately, so adding these suites does not
silently change what `scripts/test-unit.sh` discovers. The harness suite is run directly —
`.venv/bin/python -m pytest evaluation/harness/tests` — and its count is recorded in
`../harness/README.md`.
