# baseline — structure-selection

| field | value |
| --- | --- |
| metric | `overall.intent_accuracy` (plus language, domain, template and fallback rates) |
| suite | `structure-selection` — `evaluation/harness/structure_selection/run.py` |
| unit | fractions |
| direction | higher is better for accuracy; `unwanted_fallback_rate` lower is better |
| **current baseline** | **`unmeasured`** |
| regression threshold | `unmeasured` — there is no baseline, so there is no threshold |
| measurement date | — |
| dataset id + version | — |
| model + model version | — |
| prompt version | `n-a` |
| config hash | — |
| interpreter | — |
| recorded by | — |

## Why `unmeasured`

The suite **has** been run and produced figures (see
`../harness/structure_selection/README.md` §6, measured 2026-12-02, `config_hash 4cae6cc38f81f0fc`,
CPython 3.12.15). Those figures are a measurement, not a baseline: the modules under test are
uncommitted working-tree files, so there is no commit to pin them to, and a result with a missing
pin is not recordable (`../harness/README.md` §5). That suite's own README states the same and
this file does not contradict it.

A number has not been invented to fill this table. `unmeasured` is the value, and the harness
emits the same literal rather than a default, so a gate reading this file cannot pass by accident.

## What this number must not be read as

Report quality. A correct template is not a useful report; section usefulness and reviewer acceptance are measured nowhere. Domain accuracy carries unquantified label noise — one annotator, no agreement figure.

## What would make it measurable

Commit the modules under `services/worker-agent/agents/structurer/`, re-run the suite against that commit, and record the figures here with the commit, the config hash and the interpreter. A second annotator on the labels before any threshold is set.
