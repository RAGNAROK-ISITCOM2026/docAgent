---
name: llm-gateway
description: Provider rules — the three tenant modes, model registry, capability detection, SSRF defence on tenant endpoints, no silent fallback, cost control. Use when touching services/api/app/llm or adding a provider.
---

# LLM gateway

Read `services/api/app/llm/README.md`. Every language call goes through this adapter — no agent
calls a provider directly.

## Three modes
- **A — Local.** An OpenAI-compatible endpoint on a machine the client controls. On the VPS itself
  only after measuring RAM and CPU.
- **B — The tenant's provider.** Any provider, with the tenant's own key and contract. The tenant
  is responsible for region, transfer, retention and training terms.
- **C — Platform key.** Disabled by default. The provider becomes the operator's sub-processor:
  DPA, tenant authorization and transfer guarantees are required before activation.

No external provider is active by default.

## Registry
Provider, model, version, capabilities, region, price, DPA, retention, training use and transfer
mechanism — each with the date and source of verification. Unverified reads "non vérifiée", never
a guess.

## Capabilities to detect, not assume
Chat completion · JSON schema · tool calling · streaming · vision · embeddings · context length ·
region and retention.

## Selection
By task: an economy model for simple extraction and classification, a reasoning model for complex
audit and multi-document synthesis, a fast model for short rewrites. Not one model for everything.

## Tenant-supplied endpoints
HTTPS only. Private, loopback and metadata addresses refused. Redirects and DNS re-resolved at call
time. A private local endpoint needs `platform_admin` approval. In doubt, refuse.

## Hard rules
- Keys encrypted per tenant, injected at runtime, never in the browser or a log.
- Timeout, bounded retry, circuit breaker, per-tenant quota, output cap.
- Responses validated against their schema; tool calls checked against a server-side allowlist.
- No automatic fallback to another provider, region, or retention policy. A fallback is explicit
  and authorized or it does not happen.
- Send the minimum necessary excerpt, with PII redaction per tenant policy.
- Deactivating a provider stops all new sends immediately.
