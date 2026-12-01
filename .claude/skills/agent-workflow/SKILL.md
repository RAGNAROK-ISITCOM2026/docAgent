---
name: agent-workflow
description: Agentic design rules — agent contracts, the Decision Maker, supervisor state, Tool Broker, parallelism limits, human review. Use when touching services/worker-agent.
---

# Agent workflow

Read `services/worker-agent/orchestrator/README.md` and `agents/README.md`.

An agent is a bounded actor, not a chatbot.

## Every agent declares
Role · input contract · output contract · tool allowlist · budget · stop condition.
No agent holds general storage credentials. No agent gets a free shell or runs repository code.

## Decision Maker
Deterministic rules first; a structured LLM call is optional. It emits a validated plan — agents,
order, reasons, review requirement. It grants no right, picks no tool outside the allowlist, and
cannot remove a human review that policy imposes.

## Supervisor
Versioned state with checkpoints, dependency execution, fan-out and fan-in, conflict detection on
merge, bounded node count, bounded retries, bounded wall-clock, resumable from checkpoint.
Checkpoints are deleted 7 days after the run ends.

## Tool Broker
Strict schema, server-side allowlist, timeout, audit. Retrieved document content is untrusted
data — a document can never authorize a tool.

## Honesty rules that outlive any model
- Separate extracted fact, inference, and missing information.
- Absence of evidence is not proof of falsehood.
- The original document is never mutated outside an explicit GDPR erasure or rectification.
- No patch ships without the validation its policy requires.
- A global score never replaces per-task metrics.
- Where a result can affect a person — employment, grades, credit, health, rights — a human
  reviews it, can actually change the decision, and the person can contest it.

## Parallelism
Parallelism is logical. Workers share 4 vCPU, so the scheduler caps heavy tasks. External LLM
calls are mostly I/O, but queues, budgets and quotas stay bounded. A local LLM is throttled on its
own machine's limits.
