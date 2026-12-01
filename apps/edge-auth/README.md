# edge-auth — reverse proxy and Tinyauth forward-auth boundary

> Deployment unit: edge-auth
> Spec sections: 08, 08A, 02A, 11
> Phase: P0

## 1. Responsibility

`edge-auth` is the single public door. It terminates TLS, performs a forward-auth call to
Tinyauth for every request that needs a session, and only then forwards the request inward
with a small, fixed set of identity headers that it alone is allowed to set. It is also the
component that removes identity headers a client tried to inject. It is intentionally small:
no business logic, no document access, no database beyond Tinyauth's own session store.

Keycloak is explicitly **not** used in this VPS variant. Tinyauth behind a reverse proxy is
the chosen design. A future move to Keycloak would be an IAM architecture change — new trust
model, new token format, new session and group semantics — not a drop-in replacement of this
container.

**Owns**
- TLS termination, HSTS, cipher policy, certificate renewal.
- Routing: `/` → `web`, `/api/v1/*` → API unit, `/ws/*` → Realtime Gateway.
- The forward-auth decision loop and the login/logout redirect flow.
- Stripping every client-injected `Remote-*` and identity header before forwarding.
- The secure session cookie and session revocation on user departure.
- Group membership exposed to downstream units, and the MFA requirement for admin roles.

**Does not own**
- Business authorization: tenant, document, action and role checks — `../../services/api/`.
- Product surfaces and the BFF — `../web/`.
- Audit storage, quotas, idempotence — `../../services/api/`.
- Disk encryption, backup and host hardening — `../../infra/`.

## 2. Planned structure

```
apps/edge-auth/
├── proxy/
│   ├── static.yml                   # entrypoints, TLS resolver, access-log format
│   └── dynamic/
│       ├── routers.yml              # host rules -> web, /api/v1 -> api, /ws -> realtime
│       ├── mw-forward-auth.yml      # forward-auth address + authResponseHeaders allowlist
│       ├── mw-strip-identity.yml    # delete client Remote-*/X-Forwarded-User/-Groups
│       ├── mw-security-headers.yml  # HSTS, frame-ancestors, referrer, no third-party
│       ├── mw-ratelimit.yml         # per-IP login and API rate limits
│       └── tls.yml                  # min TLS 1.2, cipher suites, cert paths
├── tinyauth/
│   ├── config.yml                   # session lifetime, cookie flags, MFA policy
│   ├── users.yml                    # account source; secrets injected, never in git
│   ├── groups.yml                   # platform_admin, tenant_admin, editor, reviewer,
│   │                                # reader, auditor
│   └── data/                        # persistent SQLite volume on encrypted disk
├── policy/
│   ├── trusted-proxies.md           # proxy network CIDR + change/review procedure
│   ├── header-allowlist.md          # exact identity headers accepted downstream
│   ├── mfa-requirements.md          # admin MFA scope + Tinyauth support verification
│   └── session-revocation.md        # departure runbook: disable account, kill sessions
├── compose.edge-auth.yml            # proxy + Tinyauth wiring, non-root, read-only rootfs
├── .env.example                     # variable NAMES only, never values
└── Dockerfile                       # pinned image digests, no shell tooling in final layer
```

Environment variable names (values live outside the repository):
`EDGE_PUBLIC_HOSTNAME`, `EDGE_TLS_CERT_PATH`, `EDGE_TLS_KEY_PATH`,
`EDGE_TRUSTED_PROXY_CIDR`, `TINYAUTH_FORWARD_AUTH_URL`, `TINYAUTH_SESSION_SECRET`,
`TINYAUTH_SESSION_TTL_MINUTES`, `TINYAUTH_MFA_REQUIRED_GROUPS`, `TINYAUTH_DB_PATH`,
`WEB_UPSTREAM_URL`, `API_UPSTREAM_URL`, `REALTIME_UPSTREAM_URL`.

## 3. Interfaces & contracts

**Inbound**
- Public `443/tcp`. Port `80/tcp` exists only to redirect to HTTPS.
- Browser session cookie, set by Tinyauth, scoped to `EDGE_PUBLIC_HOSTNAME`.

**Outbound**
- Forward-auth sub-request to `TINYAUTH_FORWARD_AUTH_URL` on the private network.
  A `2xx` authorizes; a `401`/`302` triggers the login redirect; anything else fails closed.
- Proxied request to `web`, the API or the Realtime Gateway on the private network, carrying
  exactly the headers in `policy/header-allowlist.md` — for example `Remote-User`,
  `Remote-Groups`, `Remote-Email-Hash`, `X-Request-Id` — all set by the proxy, none copied
  from the client.

**Events**
- Access-log lines with `correlation_id` (seeded as `X-Request-Id` when absent), status,
  latency and route. Auth denials are logged as security events.
- No document event, no payload body, no cookie value and no email address is ever logged.

## 4. Implementation plan

### P0
- [ ] TLS termination with HTTP→HTTPS redirect, HSTS, TLS 1.2 minimum, automated renewal.
- [ ] Routers for `web`, `/api/v1/*` and `/ws/*`; everything else returns 404 at the edge.
- [ ] Forward-auth middleware attached to every authenticated router; health probes excluded.
- [ ] Strip middleware deletes `Remote-User`, `Remote-Groups`, `Remote-Email`, `Remote-Name`,
      `X-Forwarded-User`, `X-Forwarded-Groups` and any other `Remote-*` on ingress — applied
      **before** forward-auth, so an injected header can never influence the decision.
- [ ] Trusted-proxy network defined; `web` and the API bind to the private network only and
      reject identity headers from any other source.
- [ ] Session cookie: `Secure`, `HttpOnly`, `SameSite=Lax`, host-scoped, finite TTL, no
      persistent "remember me" by default.
- [ ] MFA enforced for `platform_admin` and `tenant_admin`; **verify** that the pinned
      Tinyauth version actually supports MFA and record the verified version and evidence in
      `policy/mfa-requirements.md`. If support is absent, the admin surface stays closed —
      fail closed, do not ship admin access without a second factor.
- [ ] Session revocation procedure: disable the account, invalidate stored sessions, confirm
      the next request is redirected to login; scripted and tested.
- [ ] Tinyauth SQLite volume on encrypted disk, backed up with a distinct key, restore tested.
- [ ] Containers run non-root with read-only root filesystem and no Docker socket.
- [ ] Security headers that forbid third-party resources; verify no tracker or external font.

### P1
- [ ] WebSocket upgrade path validated through forward-auth, including heartbeat survival.
- [ ] Per-IP and per-account login rate limiting with lockout and alerting.
- [ ] Periodic access review export: accounts, groups, last login.

### P3
- [ ] Documented IAM migration assessment if Keycloak is ever considered, treated as an
      architecture change with its own ADR in `docs/adr/`.

## 5. Rules & constraints

- Only the proxy may assert identity. Any `Remote-*` or identity header present on an
  inbound public request is deleted, never forwarded, never trusted.
- Downstream units accept identity headers exclusively from `EDGE_TRUSTED_PROXY_CIDR`.
  A request arriving from anywhere else is unauthenticated by definition.
- Fail closed: if Tinyauth is unreachable or returns an unexpected status, the request is
  refused. There is no bypass mode, no "allow on auth timeout", no emergency open route.
- MFA is mandatory for `platform_admin` and `tenant_admin`. Tinyauth MFA support must be
  verified against the pinned version before those roles are usable.
- `platform_admin` gets no tenant content access from this layer; it only grants a session.
  Content access remains a business decision made by the API, time-boxed and logged.
- Strictly necessary cookies only. No analytics, no third-party resource, no external font,
  no CDN — the public surface loads from this origin alone.
- Never log API keys, cookie values, document content, prompts, user questions, filenames or
  emails. Pseudonymise user identifiers in access logs; this is not disableable in production.
- Keycloak is not part of this variant. Do not add OIDC client config, realm imports or
  token introspection here on the assumption that it is "already planned".
- TLS everywhere a service leaves the VPS; the private network carries no plaintext identity
  assertion outside the host.

## 6. Definition of Done

- [ ] Header allowlist and forward-auth contract documented and versioned in `policy/`.
- [ ] Tests: forward-auth accept/deny, header-injection rejection, cookie flags, TLS policy,
      rate limit, WS upgrade, auth-service-down fails closed.
- [ ] Access logs carry `correlation_id`, pseudonymised identifiers and no personal data.
- [ ] Timeouts for the auth sub-request, bounded retries and connection limits defined.
- [ ] Metrics: auth success/denial rate, P95 auth latency, active sessions, TLS handshake
      errors — with acceptance evidence recorded.
- [ ] Operator doc plus rollback procedure (previous proxy config, previous image digest).
- [ ] Retention/erasure tables updated for sessions and access logs; account deletion removes
      the Tinyauth account and all its sessions.
- [ ] MFA support verification evidence attached for the pinned Tinyauth version.

## 7. Related

- [`../web/`](../web/README.md) — consumer of the identity headers asserted here.
- [`../../services/api/`](../../services/api/README.md) — business authorization and ACL.
- [`../../infra/compose/`](../../infra/compose/README.md) — networks, volumes, encrypted disks.
- [`../../docs/runbooks/`](../../docs/runbooks/) — revocation, certificate and rollback runbooks.
- [`../../docs/adr/`](../../docs/adr/) — IAM decisions, including the Tinyauth-over-Keycloak choice.
- Spec sections: 08 (authentication, trusted proxies, MFA, isolation), 08A (cookies, notice,
  account deletion), 02A (Identity Edge service), 11 (Tinyauth on a constrained VPS).
