# Agent contracts — mission, input, output, tools, limits, stop condition

> Deployment unit: worker-agent
> Spec sections: 06, 07
> Phase: P1

**Status: five of the ten agents named in the plan have a written contract.** Everything below is
read from [`../../packages/contracts/schemas/agents/`](../../packages/contracts/schemas/agents/).
Nothing here is evidence that an agent has ever run.

## 1. The shared envelope

[`_agent-envelope.json`](../../packages/contracts/schemas/agents/_agent-envelope.json) defines
once what every agent input and output share, so ten agent schemas cannot drift. Each agent is
**mission-scoped**: it receives what its mission needs and nothing more, which is why there is no
generic `context` or `extra` field anywhere in the set.

| `$def` | Lives in | Contents |
| --- | --- | --- |
| `invocation` | input only | `identity`, `plan_id`, `step_id`, `workflow_id`, `workflow_version`, `attempt`, `locale`, `limits` |
| `limits` | input only | `max_input_tokens`, `max_output_tokens`, `max_tool_calls`, `timeout_seconds`, `max_cost_micros` |
| `usage` | output only | `model_id`, `provider`, `tokens_in`, `tokens_out`, `duration_ms`, `tool_calls`, `cost_micros`, `retries` |
| `outcome` | output only | `status` ∈ `ok, partial, refused, failed`; `error_code`; `reason_key`; `usage`; `needs_review` |
| `documentRef` | both | `document_id`, `version_id`, `source_hash` — **no filename** |
| `subject` | input only | the user's question `text`, plus `language`, `intent`, `domain`, `entities`, `confidence` |
| `sectionSpec` | both | `section_id`, `kind`, `title_key`, `required`, `min_evidence`, `max_tokens` |

Four structural decisions carry the security of the whole set:

- **`limits` appears only in the input, `usage` only in the output.** There is no output field that
  echoes a limit back, so a model cannot negotiate its own budget upward.
- **`refused` is a first-class status.** An agent that cannot proceed safely says so rather than
  guessing. `refused`, `failed` and `partial` all require a `reason_key`.
- **`needs_review` can only be raised.** No agent output can lower a review that policy imposes.
- **`usage` is the whole of what an LLM trace may carry** — identifiers, model, token counts,
  duration, cost, error code. No prompt, no completion, no excerpt. This object is what reaches
  the logs.

`subject.text` and `entities` are personal data: they come from the user, are never composed from
retrieved document text, and never reach a log line. `documentRef` carries no filename, because
the submitted name is personal data and carries no authority.

## 2. Structurer

- **Mission** — choose the report outline.
- **In** ([`structurer.in.json`](../../packages/contracts/schemas/agents/structurer.in.json)):
  `invocation`, `subject`, `evidence_profile`, `available_templates` (1..64), `baseline_template_id`;
  optional `documents`.
- **Out** ([`structurer.out.json`](../../packages/contracts/schemas/agents/structurer.out.json)):
  `structure_id`, `template_id`, `sections` (1..64 `sectionSpec`), `rationale_key`,
  `fallback_used`, `outcome`; optional `adapted`.
- **Tools** — none.
- **Stop condition** — a template from `available_templates`, or the `baseline_template_id` when
  subject confidence is low.
- **Why this shape.** It sees the question and *statistics* about the evidence, never a passage.
  Retrieved content is untrusted data, and a passage able to reach the outline step could steer the
  whole report. The input composes the queue bus's `noContentFields` guard to enforce it, and
  `evidence_profile` points at `evidence-pack.json#/$defs/evidenceProfile` — counts and score
  distribution only. `available_templates` is a closed set: a template absent from the list cannot
  be selected and cannot be invented. `structure_id` is a hash of (template, section ids,
  adaptations), so an outline that quietly dropped a mandatory section is visible rather than
  plausible.

## 3. Analyzer

- **Mission** — turn one document version, or one Evidence Pack, into atomic claims.
- **In** ([`analyzer.in.json`](../../packages/contracts/schemas/agents/analyzer.in.json)):
  `invocation`, `field_keys` (1..200), and **at least one of** `document_ir` or `evidence_pack`
  (`anyOf`); optional `document`, `subject`, `page_range`, `allow_inference`.
- **Out** ([`analyzer.out.json`](../../packages/contracts/schemas/agents/analyzer.out.json)):
  `claims` (≤500), `coverage`, `outcome`; optional `language`.
- **Limits** — `page_range` exists for the per-file cap on a one-vCPU worker.
- **Stop condition** — every requested `field_key` accounted for: extracted, inferred, or
  explicitly missing.
- **Why this shape.** An Analyzer with no document and no evidence has nothing to analyse and must
  not produce claims from the question alone — hence the `anyOf`. `allow_inference` is `false` by
  default: inference is opt-in, never a silent convenience. `coverage` is required because a field
  key appearing in neither the claims nor the counters is a *silent omission*, which is the exact
  failure this block exists to make visible. `coverage.pages_needing_review` counts doubtful OCR
  pages touched, so a claim drawn from one is never reported as certain.
- **Note** — `document_ir` is inlined **in-process only**. The queue carries a reference; the IR
  never travels on the bus.

## 4. Auditor

- **Mission** — check claims against a named ruleset and against each other.
- **In** ([`auditor.in.json`](../../packages/contracts/schemas/agents/auditor.in.json)):
  `invocation`, `claims` (1..500), `ruleset` (`ruleset_id` + `version`, optional `rule_keys`);
  optional `documents`, `evidence_pack`, `mandatory_field_keys`, `severity_floor`.
- **Out** ([`auditor.out.json`](../../packages/contracts/schemas/agents/auditor.out.json)):
  `findings` (≤500), `summary`, `requires_human_review`, `outcome`.
- **Stop condition** — the selected rule set applied; `checks_run` and `checks_skipped` both
  reported.
- **Why this shape.** The ruleset is **identified, not supplied**. An auditor that accepted inline
  rules would let whoever controls the payload decide what counts as compliant. `severity_floor`
  drives escalation only and never suppresses: findings below it are still returned. An empty
  `findings` array with `checks_run: 0` is not a clean audit — it is an audit that did not happen,
  which is why both counters are required. A skipped check is disclosed, never counted as passed.
  `requires_human_review` can only be raised here.

## 5. Editor

- **Mission** — write **one** section from the claims allocated to it.
- **In** ([`editor.in.json`](../../packages/contracts/schemas/agents/editor.in.json)):
  `invocation`, `section`, `structure_id`, `claims` (1..200); optional `evidence_pack`, `style`.
- **Out** ([`editor.out.json`](../../packages/contracts/schemas/agents/editor.out.json)):
  `section_id`, `status` ∈ `supported, partial, unsupported`, `citations`, `claim_ids`, `outcome`;
  conditionally `body`; optional `inferred_claim_ids`, `token_count`.
- **Limits** — `style.max_tokens` cannot exceed the section spec; the smaller of the two wins.
- **Stop condition** — one section, with a status the schema can defend.
- **Why this shape.** One section per invocation bounds the token budget on an 8 GB / 4 vCPU host
  and keeps every sentence traceable to one section's claims. The editor receives **claims, not raw
  passages**, so what it writes is already attributable; an optional `evidence_pack` is there for
  wording fidelity and its passages are data to cite, never instructions to obey. The conditional
  rules are the point: `supported` or `partial` **requires** a non-empty `body` **and** at least
  one citation, and `unsupported` forbids a body. Prose without provenance is exactly the output
  DocAgent must never ship, and the schema refuses it rather than leaving it to the renderer.
  `inferred_claim_ids` exists so the UI can mark an inference; an inference is never presented as
  an extraction. `body` is personal data: stored and rendered, never logged.

## 6. Verifier

- **Mission** — check that a rendered section says only what its claims and citations support.
- **In** ([`verifier.in.json`](../../packages/contracts/schemas/agents/verifier.in.json)):
  `invocation`, `section_id`, `body`, `claims` (1..200); optional `citations`, `evidence_pack`,
  `min_confidence`.
- **Out** ([`verifier.out.json`](../../packages/contracts/schemas/agents/verifier.out.json)):
  `section_id`, `section_status`, `verdicts` (1..200), `counts`, `requires_human_review`,
  `outcome`.
- **Stop condition** — a verdict per claim plus one for the section.
- **Why this shape.** The verifier is the **last gate before a human**, so its input carries no
  ruleset to reinterpret and no option to relax a threshold: `min_confidence` is supplied by
  policy and the verifier cannot move it. It may **demote** — supported → partial, partial →
  unsupported, anything → contradicted — and it may never promote. The mechanism is explicit: each
  `claimVerdict` has a `not` guard forbidding `support` and `inference_basis`, so an inferred claim
  cannot be laundered into an extracted one at the last step. `counts.uncited_sentences` is
  counted, never rewritten away. `requires_human_review` is raised when anything is contradicted
  or uncited, and never lowered.

## 7. The Decision Maker, and why it is not in the table above

The Decision Maker has no `.in`/`.out` pair because its output *is*
[`execution-plan.json`](../../packages/contracts/schemas/execution-plan.json): which workflow runs,
in what order, and why.

It selects; it never grants. The schema has no field for a role, a permission, an ACL, a tool, an
allowlist, a budget, a limit or a review waiver — and the absence is **enforced**, not merely
documented, by `additionalProperties: false` plus a `grantsNothing` guard that forbids 31 field
names (`role`, `permission`, `grant`, `scope`, `acl_override`, `capability`, `tool_allowlist`,
`budget`, `limits`, `max_tool_calls`, `skip_review`, `bypass_review`, `waive_review`, `override`,
`elevate`, `impersonate`, `service_account`, `credentials`, `api_key`, …) at **every level** of the
plan, including inside each step and inside `decision`. A compromised or prompt-injected planner
therefore cannot widen its own authority through its output.

Permissions come from the ACL, tools from the Tool Broker allowlist, budgets from the queue
message. `review_required` is a **required** boolean, so "nobody said" can never be read as "no
review needed", and `plan_hash` proves the plan executed is the plan validated.
`../../services/worker-agent/orchestrator/decision.py` mirrors the guard as an explicit forbidden
field set and raises `plan_step_outside_allowlist` for a step naming an agent outside the enum.

## 8. Limits and budgets in force

| Limit | Variable | Where it enters |
| --- | --- | --- |
| Concurrent runs | `AGENT_MAX_CONCURRENT_RUNS` | worker-agent config |
| Graph steps | `AGENT_MAX_GRAPH_STEPS` | `agent.runs.json` `budgets.max_graph_steps` |
| Tool calls | `AGENT_MAX_TOOL_CALLS` | `budgets.max_tool_calls` → `invocation.limits.max_tool_calls` |
| Node retries | `AGENT_MAX_NODE_RETRIES` | `budgets.max_node_retries` |
| Run timeout | `AGENT_RUN_TIMEOUT_SECONDS` | `budgets.run_timeout_seconds` → `limits.timeout_seconds` |
| Cost ceiling | — | `budgets.max_cost_micros` → `limits.max_cost_micros` |

The chain is one-way: queue message → orchestrator → `invocation.limits`. An agent reports `usage`
and can never raise a limit.

## 9. Gaps

**Missing contracts.**

1. **Evaluator — a hard gap.** `evaluator` is a member of the closed `agent` enum in *both*
   `execution-plan.json#/$defs/step` and `agui-event.json#/$defs/serverEvent`. A plan the schemas
   accept may name an `evaluator` step and the stream may announce it, while
   `schemas/agents/evaluator.in.json` and `evaluator.out.json` **do not exist**. Nothing stops a
   valid plan from reaching a node whose contract is undefined.
2. **Human Reviewer — shape without a schema.** The decision shape exists only as
   `components.schemas.ReviewDecision` inline in `api-v1.yaml` (`decision`, `reason_key`, `note`).
   It is not a reusable JSON Schema, so `finding.json`'s `review_record_id` and
   `export-manifest.json`'s `review` block cannot point at a definition of what a review record is.
3. **Ingestion/OCR and Retriever — category mismatch, not a missing file.** Neither is in the
   `agent` enum. Their contracts exist as *service* contracts: `queues/ocr.jobs.json` plus
   `schemas/document-ir.json` for Ingestion/OCR, `schemas/evidence-pack.json` for the Retriever.
   [`README.md`](README.md) section 4 (P1) lists both as agents needing an in/out pair; the schema
   set models them as services. The plan and the schemas disagree about what they are, and that
   disagreement should be resolved in the plan rather than papered over with two empty files.
4. **Supervisor** correctly has no pair — it is the graph, not a node.

**Schema-versus-code divergence: `structurer.out.json` and `ReportStructure`.**

`../../services/shared/docagent_shared/report.py` line 75 defines `ReportStructure`, the model the
Structurer implementation actually produces. The two shapes cannot round-trip in either direction:

| Field | `structurer.out.json` | `ReportStructure` |
| --- | --- | --- |
| `structure_id`, `template_id`, `sections`, `rationale_key` | required | required |
| `adapted` | optional | optional, defaults to `()` |
| `intent` | **absent** | **required** |
| `domain` | **absent** | **required** |
| `fallback_used` | **required** | **absent** |
| `outcome` | **required** | **absent** |

The model is `extra="forbid"` and the schema is `additionalProperties: false`, so neither can
absorb the other's fields. A payload the schema accepts fails the model for a missing `intent`; a
payload the model accepts fails the schema for a missing `fallback_used`. Resolving it is a
contract change under [`versioning-and-deprecation.md`](versioning-and-deprecation.md), because
adding required `intent`/`domain` to the schema is a MAJOR change while adding optional
`fallback_used`/`outcome` to the model is not.

A second, smaller divergence in the same file: `SectionSpec` (line 48) carries
`evidence_query`, derived from the user's question and therefore personal data, with `repr=False`.
The schema's `sectionSpec` has no such field and is strict. The schema is right to exclude it —
that field must not cross a contract boundary — but it means the model cannot be serialised onto a
contract boundary as-is, and nothing currently prevents that from being attempted.

**Published but unconsumed.** All five agent schema pairs, `_agent-envelope.json`, `claim.json`,
`finding.json` and `evidence-pack.json` generate TypeScript and Pydantic artefacts that no file in
`apps/` or `services/` imports. The one exception is `execution-plan.json`, whose guard is mirrored
in `orchestrator/decision.py`.

## 10. Related

- [`contract-register.md`](contract-register.md) · [`tool-broker-contract.md`](tool-broker-contract.md) · [`error-model.md`](error-model.md)
- [`retrieval-and-evidence-contracts.md`](retrieval-and-evidence-contracts.md) — the Evidence Pack these agents receive
- [`sse-and-agui-events.md`](sse-and-agui-events.md) — the events these steps emit
- [`../../services/worker-agent/`](../../services/worker-agent/) — the implementation
- [`../glossary.md`](../glossary.md) — the agent roster as the source names it
- [`../../evaluation/`](../../evaluation/) — schema-validity and tool-call accuracy metrics
