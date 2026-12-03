# baseline — agent-run-success-rate

| field | value |
| --- | --- |
| metric | `overall.success_rate` and `failure_rate`, per workflow and per document type |
| suite | `agent-quality` — `evaluation/harness/agent_quality/run.py` |
| unit | fraction of runs |
| direction | higher success is better |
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

No agent run trace has been recorded. `services/worker-agent/` holds uncommitted library code
with no runtime, no Tool Broker deployment and no trace store, so the suite has no input.

A number has not been invented to fill this table. `unmeasured` is the value, and the harness
emits the same literal rather than a default, so a gate reading this file cannot pass by accident.

## What this number must not be read as

Output quality, and never a score on a person. A successful run can produce a useless report. Every figure is an aggregate; the suite refuses an input record carrying a per-person identifier and suppresses any slice below `--min-population`.

## What would make it measurable

A trace store emitting one terminal record per run with a status drawn from the declared set, and enough runs per workflow to clear the publication threshold.
