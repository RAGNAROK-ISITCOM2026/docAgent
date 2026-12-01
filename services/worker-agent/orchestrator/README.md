# orchestrator — LangGraph Supervisor and deterministic Decision Maker

> Deployment unit: worker-agent
> Spec sections: 06 (Orchestration, Planification), 07, 08, 08A-F, 11
> Phase: P1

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
- Bounded node count, bounded retries per node, run wall-clock deadline.
- Plan generation: a validated JSON plan with agents, order, reasons and review requirement.
- Human-interrupt handling: pause, surface the decision, wait, resume or abandon.
- Checkpoint retention: purge 7 days after run end.

**Does not own**
- Agent prompts, agent tools and agent I/O schemas — `../agents/`.
- Retrieval and Evidence Pack construction — `../rag/`.
- Artefact rendering and signed links — `../export/`.
- ACL, roles, quotas, approval permission checks — `../../api/app/policy/`.
- Provider selection, keys, cost ceilings per provider — `../../api/app/llm/`.

## 2. Planned structure

```
orchestrator/
  graph.py                 # LangGraph graph assembly from the validated plan
  nodes.py                 # node registry: name -> agent adapter, slot, budget share
  edges.py                 # dependency and condition edges, allowed parallel branches
  supervisor/
    state.py               # versioned run state model, migration on state_version bump
    dispatcher.py          # agent invocation through the Tool Broker and slot scheduler
    fanout.py              # branch launch, join barrier, partial-failure policy
    merge.py               # typed output merge
    conflict.py            # contradiction detection between merged outputs
    checkpoint.py          # write/read checkpoints, resume cursor
    limits.py              # max nodes, max retries per node, run deadline
    interrupt.py           # pause on approval_required, resume on command
  decision_maker/
    rules.py               # deterministic routing table: intent x doc type x policy
    planner.py             # builds the plan, optional structured LLM refinement
    plan_schema.py         # JSON plan contract, strictly validated
    guards.py              # refuse plans that add rights, tools or drop a required review
  retention/
    purge_checkpoints.py   # daily purge, 7 days after run end, logged and alerted
  tests/
    test_rules.py          # same input => same plan, deterministic
    test_plan_guards.py    # plan cannot add a tool or remove a mandated review
    test_fanout_merge.py   # branch join, typed merge, conflict surfaced
    test_resume.py         # kill mid-run, resume from checkpoint, no duplicate side effects
    test_limits.py         # node/retry/deadline caps end the run with a typed failure
```

## 3. Interfaces & contracts

**Inbound**
- Run command from `../consumer.py`: intent, tenant context, document/version refs, policy
  snapshot, budget, `run_id`, `job_id`, `correlation_id`.
- Human commands: `approve`, `reject`, `cancel`, `resume`, each with the acting `user_id`.

**Outbound**
- Agent invocations via the Tool Broker, one typed input/output per node.
- Checkpoint and run-state writes to PostgreSQL.
- Events to `agent.events` for the Realtime Gateway.

Plan sketch (validated by `plan_schema.py`):

```
{ plan_version, run_id, workflow,
  steps: [ { agent, order, depends_on: [...], reason, slot, budget_share } ],
  review_required: true|false, review_reason, max_nodes, deadline_s }
```

**The nine sequential steps of a run** (spec 07, scenario "analyze, audit, correct, structure"):

1. Validate file and identity.
2. Ingest and produce the Document IR.
3. Decision Maker returns a validated plan.
4. Retrieve external reference evidence if needed.
5. Fan out the independent agents.
6. Merge typed outputs and detect conflicts.
7. Run post-edit verification.
8. Evaluate and request approval.
9. Generate the versioned export and close the job.

**Authorized parallel branches** (spec 07): Analyzer and Auditor may analyse the same source
snapshot; Editor may propose a patch from the original snapshot and the instructions; Retriever
may prepare evidence during the analysis when the query requires it. Verifier waits for the
patches; Evaluator waits for the required outputs; Exporter waits for validation and for any
required approval.

## 4. Implementation plan

### P1
- [ ] Define and version the JSON plan contract in `packages/contracts`; publish its JSON Schema.
- [ ] Implement the deterministic routing table and assert determinism in tests.
- [ ] Add the optional structured LLM refinement behind a feature flag; validate every field
      against the plan schema and discard a non-conforming plan rather than repairing it.
- [ ] Implement the plan guards: no new right, no tool outside the broker allowlist, no removal
      of a review that policy imposes.
- [ ] Implement the versioned run state with an explicit `state_version` and a migration path.
- [ ] Implement dependency execution, the authorized fan-out set and the join barrier.
- [ ] Implement typed output merging and conflict detection; a conflict becomes a finding and,
      when policy says so, forces human review instead of silently picking a winner.
- [ ] Implement checkpoint write after every completed node and resume from the cursor.
- [ ] Implement bounded node count, bounded per-node retries and a run wall-clock deadline.
- [ ] Implement human-interrupt handling: pause on `approval_required`, persist the pending
      decision, resume on command, expire the pause with a typed timeout.
- [ ] Implement the daily checkpoint purge (7 days after run end) with alerting on failure.
- [ ] Emit route accuracy, retry count and abandon-rate metrics.

### P3
- [ ] Add the optional GitHub documentation subgraph as an additional workflow, off by default.
- [ ] Replay harness: re-execute a past plan against a fixed snapshot for regression testing.

## 5. Rules & constraints

- **No autonomous business permission.** The Supervisor executes; it never grants access, never
  approves on a user's behalf, never exports without the required approval.
- **The Decision Maker chooses a workflow, never a right.** It cannot create a permission, cannot
  pick a tool outside the allowlist, and can never remove a human review imposed by the rules.
- **Determinism first.** Rules decide; the LLM only refines, and only inside the validated schema.
  A plan that fails validation ends the run with a typed failure.
- **Bounded everything.** Node count, retries per node, wall-clock, token and cost budget. A
  breach is a typed failure, never a truncated best-effort result.
- **Resumability without duplicate effects.** Resume must be idempotent: side effects (exports,
  approvals, vector writes) are keyed so a replay cannot duplicate them.
- **Untrusted data.** Document and retrieved content never changes the plan, the graph shape or
  a limit.
- **Checkpoint retention is 7 days after run end**, and checkpoints are erased with the document
  when an erasure request targets it.
- **Logging.** `run_id`, `job_id`, `correlation_id`, node name, status, duration, token count and
  cost. Never the plan's free-text reasons if they can echo document content, never prompts or
  model responses.

## 6. Definition of Done

- [ ] Plan contract and run-state contract documented and versioned; state migration documented.
- [ ] Unit, integration, security and edge tests: determinism, plan-guard refusal, fan-out join,
      conflict detection, mid-run kill and resume, limit breaches, pause expiry.
- [ ] Logs carry `correlation_id` and `run_id` and contain no personal data.
- [ ] Node, retry, deadline, token and cost limits configured and asserted.
- [ ] Metrics (route accuracy, retries, abandon rate, human override rate) and acceptance
      evidence recorded.
- [ ] Operator runbook for stuck and paused runs plus rollback in `docs/runbooks/`.
- [ ] Retention and erasure tables updated for run state and checkpoints.

## 7. Related

- `../agents/` — the agents this graph dispatches and their contracts.
- `../rag/` — evidence retrieval invoked from step 4 and from the Retriever node.
- `../export/` — the gated final step 9.
- `../github_docs/` — optional P3 subgraph.
- `../../api/app/policy/` — ACL and approval permission checks.
- `../../api/app/llm/` — LLM Adapter used by the optional structured planning call.
- Spec sections: 06 (Supervisor and Decision Maker contracts), 07 (nine steps, parallel
  branches, parallelism rule), 08 (authorization boundaries), 08A-F (checkpoint retention).
