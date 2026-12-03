# worker-agent — agentic execution plane: orchestration, agents, RAG, export

> Deployment unit: worker-agent
> Spec sections: 02A (services 7, 8, 9, 11, 12), 06, 07, 11, 14
> Phase: P1 (RAG in P2, GitHub docs in P3)

## 1. Responsibility

worker-agent is the asynchronous intelligence plane. It is *specified* to consume run commands
from RabbitMQ, execute the supervisor graph, dispatch bounded agents, retrieve evidence and
produce versioned exports. It is deliberately separate from worker-ocr so that an OCR CPU spike
cannot starve agent runs and so that the two have different tool allowlists, limits and network
egress rules.

**LangGraph is not used.** It is an optional extra (`pyproject.toml:21`), is not installed in the
project venv (`import langgraph` → `ModuleNotFoundError`), and no adapter is written.
`build_graph()` returns the deterministic `SequentialGraph`; asking for `GraphEngine.LANGGRAPH`
raises `GraphEngineUnavailable` rather than falling back, pinned by
`orchestrator/tests/test_graph.py::test_langgraph_engine_fails_loudly_instead_of_falling_back`.
Every test in this unit has only ever run through the sequential runner.

This README is the index for the four shipped subgraphs plus one optional extension:

| Folder | Role | Phase |
| --- | --- | --- |
| `orchestrator/` | Supervisor graph (sequential runner) + Decision Maker | P1 |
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

## 2. Structure

Shipped today — the subject-driven report library (**P2**, library only: no process, no network,
every external dependency behind an injected port). P0 is not done, so none of this is deployed.

```
worker-agent/
  pyproject.toml           # docagent-worker-agent; pydantic + docagent-shared; langgraph extra
  conftest.py              # shared pytest fakes and builders for every module below
  orchestrator/            # supervisor graph + Decision Maker -- see orchestrator/README.md
    __init__.py  decision.py  state.py  nodes.py  graph.py  errors.py  entrypoint.py
    consumer.py  runs.py  ports.py          # the consume loop -- see orchestrator/README.md §2
    tests/conftest.py  test_decision.py  test_graph.py  test_state.py
    tests/test_runs.py  test_consumer.py  test_ports.py   # 176 tests; fakes only, no broker
    # pipeline: analyse_subject -> retrieve -> profile_evidence -> select_structure
    #           -> refine_section_evidence -> plan_section_evidence -> render_report
    #           -> review_gate   (the last three are structural, not plan steps)
  rag/                     # see rag/README.md
    chunking.py  embeddings.py  retrieval.py  filters.py  reranking.py  budget.py  evidence.py
    tests/
  agents/
    structurer/            # see agents/structurer/README.md
      subject.py  selector.py  adapt.py
      templates/registry.py  templates/definitions.py
      lexicons/fr.py  lexicons/ar.py  lexicons/en.py
      tests/
  export/                  # see export/README.md
    report.py  citations.py
    tests/
  tests/                   # cross-module suite: pipeline, degradation, inter-tenant isolation
    corpus.py  pipeline.py  probes.py  test_pipeline_end_to_end.py
```

Entry points, by owner module (the contract nine modules import):

| Module | Public entry points |
| --- | --- |
| `orchestrator` | `build_graph()`, `DecisionMaker`, `SupervisorState`, `RunLimits`, `Ports` |
| `rag` | `chunk_document()`, `embed_chunks()`, `retrieve()`, `build_filters()`, `assert_tenant_isolation()`, `rerank()`, `apply_budget()`, `build_evidence_pack()`, `profile_evidence()` |
| `agents.structurer` | `analyse_subject()`, `select_structure()`, `adapt_to_evidence()`, `resolve_template()`, `get_template()`, `TEMPLATE_REGISTRY`, `lexicons.resolve_query_terms()` |
| `export` | `render_report()`, `collect_citations()` |

Still specified, not built — the P1 run plane:

A run consumer, a run-job contract and the four runtime port protocols are **already written**,
inside `orchestrator/` rather than at this root: `orchestrator/consumer.py`,
`orchestrator/runs.py`, `orchestrator/ports.py`. They are unit-tested (176 tests) but have no
adapter, so they are a tested library, not a running run plane. The rest of the list below is
genuinely absent:

```
worker-agent/
  runner.py                # run bootstrap: state init, budget, deadline, teardown
  scheduler/               # slots.py, limits.py, backpressure.py
  budget/                  # accounting.py, guards.py
  broker/                  # registry.py (tool allowlist per role), invoker.py
  state/                   # store.py (checkpoints in PostgreSQL), retention.py (7-day purge)
  orchestrator/            # edges.py, supervisor/, decision_maker/, retention/
  agents/                  # base/, analyzer.py, auditor.py, editor.py, verifier.py, ...
  github_docs/             # optional P3 subgraph, disabled by default
  observability/           # events.py (AG-UI, ids only), metrics.py
```

The console script `docagent-worker-agent` (used as the image `CMD`) validates its configuration
and exits with a config error (`EX_CONFIG`, 78). The consume loop itself exists
(`orchestrator.consumer.AgentRunWorker.run`); what is missing is its four injected adapters —
broker, run-command reader, run ledger and callback — which this unit deliberately cannot
construct, having no broker client and no HTTP client. Starting anyway would fake a healthy
worker that consumes nothing.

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
      **Written and now tested, still undeployable:** `orchestrator/consumer.py` (`AgentRunWorker`,
      `Heartbeat`, `RETRYABLE_ERROR_CODES`/`TERMINAL_ERRORS`), `orchestrator/runs.py`
      (`AgentRunJob`, `RunBudgets.narrow`) and `orchestrator/ports.py` (`RunLedgerPort.claim` is
      the idempotency hook) carry 176 tests over 935 lines, against pure-Python fakes. Stays
      unticked for one reason: no broker, ledger or run-command adapter exists to drive it. The
      bounded retry itself is now correct — a requeued delivery keeps its claim open instead of
      being written terminal and then dropped as a duplicate (`orchestrator/README.md` §2).
- [ ] Implement the nine-step lifecycle (section 3 of `orchestrator/README.md`) end to end.
- [ ] Implement the slot scheduler with a hard cap on `cpu_heavy` concurrent tasks.
- [ ] Implement per-run budget: max nodes, max retries, max wall-clock, max tokens, max cost.
- [ ] Implement the Tool Broker with per-role allowlists, strict schemas, timeouts and audit.
      **Nothing exists.** A repo-wide grep for `ToolBroker`, `tool_broker` or a `broker/`
      directory under `services/` and `packages/` returns zero hits. §1 "Owns" and §5 describe the
      intended rule, not shipped code. What *is* enforced today is only a numeric ceiling on store
      searches per run (`AGENT_MAX_TOOL_CALLS`, counted in `SupervisorState.tool_calls_used`) —
      a budget, not a broker: no schema validation, no per-role allowlist, no timeout, no audit
      record.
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
