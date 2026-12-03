# 0004 - No generative LLM weights on the VPS by default
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, infra-ops, privacy officer, security reviewer
Spec sections: 00, 04, 07, 11, 14
Phase: P0

## Context

Spec section 04 opens with the constraint that shapes the whole LLM architecture: *"Dans le profil
8 Go / 4 vCPU sans GPU, le VPS n'héberge pas les poids des modèles génératifs par défaut : un LLM
local tourne sur une autre machine contrôlée par le client."* Section 11 repeats it as a deployment
property — *"aucun LLM génératif sur ce VPS par défaut"*.

The arithmetic is not close. The capacity policy keeps at least 1 GB of system RAM free and gives
CPU priority to the API, while PostgreSQL, Redis, RabbitMQ, VersityGW, the web unit, the API and an
OCR worker already share the 8 GB. A generative model worth using would claim several GB resident
and would compete for the same 4 vCPU as the OCR worker — the component section 11 restricts to
concurrency 1 precisely to protect the API.

The architectural consequence is that generation is **I/O**, not compute, from this host's point of
view. Section 07 makes the same observation about parallelism: *"Le LLM externe est majoritairement
I/O... Un LLM local consomme le CPU, la RAM ou le GPU de sa machine : sa concurrence est limitée
séparément."*

Section 04 does leave one door open, and it is a measured door, not a free one: a local endpoint on
the VPS itself is permitted *"seulement après mesure RAM/CPU"*.

What is *implemented* is the shape this forces, and it is visible in the code. The provider gateway
lives in the API unit ([`../../services/api/app/llm/`](../../services/api/app/llm/)) as an adapter
over an HTTP endpoint, and the agent worker reaches models only through injected ports:
[`../../services/worker-agent/orchestrator/ports.py`](../../services/worker-agent/orchestrator/ports.py)
states that no client is constructed there and none is a dependency, and
[`../../services/worker-agent/rag/embeddings.py`](../../services/worker-agent/rag/embeddings.py)
says the same for embeddings — *"no client is built here"*. A search of
`services/worker-agent` for a provider SDK import (`openai`, `anthropic`, `litellm`, `mistralai`,
`google.generativeai`, `cohere`, `ollama`) returns no match: the worker cannot call a model
directly even by accident, which is the property that makes "no weights here" enforceable rather
than aspirational.

## Decision

The VPS runs no generative LLM weights by default; every language model is reached over the network
through the LLM Adapter, and hosting a local endpoint on the VPS itself is permitted only after RAM
and CPU have been measured and recorded.

## Options rejected

- **Running a small generative model on the VPS by default** — breaches the free-RAM floor and
  competes with OCR for the 4 vCPU. A model small enough to fit comfortably would be too weak for
  the audit and multi-document synthesis tasks section 04 assigns to the reasoning class, so the
  cost would buy a capability nobody could use.
- **Buying a GPU host and making the local model the default** — changes the deployment profile the
  whole architecture is sized against, and makes a GPU machine a hard prerequisite for a product
  whose stated profile is a modest VPS. Available as a future ADR; not this one.
- **Making an external provider the default instead** — refused for a different reason: section 04
  requires that no external provider is active by default and that the tenant chooses
  ([`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md)). "No weights locally" must
  not become "content goes to a vendor automatically".
- **Letting the agent worker hold provider SDKs and keys so it can call models itself** — would put
  outbound credentials in the unit that processes untrusted document content, and would break the
  worker isolation rule in section 08 (outbound network closed except explicitly required
  destinations, distinct service identities and secrets). Keys stay server-side in the API plane,
  per the project rule that they never reach the browser, the logs or a prompt.

## Consequences

**Easier.** The VPS memory profile stays predictable, and the agent worker can be fully exercised in
tests with fake ports — no model, no network, no key. Model choice becomes a configuration and
contract question instead of a hosting question, which is what lets three provider modes coexist at
all.

**Harder.** Every generation is a network call, so latency, timeouts, retries and budgets are
first-class concerns rather than afterthoughts; a provider outage is a product outage for the
affected workflow, with [`../runbooks/07-llm-provider-outage.md`](../runbooks/07-llm-provider-outage.md)
as the response. Mode A also depends on a machine the operator does not control, so its availability
is the tenant's responsibility and must be stated as such.

**Must now be watched.**
- Resident memory and the free-RAM margin on the VPS, against
  [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) and
  [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md), with observations in
  [`../../infra/capacity/probe-log.md`](../../infra/capacity/probe-log.md).
- LLM call latency, token counts, error codes and provider cost — and only those. Section 10 limits
  an LLM trace to *"identifiants, modèle, nombre de tokens, durée, coût et code d'erreur
  uniquement"*; the prompt and the response are never recorded.
- The egress allowlist, since the only outbound destinations permitted are the activated provider
  endpoints: [`../../infra/docker/egress-allowlist.md`](../../infra/docker/egress-allowlist.md).
- That no provider SDK appears in a worker unit. This is a reviewable property of the dependency
  list, and it is the thing that would quietly rot first.

## Compliance impact

This decision adds **no sub-processor by itself** — it removes local hosting, it does not choose a
destination. Who receives document content, in which region, under which contract, is decided per
tenant in [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md), and that is where
the DPA, tenant authorisation, transfer guarantees and DPIA screening obligations sit.

Two rules from section 04 and section 08A-D carry directly into this one and must not be weakened by
the fact that generation is remote: **no automatic fallback** from a local model to an external
provider, or to a provider the tenant has not activated; and **no silent change** of region or
retention policy. A fallback that crossed those lines would be an unlawful transfer performed by a
retry handler.

Section 08A-E adds the default that makes mode A matter: for Sensitive documents, LLM and embedding
models are local by default, and an external provider requires an explicit, logged `tenant_admin`
decision plus human review. "Local" there means the tenant's own machine, not this VPS.

## Verification

- [`../../services/worker-agent/orchestrator/ports.py`](../../services/worker-agent/orchestrator/ports.py)
  and [`../../services/worker-agent/rag/embeddings.py`](../../services/worker-agent/rag/embeddings.py)
  — models are reached through injected ports and no client is constructed in the worker.
- [`../../services/worker-agent/tests/test_fake_port_conformance.py`](../../services/worker-agent/tests/test_fake_port_conformance.py)
  — the fakes used in tests satisfy the same protocols the real adapters must, which is what keeps
  the port boundary honest.
- [`../../scripts/vps-capacity-probe.sh`](../../scripts/vps-capacity-probe.sh) — the RAM and CPU
  measurement that would have to be produced before any local endpoint ran on this host.
- [`../runbooks/04-api-memory-pressure.md`](../runbooks/04-api-memory-pressure.md) and
  [`../runbooks/07-llm-provider-outage.md`](../runbooks/07-llm-provider-outage.md).
- A dependency review of each worker unit's requirements: no generative provider SDK.

## Related

- [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md) — who the model belongs to
- [`0011-litellm-deferred.md`](0011-litellm-deferred.md) — the gateway question this leaves open
- [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) — why the adapter
  sits in the API unit
- [`../../services/api/app/llm/README.md`](../../services/api/app/llm/README.md) — the provider
  gateway (spec 04)
