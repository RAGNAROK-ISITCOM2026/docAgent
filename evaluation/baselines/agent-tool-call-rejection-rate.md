# baseline — agent-tool-call-rejection-rate

| field | value |
| --- | --- |
| metric | `tool_call_rejection_rate` (over calls, not runs) and `tool_rejection_reasons` |
| suite | `agent-quality` — `evaluation/harness/agent_quality/run.py` |
| unit | fraction of tool calls; counts per reason |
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

A defect rate to be minimised. A call rejected because it was outside the allowlist is the Tool Broker working, and driving this number to zero by widening the allowlist would be a security regression dressed as an improvement. The rate is therefore always published broken down by reason, and a baseline will be set per reason or not at all.

## What would make it measurable

Traces carrying one record per tool call with a verdict and, when rejected, a reason code. Rejections caused by a document attempting to authorise a tool belong to the injection-inertness gate, not to this rate.
