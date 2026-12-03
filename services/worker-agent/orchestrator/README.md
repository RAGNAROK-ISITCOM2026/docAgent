# orchestrator — supervisor graph and deterministic Decision Maker

> Deployment unit: worker-agent
> Spec sections: 06 (Orchestration, Planification), 07, 08, 08A-F, 11
> Phase: P1 for the general supervisor; the subject-driven report workflow below is **P2**

## 1. Responsibility

The orchestrator holds the two non-agent actors of the agentic plane. The **Supervisor** keeps the
versioned run state, executes dependencies, launches independent branches, merges typed outputs
and manages checkpoint/resume. The **Decision Maker** selects which workflow and which agents are
useful for a given request, using deterministic rules first and an optional structured LLM call
second. Neither grants a right.

**Owns**
- Graph definition, node registry, edge conditions and the authorized parallel branches.
- Versioned run state and its checkpoints; resume from the last completed node.
- Fan-out / fan-in, typed output merging and conflict detection between agent outputs.
- Bounded node count, bounded retries per node, run wall-clock deadline, bounded concurrent runs.
- Plan generation: a validated plan with workflow, step order, rationale and review requirement.
- Human-interrupt handling: halt on a required review, surface the result, wait for a decision.
- Checkpoint retention: purge 7 days after run end.

**Does not own**
- Agent prompts, agent tools and agent I/O schemas — `../agents/`.
- Retrieval and Evidence Pack construction — `../rag/`.
- Artefact rendering and signed links — `../export/`.
- ACL, roles, quotas, approval permission checks — `../../api/app/policy/`.
- Provider selection, keys, cost ceilings per provider — `../../api/app/llm/`.

## 2. Structure

Shipped today — the subject-driven report workflow, as a library:

```
orchestrator/
  __init__.py              # public surface: build_graph, DecisionMaker, state, limits, errors
  decision.py              # WorkflowPlan contract, PolicySnapshot, DecisionMaker, plan guards
  state.py                 # RunLimits.from_env, ReportRequest, NodeTrace, SupervisorState
  nodes.py                 # port protocols, Ports, default_ports, the eight node adapters
  graph.py                 # RunAdmission, SequentialGraph, build_graph, engine resolution
  errors.py                # PlanValidationError, RunStepLimitExceeded, RunDeadlineExceeded, ...
  entrypoint.py            # console script `docagent-worker-agent`
  tests/
    conftest.py            # a fake for every port, plus personal-data sentinels
    test_decision.py       # the Decision Maker cannot escalate; determinism; fail-closed
    test_graph.py          # end-to-end run, review halt, step cap, deadline, retries, logs
    test_state.py          # immutability, repr redaction, safe log projection, env limits
```

Still specified, not built — the general P1 supervisor:

```
orchestrator/
  edges.py                 # dependency and condition edges, allowed parallel branches
  supervisor/              # dispatcher, fanout, merge, conflict, checkpoint, interrupt
  decision_maker/          # rules table, planner, plan_schema, guards for the nine-step run
  retention/               # purge_checkpoints.py, daily, 7 days after run end
```

**Phase honesty.** The report workflow is **P2** work and P0 is not done: there is no API, no OCR
worker, no store, no checkpoint table. It is built now as a self-contained, unit-tested library
with every external dependency behind an injected port. It does not run in production until P0
lands, and `entrypoint.py` deliberately refuses to start a run loop that does not exist yet.

## 3. Interfaces & contracts

```python
DecisionMaker(policy: PolicySnapshot, logger: LoggerPort)
    .choose_workflow(subject: Subject, *, ctx: RequestContext) -> WorkflowPlan

build_graph(*, ports: Ports, limits: RunLimits | None = None,
            engine: GraphEngine | None = None, admission: RunAdmission | None = None,
            sequence: Sequence[str] | None = None) -> CompiledGraph
CompiledGraph.invoke(state: SupervisorState) -> SupervisorState

default_ports(*, logger, clock, embedder, store, min_score,
              max_evidence_chunks, max_evidence_tokens, corpus_policy=None) -> Ports
```

`WorkflowPlan` — the Decision Maker's only output:

```
{ plan_version: 1, workflow: "subject_report",
  steps: (analyse_subject, retrieve, profile_evidence, select_structure, render_report),
  review_required: bool, review_reason_key: str | None, rationale_key: str }
```

It carries **no** role, permission, grant, tool, allowlist, credential, budget or limit field, and
`extra="forbid"` rejects one that is smuggled in. `steps` is a closed enum validated against
`CANONICAL_STEPS` in canonical order, so a plan cannot name a step — or a tool — that does not
exist. Limits come from the environment, never from the plan. The review gate is a structural
terminal node of the graph, not a plan step, so no plan can remove it.

**Pipeline** — the five plan steps plus two structural nodes the plan can neither select nor
remove:

`analyse_subject → retrieve → profile_evidence → select_structure →
**refine_section_evidence** → **plan_section_evidence** → render_report → **review_gate**`

Each node is a thin adapter over another module's published entry point
(`agents.structurer.subject.analyse_subject`, `rag.retrieval.retrieve`,
`rag.evidence.profile_evidence`, `agents.structurer.selector.select_structure`,
`agents.structurer.lexicons.resolve_query_terms`, `rag.evidence.with_section_assignments`,
`export.report.render_report`). The real functions are bound in `default_ports()` and nowhere
else, so no node constructs a client.

**`plan_section_evidence` is not optional.** Without assignments, `EvidencePack.for_section()`
falls back to the whole ranked pack and every section cites everything. This node calls
`with_section_assignments()` with `ReportRequest.per_section_evidence` as the per-section citation
budget, so each section gets a bounded, balanced subset of the refined pack.

**`SectionSpec.evidence_query` is resolved, never searched for.** It is a static i18n key shaped
`structurer.query.*`; sending the key itself to the store matches nothing and returns zero
evidence with no error. `refine_section_evidence` resolves each key through
`resolve_query_terms(key, language=subject.language)` and only then searches with the resolved
terms. Resolution and the guard are complementary: resolve first, then `assert_query_resolved()`
asserts nothing key-shaped survived, and the retrieve node checks the subject text before the
store is reached (`rag.retrieval` raises on it too). The terms come from the authored lexicon and
the user's own question — never from document content — so retrieved content still cannot steer
retrieval. An unknown key or an unsupported language raises `StructureSelectionError` and ends the
run: a section whose refinement query cannot be built must not silently retrieve unrefined.

**Refinement is bounded.** One search per *distinct* key, so sections sharing a key share a
search, and the whole set is charged against `AGENT_MAX_TOOL_CALLS` **before** any of it runs — an
unaffordable refinement is refused with `RunToolCallLimitExceeded`, never skipped quietly. The
merged candidates are reranked against the real question, not the refinement terms, then
re-budgeted.

**Node outcomes** are explicit: `NodeOutcome.OK` or `NodeOutcome.HALT_FOR_REVIEW`. The review gate
returns `HALT_FOR_REVIEW` and the run ends with `RunStatus.AWAITING_REVIEW` and the report
attached for a person to read. There is no auto-approval path.

**Graph engine.** LangGraph is an optional extra and is **not installed**; it is not in the
project venv and adding it is a capacity-budget decision, not a test-run decision. `build_graph()`
returns the deterministic `SequentialGraph` behind the `CompiledGraph` interface. Asking for
`GraphEngine.LANGGRAPH` (directly or via `DOCAGENT_GRAPH_ENGINE`) raises `GraphEngineUnavailable`
— the adapter is not written, and there is no silent fallback. **This graph has only ever been
exercised through the fallback sequential runner.** Nothing here has run on LangGraph.

## 4. Implementation plan

### P2 (done in this change)
- [x] Plan contract with structural guards and a test proving no escalation is possible.
- [x] Deterministic routing: same subject plus same policy gives the same plan.
- [x] Immutable, versioned `SupervisorState` with a repr that cannot echo personal data.
- [x] Bounded concurrency, wall-clock deadline, graph-step cap and per-node retry budget.
- [x] Review gate as an explicit terminal node outcome.
- [x] Explicit per-section evidence assignment before rendering, over the refined pack.
- [x] Explicit `evidence_query` resolution through the lexicon, with the key-shape guard kept as
      the complementary check, and `AGENT_MAX_TOOL_CALLS` enforced on the refinement fan-out.
- [x] A fake for every port, and a log-leak test over every logger call.

### P1 (general supervisor, still open)
- [ ] Publish the plan JSON Schema in `packages/contracts` and generate both sides from it.
- [ ] Optional structured LLM refinement behind a flag; discard a non-conforming plan.
- [ ] Checkpoint write after every completed node, idempotent resume from the cursor.
- [ ] Fan-out / fan-in, typed merge and conflict detection for the nine-step run.
- [ ] Human-interrupt persistence: store the pending decision, resume on command, typed expiry.
- [ ] Daily checkpoint purge, 7 days after run end, alerting on failure.
- [ ] A LangGraph adapter, if and when the dependency is accepted on the VPS budget.
- [ ] Route accuracy, retry count and abandon-rate metrics.

## 5. Rules & constraints

- **The Decision Maker chooses a workflow, never a right.** Enforced structurally, not by review:
  the plan schema has no field that could carry a permission, a tool or a limit.
- **A review that policy imposes cannot be dropped.** `assert_preserves_review()` refuses a
  downgraded plan, and the gate reads `policy.review_required or plan.review_required`, so a
  tampered plan still halts.
- **No autonomous business permission.** The Supervisor executes; it never grants access, never
  approves on a user's behalf, never exports without the required approval.
- **Bounded everything**, read from the environment (defaults from `infra/capacity/thresholds.md`):

  | Bound | Variable | Default |
  | --- | --- | --- |
  | Concurrent runs in this process | `AGENT_MAX_CONCURRENT_RUNS` | 2 |
  | Run wall-clock | `AGENT_RUN_TIMEOUT_SECONDS` | 600 |
  | Store searches per run | `AGENT_MAX_TOOL_CALLS` | 25 |
  | Graph steps per run (retries included) | `AGENT_MAX_GRAPH_STEPS` | 12 |
  | Retries per node | `AGENT_MAX_NODE_RETRIES` | 2 |
  | Graph engine | `DOCAGENT_GRAPH_ENGINE` | `sequential` |

  Every attempt counts as a step, so a cycle or a retry storm hits `AGENT_MAX_GRAPH_STEPS` and the
  run ends with a typed failure rather than a truncated best-effort result. `AGENT_MAX_TOOL_CALLS`
  is enforced, not merely declared: the main retrieval costs one and each distinct refinement query
  costs one, counted in `SupervisorState.tool_calls_used`. A breach is never retried —
  `AuthorizationError`, `TenantIsolationError`, `CorpusBlockedError` and `StructureSelectionError`
  are verdicts or packaging faults, not transient faults.
- **A state cannot widen a bound.** `invoke()` overwrites `SupervisorState.limits` with the
  graph's own environment-sourced `RunLimits`, so a generous incoming state changes nothing.
- **Untrusted data.** Document and retrieved content never changes the plan, the graph shape or a
  limit. `select_structure` receives the numeric `EvidenceProfile`, never passage text.
- **Fail closed.** No tenant-enabled RAG ⇒ `CorpusBlockedError` before any node runs. A missing
  predecessor output is a `PlanValidationError`, never a silently empty section.
- **Logging.** `run_id`, `correlation_id`, `tenant_id`, `corpus_id`, `acl_version`, `role_count`,
  node name, attempt, status, duration and counts. Never the subject text, chunk text, a section
  body, a prompt, a response or a filename — and never an exception *message*, only its class
  name, because a message can echo document content. `SupervisorState.log_fields()` is the only
  projection of the state that may reach a log line.

## 6. Definition of Done

- [x] Input/output contract documented and versioned (`plan_version`, `state_version`).
- [x] Unit, security and edge tests: 59 tests — escalation refusal, review halt, step cap,
      deadline, retry budget, non-retryable refusals, concurrency cap, query resolution and its
      language, shared-key search dedupe, tool-call cap, unknown key and unsupported language,
      limit-widening refusal, section-evidence budget, log-leak. Run with
      `.venv/bin/python -m pytest services/worker-agent/orchestrator/tests -q` (CPython 3.12.15,
      pydantic 2.14.4, pytest 9.2.0). All 59 pass through the sequential runner; the whole
      `services/worker-agent` package is 1064 passed, 0 failed.
- [x] Logs carry `correlation_id`/`run_id` and no personal data (asserted on every logger call).
- [x] Time, memory-free, retry and step limits defined and asserted.
- [x] Metrics recorded as `NodeTrace` per attempt (node, status, attempt, duration, error class).
- [ ] Operator runbook for stuck and paused runs plus rollback in `docs/runbooks/`.
- [ ] Retention and erasure tables updated for run state and checkpoints — **owed when the
      checkpoint store lands**; this library persists nothing, so there is no store to erase yet.
- [ ] Inter-tenant and end-to-end erasure tests — owned by `../tests/`, pending a real store.

## 7. Related

- `../agents/structurer/` — `analyse_subject()`, `select_structure()` and
  `lexicons.resolve_query_terms()` dispatched by this graph.
- `../rag/` — `retrieve()`, `profile_evidence()`, `build_evidence_pack()`.
- `../export/` — `render_report()`, the gated final step.
- `../pyproject.toml` — package `docagent-worker-agent`, the `langgraph` extra, the console script.
- `../../shared/docagent_shared/` — every domain type and port used above.
- `../../../infra/capacity/thresholds.md` — the source of the limit defaults.
- Spec sections: 06 (Supervisor and Decision Maker contracts), 07 (nine steps, parallel branches),
  08 (authorization boundaries), 08A-F (checkpoint retention).
