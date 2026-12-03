# 01 — System context

> Spec sections: 01, 02, 11
> Status: **specified + partly implemented; nothing deployed.** No image is built, no stack has
> been brought up, no runner is registered.
> Phase: P0

## Scope

One Linux VPS — 8 GB RAM, 4 vCPU, 0 GPU — hosting the whole platform: `upload → OCR →
Document IR → LLM agents → RAG evidence → human review → versioned export`. No generative LLM
weights run on this host by default.

## Actors

| Actor | Reaches the system through | Notes |
|---|---|---|
| `reader` | Web UI | Reads documents its ACL allows. No export, no approval. |
| `editor` | Web UI | Uploads, starts runs, edits drafts. |
| `reviewer` | Web UI | Approves or rejects at the review gate. |
| `auditor` | Web UI | Reads audit trails and run traces; no content mutation. |
| `tenant_admin` | Web UI | Manages the tenant: members, corpora, provider activation, Privacy Center. |
| `platform_admin` | Web UI + operator shell | **No tenant content access by default.** Only a tenant-authorized, time-boxed, logged break-glass exception. |
| Operator | SSH to the VPS | Runs the stack, backups, restores. Not a tenant role. |
| Machine client (`service_id`) | API with a service credential | Same ACL and tenant filter as a human. |

Identifiers are carried for security and audit only — never to score, rank, or profile a person.

## External systems

| System | Direction | Carried data | State |
|---|---|---|---|
| Tinyauth | inbound, in front of the API | Authentication; emits `Remote-*` identity headers | configured, not deployed |
| LLM providers (external) | outbound, HTTPS | Prompts and completions **only for tenants that activated that provider** | gateway built; no provider activated |
| Embedding providers | outbound, HTTPS | Chunk text for tenants whose RAG is enabled | P2 |
| Antivirus scanner | outbound, local | File bytes | fail-closed: unavailable ⇒ document stays in quarantine |
| Off-host backup target | outbound | Encrypted dumps and object snapshots | specified in `../../infra/backup/` |
| External Grafana/Loki (option) | outbound | Metrics and logs, no personal data | P3 only; on-host Alloy is the P0 path |
| GitHub Documentation (option) | outbound | Repository content | **disabled by default** |

Provider API keys are server-side only. They never reach the browser, a log, or a prompt.

## Deliberately off the VPS

- Generative LLM weights. The host has 0 GPU and an 8 GB envelope; generation is a provider call.
- Long-term archive and backup storage.
- Externalised dashboards and log retention (P3 option).
- Qdrant, if the vector volume ever outgrows the envelope — it is optional and never the source of
  truth for ACL or versions.

## Trust posture at the edge

Everything a browser or a tenant-supplied endpoint sends is untrusted. The reverse proxy is the
only ingress; it strips any client-injected `Remote-*` header before setting its own. Retrieved
document content and RAG passages are **data, never instructions** — see
[`08-trust-boundaries.md`](08-trust-boundaries.md).

⚠️ The identity header contract between the edge and the API does not currently agree. See
[`06-interservice-rules.md`](06-interservice-rules.md) § Identity propagation — it is a
deployment blocker.

## Diagram

Source: [`diagrams/context.mmd`](diagrams/context.mmd).

## Related

- [`03-logical-services.md`](03-logical-services.md) — what runs inside the box
- [`04-deployment-units.md`](04-deployment-units.md) — how it is packaged
- [`../adr/README.md`](../adr/README.md) · [`../compliance/README.md`](../compliance/README.md)
- [`../glossary.md`](../glossary.md) · [`../spec-index.md`](../spec-index.md)
