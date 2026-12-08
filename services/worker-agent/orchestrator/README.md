# orchestrator — supervisor graph, deterministic Decision Maker, and the runtime adapters

> Deployment unit: worker-agent
> Spec sections: 06 (Orchestration, Planification), 07, 08, 08A-F, 11
> Phase: P1 for the supervisor and the consume loop; the subject-driven report workflow is **P2**

## 1. Responsibility

The orchestrator holds the two non-agent actors of the agentic plane. The **Supervisor** keeps the
versioned run state, executes the plan's steps, merges typed branch outputs and bounds everything.
The **Decision Maker** selects which workflow — and therefore which agents — runs for a given
request, using deterministic rules. Neither grants a right.

**Owns**
- Graph definition, node registry, the plan-to-sequence mapping and the authorized branches.
- Versioned run state; bounded node count, retries per node, run wall-clock, concurrent runs.
- Plan generation: a validated plan with workflow, step order, rationale and review requirement.
- Human-interrupt handling: halt on a required review, surface the result, wait for a decision.
- The consume loop for `agent.runs`, and the four runtime adapters that drive it.
- The structured logger and its field allowlist for this unit.

**Does not own**
- Agent prompts, agent tools and agent I/O schemas — `../agents/`.
- Retrieval and Evidence Pack construction — `../rag/`.
- Artefact rendering, the manifest and the export consumer — `../export/`.
- ACL, roles, quotas, approval permission checks — `../../api/app/policy/`.
- Provider selection, keys, cost ceilings per provider — `../../api/app/llm/`.
- The run ledger itself: PostgreSQL owns it, behind the API's `/internal/v1` plane.

## 2. Structure

```
orchestrator/
  __init__.py              # public surface (56 names)
  decision.py              # WorkflowPlan, PolicySnapshot, DecisionMaker, plan guards, reconcile
  state.py                 # RunLimits, ReportRequest, SupervisorState + the agent-output shapes
  nodes.py                 # port protocols, Ports, default_ports, the thirteen node adapters
  graph.py                 # RunAdmission, SequentialGraph, build_graph, sequence_for
  errors.py                # the typed orchestrator failures
  runs.py                  # RunIdentity, RunBudgets, AgentRunJob.from_bytes
  ports.py                 # QueueMessage, ConsumerPort, RunInputPort, RunLedgerPort, RunCallback
  consumer.py              # ConsumerConfig, Heartbeat, RunOutcome, AgentRunWorker
                           #   run(side=...) alternates agent.run with assistant.reply
  assistant.py             # the assistant.reply consumer (ADR 0023): AssistantReplyJob,
                           #   AssistantWorker, the action allowlist and citation filter
  runtime.py               # RuntimeDependencies, build_ports  <- the caller of default_ports
  logs.py                  # the field allowlist and StderrJsonLogger
  entrypoint.py            # console script `docagent-worker-agent`
  adapters/                # the runtime extra: aio-pika and httpx, imported function-scoped
    availability.py        #   AdapterUnavailable, missing_runtime_clients
    amqp.py                #   AmqpConsumer: ConsumerPort over AMQP
    internal_api.py        #   InternalRunInput / InternalRunLedger / InternalRunCallback
    assistant_api.py       #   InternalAssistantApi: /internal/v1/assistant context + reply
    anthropic_assistant.py #   AnthropicAssistant: strict-JSON chat reply, priced and bounded
    embedder.py            #   E5Embedder: local multilingual-e5-small (extra `embeddings`)
    run_vector_store.py    #   RunDocumentVectorStore: index the run's document, search only it
  tests/                   # 390 tests
    conftest.py            #   a fake for every port, including the five agent ports
    test_decision.py 18    test_graph.py 29     test_state.py 12      test_runs.py 65
    test_consumer.py 93    test_ports.py 20     test_workflows.py 62  test_wiring.py 91
    test_assistant.py 33   -- the assistant consumer, its Claude adapter and API adapter
```

### The assistant (2026-12-08, ADR 0023)

`assistant.reply` is consumed by THIS process, not a new container: `entrypoint.consume` opens a
second prefetch-1 `AmqpConsumer` and passes `AgentRunWorker.run(side=...)` one poll of it, so the
two queues strictly alternate. Per message: read the context over `/internal/v1` (the user's
words, last 10 turns, the blocks the user may read now, the API-resolved LLM target), one Claude
call for STRICT JSON `{text, citations, action}`, keep only served-block citations and allowlisted
actions, store the reply or a `failed`/`unavailable` code. A transient failure is retried once
(bounded by `redelivered`); nothing loops. Replies are not reviewed; reports still are.
`ASSISTANT_REPLY_QUEUE` overrides the queue name (default `assistant.reply`).

### What changed on 2026-12-03, and why it mattered

Three things in this folder were structurally dead. They are not any more.

**`default_ports()` had no caller.** It is the only function that binds the real `rag`, `agents`
and `export` entry points, and nothing invoked it, so the whole agent plane was unreachable from
the graph. `runtime.build_ports()` is now that caller, and `test_wiring.py` asserts it binds every
port — including the five agents — so the orphan cannot come back silently.

**The Decision Maker had one workflow and no caller.** `WorkflowName` had a single member and the
plan was read from the stored command, never produced, so `CorpusBlockedError` on a RAG-disabled
corpus was dead code. There are now three workflows, deterministic rules that select between them,
and exactly one production call site: `AgentRunWorker.execute()`, once per run.

**The plan did not drive the graph.** `build_graph` ignored `plan.steps` and always ran
`default_sequence()`. `SequentialGraph` now resolves `sequence_for(state.plan)` at `invoke()`, so a
plan that selects `evidence_audit` really does run the Auditor and the Verifier.

The five contracted agents are reached only through `agents.base.runtime.run_agent` with their
registered `AgentContract`. No node calls `analyze()`, `audit()`, `edit_section()`, `verify()` or
`retrieve_evidence()` directly: that would skip the limit clamp, the tool budget, the output
validation, the provenance re-check and the review floor, which is everything `run_agent` is for.

**Bypass audit, 2026-12-03 — clean.** Re-checked deliberately rather than assumed: there are
exactly five `run_agent` call sites in this folder, one per contracted agent, each passing the
module-level `*_CONTRACT` constant and never an ad-hoc contract. The agent functions appear only
as the callable handed *into* `run_agent` (`lambda ctx: analyze(ctx, extractor=extractor)` and
friends), so the clamp, the deadline, the output validation and the review floor all run around
them with no way past. The Tool Broker is reached by one agent only — `broker=broker` is passed
to `AUDITOR_CONTRACT` alone, which is correct, because the Auditor's read-only `rules.lookup` is
still the only declared tool and every other contract declares `tools=frozenset()` with
`max_tool_calls=0`. Nothing in this folder constructs a `ToolSpec`, widens an allowlist, or calls
a tool handler directly.

### The three workflows

| Workflow | Adds | Selected when |
| --- | --- | --- |
| `subject_report` | — (the original five steps) | the baseline, and **any** low-confidence subject |
| `cited_analysis` | Retriever, Analyzer, Editor, Verifier | `extract`, `compare`, `timeline`, `procedure` |
| `evidence_audit` | + Auditor | person-affecting intents, or a Confidential/Sensitive corpus |

Ambiguity is checked **first**: below `LOW_CONFIDENCE` the baseline runs whatever the intent says,
per ADR 0012. An intent read from a question we barely parsed is not a basis for a heavier workflow.

### Still specified, not built

```
orchestrator/
  supervisor/checkpoint.py # see §4: no checkpoint store exists, deliberately
  decision_maker/          # the optional structured LLM refinement, behind a flag
  retention/purge_checkpoints.py
```

## 3. Interfaces & contracts

```python
DecisionMaker(policy: PolicySnapshot, logger: LoggerPort)
    .choose_workflow(subject: Subject, *, ctx: RequestContext) -> WorkflowPlan

reconcile_plan(stored: WorkflowPlan, derived: WorkflowPlan, policy: PolicySnapshot) -> WorkflowPlan
sequence_for(plan: WorkflowPlan) -> tuple[str, ...]

build_graph(*, ports, limits=None, engine=None, admission=None, sequence=None) -> CompiledGraph
CompiledGraph.invoke(state: SupervisorState) -> SupervisorState

default_ports(*, logger, clock, embedder, store, min_score, max_evidence_chunks,
              max_evidence_tokens, corpus_policy=None, broker=None, extractor=None,
              policy_requires_review=False) -> Ports
build_ports(deps: RuntimeDependencies, ctx, run_input, *, corpus_policy=None) -> Ports
```

`WorkflowPlan` carries **no** role, permission, grant, tool, allowlist, credential, budget or limit
field, `extra="forbid"` rejects one that is smuggled in, and `assert_plan_grants_nothing()` fails if
a future field would introduce one. `plan_id` is a *property*, not a field, so a derived identity
cannot be tampered with. `steps` is validated twice: against the global `STEP_ORDER` for shape and
order, and against `WORKFLOW_STEPS[workflow]` for membership — a `subject_report` plan therefore
cannot name an agent step at all.

**`reconcile_plan` is where the stored plan meets the rules.** The rules win on the workflow; the
stored plan may only *narrow* the step selection and *raise* review. A stored plan naming a
different workflow is **superseded, not refused**, and the substitution is logged as
`agent.plan_superseded`. The direction is what makes that safe: re-evaluating the same policy
snapshot moves toward more scrutiny, never less, and refusing instead would kill every in-flight
run the moment the rule table is deployed.

**Pipeline.** The plan's steps, plus three structural nodes it can neither select nor remove. The
two evidence nodes are inserted before whichever node first *consumes* a per-section assignment —
`write_sections` where the Editor runs, `render_report` otherwise:

`analyse_subject → retrieve_evidence → profile_evidence → select_structure → extract_claims →
audit_claims → **refine_section_evidence** → **plan_section_evidence** → write_sections →
verify_sections → render_report → **review_gate**`

`render_report` is *assembly* on a workflow where the Editor wrote the sections, not generation:
re-rendering from the pack would silently discard the Editor's cited prose and the Verifier's
verdicts on it.

**Review is a floor with three sources** — the policy snapshot, the plan, and the agents —
combined in exactly one place, `SupervisorState.review_required`. `with_review_floor(False)` on a
raised state is a no-op: there is no code path that lowers it. An Auditor finding, a Verifier
contradiction, an uncited sentence, an unverifiable section, a retrieval abstention and an audit
that could not run all raise it. The gate reads the floor, so neither a tampered plan nor a quiet
agent can auto-approve.

**Graph engine.** LangGraph remains an optional extra and is not installed. Asking for it raises
`GraphEngineUnavailable`; there is no silent fallback. This graph has only ever run on the
deterministic `SequentialGraph`.

### The runtime adapters

| Port | Adapter | Transport |
| --- | --- | --- |
| `ConsumerPort` | `adapters.AmqpConsumer` | AMQP, prefetch 1, explicit ack/nack |
| `RunInputPort` | `adapters.InternalRunInput` | `GET /internal/v1/runs/{run_id}/command` |
| `RunLedgerPort` | `adapters.InternalRunLedger` | `POST /internal/v1/runs/{run_id}/claim` |
| `RunCallbackPort` | `adapters.InternalRunCallback` | `PATCH /internal/v1/runs/{run_id}` |

All three HTTP ports share one client. The worker gets **no database connection**: a second writer
to the run ledger with its own idea of what a claim means is a worse surface than one internal
router. Redirects are not followed — a redirect would hand this worker's identity headers to
whatever answered. The AMQP adapter declares nothing: `infra/` owns queue topology, and a consumer
that can create its own queue can create it with the wrong dead-letter target.

**No shared secret.** The API's internal surface authenticates on two gates it owns
(`api/app/core/identity.py:internal_principal`): the peer must sit inside
`API_INTERNAL_PEER_CIDRS`, and `Remote-Service` must name a service in that surface's allowlist
with `Remote-User` absent. This client therefore sends `Remote-Service: worker-agent` and holds no
credential — a bearer token on top would be a third thing to rotate and leak while authenticating
nothing the CIDR gate does not already decide.

**The claim route exists.** `services/api/app/internal_v1.py` implements
`POST /internal/v1/runs/{run_id}/claim` alongside the command and callback routes. The worker's
HTTP adapter uses the internal service identity and tenant-scoped API surface; the container is no
longer gated: retrieval is in-document lexical (`adapters/lexical_retriever.py`), or dense over
Qdrant when `QDRANT_URL` is set (`adapters/run_vector_store.py`), see below.

**The status mapping is the security-relevant part**, because it decides what is retried:

| Response | Raised | Broker decision |
| --- | --- | --- |
| 401, 403 | `AuthorizationError` | DLQ — a verdict replays identically |
| 400, 422 | `RunContractError` | DLQ — replaying a malformed request replays the bug |
| 404, 409, 423, 429, 5xx | `RunInputUnavailable` | requeue — 404 included: publish and commit are not atomic. A 404 on a **redelivered** message is not that race and settles the run `failed` instead (`consumer._missing_on_redelivery`): `attempt` never increments on a requeue, so without this one missing command looped at the head of the queue forever |
| transport fault | `RunInputUnavailable` | requeue, carrying the error *class* only |

**New operator variables** (names only; `infra/env/worker-agent.env.example` is teammate G's):
`INTERNAL_API_URL`, and the optional `INTERNAL_API_SERVICE_ID` (default `worker-agent`). **No new
secret is introduced.** The image must install the `runtime` extra
(`uv sync --extra runtime`) or the worker exits 78 naming the missing clients.

## 4. Implementation plan

### Done in this change
- [x] `default_ports()` has a caller (`runtime.build_ports`) and binds the five agents.
- [x] Three workflows, deterministic selection, and one production call site for the planner.
- [x] `sequence_for(plan)`: the plan actually decides which nodes execute.
- [x] The four runtime adapters, behind the `runtime` extra; `main()` consumes when configured.
- [x] Bounded fan-out and a typed fan-in with conflict detection — see the finding below.
- [x] An allowlist logger for this unit (`logs.py`), not a redaction pass.
- [x] `AGENT_MAX_GRAPH_STEPS` default raised 12 → 24, with the arithmetic recorded in `state.py`.

### Fan-out, fan-in and checkpoints — the finding

**Fan-out and fan-in now exist; thread parallelism and checkpoints deliberately do not.**

`write_sections` and `verify_sections` are genuine fan-out nodes: one bounded branch per planned
section, each seeing only the claims allocated to it and only the evidence assigned to it. The
fan-in is a typed merge in structure order with real conflict detection — a branch answering for an
unplanned section, two branches answering for the same one, or a planned section with no branch at
all each raise `RunBranchConflict`. The merge never resolves a conflict by preferring a branch: a
report assembled by picking a winner is a report nobody can audit. The branch count is capped at
`MAX_SECTION_BRANCHES` (24) and a breach is refused, never trimmed.

**Execution is serial, and that is the capacity decision, not an omission.** The branches are
ordinary blocking Python on a host with 4 vCPU where the API has CPU priority and OCR already holds
a core at concurrency 1. The Editor and the Verifier are string and set work, not I/O: threads
would add peak RSS and scheduler pressure for no latency win, and the agent-workflow rule is
explicit that parallelism here is logical. If those branches ever become provider-bound LLM calls
the trade changes — and the merge is already written for it, so only the loop would move.

**There is still no checkpoint store, and `RunLedgerPort` remains the only durability boundary.**
`grep -ri checkpoint orchestrator/*.py` returns nothing, and that is accurate. A checkpoint store
is not a code change: it is a new PostgreSQL table holding run state, which is personal data, and
it would need a retention row (7 days after run end), an erasure row, a purge job and a DPIA
screening update — all of which live in `db/` and `docs/compliance/`, owned by teammate B. Adding
the table from here without those rows would create exactly the undeclared personal-data store
CLAUDE.md §3 forbids. **The consequence, stated plainly: a worker killed mid-graph loses the whole
run.** The claim stays open, the ledger's lease expires, and the run restarts from
`analyse_subject`. That is survivable because the run deadline is 600 s and every node is bounded,
but it is a real cost, and it is why the retention table's `langgraph.checkpoints` row currently
describes a store that does not exist.

**Re-decided 2026-12-03 against the live database, not re-asserted.** The migration chain has now
been executed for the first time (`0011_run_documents`), so `run_claims` and `run_documents` are
real tables and `RunLedgerPort` is about to get a Postgres implementation whose check-and-take is
atomic across replicas. That is a genuine change of premise, and it was worth re-opening the
question. The answer is the same and the reasoning is now better, in three parts:

1. **The worker cannot write a checkpoint, and should not be able to.** The measured grants are
   `run_claims worker=SELECT` and `run_documents worker=SELECT`; this unit holds **no database
   connection at all**, by the decision recorded in §2. A checkpoint store written from here
   needs either a new INSERT/UPDATE grant for the worker role — widening least privilege and
   reversing the single-writer decision — or a new internal API write route. Both sit outside
   this folder.
2. **An opaque checkpoint blob is the enemy of provable erasure, and this is the argument the
   migration made available.** A serialised `SupervisorState` carries claim statements, section
   bodies and evidence excerpts: content. `0011_run_documents` is explicit that its own cheapness
   comes from holding "references only, never content", which is what lets an erasure prove
   itself by cascade. A blob inverts that — you cannot show a particular document's text is gone
   from an opaque column without parsing it, and CLAUDE.md §3 forbids reporting "erased" without
   proof. So the honest design is not "add a checkpoint table": it is a typed, reference-only
   resume cursor, which is a real design task and not this wave's.
3. **Tenant isolation in the database is currently inert.** The stack connects as a superuser
   (`bypassrls`), so RLS and every least-privilege grant are not in force at runtime. Adding a
   new personal-data store into that environment means adding one whose isolation cannot be
   verified today. Fail closed: not now.

What the migration *does* change, stated plainly in the other direction: `RunLedgerPort` stops
being a process-local dictionary that was "simply wrong under the deployment this architecture
assumes" and becomes a real lease. That **strengthens** leaving it as the only durability
boundary. The cost of having no checkpoints is unchanged — a worker killed mid-graph loses the
run and restarts from `analyse_subject` — but it is now bounded by a lease that actually works.

One word in the older framing was also wrong and is corrected here: **the VPS budget is not the
blocker.** Run state is small, a checkpoint row per node would cost kilobytes, and
8 GB / 4 vCPU / 0 GPU would carry it without trouble — so it would be dishonest to file this
under capacity. The blocker is that the
table is personal data whose retention, erasure, purge and DPIA rows live in `db/` and
`docs/compliance/` and are owned elsewhere. Creating it from here is precisely the undeclared
personal-data store CLAUDE.md §3 forbids; creating it there, with its rows, is a sound P0 item.
Fan-out and fan-in are already done (above), so checkpoints are the only part of this heading
still outstanding, and `RunLedgerPort` remains the only durability boundary.

What a reader should correct, and why it is not a one-line deletion: `langgraph.checkpoints` is
declared in **four** places under `services/api/app/privacy/`, which is not this folder's path —

| File | Row | Claim it makes |
| --- | --- | --- |
| `retention.py:41` | `RetentionRule("langgraph.checkpoints", 7 * _DAY, DELETE)` | a 7-day purge exists |
| `stores.py:139` | `StoreIdentity(..., FAMILY_CHECKPOINTS, ("checkpoints",))` | a store family exists |
| `checklists.py:81` | `("langgraph.checkpoints", _NA)` | access: in scope, not portable |
| `checklists.py:160` | `("langgraph.checkpoints", _DELETE)` | **erasure deletes it** |

A fifth site assumes it too, found only by reading the executed migration:
`db/migrations/versions/0011_run_documents.py` says an erasure sweep reads `run_documents` "to
find the runs whose state, **checkpoints** and journal entries must also go". That sentence
describes a sweep step with nothing to sweep.

`stores.py:_validate_registry()` runs at import and raises `ValidationFailed` when the registry
and the retention table disagree, so the row has to be removed from all four together or not at
all. The last row is the one that matters: an erasure checklist carrying a delete step for a store
nobody writes is a step that can be reported satisfied without erasing anything, and CLAUDE.md §3
says never report "erased" without proof. Two honest options — drop the four rows until the store
exists, or keep them and mark the family explicitly *not provisioned* so the purge job and the
erasure proof both treat it as unimplemented rather than clean. Silently keeping a delete step for
a store that does not exist is not one of them. Raised to the privacy-register owners, since
`services/api`, `db/` and `docs/compliance/` all sit outside this folder's path.

**Answered the same wave (W4-2), and the defect had a second half.** The register owner took the
second option: `db/schema/retention.md` and `db/schema/erasure.md` now mark the family explicitly
*not provisioned*, so it fails closed rather than reporting itself swept. The half this folder
could not see: the erasure row's verification query counted rows in **`run_checkpoint_refs`**, a
table no migration creates — so the proof for this store could only ever have raised
`relation ... does not exist`. Both registers now say the family has no runnable proof. What is
still outstanding is the `app/privacy/` side (W5): the purge and erasure adapters need the same
vocabulary, so that a checkpoint family nothing writes reports *not provisioned* rather than
*swept* or *erased*. Until then the four rows above are unchanged.

### 2026-12-03, second pass: a socket was finally opened, and it found three defects

**The "no socket has ever been opened" caveat is no longer true.** `AgentRunWorker` was driven
against the live RabbitMQ 4.1 in `docagent-dev-mq` and the real `app.internal_v1` router served
by uvicorn over real TCP, with the real `AmqpConsumer`, `InternalRunInput`, `InternalRunLedger`
and `InternalRunCallback`. The measured loop:

```
POST /runs/{id}/claim      200   claimed: true
GET  /runs/{id}/command    200
graph                      8 steps (5 planned + 3 structural) -> awaiting_review
PATCH /runs/{id}           200   ledger.run_settled
PATCH /runs/{id}           200   internal.run.reported, journal sequence 2
handled=1 runs_done=1 runs_failed=0
```

Everything up to the graph already worked. **Everything after it was broken, in three independent
ways, and 2,124 passing tests could not see any of them** — because each one lives exactly at the
boundary the fakes stand in for. That is the finding worth keeping, more than the three fixes.

| # | Defect | Why the suite missed it |
| --- | --- | --- |
| 1 | `ports_factory` never supplied a `corpus_policy` and nothing else did, so `rag.filters._validated_policy` raised `CorpusBlockedError` at `retrieve` on **every** run. The corpus's recorded grounds were already travelling in the run command; nothing read them. | The fakes pass a policy straight into `build_ports`, so the production path that supplies none was never exercised. |
| 2 | `InternalRunCallback` added `terminal: False`. `RunLedgerFinish.terminal` is `Literal[True]` and `RunCallback` has no such field under `extra="forbid"`, so the body matched **neither** model: every callback 422'd — *after* the ledger had already settled the run with a 200. | The callback fake accepted any mapping. |
| 3 | `_report` built its body from `job.log_fields()` — a **log** projection also carrying `corpus_id`, `plan_ref`, `attempt`, `document_count` — instead of `job.identity.log_fields()`. Four forbidden fields. And `RunStatus.COMPLETED` is `"completed"` while the callback's vocabulary wants `"succeeded"`, so a run that genuinely *succeeded* had its report refused. | Same fake. Nothing validated a callback body against `internal_v1`'s own model. |

Defects 2 and 3 share a shape: **a log projection was used as a wire contract.** They are two
vocabularies that happened to share a method name, and the API's own docstring says the body is
"`job.log_fields()` on both workers" — written against `RunIdentity.log_fields()`, not
`AgentRunJob.log_fields()`. The same defect existed in `worker-ocr`; see its README.

Fixed: `PolicySnapshot` now carries `corpus_id` / `legal_basis` / `purpose` / `max_sensitivity`
and `runtime.corpus_policy_from` derives a `CorpusPolicy` from it — returning **None** when the
command records none, so the fail-closed refusal is unchanged and a corpus with no recorded legal
basis is still blocked. `CALLBACK_STATUS` is an explicit projection, and `pending` / `running`
are deliberately absent from it: they are states a run passes through, not outcomes, and
`_report` refuses them rather than telling the stream a run has settled when it has not. All
three fixes were mutation-checked — restoring each defect turns a named test red.

### Still open
- [ ] Checkpoint store, resume from cursor, and the 7-day purge — blocked on the retention and
      erasure rows above, not on this code.
- [ ] The live run above used the **in-memory** run ledger and run-command repository: the SQL
      adapters need a DSN and reading one out of `infra/env` is forbidden. W2 proved the five
      claim-lease outcomes against real SQL, so each half of that contract is proven and the
      *combination* is not. Also still unproven against a real socket: a redelivery, a lease held
      by a second worker (423), and the DLQ path.
- [x] Startup no longer refuses (2026-12-05): `build_dependencies()` wires the in-document
      lexical retriever (`adapters/lexical_retriever.py`) instead of an embedder and vector store.
      Dense `EmbeddingPort` / `VectorStorePort` adapters remain P2. Historical note: **Deliberately not weakened.** The live run bypassed it from a harness
      by injecting an *empty* vector store, which is the honest stand-in for "no corpus indexed":
      zero chunks means retrieval can return nothing and therefore cannot cite anything wrong. A
      stub embedder returning plausible vectors would be worse than not starting.
      Qdrant is optional by ADR 0005 and the embedder is a capacity decision.
- [x] Dense retrieval wired (2026-12-08): with `QDRANT_URL` set, `build_dependencies()` wires
      `E5Embedder` (query prefix) and a per-run `RunDocumentVectorStore` instead of the lexical
      retriever. Startup refuses `qdrant_client_not_installed` / `embeddings_client_not_installed`
      / `embedding_model_unavailable` rather than wiring half a backend. Indexing happens on a
      run's first search; search is scoped to the run's document.
- [ ] Nothing populates `PolicySnapshot`'s new corpus fields yet. The producer is `services/api`;
      until it does, retrieval stays blocked — correctly, and now because of a missing *input*
      rather than a missing code path. Raised as I4-3 in `scratchpad/handoff.md`.
- [ ] `infra/` declares no RabbitMQ topology at all: `rabbitmqctl list_queues` on the dev broker
      returns nothing, so the queues the adapters bind to do not exist until someone creates
      them. The adapter declaring nothing is correct (a consumer that can create its own queue
      can create it with the wrong dead-letter target); the missing half is `infra/`'s.
- [ ] `plan_ref` reaches the logs verbatim and its validator refuses only URL shapes, so a producer
      naming its stored plan after an uploaded file would log a filename. Owed on the producer side
      of the `agent.runs` contract.
- [ ] Publish the plan JSON Schema in `packages/contracts` and generate both sides from it.
      `schemas/execution-plan.json` still has a different shape from `decision.WorkflowPlan`.
- [ ] Optional structured LLM refinement behind a flag; discard a non-conforming plan.
- [ ] Route accuracy, retry count and abandon-rate metrics.

## 5. Rules & constraints

- **The Decision Maker chooses a workflow, never a right.** Enforced structurally: the plan schema
  has no field that could carry a permission, a tool or a limit, and `plan_id` is a property.
- **A review that policy imposes cannot be dropped.** Three sources, one floor, no lowering path.
- **A planned step with no adapter stops the run** (`NodePortUnbound`). Skipping it would report a
  completed run in which the Auditor, the Editor or the Verifier never executed.
- **Bounded everything**, read from the environment (defaults from `infra/capacity/thresholds.md`):

  | Bound | Variable | Default |
  | --- | --- | --- |
  | Concurrent runs in this process | `AGENT_MAX_CONCURRENT_RUNS` | 2 |
  | Run wall-clock | `AGENT_RUN_TIMEOUT_SECONDS` | 600 |
  | Store searches per run | `AGENT_MAX_TOOL_CALLS` | 25 |
  | Graph steps per run (retries included) | `AGENT_MAX_GRAPH_STEPS` | **24** |
  | Retries per node | `AGENT_MAX_NODE_RETRIES` | 2 |
  | Fan-out branches per node | `MAX_SECTION_BRANCHES` (code) | 24 |
  | Graph engine | `DOCAGENT_GRAPH_ENGINE` | `sequential` |

  Every attempt counts as a step. A breach is never retried: `AuthorizationError`,
  `TenantIsolationError`, `CorpusBlockedError`, `StructureSelectionError`, `NodePortUnbound`,
  `RunFanOutLimitExceeded` and `RunBranchConflict` are verdicts or packaging faults.
- **A state cannot widen a bound.** `invoke()` overwrites `SupervisorState.limits` with the graph's
  own environment-sourced `RunLimits`, and `RunBudgets.narrow()` intersects per message.
- **Untrusted data.** Document and retrieved content never changes the plan, the graph shape or a
  limit. Workflow selection reads the subject's *classification* and the policy snapshot only;
  `select_structure` receives the numeric `EvidenceProfile`, never passage text.
- **Fail closed.** No tenant-enabled RAG ⇒ `CorpusBlockedError` before any node runs — now on a
  live path. A missing predecessor output is a `PlanValidationError`, never a silent empty section.
- **Logging is an allowlist** (`logs.py`), not a redaction pass: an unknown field is dropped and
  only its *name* is reported. Never a claim statement, a section body, a chunk excerpt, a prompt,
  a response, a filename, an email or an exception *message* — only its class name.
- **Credentials never appear in a repr.** `AmqpSettings` hides the AMQP URI (it carries a password)
  and `InternalApiSettings` hides both the token and the base URL.

## 6. Definition of Done

- [x] Input/output contract documented and versioned (`plan_version`, `state_version`).
- [x] Unit, integration, security and edge tests: **390 tests** in this folder (was 356).
      `test_workflows.py` (62) covers selection, plan-driven sequencing, the five agents through
      the graph, the fan-in conflicts, the review floor and demotion-only verdicts.
      `test_wiring.py` (91) covers the `default_ports` caller, the adapter refusals, the
      status-to-retry mapping through `httpx.MockTransport`, the log allowlist, the startup
      ladder, the callback body's absent `terminal`, and that the derived corpus policy really
      reaches the bound `retrieve` port — the last one added because deleting the derivation left
      the whole suite green. Run: `.venv/bin/python -m pytest services/worker-agent` → **2146 passed**
      (this unit's baseline was 1339; the remainder is teammate D's agent suite landing alongside).
- [x] Logs carry `correlation_id`/`run_id` and no personal data (asserted on every logger call,
      plus an allowlist that fails closed on an unknown field).
- [x] Time, memory-free, retry, fan-out and step limits defined and asserted.
- [x] Metrics recorded as `NodeTrace` per attempt and `AgentStepReport` per agent invocation.
- [ ] Operator runbook for stuck and paused runs plus rollback in `docs/runbooks/`.
- [x] Retention and erasure tables: **nothing owed by this folder** — it persists nothing. The
      checkpoint store that *would* owe a row is deliberately not built; see §4.
- [ ] Inter-tenant and end-to-end erasure tests — owned by `../tests/`, pending a real store.
- [x] No new data transfer: the adapters talk to the in-cluster broker and the API only. No new
      provider, no region change, no DPIA screening change.

**Scope caveat, corrected 2026-12-03:** the graph has still only ever run through the sequential
runner — LangGraph remains an unwritten adapter and asking for it raises. But the consumer no
longer runs only against fakes: it has been driven end to end over a real AMQP socket and a real
HTTP socket against the real `/internal/v1` router, and that run is what found the three defects
in §4. What remains un-socketed is the *persistence* half — the ledger and the run-command
repository were the in-memory adapters, because the SQL ones need a DSN this unit may not read.

## 7. Related

- `../agents/` — the five contracted agents this graph dispatches, and `base/runtime.run_agent`.
- `../rag/` — `retrieve()`, `profile_evidence()`, `build_evidence_pack()`.
- `../export/` — `render_report()`, and the `export.jobs` consumer.
- `../pyproject.toml` — the `runtime` extra (`aio-pika`, `httpx`) and the console script.
- `../../shared/docagent_shared/` — every domain type and port used above.
- `../../../infra/capacity/thresholds.md` — the source of the limit defaults.
- `../../../docs/adr/0012-deterministic-decision-maker.md` — rules first, the plan grants nothing.
- `../../../docs/adr/0013-mandatory-human-review.md` — the review no plan and no agent may remove.
- Spec sections: 06 (Supervisor and Decision Maker contracts), 07, 08, 08A-F.
