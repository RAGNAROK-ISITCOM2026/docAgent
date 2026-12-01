# apps — user-facing deployment units (web + edge-auth)

> Deployment unit: web + edge-auth
> Spec sections: 02, 02A, 08, 11, 12
> Phase: P0

## 1. Responsibility

`apps/` holds the only two deployment units that terminate user traffic. `edge-auth` is the
network and identity boundary (TLS, Tinyauth forward-auth, identity-header hygiene);
`web` is the Next.js App Router application plus its server-only BFF. Everything a browser
can reach passes through these two containers, and nothing else in the repository is exposed
to the public network. Both are deliberately thin: they translate between a browser session
and the versioned FastAPI contract, and they carry no document intelligence of their own.

**Owns**
- The public HTTPS surface, TLS termination and the forward-auth loop.
- Browser session semantics: secure session cookie, login redirect, logout, revocation.
- The 10 product surfaces of spec 12 and their App Router routing.
- The server-only BFF boundary where provider API keys and service credentials stay.
- Strictly-necessary cookies only, and the no-third-party-resource rule for the front end.

**Does not own**
- Business authorization, tenant/document ACL, quotas, idempotence — `services/api/`.
- OCR, Document IR, parsing — `services/worker-ocr/`.
- LangGraph orchestration, agents, retrieval, export generation — `services/worker-agent/`.
- Shared request/response/event schemas — `packages/contracts/`.
- Design tokens and shared components — `packages/ui/`.
- Datastores, queues, object gateway — `infra/compose/` and `db/`.

## 2. Planned structure

```
apps/
├── README.md                  # this index
├── web/                       # deployment unit "web": Next.js App Router + BFF
│   ├── README.md              # surfaces, BFF boundary, i18n, a11y, WS client
│   ├── app/                   # route groups: (public), (app), api (BFF handlers)
│   ├── components/            # surface-scoped composition over @docagent/ui
│   ├── lib/                   # server-only API client, session, i18n, AG-UI codec
│   ├── hooks/                 # run stream, diff selection, citation targeting
│   └── Dockerfile             # non-root, standalone output
└── edge-auth/                 # deployment unit "edge-auth": proxy + Tinyauth
    ├── README.md              # forward-auth flow, header stripping, MFA, sessions
    ├── proxy/                 # static + dynamic reverse-proxy configuration
    ├── tinyauth/              # Tinyauth config, groups, persistent SQLite volume
    ├── policy/                # trusted proxies, header allowlist, revocation runbook
    └── compose.edge-auth.yml  # container wiring for the edge pair
```

## 3. Interfaces & contracts

**Inbound**
- `edge-auth`: public `443/tcp` only. Host-based routers forward `/` to `web`,
  `/api/v1/*` to the API unit, `/ws/*` to the Realtime Gateway.
- `web`: requests arriving from the trusted proxy network, carrying the identity headers
  asserted by `edge-auth` after a successful forward-auth decision.

**Outbound**
- `web` → FastAPI over the private network: `DOCAGENT_API_BASE_URL`, versioned `/v1/*`
  REST only. Every call propagates `tenant_id`, `user_id`, `job_id`, `run_id`,
  `correlation_id`.
- `web` → Realtime Gateway WebSocket: `DOCAGENT_WS_URL`, authorized per `run_id`.
- `edge-auth` → Tinyauth forward-auth endpoint on the private network.

**Events**
- AG-UI frames (run/step lifecycle, progress, errors, completion, approval prompts)
  flow API → `web` → browser. Frame types are declared in `packages/contracts/`.
- No business event originates in `apps/`; the UI only issues commands
  (`start`, `approve`, `reject`, `cancel`) that the API validates.

## 4. Implementation plan

### P0
- [ ] Create both units as separate containers in `infra/compose/`, non-root, no Docker socket.
- [ ] Public ingress reaches `web` only through `edge-auth`; direct container ports closed.
- [ ] Forward-auth loop proven end to end: anonymous request redirects, authenticated
      request reaches `web` with identity headers present.
- [ ] Negative test: a client-supplied `Remote-User` / `X-Forwarded-User` header never
      reaches `web` or the API.
- [ ] Session cookie is `Secure`, `HttpOnly`, `SameSite=Lax`, host-scoped; no other cookie set.
- [ ] CSP with no third-party origin; all fonts and assets self-hosted.
- [ ] Health endpoints for both units, excluded from the auth middleware chain.
- [ ] Memory caps set so that the pair stays well inside the 8 GB profile with 1 GB free.

### P1
- [ ] WebSocket route pinned through `edge-auth` with upgrade headers and heartbeat survival.
- [ ] Admin-only route group requires an MFA-satisfied session claim.

### P2
- [ ] RAG Workspace surface wired behind the same ACL-aware BFF handlers.

### P3
- [ ] Load test the edge pair for connection limits, back-pressure and 5xx behaviour.

## 5. Rules & constraints

- No route handler in `web` runs OCR, RAG batch work or a long generation. The UI issues a
  command, FastAPI creates the job, RabbitMQ makes it durable, workers execute, events
  stream back. A request that would block for minutes is an architecture bug, not a timeout
  to raise.
- Provider API keys, service tokens and datastore credentials never exist in client code.
  No secret is ever exposed through a `NEXT_PUBLIC_*` variable.
- Only the proxy may assert identity. `web` and the API accept identity headers exclusively
  from the trusted proxy network and strip anything client-injected.
- Never log cookies, document content or excerpts, prompts, LLM responses, user questions,
  filenames or emails. Not disableable in production.
- The UI may hide a capability for clarity, but authorization is always decided server-side;
  a hidden button is not a permission check.
- Strictly necessary session cookies only — no analytics, no tracker, no third-party resource.
- Fail closed: an unverifiable session, an unknown sensitivity level, or a missing legal
  basis yields a blocked surface with an explicit reason, never a degraded "best effort".

## 6. Definition of Done

- [ ] Inbound/outbound contract documented and versioned against `packages/contracts/`.
- [ ] Unit, integration, security (header injection, cookie flags, CSP) and edge-case tests.
- [ ] Structured logs carry `correlation_id` and `run_id` and contain no personal data.
- [ ] Request timeouts, memory caps, bounded retries and per-tenant quota behaviour defined.
- [ ] Metrics exported (request rate, P95, auth denials, WS connections) with acceptance evidence.
- [ ] Operator doc and rollback procedure for both units in `docs/runbooks/`.
- [ ] Retention/erasure tables updated for any state these units persist (sessions only).
- [ ] Cross-tenant leak test and no-personal-data-in-logs test both green.

## 7. Related

- [`web/`](./web/README.md) — Next.js App Router + BFF.
- [`edge-auth/`](./edge-auth/README.md) — reverse proxy + Tinyauth forward-auth.
- [`../services/api/`](../services/api/README.md) — API & Policy, Realtime Gateway, Privacy Service.
- [`../packages/contracts/`](../packages/contracts/README.md) — shared schemas and event types.
- [`../packages/ui/`](../packages/ui/README.md) — design tokens and shared components.
- [`../infra/compose/`](../infra/compose/README.md) — deployment units and networks.
- Spec sections: 02 (Next.js vs FastAPI split), 02A (service catalogue, deployment units),
  08 (security and identity), 11 (VPS constraints), 12 (application contracts).
