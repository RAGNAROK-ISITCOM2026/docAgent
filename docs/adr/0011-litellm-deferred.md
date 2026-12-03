# 0011 - LiteLLM deferred; the internal LLM Adapter stays
Status: proposed
Date: 2026-12-03
Deciders: architecture owner, backend lead, privacy officer, infra-ops
Spec sections: 02A, 04, 08A-D, 11
Phase: P1

> **This decision is DEFERRED, not accepted.** LiteLLM is neither adopted nor rejected. The record
> exists so that the question has a stated gate instead of being reopened from memory every quarter.

## Context

Section 02A describes the LLM Provider Gateway and then qualifies the implementation: *"Adapter
interne ; LiteLLM facultatif si gouvernance multi-provider nécessaire."* The source names the
component and attaches a condition — a **governance** need, not a convenience need.

That wording is precise and worth preserving. LiteLLM's value is in multi-provider governance:
unified model naming across vendors, key management, budget enforcement, routing, retries and cost
accounting in one place. The question is whether DocAgent's governance requirements exceed what the
internal adapter already does, because the requirements themselves are not optional — they come from
section 04: a model registry with capabilities, region, price, DPA, retention, training use and
transfer mechanism each carrying a verification date and source; per-tenant keys stored server-side
and injected at runtime; timeout, bounded retry, circuit breaker, per-tenant quota and output limit;
and no automatic, unauthorised fallback.

The reason this is not an easy yes is that DocAgent's governance model is unusual in a way a generic
gateway does not anticipate. Under [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md),
the provider is chosen **per tenant**, separately for generation and embeddings, and mode C is a
different *legal* arrangement from mode B — the operator becomes the engager of a further processor.
A gateway that makes providers interchangeable is designed to smooth over exactly the distinction
this architecture must keep sharp, and its most attractive feature, fallback routing, is the one
behaviour section 04 forbids outright.

What exists today is the internal adapter in
[`../../services/api/app/llm/`](../../services/api/app/llm/): `modes.py` for activation and the
three modes, `registry.py` for the model registry with verification dates,
`endpoints.py` for the SSRF defence on tenant-supplied endpoints, `router.py` and `gateway.py` for
task-class selection and the outbound call. It is *implemented* and covers the section 04
requirements. There is also a capacity dimension: a gateway in front of the adapter is another
process or another dependency inside the API unit, on a host that keeps 1 GB free and gives CPU
priority to the API ([`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md)).

## Decision

DocAgent keeps its internal LLM Adapter and does **not** adopt LiteLLM now; the question stays open
and is settled only by the gate below.

### Gate

LiteLLM is adopted only when **all** of the following hold, recorded in a superseding ADR:

1. A named governance requirement exists that the internal adapter cannot meet without
   disproportionate effort — a concrete requirement, not "more providers". Candidates: a provider
   count that makes per-provider adapter code the dominant maintenance cost, or a vendor API shape
   the adapter cannot normalise.
2. LiteLLM can be configured so that **no fallback crosses a provider or mode boundary** without an
   explicit, tenant-authorised activation, demonstrated by a test, not by a configuration flag.
3. It preserves per-tenant key isolation with keys injected at runtime and never logged, and emits
   no telemetry outside the VPS by default.
4. Its trace output can be constrained to the section 10 allowlist — identifiers, model, token count,
   duration, cost, error code — with **no prompt and no response** recorded anywhere, including any
   debug or spend-logging path.
5. Its resident memory and CPU cost are measured on this host and fit the budget in
   [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md).
6. Its licence is validated for the intended commercial, multi-tenant use.
7. If it is operated as a hosted service rather than self-hosted, the full sub-processor path is
   complete first: DPA, documented region, encryption, restricted access, proven erasure, tenant
   information and a DPIA screening update.

Any single failure leaves this ADR in force.

## Options rejected

- **Adopting LiteLLM now, pre-emptively** — adds a dependency that handles provider keys and sees
  every prompt, before a governance requirement exists that justifies it. Conditions 2 and 4 above
  would have to be verified anyway, so the work is not avoided by doing it earlier; only the risk is
  brought forward.
- **Rejecting LiteLLM permanently** — the source keeps it as an option, and the maintenance argument
  is real at a larger provider count. A permanent rejection would have to be re-argued from scratch,
  which is the folklore this ADR exists to prevent.
- **Adopting it only for cost accounting** — partial adoption still puts a third party in the
  outbound path and still requires conditions 2, 3 and 4. Cost accounting is already available from
  the registry and the trace fields section 10 permits
  ([`../../scripts/cost-report.sh`](../../scripts/cost-report.sh)).
- **Writing one adapter per provider with no shared abstraction** — the alternative to both options,
  and the one that actually rots. The internal adapter already provides the shared interface; this
  ADR is not an argument against abstraction, only against this particular dependency for now.

## Consequences

**Easier.** The outbound path stays short and auditable: the activation record, the registry, the
SSRF check, the call. Nothing between DocAgent and the provider can retry, reroute or log on its own
initiative, which is what makes "no silent transfer" a property of a small amount of readable code.

**Harder.** Every new provider shape is adapter work the team does itself — capability detection,
response validation, error mapping, token and cost accounting. If the provider count grows, this
becomes the dominant maintenance cost, and that growth is precisely condition 1 of the gate.

**Must now be watched.**
- The number of supported providers and the adapter code per provider. This is the leading indicator
  that condition 1 is approaching.
- Provider error and timeout rates, which would show the adapter's resilience falling short of what
  a mature gateway offers: [`../runbooks/07-llm-provider-outage.md`](../runbooks/07-llm-provider-outage.md).
- Registry completeness and verification dates:
  [`../../scripts/provider-registry-verify.sh`](../../scripts/provider-registry-verify.sh).

## Compliance impact

Deferring adds **no sub-processor, no transfer and no DPIA screening change** — which is the
compliance argument for deferring. Adopting LiteLLM later would change the data flow: if
self-hosted on the VPS it is a new component in the path that handles keys and sees prompts, and if
hosted it is a further processor, requiring the complete path in gate condition 7 and an update to
the published sub-processor list before activation.

Gate condition 4 is the one that would fail quietly. A gateway that logs prompts and responses for
spend attribution would breach section 10's rule that document content, prompts, LLM responses and
user questions are never logged — a rule that is **not disableable in production**. That has to be
proven absent, not assumed configurable.

## Verification

While this ADR stands:
- [`../../services/api/app/llm/README.md`](../../services/api/app/llm/README.md) and the modules
  under [`../../services/api/app/llm/`](../../services/api/app/llm/) remain the single outbound path.
- [`../../scripts/provider-registry-verify.sh`](../../scripts/provider-registry-verify.sh) — the
  governance fields the gateway would otherwise own.
- [`../../services/api/tests/security/`](../../services/api/tests/security/) — endpoint refusal and
  no-unauthorised-fallback behaviour.

If the gate is reached, the superseding ADR must attach: the named governance requirement, the
no-cross-boundary-fallback test, the trace-field audit showing no prompt or response is recorded,
the memory measurement on this host, and the licence conclusion.

## Related

- [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md) — the governance model a
  gateway would have to preserve
- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  why there is an outbound path at all
- [`0018-externalise-observability-stack-deferred.md`](0018-externalise-observability-stack-deferred.md)
  — the same gate pattern for a different off-VPS dependency
- [`../../services/api/app/llm/README.md`](../../services/api/app/llm/README.md) — the adapter that
  stays
