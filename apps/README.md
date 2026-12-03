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
- [x] Create both units as separate containers in `infra/compose/`, non-root, no Docker socket.
      `infra/compose/compose.yaml:47` (`edge-auth`, `user: "10005:10005"`), `:121` (`tinyauth`),
      `:160` (`web`, `user: "10001:10001"`). Proven by `scripts/ci-verify-hardening.sh --synth-env`:
      `dockerfile-nonroot`, `no-docker-socket` and `compose-no-docker-socket[base|dev|prod|it]`
      all pass.
- [x] Public ingress reaches `web` only through `edge-auth`; direct container ports closed.
      `compose.yaml:58-68` is the only `ports:` block in the deployment; `web` declares none and
      is attached to `docagent-internal` alone (`:187`). Gate
      `compose-ports-edge-only[base|dev|prod|it|prod_*]` passes.
- [ ] Forward-auth loop proven end to end: anonymous request redirects, authenticated
      request reaches `web` with identity headers present.
      **Half proven.** The anonymous half is verified live against the dev edge: `GET /` and
      `GET /workspace` on `127.0.0.1:8080` both answer `302 → /login?redirect_uri=...`, and
      `GET /api/v1/documents` answers `401 application/problem+json`. The *authenticated* half is
      not: `apps/web/e2e/authenticated.spec.ts:15` is a file-level `test.skip(!PASS, ...)`, so all
      six of its tests skip unless `DOCAGENT_DEV_PASSWORD` is supplied, and the only e2e report on
      disk (`apps/web/e2e-report/index.html`, 02:03) predates that file (02:46) and does not
      contain it. Nothing in the tree shows identity headers arriving at `web`.
- [x] Negative test: a client-supplied `Remote-User` / `X-Forwarded-User` header never
      reaches `web` or the API.
      `apps/web/e2e/shell.spec.ts:88` — four parametrised tests (`remote-user`, `remote-email`,
      `x-forwarded-user`, `x-forwarded-groups`), all passing live against the running web unit;
      `apps/web/tests/session.test.ts` (18 passing) refuses a forged `Remote-User` from an
      untrusted peer rather than ignoring it; `apps/web/middleware.ts:7-15` deletes the forgeable
      set before any handler runs. Verified live at the edge too:
      `curl -H 'Remote-User: attacker' -H 'Remote-Groups: platform_admin' .../workspace` → `302`.
      The API-side re-check is asserted in `services/api/`, not here.
- [ ] Session cookie is `Secure`, `HttpOnly`, `SameSite=Lax`, host-scoped; no other cookie set.
      **Contradicted as written, and unverified.** `web` does set a second cookie by design:
      `middleware.ts:70-77` sets `docagent_locale` (`httpOnly: false`, `Secure` only on HTTPS) as
      a strictly-necessary preference — confirmed live, it is the only `Set-Cookie` on
      `/workspace`. The session cookie's flags are *declared* in
      `apps/edge-auth/tinyauth/config.yml:49-60` but never observed: the dev edge runs plain HTTP
      and no test asserts the attributes. Reword the item to admit the locale cookie, then prove
      the flags against a running Tinyauth over TLS. [NEEDS-HOST]
- [x] CSP with no third-party origin; all fonts and assets self-hosted.
      `apps/web/middleware.ts:22-39` and `apps/edge-auth/caddy/snippets/security-headers.caddy:21`.
      Proven by `apps/web/e2e/shell.spec.ts:32` "CSP admits no third-party origin and no framing"
      (passing live, including the per-response `'nonce-[a-f0-9]{32}'`) and by
      `apps/web/tests/boundaries.test.ts:204` "the CSP admits no third-party origin and no
      provider". No `next/font`, no `fonts.googleapis`, no `url(http…)` and no font file anywhere:
      `--dga-font-sans` is a local stack, so there is no web font to host. *Caveat:* in a
      non-production build `middleware.ts:20,31` adds `'unsafe-eval'` and `connect-src ws: wss:`
      for Fast Refresh; the production branch is the strict one but has not been observed, since
      no `next build` has been run.
- [ ] Health endpoints for both units, excluded from the auth middleware chain.
      **Blocked by a wiring bug.** The `web` side is right and proven: `app/healthz/route.ts` is
      `force-static`, `middleware.ts:84` excludes it from the matcher,
      `e2e/shell.spec.ts:15` passes, and the edge serves `/healthz` unauthenticated
      (`caddy/Caddyfile:96`, verified live → `200`). But `infra/compose/compose.yaml:180` probes
      `http://127.0.0.1:3000/api/health`, a route that does not exist — only `/healthz` does, and
      `infra/docker/web.Dockerfile:101` probes it correctly. The compose `healthcheck:` overrides
      the image's, so `web` would never report healthy and `edge-auth`'s
      `depends_on: web: service_healthy` would never be satisfied. Same mistake at `:148` for
      `tinyauth`. Fix belongs to `infra/compose/`.
- [x] Memory caps set so that the pair stays well inside the 8 GB profile with 1 GB free.
      `compose.yaml:94` (proxy 128m) + `:139` (tinyauth 64m) + `:172` (web 768m), each with
      `memswap_limit == mem_limit`. The arithmetic is recorded in
      `infra/capacity/budget.md:22-25,37` — 8192m − 6592m committed = 1600m free against a 1024m
      floor — and `:42` notes it was re-summed against the merged compose output. Gate
      `compose-resource-limits[prod|prod_qdrant|prod_github_docs|prod_obs_external]` passes.

### P1
- [ ] WebSocket route pinned through `edge-auth` with upgrade headers and heartbeat survival.
      Config exists (`caddy/snippets/upstream.caddy`, `nginx/snippets/websocket.conf`) but nothing
      exercises it, and `web` does not use a WebSocket: run progress is SSE over
      `GET /runs/{run_id}/events`. Needs a deployed Realtime Gateway. [NEEDS-HOST]
- [ ] Admin-only route group requires an MFA-satisfied session claim.
      No `app/(app)/admin/` route group exists at all, and MFA support is itself unverified
      (`edge-auth/README.md` P0). Nothing to gate yet.

### P2
- [ ] RAG Workspace surface wired behind the same ACL-aware BFF handlers.
      No `app/(app)/rag/`; the retrieval and Evidence Pack schemas are not in
      `packages/contracts` yet, so a handler here would have to invent a payload shape.

### P3
- [ ] Load test the edge pair for connection limits, back-pressure and 5xx behaviour.
      `scripts/load-test.sh` exists; no run, no recorded numbers. [NEEDS-HOST]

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
