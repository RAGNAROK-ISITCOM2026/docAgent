# 16 - Local developer stack and browser testing
Status: verified 2026-12-03
Severity: SEV4

> Deployment unit: n-a (a developer workstation, never the VPS)
> Spec sections: 02A, 08
> Phase: P0

**State: executed and green on an Arch workstation, 2026-12-03.** This is not the VPS
deployment — `infra/compose/` is that, and it cannot build yet (no `dev` Dockerfile target, no
`docagent/python-base` or `node-base` images, `TINYAUTH_IMAGE` and `VERSITYGW_IMAGE` unpinned).
This runbook describes the host stack that *does* run, so the application can be exercised
before those gaps are closed.

This runbook is an addition to the fourteen planned in [`README.md`](README.md).

## Symptoms

Use this when: bringing the application up on a workstation for the first time; the workspace
renders "Page introuvable"; the Tinyauth login page is blank; or the Playwright MCP server
refuses to start.

## Impact

None on production. A developer who runs the web unit directly on its own port bypasses the
identity edge, which is the boundary most of the test suite exists to prove — so conclusions
drawn from `localhost:3200` about authorization are worthless.

## Checks

| Check | Expected |
|---|---|
| `docker ps --filter name=docagent-dev` | five containers: pg, redis, mq, tinyauth, edge |
| `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/` | `302` to `/login` |
| `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/v1/documents` | `401` |
| `curl -s http://127.0.0.1:8000/readyz` | `{"ready":true,...}` |
| `bun run test:e2e` | 23 passed |

## Procedure

1. `bash scripts/dev-stack.sh up` — starts the data services and the identity edge, then
   applies migrations. Host ports are 55432 / 56379 / 55672 / 8080, loopback only, because the
   default ports are commonly already taken by other projects on a workstation.
2. In a second terminal, the api:
   `set -a && . infra/env/api.env && set +a && PYTHONPATH=services/api:services/shared \`
   `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir services/api --reload`
3. In a third, the web unit: `bun run dev` — it sources `infra/env/web.env` itself. Started
   without that file the web unit reads no `TRUSTED_PROXY_CIDRS`, discards the identity the
   edge asserted, and `(app)/layout.tsx` bounces every signed-in visitor back to `/login` —
   where Tinyauth, seeing a valid session, parks them on `/logout`.
4. Open **http://localhost:8080** — never `:3200`, and never `127.0.0.1`. Credentials:
   `grep DEV_LOGIN infra/env/edge-auth.env`
   The Tinyauth session cookie is host-scoped to `APP_URL`, so reaching the edge as
   `127.0.0.1` after signing in on `localhost` silently drops the session and bounces
   back to the login page — the two are different hosts to a browser, however identical
   they look. Login lands on `/workspace` via a fixed `redirect_uri`; without it
   Tinyauth strands the user on its own `/logout` page.
5. `bun run test:e2e` with `DOCAGENT_DEV_USER` / `DOCAGENT_DEV_PASSWORD` exported from
   `infra/env/edge-auth.env`.

`scripts/dev-stack.sh down` stops the five containers. It never removes them and never touches
a container it did not create.

## Known gaps, in the order they bite

1. ~~**No tenant reaches the api.**~~ Resolved, and the original entry had the mechanism
   backwards: `services/api/app/core/identity.py` treats `Remote-Tenant` as **never trusted**
   and resolves the tenant server-side from the principal through `TenantMembershipPort`. The
   web unit is correct to send only `Remote-User` / `Remote-Groups` / `Remote-Email-Hash`.
2. ~~**No seed data.**~~ Resolved: `tenants` / `users` / `memberships` each hold one row, and
   `users.external_subject` matches `DEV_LOGIN_USERNAME`, so the dev login resolves to a tenant.
3. **Tinyauth v3 has no group support**, so `Remote-Groups` cannot come from the forward-auth
   response. The dev edge injects `DEV_REMOTE_GROUPS`; production needs a real group source.
4. **Tinyauth v3 cannot be served under a base path.** Its login SPA reads
   `window.location.pathname` directly, and it emits root-absolute `/assets/*` and `/api/*`
   links. `apps/edge-auth/tinyauth/config.yml` assumes a `/auth` mount, and
   `apps/edge-auth/caddy/Caddyfile` routes only `/auth/*` to it — that combination serves a
   blank login page. `apps/edge-auth/caddy-dev/Caddyfile` shows the working routing; the VPS
   edge needs the same correction before first deploy.
5. **No Anthropic key.** `ANTHROPIC_API_KEY` is empty in `api.env` and `worker-agent.env`; the
   model is pinned to `claude-sonnet-5`. Only agent runs need it.

## Browser testing

Playwright drives Chromium from the shared browser cache
(`~/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`); the config points at it so no
second browser install is required. Two suites, both run against the **edge**:

- `apps/web/e2e/shell.spec.ts` — hardening headers, CSP shape, FR/AR locale negotiation and
  RTL, forged locale cookie, client-asserted identity, fail-closed BFF responses.
- `apps/web/e2e/authenticated.spec.ts` — unauthenticated redirect, the login redirect's
  `redirect_uri` being a fixed route rather than the requested path, typed 401 on the API,
  forged `Remote-User` stripped at the edge, then a real Tinyauth login landing on
  `/workspace` by itself.

**Playwright MCP server.** It defaults to the `chrome` channel and looks for
`/opt/google/chrome/chrome`, which an Arch workstation with Brave does not have; the server then
fails to start with `Chromium distribution 'chrome' is not found`. Add `--browser chromium` to
its args in `~/.claude.json` so it uses the same cached Chromium as the suite. **The change
only takes effect after Claude Code is restarted** — an MCP connection cannot be reloaded
mid-session — so a run that still reports the missing-Chrome error is a stale connection, not a
failed patch.

## Rollback

Stop the containers (`scripts/dev-stack.sh down`) and the two host processes. Nothing in this
procedure writes outside `infra/env/*.env` (gitignored), the Docker volumes of the five
`docagent-dev-*` containers, and `apps/web/.next`.

## Related

- [`scripts/dev-stack.sh`](../../scripts/dev-stack.sh)
- [`apps/edge-auth/caddy-dev/Caddyfile`](../../apps/edge-auth/caddy-dev/Caddyfile)
- [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md)
