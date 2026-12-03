# baseline — agent-retry-rate

| field | value |
| --- | --- |
| metric | `retry_rate`, `retries_per_run`, `max_retries_observed` |
| suite | `agent-quality` — `evaluation/harness/agent_quality/run.py` |
| unit | fraction of runs; mean retries per run; a count |
| direction | lower is better, but zero may mean retries are not recorded |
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

Resilience. A retry that succeeded still cost time and tokens, and a retry policy with no recorded bound is a budget hole. `retry_rate` and `retries_per_run` answer different questions and are both published.

## What would make it measurable

Traces that record every retry, plus the declared bound to compare against. A retry that is not recorded cannot be measured and must not be reported as zero.
