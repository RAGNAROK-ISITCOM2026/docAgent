# worker-agent — agentic execution plane: orchestration, agents, RAG, export

> Deployment unit: worker-agent
> Spec sections: 02A (services 7, 8, 9, 11, 12), 06, 07, 11, 14
> Phase: P1 (RAG in P2, GitHub docs in P3)

## 1. Responsibility

worker-agent is the asynchronous intelligence plane. It consumes run commands from RabbitMQ,
executes the LangGraph graph, dispatches bounded agents, retrieves evidence, and produces
versioned exports. It is deliberately separate from worker-ocr so that an OCR CPU spike cannot
starve agent runs and so that the two have different tool allowlists, limits and network egress
rules.

This README is the index for the four shipped subgraphs plus one optional extension:

| Folder | Role | Phase |
| --- | --- | --- |
| `orchestrator/` | LangGraph Supervisor + Decision Maker | P1 |
| `agents/` | the bounded agent runtime and its contracts | P1 |
| `rag/` | indexing, retrieval, Evidence Pack | P2 |
| `export/` | PDF/DOCX/JSON/CSV generation, manifest, signed links | P1 |
| `github_docs/` | optional documentation subgraph, disabled by default | P3 |

**Owns**
- Run lifecycle: accept command, build state, execute plan, emit events, close run.
- Bounded concurrency and the heavy-task scheduler that protects the shared 4 vCPU.
- Per-run budget, wall-clock and retry accounting; cancellation and human interrupts.
- Tool Broker enforcement for every agent tool call.
- Checkpoint storage and its 7-day retention after run end.

**Does not own**
- Authentication, ACL decisions, quotas, job creation — `../api/app/policy/`.
- Provider keys, model registry, provider activation — `../api/app/llm/`.
- Raw file validation, OCR, Document IR — `../worker-ocr/`.
- Erasure, rectification, limitation execution — `../api/app/privacy/`.
- WebSocket fan-out to browsers — `../api/app/realtime/`.

## 2. Planned structure

```
worker-agent/
  consumer.py              # RabbitMQ consumer for run commands, ack/nack, DLQ
  runner.py                # run bootstrap: state init, budget, deadline, teardown
  scheduler/
    slots.py               # named slots: cpu_heavy, llm_io, retrieval, export
    limits.py              # per-run and per-tenant concurrency caps
    backpressure.py        # refuse/defer when queue depth or RAM margin is breached
  budget/
    accounting.py          # token, cost, wall-clock and node-count counters
    guards.py              # hard stop when a budget is exhausted, typed failure
  broker/
    registry.py            # tool allowlist per agent role
    invoker.py             # strict schema in/out, timeout, audit record
  state/
    store.py               # checkpoint persistence (PostgreSQL), versioned state
    retention.py           # purge checkpoints 7 days after run end
  orchestrator/            # see orchestrator/README.md
  agents/                  # see agents/README.md
  rag/                     # see rag/README.md
  export/                  # see export/README.md
  github_docs/             # see github_docs/README.md (disabled by default)
  observability/
    events.py              # AG-UI event emission, ids only
    metrics.py             # route accuracy, retries, abandon rate, cost per run
  tests/
    test_lifecycle.py      # nine steps, ordering, cancellation
    test_concurrency.py    # heavy-task cap respected under load
    test_budget.py         # budget exhaustion fails the run cleanly
    test_broker.py         # tool outside the allowlist is refused
```

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ `agent.runs` — `{tenant_id, user_id, document_id, version_id, intent,
  run_id, job_id, correlation_id, budget, policy_snapshot}`. References only.
- RabbitMQ `agent.commands` — `approve`, `reject`, `cancel`, `resume` for a live run.
- Internal REST read of the Document IR object ref and the document's sensitivity level.

**Outbound**
- LLM calls exclusively through the LLM Adapter in the `api` unit; never a direct provider SDK.
- Qdrant (optional) for retrieval, VersityGW for snapshots and export artefacts.
- PostgreSQL for run state, checkpoints, findings, approvals and audit rows.

**Events**
- `agent.events`: `run.started`, `step.started`, `step.completed`, `conflict.detected`,
  `approval.required`, `run.paused`, `run.failed`, `run.completed`. Each carries
  `run_id/job_id/correlation_id` and never a prompt, excerpt or model response.

## 4. Implementation plan

### P1
- [ ] Implement the run consumer with idempotency on `run_id` and bounded retry.
- [ ] Implement the nine-step lifecycle (section 3 of `orchestrator/README.md`) end to end.
- [ ] Implement the slot scheduler with a hard cap on `cpu_heavy` concurrent tasks.
- [ ] Implement per-run budget: max nodes, max retries, max wall-clock, max tokens, max cost.
- [ ] Implement the Tool Broker with per-role allowlists, strict schemas, timeouts and audit.
- [ ] Implement checkpoint write/read and resume from the last completed node.
- [ ] Implement the 7-day checkpoint purge job with failure alerting.
- [ ] Run non-root with tmpfs scratch, CPU/RAM/PID limits, egress limited to the API, queue,
      storage and the activated provider endpoint.
- [ ] Emit AG-UI events and agent metrics; aggregate only, never per person.

### P2
- [ ] Wire `rag/` retrieval into the graph behind the ACL pre-filter and post-check.

### P3
- [ ] Enable `github_docs/` as a separate isolated worker, off by default.
- [ ] Multi-tenant load test; confirm the ≥ 1 GB free-RAM margin under concurrent runs.

## 5. Rules & constraints

- **Parallelism is logical, not free.** Independent branches may be declared in the graph, but
  workers share 4 vCPU: the scheduler caps heavy tasks (OCR and parsing above all) and queues
  the rest. External LLM calls are mostly I/O-bound, yet queues, budgets and quotas stay bounded.
  A local LLM consumes its own machine's CPU/RAM/GPU and is throttled by a separate concurrency
  limit, independent of the VPS slots.
- **No agent holds general storage credentials.** Access is per-run, per-object, via the broker.
- **Retrieved document content is untrusted data, never an instruction.** It can never authorize
  a tool, widen a budget, or remove a review.
- **No autonomous business permission.** The graph proposes; the API's policy layer and the human
  reviewer decide.
- **No automatic provider fallback.** Never from a local LLM to an external provider, never to a
  provider the tenant has not activated.
- **No silent degradation.** A budget breach, a conflict or a failed verification ends the run
  with a typed failure, not a best-effort answer.
- **Logging.** Ids, model name, token count, duration, cost and error code only.
- **Isolation from worker-ocr.** Separate deployment unit, separate service identity, separate
  secrets, separate limits.

## 6. Definition of Done

- [ ] Run command, command and event contracts documented and versioned in `packages/contracts`.
- [ ] Unit, integration, security and edge tests: cancellation mid-fan-out, budget exhaustion,
      broker refusal, checkpoint resume, concurrent runs under the heavy-task cap.
- [ ] Logs carry `correlation_id` and `run_id` with no personal data; log-leak test passes.
- [ ] Time, memory, retry and budget limits configured per run and per tenant, asserted in tests.
- [ ] Metrics (agent goal accuracy, tool-call accuracy, route accuracy, retries, abandon rate,
      human override rate, cost/latency per run) recorded with acceptance evidence.
- [ ] Operator runbook and rollback in `docs/runbooks/`; stuck-run and DLQ procedures included.
- [ ] Retention and erasure tables updated for checkpoints, snapshots and export artefacts.

## 7. Related

- `orchestrator/` · `agents/` · `rag/` · `export/` · `github_docs/`
- `../worker-ocr/` — produces the Document IR this unit consumes.
- `../api/` — policy, ACL, LLM Adapter, realtime gateway, Privacy Service.
- `../shared/` — ids, logging allowlist, queue and storage clients.
- `../../packages/contracts/` — run, event and agent I/O schemas.
- Spec sections: 02A (logical services vs deployment units), 06 (agent contracts),
  07 (graph execution and the parallelism rule), 11 (VPS budget), 14 (roadmap).
