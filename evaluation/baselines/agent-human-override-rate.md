# baseline — agent-human-override-rate

| field | value |
| --- | --- |
| metric | `human_override_rate`, over runs that actually reached a reviewer |
| suite | `agent-quality` — `evaluation/harness/agent_quality/run.py` |
| unit | fraction of reviewed runs |
| direction | **no target** — see below |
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

A reviewer performance measure, a reason to remove review, or a per-person statistic. It is an aggregate over runs. A low override rate is not evidence that review can be skipped: human review arbitrates and no score removes it (`../README.md` §5). Runs still pending review are excluded from the denominator rather than counted as 'not overridden'.

## What would make it measurable

Review decisions recorded per run, plus enough reviewed runs to clear the minimum population threshold. The suite reports `unmeasured` below it, by design.
