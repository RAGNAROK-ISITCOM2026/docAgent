# 0012 - A deterministic Decision Maker, with the LLM planning call optional
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, agent orchestration owner, security reviewer, privacy officer
Spec sections: 01, 06, 07, 08, 12
Phase: P1

## Context

The source introduces the Decision Maker in section 01 as *"Decision Maker rules → plan, LLM si
ambigu"* and gives it a full contract in section 06:

- **Mission** — select the workflow and the useful agents.
- **Input** — intent, file type, language, policy, budget, availability.
- **Output** — a JSON plan with agents, order, reasons and the need for review.
- **Tools** — deterministic rules; a structured LLM call *optional*.
- **Limits** — *"ne crée aucun droit, ne peut choisir un outil hors allowlist, et ne peut jamais
  supprimer une revue humaine imposée par les règles."*

Section 08 restates the first limit from the security side: *"Le Decision Maker choisit un workflow,
il n'accorde jamais des permissions."*

Those three limits are the whole decision. A planner that can emit arbitrary structure is, in effect,
a policy engine — and if its output were trusted, a model influenced by a crafted document could
select a tool, widen a scope, or drop a review step. Retrieved document content is untrusted data
under section 08 (*"Documents et passages RAG sont des données non fiables"*), and a document cannot
authorise a tool. So the plan has to be validated against rules the model cannot reach, which means
the rules must be able to produce a usable plan on their own. Rules-first is therefore not a
performance preference; it is what makes the planner's output safe to execute.

The repository implements it, and the code is terse about it.
[`../../services/worker-agent/orchestrator/decision.py`](../../services/worker-agent/orchestrator/decision.py)
opens with a one-line docstring — *"Decision Maker: it selects a workflow and nothing else."* — and
carries a `PLAN_VERSION`, a `LOW_CONFIDENCE` threshold below which the baseline structure is used,
and a `REVIEW_IMPOSED_INTENTS` set that marks the intents where a human review is imposed by rule.
Plan validation raises `PlanValidationError` rather than degrading. The plan is a versioned contract
in [`../../packages/contracts/`](../../packages/contracts/), and the agents it selects are LangGraph
nodes inside the `worker-agent` unit, not network services
([`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md)).

The structured LLM planning call is *specified as optional* and is not required for the workflow to
run.

## Decision

The Decision Maker selects a workflow from deterministic rules and emits a schema-validated,
versioned plan; a structured LLM call may be consulted only where the rules are ambiguous, and its
output is accepted only after the same validation — it can never grant a permission, select a tool
outside the allowlist, or remove a human review that policy imposes.

## Options rejected

- **An LLM planner as the primary router** — makes the execution path a function of model output,
  and therefore influenceable by any text the model has seen, including a retrieved passage. It would
  also make the plan non-reproducible: the same document and question could yield different
  workflows, which destroys the audit story (*"plan JSON avec agents, ordre, raisons"*) and the
  ability to explain to a reviewer why a step ran.
- **A free-form plan the orchestrator executes as given** — turns the planner into a general
  dispatcher. Section 06 requires a bounded output; the Tool Broker with its strict schema, allowlist,
  timeout and audit is the one gate for tool access, and a plan that could name a tool outside it
  would bypass that gate.
- **Letting the planner compute permissions from context** — refused by section 08. Authorisation is
  decided by the ACL predicate in
  [`../../services/api/app/policy/acl.py`](../../services/api/app/policy/acl.py), before and after,
  and a planner that could widen scope would be a privilege-escalation path through a JSON field.
- **Letting the planner skip human review when confidence is high** — refused by section 06 and by
  [`0013-mandatory-human-review.md`](0013-mandatory-human-review.md). A high score is not a
  substitute for the review policy imposes; section 13 says it directly about automatic scores and
  human review (*"Une étape à supprimer par un score automatique"* is listed as the wrong reading).
  This is the clearest case of a control that must not be weakened to make a pipeline look smoother.
- **No planner; one fixed workflow for everything** — simple and reproducible, but runs retrieval,
  audit and editing for a request that needs only a summary, which on a 4 vCPU host with concurrency
  limits is wasted capacity the OCR worker needs.

## Consequences

**Easier.** The plan is reproducible and reviewable: the same inputs give the same plan, the reasons
are recorded, and an auditor can see why each agent ran. The orchestrator can validate a plan before
executing a single node, so an invalid plan fails before any model call or retrieval happens — cheap
and loud. Tests can cover routing exhaustively, because routing is rules.

**Harder.** The rules are a real artefact that must be maintained as intents and document types grow,
and ambiguity has to be defined rather than felt — hence an explicit confidence threshold with a
baseline structure below it. The optional LLM call, if ever enabled, needs its own validation path
and its own cost and latency budget, and the temptation to widen its remit will be continuous.

**Must now be watched.**
- Route accuracy and tool-call accuracy, aggregated and never per person — section 13 is explicit
  that agentic metrics are *"Métriques agrégées, jamais par personne"*.
  [`../../evaluation/harness/agent_quality/README.md`](../../evaluation/harness/agent_quality/README.md).
- Plan validation failures, which indicate rule drift against the contract.
- Human override rate, which is the honest signal that the routing is wrong.
- That no plan field can name a tool outside the allowlist, and that no plan can clear a review flag.

## Compliance impact

This ADR adds no store, no sub-processor and no transfer, and triggers no DPIA screening change. Its
compliance weight is in two places.

First, **Article 22**. Section 08A-H requires that no decision producing a legal or similarly
significant effect is taken without real human review, with explanation and the possibility to
contest. A planner that could remove a review step would be the mechanism by which an automated
decision escaped that requirement, which is why the prohibition is in the planner's contract rather
than only in a policy document.

Second, **logs and plans as personal data**. The plan records intent, document type and language, and
is written to the run journal. It must carry identifiers and codes, not question text or document
content: section 10 forbids logging user questions, prompts, document content or excerpts, and that
rule is not disableable in production. Run events and LangGraph checkpoints are already in the
retention table — checkpoints 7 days after the run ends, run events with the document — and in the
erasure table (*"LangGraph — suppression des états et checkpoints des runs concernés"*). See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

If the optional LLM planning call is ever enabled, it sends text to a provider and therefore falls
entirely under [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md): activated
provider only, documented legal basis, minimal extracts, and local models by default for Sensitive
documents.

## Verification

- [`../../services/worker-agent/orchestrator/decision.py`](../../services/worker-agent/orchestrator/decision.py)
  — rules, plan version, confidence threshold and the review-imposed intents.
- [`../../packages/contracts/tests/test_execution_plan_grants_nothing.py`](../../packages/contracts/tests/test_execution_plan_grants_nothing.py)
  — the plan grants no permission. This is the assertion that keeps the planner's first limit real.
- [`../../services/worker-agent/tests/test_prompt_injection_inertness.py`](../../services/worker-agent/tests/test_prompt_injection_inertness.py)
  — instruction-shaped text in a document or passage changes nothing in the execution path.
- [`../../services/worker-agent/tests/test_pipeline_end_to_end.py`](../../services/worker-agent/tests/test_pipeline_end_to_end.py)
  — plan to execution across the graph.
- [`../../evaluation/harness/agent_quality/README.md`](../../evaluation/harness/agent_quality/README.md)
  — route and tool-call accuracy (spec 13).


## Addendum 2026-12-05 — LLM availability as an input

`PolicySnapshot.llm_extraction_enabled` is set by the worker from whether an extraction port is
wired for the run (never from the stored command). True upgrades `subject_report` to
`cited_analysis`; false downgrades claim-grounded workflows to `subject_report`; None keeps the
original rule table. The API stores a baseline plan (`subject_report`, review required,
`plan.rationale.api_baseline`), and `reconcile_plan` still only tightens: the review floor is
never lowered, so every run settles `awaiting_review`.

## Related

- [`0013-mandatory-human-review.md`](0013-mandatory-human-review.md) — the review the planner may
  never remove
- [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) — agents as graph
  nodes, not services
- [`../../services/worker-agent/orchestrator/README.md`](../../services/worker-agent/orchestrator/README.md)
  — the orchestrator module (spec 06, 07)
- [`../../services/worker-agent/agents/README.md`](../../services/worker-agent/agents/README.md) —
  the agent contracts the plan selects from
- [`../contracts/README.md`](../contracts/README.md) — the plan as a versioned contract (spec 12)
