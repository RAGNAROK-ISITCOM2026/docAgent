# 0007 - Three LLM provider modes, with the platform key off by default
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, privacy officer, security reviewer, backend lead
Spec sections: 00, 04, 08, 08A-A, 08A-D, 08A-E, 12
Phase: P0

## Context

Section 04 makes provider choice a tenant decision rather than a platform one, separately for
generation and for embeddings, and defines exactly three modes:

- **mode A — local.** An OpenAI-compatible endpoint on a machine the tenant controls. *"Les textes
  restent sur l'infrastructure choisie par le client. Aucun transfert vers un fournisseur de
  modèle."*
- **mode B — the tenant's provider.** Any provider, with the tenant's own key and contract. *"Le
  tenant choisit, contracte et vérifie région, transfert, conservation et entraînement. DocAgent
  transmet sur son instruction documentée."*
- **mode C — the platform key.** *"Désactivé par défaut."* The operator supplies the key, and the
  provider becomes a sub-processor of the operator: *"DPA, autorisation du tenant et garanties de
  transfert obligatoires avant activation."*

The reason there are three and not one is that they are three different legal arrangements, not
three configuration conveniences. Under section 08A-A the tenant is the controller for its documents
and the operator is a processor; mode B keeps the provider relationship between the tenant and the
provider, while mode C inserts the operator as the party who engaged a further processor. That is a
materially different obligation, which is why the default is off.

Section 04 then attaches activation rules that are compliance controls: the screen shows provider,
endpoint, region, retention period, training use and a link to the terms, with anything unknown shown
as *"non vérifiée"*; a warning is displayed before activation; the `tenant_admin` confirms and the
date, author, provider and **the exact text shown** are logged as the tenant's instruction; there is
no automatic fallback to an external provider or to one the tenant has not activated; a
tenant-supplied endpoint must be HTTPS with private, loopback and metadata addresses refused and DNS
and redirects re-validated; and disabling a provider stops all new sending.

This is implemented in [`../../services/api/app/llm/`](../../services/api/app/llm/) and the code
mirrors the reasoning closely enough to quote.
[`../../services/api/app/llm/modes.py`](../../services/api/app/llm/modes.py) states that mode C is
*"off by default, and refused unless the operator enabled it and the tenant authorized it with a DPA
on file"*, and that an activation records the exact text the `tenant_admin` was shown, *"that record
is the tenant's documented instruction"*.
[`../../services/api/app/llm/registry.py`](../../services/api/app/llm/registry.py) carries a
verification date and source on every governance field and reports an unverified field as unverified
rather than as a reassuring default.
[`../../services/api/app/llm/endpoints.py`](../../services/api/app/llm/endpoints.py) is the SSRF
defence: HTTPS only, private/loopback/link-local/multicast/reserved/metadata addresses refused, DNS
re-resolved at connect time with the connection pinned to the validated address against rebinding,
and redirects re-validated in full.

## Decision

Each tenant chooses, separately for generation and for embeddings, between a local endpoint it
controls (A), its own provider and contract (B), or the platform key (C) — with no provider active by
default, mode C disabled until the operator has enabled it and the tenant has authorised it with a
DPA on file, and no automatic fallback between modes or to a provider the tenant has not activated.

## Options rejected

- **One platform provider for everybody** — the simplest product decision and the wrong legal one.
  It makes the operator the engager of a sub-processor for every tenant's documents, requires a DPA
  and transfer analysis before anyone can use the product, and removes the choice section 08A-D
  guarantees (*"L'utilisateur reste libre"*).
- **Local models only** — forecloses mode B and C entirely, and on a 0-GPU VPS would mean no
  generative capability at all unless every tenant runs their own inference host
  ([`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md)).
- **Automatic fallback from the local endpoint to an external provider on failure** — the single most
  tempting reliability feature in this design, and categorically refused. It would move document
  content to a destination the tenant did not choose, at the moment nobody is watching, decided by a
  retry handler. Section 04 forbids it and section 08A-D explains the cost: an unlawful transfer. A
  failed local call is an error, surfaced; see
  [`../runbooks/07-llm-provider-outage.md`](../runbooks/07-llm-provider-outage.md).
- **Trusting a tenant-supplied endpoint because the tenant supplied it** — a tenant-controlled
  string that the server will fetch is an SSRF primitive aimed at the VPS's own network and its
  cloud metadata service. Section 04 refuses private, loopback and metadata addresses and re-resolves
  DNS and redirects; a private local endpoint additionally requires `platform_admin` authorisation.
  *"En cas de doute, refus."*
- **Showing an unverified governance field as a sensible default** — the activation screen is the
  record of the tenant's instruction. Presenting an unverified retention period as if it were
  verified would make that record misleading, which is why the registry reports "unverified".
- **Holding provider keys in the worker that processes documents** — keys stay server-side in the
  API plane and are injected at runtime; they never reach the browser, a log or a prompt.

## Consequences

**Easier.** A tenant with strict requirements can use DocAgent with mode A and transfer nothing. The
activation record gives the operator the documented instruction section 08A-A requires, and
disabling a provider is a single switch that stops new sending.

**Harder.** Capability is no longer uniform: the model registry must detect per provider what is
actually supported — JSON schema output, tool calling, streaming, vision, embeddings, context length,
region and retention — and the agents must degrade honestly when a capability is absent rather than
assume it. Cost and budget tracking is per tenant and per provider. Operationally there is no single
provider to monitor, so an outage is per tenant.

**Must now be watched.**
- Provider, model, version, capabilities, region, price, DPA, retention, training use and transfer
  mechanism, each with a verification date and source:
  [`../../scripts/provider-registry-verify.sh`](../../scripts/provider-registry-verify.sh).
- Cost, latency, token counts and error codes per provider — and nothing else, per section 10.
  [`../../scripts/cost-report.sh`](../../scripts/cost-report.sh).
- That no fallback crosses a mode boundary. This is a behavioural property worth a dedicated test,
  because a well-meaning retry is how it would appear.
- The egress allowlist: only activated endpoints are reachable.
  [`../../infra/docker/egress-allowlist.md`](../../infra/docker/egress-allowlist.md).

## Compliance impact

This is the decision with the largest compliance surface in the repository.

**Roles.** Mode A: no model-provider transfer at all. Mode B: the contract is between the tenant and
the provider; the operator transmits on the tenant's documented instruction and remains responsible
for the security of the transmission, for its own default settings, and for flagging an instruction
that appears unlawful. Mode C: the provider is a **further processor of the operator**, requiring a
DPA, tenant authorisation and transfer guarantees before activation, plus publication in the
sub-processor list and notice to tenants before any change.

**Transfers.** Outside the EU/EEA, an adequacy decision or appropriate safeguards are required, per
section 08A-D. A change of region or retention policy may never happen silently.

**Sensitive data.** Section 08A-E sets the default that overrides convenience: for Sensitive
documents, LLM and embedding models are local by default, and an external provider requires an
explicit, logged `tenant_admin` decision plus human review. Unknown sensitivity is treated as
Sensitive. Without a recorded legal basis and purpose the corpus stays blocked in quarantine.

**Minimisation.** Only the necessary extracts are sent, with PII redaction per the tenant's policy.

**DPIA.** Activating mode C, or a tenant activating a new provider in mode B, is a new transfer of
personal data: provider, region and legal basis must be documented and the DPIA screening updated in
the same change. The Privacy Center must show which AI provider is currently active, per section 12.

Nothing in this ADR asserts that DocAgent is GDPR-compliant. It records requirements and the controls
that implement them; the legal validation belongs to the operator and each tenant.

## Verification

- [`../../services/api/app/llm/modes.py`](../../services/api/app/llm/modes.py) — mode C refused
  unless enabled and authorised; the activation record.
- [`../../services/api/app/llm/endpoints.py`](../../services/api/app/llm/endpoints.py) — the SSRF
  defence, with the rebinding and redirect cases.
- [`../../services/api/app/llm/registry.py`](../../services/api/app/llm/registry.py) — unverified
  governance fields reported as unverified.
- [`../../services/api/tests/security/`](../../services/api/tests/security/) — endpoint refusal,
  activation gating and no-fallback behaviour, run by
  [`../../scripts/test-security.sh`](../../scripts/test-security.sh).
- [`../../scripts/provider-registry-verify.sh`](../../scripts/provider-registry-verify.sh) — registry
  completeness and verification dates.
- [`../runbooks/12-provider-activation.md`](../runbooks/12-provider-activation.md) — the activation
  procedure and what must exist before it runs.
- [`../runbooks/07-llm-provider-outage.md`](../runbooks/07-llm-provider-outage.md) — the outage
  response that must not become a fallback.

## Related

- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  why every model is remote
- [`0011-litellm-deferred.md`](0011-litellm-deferred.md) — whether a third-party gateway should sit
  in front of these modes
- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — embeddings are personal data and follow
  these same rules
- [`../compliance/README.md`](../compliance/README.md) — roles, legal basis, transfers (spec 08A)
- [`../../services/api/app/llm/README.md`](../../services/api/app/llm/README.md) — the gateway module
