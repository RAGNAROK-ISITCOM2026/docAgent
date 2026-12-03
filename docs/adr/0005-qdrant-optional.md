# 0005 - Qdrant stays optional and separately activatable
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, RAG engineer, infra-ops, privacy officer
Spec sections: 00, 01, 02A, 05, 09, 11, 14
Phase: P0

## Context

Qdrant is the only data store the source marks as optional, and it marks it that way consistently:
the section 01 diagram labels it *"Qdrant (option)"*, the section 02A catalogue says *"Qdrant
externalisé ou activé après benchmark"*, section 09 lists it as *"Qdrant (option)"*, and section 11
makes the condition explicit — *"Ne l'activer que si le RAG est nécessaire et les ressources
mesurées."* Section 05 closes with the operating decision: start with a small corpus and a single
embedding profile, and *"héberger Qdrant séparément si la mémoire ou le disque deviennent
contraignants."*

Two constraints meet here. The first is capacity: a vector index is a resident-memory component on a
host that must keep 1 GB free, and it grows with the corpus rather than with traffic. The second is
phase ordering: RAG is P2, and section 14 is explicit that P2 does not start before P0 is
measurably done. An index activated early is an index holding memory for a capability nobody is
using yet.

The third constraint is the one that is easiest to get wrong. Section 09 states what Qdrant must
never be: *"Source de vérité sur ACL et versions."* Vectors are a search accelerator; the
authoritative tenant, ACL and version facts stay in PostgreSQL
([`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md)).
Section 05 reinforces it from the privacy side: *"Les vecteurs sont traités comme des données
personnelles : même ACL, conservation et effacement que le document."*

What is *implemented* reflects the optionality honestly. Retrieval in
[`../../services/worker-agent/rag/retrieval.py`](../../services/worker-agent/rag/retrieval.py) goes
through an injected `VectorStorePort` rather than a Qdrant client, so the RAG unit imports and tests
with no index running; the ACL filter is built before the search in
[`../../services/worker-agent/rag/filters.py`](../../services/worker-agent/rag/filters.py) and the
returned chunks are re-checked afterwards. On the deployment side, Qdrant is a **separate compose
overlay**, [`../../infra/compose/compose.qdrant.yaml`](../../infra/compose/compose.qdrant.yaml), not
a service in the base stack — activation is an explicit act, which is what "optional" has to mean
operationally. Nothing here is *deployed*.

## Decision

Qdrant remains an optional component, absent from the base deployment and activated only through its
own overlay once the RAG need is real and the memory and disk cost have been measured on this host;
it is never the source of truth for ACL or versions, and is externalised rather than grown in place
if the VPS profile tightens.

## Options rejected

- **Qdrant in the base stack from P0** — holds resident memory for a P2 capability, against a policy
  that keeps 1 GB free, and invites indexing a corpus before the chunking and embedding profile
  contract is stable. Section 14's ordering exists to prevent exactly this.
- **No vector index at all; keyword search only** — would not satisfy the Evidence Pack contract in
  section 05, which requires scored passages with page and block citation for a Q&A over documents.
  The source keeps Qdrant as the designated index, optional in deployment but not replaced.
- **pgvector inside PostgreSQL instead** — tempting because it removes a container, and it is a
  legitimate future ADR. It is not this decision: the source names Qdrant, and putting vector search
  into the source-of-truth database makes the index share the connection pool and the memory the
  capacity policy is keeping small for the API, while blurring the section 09 boundary that keeps
  ACL and versions out of the index.
- **An external managed vector service** — moves embeddings, which are personal data under section
  05, off the VPS to a sub-processor. That needs a DPA, a documented region, encryption, restricted
  access and proven erasure first, per the section 10 gate. Self-hosting Qdrant on another machine
  the operator controls is the cheaper form of the same externalisation.
- **Treating Qdrant metadata as the ACL** — refused by section 09. Filters in the index are a
  performance and defence-in-depth measure; the authoritative check is the predicate in
  [`../../services/api/app/policy/acl.py`](../../services/api/app/policy/acl.py), before and after.

## Consequences

**Easier.** The base stack stays within budget and the RAG code stays testable without
infrastructure. Activation and deactivation are reversible operations on an overlay, with
[`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md) as
the procedure, so "move it off the VPS" is a planned operation rather than an emergency.

**Harder.** Two code paths must stay honest: the one with an index and the one without. A retrieval
request when no index is active must fail or degrade explicitly — the degradation behaviour is
exercised by
[`../../services/worker-agent/tests/test_pipeline_degradation.py`](../../services/worker-agent/tests/test_pipeline_degradation.py)
— and must never silently return an empty Evidence Pack that a generation step then treats as "no
contradictions found". Section 05's low-relevance rule is the same instinct: below the threshold the
answer is *"preuve insuffisante"*.

**Must now be watched.**
- Resident memory and disk of the index once activated, against
  [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md), with the trigger to
  externalise written down rather than improvised.
- Retrieval quality, because an index that is cheap and wrong is worse than none:
  [`../../evaluation/harness/rag_quality/README.md`](../../evaluation/harness/rag_quality/README.md).
- **Point deletion actually working**, per tenant and document, with a control search afterwards —
  section 08A-G requires the check, not just the delete.
- Inter-tenant isolation at the index boundary:
  [`../../services/worker-agent/tests/test_inter_tenant_isolation.py`](../../services/worker-agent/tests/test_inter_tenant_isolation.py).

## Compliance impact

Activating Qdrant is a **new store holding personal data**, so it may not be activated before it
appears in the retention and erasure tables — vectors inherit the document's retention period, and
erasure means deleting points by `tenant_id` and `document_id` followed by a verification search. See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md). Under the ADR rules in
[`README.md`](README.md), enabling an optional component is itself an ADR, so activation produces a
record of its own that supersedes the "not activated" state described here.

Indexing is not automatic. Section 05 requires indexing **only documents whose RAG the tenant has
enabled** — *"jamais tout le corpus par défaut"*. Indexing also sends text to an embedding provider,
so the provider rules of [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md)
apply to embeddings exactly as they do to generation, including the section 08A-E default that
Sensitive documents use local embeddings.

Running Qdrant off the VPS is a transfer to a sub-processor: DPA, documented and validated region,
encryption, restricted access and proven erasure before activation, plus a DPIA screening update.
Rectification has a consequence here too, per section 08A-H: a corrected value means the superseded
version is excluded from RAG and from exports, which means its points are removed, not merely
outranked.

## Verification

- [`../../services/worker-agent/rag/tests/test_retrieval.py`](../../services/worker-agent/rag/tests/test_retrieval.py)
  — filtered retrieval against the vector-store port.
- [`../../services/worker-agent/tests/test_inter_tenant_isolation.py`](../../services/worker-agent/tests/test_inter_tenant_isolation.py)
  — no cross-tenant retrieval.
- [`../../services/worker-agent/tests/test_pipeline_degradation.py`](../../services/worker-agent/tests/test_pipeline_degradation.py)
  — behaviour when retrieval is unavailable or returns too little.
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — no trace of the test
  document in any active store, the vector index included once it is active.
- [`../runbooks/14-move-qdrant-or-observability.md`](../runbooks/14-move-qdrant-or-observability.md)
  — the activation and externalisation procedure.

## Related

- [`0014-chunking-and-embedding-profile-versioning.md`](0014-chunking-and-embedding-profile-versioning.md)
  — what gets indexed, and how a reindex is possible at all
- [`0015-hybrid-search-and-reranking-deferred.md`](0015-hybrid-search-and-reranking-deferred.md) —
  the retrieval refinements that stay deferred
- [`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md) —
  why the index is never authoritative
- [`../../services/worker-agent/rag/README.md`](../../services/worker-agent/rag/README.md) — the RAG
  module (spec 05)
