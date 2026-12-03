# 0013 - Human review is mandatory whenever a result can affect a person
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, privacy officer, security reviewer, QA owner
Spec sections: 06, 07, 08, 08A-E, 08A-H, 12, 13
Phase: P1

## Context

Section 06 gives the Human Reviewer a contract like every other actor, and its limits clause is the
strongest sentence in that section: authorisation is verified **at the moment of approval**, and
review is mandatory *"si le résultat peut affecter une personne (emploi, notes, crédit, santé,
droits), avec pouvoir réel de modifier la décision et possibilité de contester."*

Three requirements are packed into that phrase, and each one fails differently if it is dropped:

1. **Mandatory where impact is possible** — the trigger is the *possibility* of affecting a person,
   not a confidence score and not the severity the system assigned itself.
2. **Real power to change the decision** — a reviewer who can only acknowledge is a rubber stamp.
   Section 08A-H requires explanation and the possibility to contest alongside it.
3. **Authorisation checked at approval time** — not when the suggestion was created. A reviewer's
   role may have been revoked, or the document's ACL changed, in between.

Section 08A-H ties it to Article 22: *"Aucune décision produisant un effet juridique ou important
sans revue humaine réelle ; explication et contestation possibles."* Section 08A-E adds human review
to the Sensitive-data path, where an external provider may be used only on an explicit, logged
`tenant_admin` decision. Section 13 closes the loophole from the metrics side, listing "a step to be
removed by an automatic score" as the **wrong** way to read what human review is.

The repository carries the rule into the orchestrator rather than into prose:
[`../../services/worker-agent/orchestrator/decision.py`](../../services/worker-agent/orchestrator/decision.py)
defines `REVIEW_IMPOSED_INTENTS` — audit, risk and decision intents — with the comment that *"A
result that can affect a person is reviewed by a human who can change the decision."* The planner
cannot clear that flag ([`0012-deterministic-decision-maker.md`](0012-deterministic-decision-maker.md)),
and section 07 orders the graph so the exporter waits for the required approval. On the API side the
approval path is in [`../../services/api/app/policy/`](../../services/api/app/policy/) with the
decision written to the audit journal, and section 12 specifies the Review Queue and the
*"journal d'approbation"* that make the decision attributable and timestamped.

## Decision

Any result that can affect a person — employment, grades, credit, health, rights — requires approval
by a human reviewer who can change or reject it, with the reviewer's authorisation checked at the
moment of approval, the decision recorded with its author and timestamp, and no automatic score,
agent output or plan able to remove that requirement.

## Options rejected

- **Review above a confidence or severity threshold only** — makes the safeguard a function of the
  system's own self-assessment, which is exactly what fails when the system is confidently wrong.
  Section 13 names this misreading explicitly. Thresholds are useful for *prioritising* a queue; they
  may not gate whether review happens.
- **Review as an opt-in tenant setting** — would let the obligation be configured away. A tenant may
  add review where policy does not impose it; it may not remove review where policy does. Section 06
  says *"imposée par les règles"*.
- **Acknowledge-only review** — satisfies the letter and defeats the purpose. Article 22's protection
  is meaningful only if the reviewer can reach a different outcome, which is why the contract says
  *"pouvoir réel de modifier la décision"*.
- **Checking authorisation when the suggestion was produced** — the subtle version of the failure. A
  run may be queued for hours; a role may be revoked, a document frozen under a restriction request,
  or an ACL changed in that window. The check belongs at the approval call, which is also why the ACL
  predicate runs before **and after** the approval operation.
- **Letting the Editor apply patches directly for convenience** — refused by section 06: the Editor
  never modifies the original, and *"aucun patch n'est publié sans validation requise"*. The only
  paths that change an original are GDPR rectification and erasure through the Privacy Service, both
  explicit and traced.
- **Treating absence of evidence as a finding the system can act on** — section 06 forbids the
  Auditor from turning missing evidence into proof of falsehood, and section 05 requires an
  *"preuve insuffisante"* answer below the relevance threshold. Human review is where that ambiguity
  is resolved, not an automatic resolution step.

## Consequences

**Easier.** The system has a defined place to stop, which makes it safe for the agents to be
assertive: the Editor can propose a confident patch and the Auditor can raise a serious finding
because neither is the last word. The audit journal gets an attributable human decision for every
impactful outcome, which is the evidence an Article 22 explanation is built from.

**Harder.** Throughput now depends on reviewer availability, so the Review Queue becomes a product
surface that needs assignment, prioritisation and visible ageing (section 12). The review step is
also the place where pressure to "speed things up" will concentrate, and this ADR is the record that
says no — a review removed to improve a metric is a control removed, not an optimisation.

**Must now be watched.**
- Human override rate, aggregated and never per person. Section 08A-I is explicit that decision
  journals serve security, audit and evidence and *"pas d'évaluation ni de classement des salariés"*.
  [`../../evaluation/harness/agent_quality/README.md`](../../evaluation/harness/agent_quality/README.md).
- Review queue depth and age — a queue nobody drains is a denial of the safeguard by other means.
- That no export or publication path can complete without the required approval.
- That authorisation is re-evaluated at approval, including for a document frozen under a
  restriction request (*"ni LLM, ni RAG, ni export"*).

## Compliance impact

This is the control that implements **Article 22** in DocAgent, together with the explanation and
contestation requirements of section 08A-H, and it participates in the **Article 9/10** path of
section 08A-E for Sensitive documents.

Approvals are personal data about the reviewer: who decided what, when. They are audit material and
are retained accordingly — the audit journal is kept for 12 months and **pseudonymised** rather than
deleted on erasure, so the fact that a decision was taken survives while the content it concerned
does not. Access to nominative journals is restricted to the `auditor` role and is itself logged. See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

No store, sub-processor or transfer is added by this ADR, and no DPIA screening change is triggered —
but the inverse matters: a DPIA under section 08A-K is more likely to be required precisely where this
control applies, since evaluation of persons is one of its named triggers. Section 08A-I also requires
that users are informed before the journals are used and that local employment law is verified by the
tenant.

## Verification

- [`../../services/worker-agent/orchestrator/decision.py`](../../services/worker-agent/orchestrator/decision.py)
  — the intents where review is imposed by rule.
- [`../../packages/contracts/tests/test_execution_plan_grants_nothing.py`](../../packages/contracts/tests/test_execution_plan_grants_nothing.py)
  — a plan cannot create rights, and therefore cannot authorise its own approval.
- [`../../services/api/tests/security/`](../../services/api/tests/security/) — authorisation checked
  at approval time, including the revoked-role and frozen-document cases.
- [`../../services/worker-agent/tests/test_pipeline_end_to_end.py`](../../services/worker-agent/tests/test_pipeline_end_to_end.py)
  — the exporter waits for the required approval.
- [`../../services/api/app/policy/README.md`](../../services/api/app/policy/README.md) — roles, ACL
  ordering and the authorization audit.
- [`../runbooks/08-suspected-cross-tenant-leak.md`](../runbooks/08-suspected-cross-tenant-leak.md) —
  the response when an approval or read appears to have crossed a boundary.

## Related

- [`0012-deterministic-decision-maker.md`](0012-deterministic-decision-maker.md) — the planner that
  may never remove this step
- [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md) — Sensitive documents, human
  review and provider choice
- [`0016-nli-deferred.md`](0016-nli-deferred.md) — why no automatic entailment check replaces review
- [`../../services/worker-agent/agents/README.md`](../../services/worker-agent/agents/README.md) —
  the Human Reviewer contract (spec 06)
- [`../compliance/README.md`](../compliance/README.md) — subject rights and automated decisions
  (spec 08A-H)
