# baseline — agent-timeout-rate

| field | value |
| --- | --- |
| metric | `timeout_rate`, with `duration_ms` p50/p95/p99 |
| suite | `agent-quality` — `evaluation/harness/agent_quality/run.py` |
| unit | fraction of runs; milliseconds |
| direction | lower is better |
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

A capacity figure for the VPS. These are run outcomes, not throughput; peak RSS and pages per minute belong to the capacity model, measured on the target host.

## What would make it measurable

Traces carrying `timed_out` and `duration_ms`, measured on the 8 GB / 4 vCPU target rather than a developer machine, with the declared per-run wall-clock budget recorded next to the baseline.
