# 0016 - NLI deferred until a multilingual benchmark and a memory profile exist
Status: proposed
Date: 2026-12-03
Deciders: architecture owner, QA owner, RAG engineer, infra-ops
Spec sections: 00, 06, 11, 13, 14
Phase: P3

> **This decision is DEFERRED, not accepted.** Natural-language inference is neither adopted nor
> rejected. The gate below is what would settle it.

## Context

The source mentions NLI four times and keeps it optional every time. Section 06 lists it among the
Auditor's tools as *"NLI optionnel"* and among the Verifier's as *"NLI optionnel"*. Section 00 cites
the source's own heading *"NLI recommandé, pas obligatoire au MVP"*. Section 13 defers it explicitly:
*"NLI reste optionnel jusqu'à benchmark linguistique et profilage mémoire."* Section 14 places it in
P3, *"après mesure CPU/RAM et qualité"*.

Section 13 also does something more useful than deferring it — it says what NLI *is*, in a table
whose second column is what not to mistake it for. NLI *"Classifie relation premise/hypothesis :
entailment, contradiction, neutral"*, and it is **not** *"Un détecteur universel de vérité"*. The
same table says Faithfulness measures whether claims are supported by the retrieved context and is
not absolute proof of a document's truth, and that human review is not *"Une étape à supprimer par
un score automatique"*.

That framing is the real content of this ADR. An entailment classifier would be genuinely useful to
the Auditor, which must detect unsupported claims and contradictions, and to the Verifier, which
must check that a patch preserves meaning. But a classifier that is wrong in a predictable direction
is worse than no classifier, because it produces findings that look mechanical and authoritative. In
particular, section 06 constrains the Auditor not to turn an absence of evidence into proof of
falsehood — and *neutral* is exactly the class that is easiest to misread as *contradiction* when a
model is applied outside its training distribution.

Which brings the language question to the front. DocAgent's corpora are French, Modern Standard
Arabic and bilingual documents (sections 03 and 13). Multilingual NLI quality is uneven across
languages and much weaker on Arabic than on English in most published models, and a classifier that
performs well on one language and poorly on another, inside one pipeline, produces a quality
difference between tenants that nobody sees until someone complains.

The second constraint is the usual one: a transformer classifier is resident memory and CPU inference
on a host with 8 GB, 0 GPU, a 1 GB free-RAM floor and an OCR worker restricted to concurrency 1.
Section 11's prohibition on running unmeasured models locally applies here as directly as it does to
reranking in [`0015-hybrid-search-and-reranking-deferred.md`](0015-hybrid-search-and-reranking-deferred.md).

What exists in the repository is the *space* for it, not the thing: the harness and datasets plan an
NLI suite behind a flag and an NLI contradiction set
([`../../evaluation/harness/README.md`](../../evaluation/harness/README.md),
[`../../evaluation/datasets/README.md`](../../evaluation/datasets/README.md)), and the shared package
plans an optional NLI result type added only after the benchmark and the memory profile
([`../../services/shared/README.md`](../../services/shared/README.md)). None of it is implemented,
and the Auditor and Verifier work without it using deterministic validators, exact matching, an
evidence checker and the LLM Adapter.

## Decision

The Auditor and the Verifier operate without an NLI model; adopting one is deferred until the gate
below is met, and in no case will an NLI verdict replace a human review or convert a *neutral*
classification into a contradiction finding.

### Gate

A superseding ADR may adopt NLI only with all of the following recorded:

1. A **multilingual benchmark** on a representative annotated set covering French, Modern Standard
   Arabic and bilingual documents, built from synthetic or genuinely anonymised documents per section
   13, with per-language scores reported separately — never a single averaged score that hides the
   weakest language.
2. Per-language precision and recall for the *contradiction* class specifically, since a false
   contradiction is the expensive error: it creates a finding a human must disprove.
3. A **memory and CPU profile on this host**: resident memory, inference time per claim/evidence pair,
   and the effect on API P95 and on OCR contention, against
   [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) and
   [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md). Section 11's rule
   against unmeasured local models is not satisfied by a published benchmark from elsewhere.
4. A defined behaviour for *neutral* that cannot become a contradiction finding, respecting section
   06's limit on the Auditor.
5. Confirmation that no NLI verdict removes or downgrades a human review that policy imposes
   ([`0013-mandatory-human-review.md`](0013-mandatory-human-review.md)).
6. If the classifier is hosted rather than local: the full provider path under
   [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md), because premise and
   hypothesis are document content — activated provider, documented region and legal basis, DPA where
   the operator engages it, local by default for Sensitive documents, and a DPIA screening update.
7. The licence of the chosen model validated for the intended commercial, multi-tenant use.

## Options rejected

- **Adopting a multilingual NLI model now** — would run an unmeasured model on a constrained host and
  would apply uneven per-language quality to tenants' findings. Section 13 defers it for exactly
  these two reasons.
- **Adopting NLI for French only, with it disabled for Arabic** — superficially attractive and
  quietly unfair: two tenants get different audit depth with no visible explanation, and a bilingual
  document gets inconsistent treatment within one file.
- **Using a generative LLM as an entailment judge instead** — a different technique with the same
  obligations, no better calibrated, harder to measure, and billed per call. It also sends premise and
  hypothesis to a provider, so it carries gate condition 6 without the determinism that would justify
  it. If it is ever proposed, it needs its own benchmark.
- **Treating the Faithfulness metric as a substitute** — section 13's table separates them
  deliberately: Faithfulness measures support by retrieved context, not entailment, and neither is a
  truth detector.
- **Rejecting NLI permanently** — the source recommends it and places it in P3. A permanent rejection
  decided without the benchmark is the same unmeasured decision, inverted.

## Consequences

**Easier.** The agent worker stays free of model weights and stays fully testable with fake ports
([`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md)).
Auditor and Verifier findings come from deterministic validators and explicit evidence comparison, so
every finding can be explained to a reviewer without reference to a classifier's confidence.

**Harder.** Semantic contradiction detection is weaker than it would be with a good entailment model:
numeric, date and field-level inconsistencies are caught by rules, but a paraphrased contradiction
across two paragraphs may not be. The honest mitigation is the one section 06 and section 13 already
require — the Auditor reports unsupported claims as unsupported rather than as false, and human
review arbitrates.

**Must now be watched.**
- Auditor finding quality and the human override rate on findings, aggregated and never per person
  ([`../../evaluation/harness/agent_quality/README.md`](../../evaluation/harness/agent_quality/README.md)).
- Faithfulness and citation accuracy, which cover adjacent ground
  ([`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md)).
- Whether a multilingual annotated set covering Arabic actually becomes available — gate condition 1
  is the real blocker here, more than the memory profile.

## Compliance impact

Deferring adds **no store, no sub-processor, no transfer and no DPIA screening change**.

Adoption would. A local classifier adds memory and CPU but no recipient; a hosted one adds a
recipient for document content, with activation, legal basis, region, DPA and DPIA screening as
preconditions, and section 08A-E's default that Sensitive documents use local models.

One obligation does not move either way, and this ADR states it so that no future adoption can read
it differently: NLI is **not** a basis for an automated decision. Section 08A-H requires real human
review for any decision with legal or significant effect, and section 13 lists "a step to be removed
by an automatic score" as the wrong reading of human review. An entailment verdict may inform a
finding's severity; it may never be the reason a review did not happen.

## Verification

While this ADR stands:
- [`../../services/worker-agent/agents/README.md`](../../services/worker-agent/agents/README.md) —
  the Auditor and Verifier contracts, operating without NLI.
- [`../../evaluation/harness/agent_quality/README.md`](../../evaluation/harness/agent_quality/README.md)
  — the finding-quality metrics that would have to improve to justify adoption.
- [`../../evaluation/datasets/README.md`](../../evaluation/datasets/README.md) — where the
  contradiction set would live, and the rule that it is synthetic or genuinely anonymised.

If the gate is reached, the superseding ADR must attach the per-language benchmark, the
contradiction-class precision and recall, the memory and CPU profile measured on this host, the
*neutral* handling rule, the licence conclusion, and — for a hosted model — the provider and transfer
analysis.

## Related

- [`0013-mandatory-human-review.md`](0013-mandatory-human-review.md) — the review no score replaces
- [`0015-hybrid-search-and-reranking-deferred.md`](0015-hybrid-search-and-reranking-deferred.md) —
  the same gate pattern for retrieval models
- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  why a model on this host needs a measurement first
- [`../../evaluation/README.md`](../../evaluation/README.md) — the roles of RAGAS, Faithfulness, NLI,
  business rules and human review (spec 13)
