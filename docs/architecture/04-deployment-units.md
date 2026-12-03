# 04 — Deployment units

> Spec sections: 02A, 11
> Status: **specified. Nothing is deployed** — no image is built, no stack has been brought up,
> no runner is registered.
> Phase: P0

14 logical services ([`03`](03-logical-services.md)) map onto **7 groupings** at launch, inside the
6–8 target. Boundaries are modules and permissions, not necessarily containers.

## The mapping

Unit names below are the actual service keys in `../../infra/compose/compose.yaml`.

| Grouping | Compose services | Logical services it carries | Why grouped |
|---|---|---|---|
| `web` | `web` | Web / BFF | One Next.js process. Never runs OCR, RAG batch, or a long generation. |
| `edge-auth` | `edge-auth`, `tinyauth` | Identity Edge | The proxy and the authenticator share one trust boundary and one release cadence. |
| `api` | `api`, `migrations` (one-shot) | API & Policy, Realtime Gateway, Document Service, LLM Provider Gateway, Privacy Service | One ACL implementation, one request context, one error envelope. Splitting them would duplicate the policy layer — the opposite of safe. |
| `worker-ocr` | `worker-ocr` | Ingestion & OCR | Separate because its memory profile and concurrency are unlike anything else. Concurrency 1 at start. |
| `worker-agent` | `worker-agent` | Agent Orchestrator, Agent Runtime, Knowledge / RAG, Export | Agents are graph nodes with their own contracts and permissions — **never network microservices**. |
| data services *(grouping, not a unit name)* | `postgres`, `redis`, `rabbitmq`, `versitygw` | — | Stateful backing services, grouped for operational convenience only. |
| observability *(grouping, not a unit name)* | — | Observability | Alloy exists as configuration in `../../infra/observability/alloy`. **It is not in `compose.yaml`.** |

⚠️ **Correction to this folder's README.** `README.md` §3 lists `data` and `observability` among
compose unit names. No compose service is literally named either one; they are groupings. Use the
service keys above when referring to something runnable.

Networks: `docagent-internal`, `docagent-edge`, `docagent-egress` — so only units that need egress
have it. See [`08-trust-boundaries.md`](08-trust-boundaries.md).

Unmapped: GitHub Documentation (logical service 12) has no unit — it is absent and disabled by
default.

## Extraction criteria

Extract a logical service into its own unit only when it needs **independent scaling, security,
availability, or release cadence**. Nothing else qualifies — not tidiness, not a diagram.
Never turn an individual agent into a network microservice.

Likely future extractions and their triggers:

| Candidate | Trigger |
|---|---|
| Knowledge / RAG out of `worker-agent` | Indexing competes with agent runs for the 8 GB envelope |
| Qdrant as a unit | Vector volume outgrows the envelope; it stays optional and never the source of truth for ACL or versions |
| Export out of `worker-agent` | Renderers arrive and their memory profile conflicts with agent runs |
| Realtime Gateway out of `api` | Long-lived connection count starves API request handling |

Record any extraction here with the trigger that caused it (P3 item in `README` §4).

## ⚠️ Two confirmed deployment blockers

1. **`web` can never become healthy.** `compose.yaml:180` probes
   `http://127.0.0.1:3000/api/health`. That route does not exist — `apps/web` exposes
   `app/healthz`, and there is no `app/api/health`. The probe never passes, so `web` stays
   unhealthy and every `depends_on: service_healthy` waiting on it deadlocks. `compose.yaml:148`
   probes the same path on `tinyauth`, already flagged there with a `TODO(probe)` marker.
2. **`edge-auth` cannot start with its own Caddyfile.** `../../infra/docker/edge-auth.Dockerfile:73`
   builds from stock `caddy:2.9.1-alpine` with **no `xcaddy` stage**, so the
   `github.com/mholt/caddy-ratelimit` module is absent. `../../apps/edge-auth/caddy/Caddyfile:40`
   orders the `rate_limit` directive, and Caddy then fails with "unknown directive" — loudly, by
   design, rather than silently dropping the login rate limit.

Both are `../../infra/` fixes, not architecture changes. They are recorded here because they block
the first bring-up of this mapping.

## Stale comment, not fixed here

`compose.yaml:3-4` states "The repo is pre-code: no application source and no built image exists
yet." Source now exists across `services/`, `apps/` and `packages/`; only the no-built-image half
still holds. The file is owned by `../../infra/` and is not edited from this folder.

## Related

- [`03-logical-services.md`](03-logical-services.md) · [`09-capacity-model.md`](09-capacity-model.md)
- [`../../infra/README.md`](../../infra/README.md) · [`../runbooks/README.md`](../runbooks/README.md)
- [`../adr/README.md`](../adr/README.md)
