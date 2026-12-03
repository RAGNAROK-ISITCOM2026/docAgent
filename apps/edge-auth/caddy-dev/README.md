# apps/edge-auth/caddy-dev

## 1. Responsibility

The identity edge for a **developer workstation**, and nothing else. It terminates plain HTTP on
loopback `:8080`, asks Tinyauth who the caller is, and forwards inward with the same header
allowlist the VPS edge uses. The production edge is [`../caddy`](../caddy); this directory never
ships and is never referenced by `infra/compose/`.

## 2. Structure

```
caddy-dev/
  Caddyfile   # single file; snippet defined before first use, as Caddy requires
  README.md
```

## 3. Interfaces & contracts

Inbound: `http://127.0.0.1:8080`. Upstreams are supplied as environment variables so the same
file works whether the api and web run on the host or in containers:
`TINYAUTH_UPSTREAM`, `WEB_UPSTREAM`, `API_UPSTREAM`, `DEV_REMOTE_GROUPS`.

Routing, in specificity order:

| Path | Upstream | Authenticated |
|---|---|---|
| `/healthz` | — | no |
| `/login` `/logout` `/continue` `/totp` `/forgot-password` `/unauthorized` `/error` | tinyauth | no |
| `/assets/*` `/favicon*` `/apple-touch-icon.png` `/site.webmanifest` | tinyauth | no |
| `/api/v1/*` | api | yes — typed 401 on denial |
| `/api/*` | tinyauth | no (it *is* the login surface) |
| everything else | web | yes — 302 to `/login` on denial |

## 4. What it keeps from the production contract

- every client-sent identity header is stripped on ingress, **before** `forward_auth`;
- identity enters only through `copy_headers` on the forward-auth response;
- a non-2xx from Tinyauth never falls through to the upstream.

## 5. Rules & constraints

- **Dev only.** Plain HTTP, no ACME, no rate limiting. Never expose it off loopback.
- `DEV_REMOTE_GROUPS` is injected because Tinyauth v3 has no group support. A group is an input
  to authorization and never a decision — the api still re-checks tenant filter and ACL — but a
  real group source is required before any deployment.
- Snippets must be declared above their first `import`; Caddy fails to adapt otherwise.
- `redir` inside `handle_response` does **not** terminate the chain here: the request still
  reaches the upstream, which is an authentication bypass. Use `header Location` + `respond`.

## 6. Definition of Done

Verified live against the running dev edge on 2026-12-03. `caddy validate` on this Caddyfile also
returns `Valid configuration` (Caddy 2.9.1, the pinned version).

- [x] Unauthenticated `/` and `/workspace` answer 302 to `/login`
      Both return `302` with `Location: /login?redirect_uri=http://localhost:8080/workspace`.
- [x] Unauthenticated `/api/v1/*` answers 401 `application/problem+json`
      `GET /api/v1/documents` → `401`, `Content-Type: application/problem+json`.
- [x] A client-sent `Remote-User` does not reach the web unit
      `curl -H 'Remote-User: attacker' -H 'Remote-Groups: platform_admin' /workspace` → `302` to
      `/login`: refused at the edge, so it never reaches `web` at all. The web unit refuses it
      independently as well — `apps/web/e2e/shell.spec.ts:88`, four passing tests.
- [ ] A real Tinyauth login reaches the authenticated shell
      **Unticked: no evidence in the tree.** The tests that would prove it never run — see the
      next item. It may well work (the login page returns `200` and Tinyauth is up), but "it
      worked while someone watched" is not a check, and nothing records the outcome.
- [ ] Covered by `apps/web/e2e/authenticated.spec.ts`
      **Unticked: the file exists but none of it executes.** `authenticated.spec.ts:15` is a
      *file-level* `test.skip(!PASS, …)`, so without `DOCAGENT_DEV_PASSWORD` all six tests skip —
      including the three *unauthenticated* edge assertions that need no password at all. Measured:
      **17 passed / 6 skipped**, the 6 being this entire file; and the only report on disk
      (`apps/web/e2e-report/index.html`, 02:03) predates the file (02:46).
      Two fixes owed: move the skip inside the `authenticated, through the edge` describe so the
      anonymous assertions always run, and give CI a dev credential so the login path is really
      exercised. [NEEDS-HOST] for the credential.
      `docs/runbooks/16-local-dev-stack.md:89` repeats the same overstated claim and needs the
      same correction.

## 7. Related

- [`../caddy/Caddyfile`](../caddy/Caddyfile) — the VPS edge, which still needs corrections 2-4 of
  [`docs/runbooks/16-local-dev-stack.md`](../../../docs/runbooks/16-local-dev-stack.md)
- [`../policy/header-allowlist.md`](../policy/header-allowlist.md)
- [`../../../scripts/dev-stack.sh`](../../../scripts/dev-stack.sh)
