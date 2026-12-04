# apps/edge-auth — reverse proxy and Tinyauth forward-auth boundary

> Deployment unit: edge-auth
> Spec sections: 08, 08A, 02A, 11
> Phase: P0

> **Status: the production tree is still written, not validated. The dev edge is live.**
> Corrected 2026-12-03 — the earlier wording ("the binaries are not installed on the authoring
> host", "nothing has been exercised against a running stack … or a real Tinyauth instance") is
> no longer accurate:
>
> - A Caddy **2.9.1** binary is reachable inside the running `docagent-dev-edge` container
>   (`scripts/dev-stack.sh:76-77` mounts `caddy-dev/Caddyfile` into stock `caddy:2.9.1-alpine`),
>   and a Tinyauth instance is running beside it. `caddy validate` on
>   [`caddy-dev/Caddyfile`](./caddy-dev/Caddyfile) returns **`Valid configuration`**.
> - **Contradiction #6 in section 5 is now confirmed empirically, not just suspected:**
>   `caddy list-modules` inside that pinned stock image lists **no rate-limit module at all**.
>   The production `caddy/Caddyfile`'s `rate_limit` directive will therefore fail to adapt and the
>   unit will refuse to start on the image `infra/docker/edge-auth.Dockerfile` names today —
>   exactly the failure predicted in `caddy/snippets/rate-limit.caddy:3-5`. A hard blocker, not a
>   note.
> - `nginx -t` is still unrun; no nginx binary or image is present on this host.
>
> The production `caddy/` and `nginx/` trees remain **unvalidated**: neither is mounted into any
> container, so nothing has adapted them. Treat every claim about them as **specified**, not
> deployed. To validate `caddy/` without deploying, mount it read-only into the pinned image and
> run `caddy validate --config /etc/caddy/Caddyfile` with the unit's env names supplied — that
> needs a container start, so it is [NEEDS-HOST] for this audit. Items marked `TODO(verify)` in
> the configs are still the ones most likely to need a change on first contact.

## 1. Responsibility

`edge-auth` is the single public door and the only unit reachable from the internet. It
terminates TLS, performs a forward-auth call to Tinyauth for every request that needs a
session, and only then forwards the request inward carrying a small, fixed set of identity
headers that it alone is allowed to set. It is also the component that **removes** identity
headers a client tried to inject. It is intentionally small: no business logic, no document
access, no database beyond Tinyauth's own session store.

Keycloak is explicitly **not** used in this VPS variant. Tinyauth behind a reverse proxy is
the chosen design. A future move to Keycloak would be an IAM architecture change — new
trust model, token format, session and group semantics — not a drop-in replacement.

**Owns**
- TLS termination, HSTS, cipher policy, certificate renewal (Caddy) or certificate
  consumption (Nginx).
- Routing: `/` → `web`, `/api/v1/*` → API, `/ws/*` → Realtime Gateway, Tinyauth's own paths
  at the root (`/login`, `/assets/*`, `/api/login`, … — the exact list is in
  `nginx/conf.d/docagent.conf` and `caddy/Caddyfile`); `/auth/*` is a legacy 301 to them.
- The forward-auth decision loop and the login redirect flow.
- Stripping every client-injected identity header **before** the auth sub-request.
- Seeding and propagating `X-Request-Id` as `correlation_id`.
- Per-IP rate limits, request body cap, and typed `problem+json` rejections.
- The privacy-safe access log format.
- The secure session cookie policy and session revocation on departure.

**Does not own**
- Business authorization — tenant, document, action and role checks: `../../services/api/`.
- Product surfaces and the BFF: `../web/`.
- Audit storage, quotas, idempotence: `../../services/api/`.
- Its own image: `../../infra/docker/edge-auth.Dockerfile`.
- Its own runtime wiring, volumes, tmpfs and limits: `../../infra/compose/`.
- Disk encryption, backup and host hardening: `../../infra/`.

## 2. Planned structure

Two interchangeable, first-class implementations of one contract. **Caddy is the default.**
The earlier Traefik-shaped tree (`proxy/static.yml`, `proxy/dynamic/*.yml`) is gone: this
unit is Caddy or Nginx, selected by `EDGE_PROXY`.

```
apps/edge-auth/
├── README.md                          # this file
├── .env.example                       # variable NAMES only, never values
├── caddy/                             # DEFAULT implementation (EDGE_PROXY=caddy)
│   ├── Caddyfile                      # global options, private listener, public site, routes
│   └── snippets/
│       ├── identity.caddy             # header stripping, correlation id, forward_auth  <- most security-critical
│       ├── security-headers.caddy     # HSTS, CSP, frame-ancestors, Permissions-Policy
│       ├── access-log.caddy           # privacy-safe log filter (GDPR P0)
│       ├── rate-limit.caddy           # per-IP zones: login / api / web
│       ├── tls.caddy                  # tls_acme (default) | tls_operator_cert
│       ├── upstream.caddy             # proxy timeouts, stream mode, body cap
│       └── errors.caddy               # typed problem+json for every edge rejection
├── nginx/                             # ALTERNATIVE implementation (EDGE_PROXY=nginx)
│   ├── nginx.conf                     # workers, pid on tmpfs, log format, maps, limit zones
│   ├── conf.d/
│   │   └── docagent.conf              # envsubst TEMPLATE: server blocks, routes, auth_request
│   └── snippets/
│       ├── identity-strip-all.conf    # strip every identity header  <- most security-critical
│       ├── forward-auth-browser.conf  # auth_request + allowlist, 401 -> login redirect
│       ├── forward-auth-api.conf      # auth_request + allowlist, 401 -> typed JSON
│       ├── security-headers.conf      # same header set as Caddy, with `always`
│       ├── proxy-common.conf          # http/1.1, X-Forwarded-*, timeouts, no error interception
│       ├── websocket.conf             # upgrade map, 1h read timeout, no buffering
│       ├── tls.conf                   # TLS 1.2/1.3, cipher list, stapling, no tickets
│       ├── real-ip.conf               # intentionally EMPTY = trust nothing
│       └── errors.conf                # named locations: @login_redirect, @unauthorized_json, …
├── tinyauth/
│   ├── config.yml                     # session lifetime, cookie flags, MFA policy
│   ├── groups.yml                     # the six roles and what a group does NOT grant
│   └── users.yml.example              # account SOURCE shape only — never a credential
└── policy/
    ├── trusted-proxies.md             # proxy CIDR + change/review procedure
    ├── header-allowlist.md            # the exact identity headers accepted downstream
    ├── mfa-requirements.md            # admin MFA scope + the unticked verification gate
    └── session-revocation.md          # departure runbook: disable, kill sessions, verify
```

Moved out of this folder since the earlier draft: the Dockerfile now lives at
`../../infra/docker/edge-auth.Dockerfile` and the compose wiring at `../../infra/compose/`,
per the deployment conventions. The Tinyauth session store is the named volume
`tinyauth-db`, not a `data/` directory here.

## 3. Interfaces & contracts

### 3.1 Choosing an implementation

| | **Caddy** (default) | **Nginx** (alternative) |
| --- | --- | --- |
| Certificates | ACME, issued and renewed automatically; needs inbound 80 and a writable `/data` | Operator-supplied only — no ACME client. You own renewal and reload |
| Why pick it | Nothing to run, nothing to cron, no expiry incident | You already have a certificate pipeline, an internal PKI, or an Nginx-only policy |
| Auth semantics | `forward_auth` — a sub-request that *passes a non-2xx response through* to the client | `auth_request` — a sub-request that accepts **2xx only**, maps 401/403 specially, and turns **everything else into 500** |
| Rate limiting | Needs the third-party `caddy-ratelimit` module (xcaddy build) | Built in (`limit_req`, `limit_conn`), finer-grained (`burst`, `nodelay`) |
| Env vars in config | Native (`{$VAR}`, with `{$VAR:default}`) | None. `conf.d/docagent.conf` must be rendered by `envsubst` at start |
| Error log privacy | Structured and filterable, same pipeline as the access log | **Not formattable.** Includes the full request line and raw client IP. See 3.5 |
| Metrics | Prometheus endpoint native | `stub_status` plain text only; needs an exporter for alloy |
| Config surface | ~1 file + 7 snippets | 1 main + 1 template + 9 snippets, and `add_header` inheritance is a real footgun |

**Default is Caddy** because the two things most likely to cause a real outage or a real
leak on a one-VPS deployment are an expired certificate and a non-compliant log line, and
Caddy removes both by construction. Nginx exists because "we already terminate TLS our way"
is a legitimate operator constraint, not a mistake to argue with.

### 3.2 Switching

1. Set `EDGE_PROXY=nginx` (or `caddy`).
2. Nginx additionally requires `EDGE_TLS_CERT_PATH` and `EDGE_TLS_KEY_PATH`, and
   `NGINX_ENVSUBST_FILTER`. Caddy additionally requires `EDGE_ACME_EMAIL`.
3. **Nginx only — render the two templates on the host first.** Nginx cannot read the
   environment, and the image has no entrypoint to render one (it deletes
   `/docker-entrypoint.d`, because that script runs as root and writes into a read-only
   rootfs). So `nginx.conf` and `conf.d/docagent.conf` are **envsubst templates**:

   ```
   export NGINX_ENVSUBST_FILTER='^(EDGE_|TINYAUTH_|WEB_|API_|REALTIME_)'
   envsubst "$(env | grep -oE "$NGINX_ENVSUBST_FILTER[A-Z_]*" | sed 's/^/$/' | tr '\n' ' ')" \
     < apps/edge-auth/nginx/nginx.conf > <render-dir>/nginx.conf
   envsubst "…same list…" \
     < apps/edge-auth/nginx/conf.d/docagent.conf > <render-dir>/conf.d/docagent.conf
   ```

   The filter matters: without it envsubst would eat Nginx's own `$uri`, `$host`,
   `$remote_addr` and every other variable, and the result would be a config that parses
   and silently logs nothing. The two rendered files are bind-mounted read-only **over**
   the directory bind. Rendering on the host has a side benefit: the exact config that will
   run is reviewable and diffable before anything starts.
4. The compose unit selects the image and the tmpfs/volume set from 3.6. Nothing
   downstream changes: `web` and `api` see the same four headers, the same routes, the same
   status codes.
5. Re-run the edge test suite (6.2). Switching implementation is a security-relevant
   change and gets the full suite, not a smoke test.

**Parity is a maintenance obligation.** A change made to one implementation and not the
other is a silent change of security posture for whoever flips `EDGE_PROXY` next. Both
files carry a comment saying so.

The contract covers **routes, status codes, headers, limits and logging**. It deliberately
does not cover response *body bytes* on an auth denial: Caddy answers from its
`handle_response` block and Nginx from `@unauthorized_json`. Clients branch on status,
never on body.

### 3.3 Inbound

- Public **`443/tcp` only**. `80/tcp` exists solely to redirect to HTTPS, to answer the
  image's health probe, and (under Caddy) the ACME HTTP-01 challenge. HTTP/3 is
  deliberately disabled in both implementations, because enabling it would require
  publishing `443/udp`.
- Inside the container the listeners are **8443** and **8080** (unprivileged), published
  by compose as 443 and 80. That is what lets `cap_drop: [ALL]` stand without restoring
  `CAP_NET_BIND_SERVICE`. Caddy needs `auto_https disable_redirects` as a consequence: its
  generated redirect would say `https://host:8443`, which is correct inside the container
  and wrong for the client, so the redirect is written by hand against the literal public
  hostname.
- TLS 1.2 minimum, 1.3 preferred, modern suites only; TLS 1.0/1.1 are not offered.
- A request whose SNI/Host is not `EDGE_PUBLIC_HOSTNAME` gets nothing: Nginx rejects the
  handshake (`ssl_reject_handshake`), Caddy matches no site and returns a bare 404.
- The port-80 redirect targets the **literal** `EDGE_PUBLIC_HOSTNAME`, never `$host` —
  reflecting a client-supplied Host would make the redirect an open redirect.

### 3.4 The identity contract

Full detail in [`policy/header-allowlist.md`](policy/header-allowlist.md). In brief:

**Stripped on every route, before the auth sub-request:** `Remote-User`, `Remote-Groups`,
`Remote-Name`, `Remote-Email`, `Remote-Email-Hash`, `X-Forwarded-User`,
`X-Forwarded-Groups` (plus `Remote-*` as a prefix catch-all under Caddy), and
`X-Real-IP` / `X-Correlation-Id` / `X-Forwarded-Host|Proto|Port`.

- Caddy: `request_header -<name>` inside an explicit `route` block.
  The `route` is **load-bearing**: Caddy's default directive order puts `request_header`
  *after* `forward_auth`, so outside a `route` these deletions would run too late and would
  delete the identity `forward_auth` had just set.
- Nginx: `proxy_set_header <name> "";` — an empty value makes Nginx omit the header, and
  this is the only "delete header" mechanism stock Nginx has. Each asserted name is set
  **exactly once** per location, because duplicate `proxy_set_header` entries for one name
  are both emitted — which would send the forged value alongside the real one.
- Nginx also sets `underscores_in_headers off`, so a client sending `Remote_User` cannot be
  read as `Remote-User` by a framework that normalises underscores.

**Set by the proxy, and nothing else, reaches downstream:** `Remote-User`,
`Remote-Groups`, `Remote-Email-Hash`, `X-Request-Id`. An email **hash**, never a raw email.
If the pinned Tinyauth does not emit the hash, the header is simply absent — there is no
fallback to `Remote-Email`.

**Forward-auth, fail closed.** Sub-request to the `TINYAUTH_FORWARD_AUTH_URL` **origin**
(scheme://host:port, no path — the path is configuration):

| Auth response | Result |
| --- | --- |
| `2xx` | request proceeds; `Remote-*` copied from the **response** |
| `401` / `403` | `/` → `302 /login`; `/api/v1`, `/ws` → typed `401 problem+json` |
| anything else | request is **not** proxied |
| unreachable / timeout | request is **not** proxied (Caddy 502, Nginx 500) |

Nginx gets this for free: `auth_request` accepts 2xx only and converts every other
outcome — 5xx, 3xx, a 404 from a wrong path, a refused connection — into a 500. The
corresponding Caddy risk is a `handle_response` that lets a non-2xx fall through; there is
none, and the snippet says why in a comment. **An unavailable auth service denies.** There
is no bypass mode, no "allow on auth timeout", no emergency open route.

Both implementations send `X-Forwarded-Uri` as the **path only**, never the full URI: a
query string can carry a search term or a filename, and forwarding it would copy that into
Tinyauth's own logs. The login redirect carries a **fixed** `redirect_uri` — the literal
`https://<EDGE_PUBLIC_HOSTNAME>/workspace`, built from the hostname this proxy serves and
never from `$host`, `{host}` or the requested URI. A reflected value would be an
open-redirect surface and would copy a document-identifying path into Tinyauth; a constant
is neither.

Omitting the parameter altogether was the earlier choice, on the assumption that the
post-login landing page is the web unit's default route. **It is not.** Tinyauth v3 strands
the user on its own `/logout` page after a successful sign-in, so nobody reaches the app at
all. Observed live on the dev edge (`caddy-dev/README.md` section 6) and corrected in both
implementations: `(forward_auth_browser)` in `caddy/snippets/identity.caddy`, and
`@login_redirect` in `nginx/snippets/errors.conf` reading `$post_login_url` from the
rendered `conf.d/docagent.conf`. Both emit the identical **relative** `Location`
(`absolute_redirect off` on the Nginx side), so `EDGE_PROXY` cannot change the response.

The redirect target is `/login`, not `/auth/login`, in both files: Tinyauth v3 cannot be
served under a base path (its login SPA reads `window.location.pathname` and its HTML links
`/assets/…` root-absolute), so both edges serve it at the root of the public host. Under
`/auth/*` its assets fell through to the authenticated web route and were 302'd to the login
page — a blank login page with "MIME type text/html" console errors, observed on the Caddy
VPS edge on 2026-12-05.

### 3.5 Access log — a GDPR P0 gate, not a preference

**Nginx's built-in `combined` format is forbidden here and must never be used.** It logs
`$request` (which embeds the query string), `$http_referer`, `$http_user_agent` and the
unmasked `$remote_addr`. Caddy's default JSON log is equally non-compliant: it records all
request headers (only `Cookie` and `Authorization` are redacted), the full URI, response
headers and the unmasked client IP.

Both implementations therefore define an explicit format. **Fields logged:** timestamp,
method, normalised **path** (`$uri` / `request>uri` with the query string stripped), a
static route label, status, duration, upstream status and duration, bytes sent,
`correlation_id`, and the client **network** — IPv4 masked to `/24`, IPv6 to `/48`.

**Fields that cannot appear:** cookie value, `Authorization`, raw email, user name or any
user identifier, filename, document content or excerpt, prompt, LLM response, query string,
request or response body, `User-Agent`, `Referer`. Not disableable in production.

Mechanisms: Caddy uses `format filter` with `request>headers delete`, `resp_headers
delete`, `request>tls delete`, `user_id delete`, a `regexp` filter that removes the query
string, and `ip_mask`; `correlation_id` is lifted to a top-level field with `log_append`
so it survives the header deletion. Nginx uses a custom `log_format … escape=json` built
from `$uri` (never `$request`/`$request_uri`), with `escape=json` making every string
field injection-proof, and a `map` that masks the address because Nginx has no `ip_mask`.
Both maps and filters **fail closed on privacy**: an address shape neither anticipated logs
as `masked` rather than in full.

Two consequences worth stating:

- **Contract dependency.** Because the path is logged, no route in `packages/contracts/`
  may embed a filename, an email, or free text in its path. Opaque identifiers only.
- **Attribution does not happen here.** The edge log carries no user identifier by design.
  Tracing an action to a person runs through the API's audit journal via `correlation_id`.
- **Nginx error-log caveat.** `error_log` has no configurable format and includes the full
  request line and raw client IP at `error` level. Level is held at `error`, and that stream
  must be treated as restricted-access with short retention — **not** shipped to the general
  log store next to access logs. Caddy has no equivalent gap. This is a genuine reason to
  prefer Caddy.

### 3.6 Runtime requirements — for the compose worker

Both run **non-root as UID/GID 10005** with `read_only: true`, `cap_drop: [ALL]`,
`no-new-privileges`, and the unit's limits (192m / 0.25 CPU / 128 PIDs).

**Port binding.** Both listen on **8443/8080 inside the container** (published as 443/80),
so no capability and no `sysctl` is needed. `/healthz` is on **8080** because that is what
the image's `HEALTHCHECK` probes; metrics are on **9113**, never published.

**Writable paths — Caddy:**

| Path | Kind | Why |
| --- | --- | --- |
| `/data` | named volume `caddy-data` | ACME account key + certificates. **Must persist** — a tmpfs here re-issues on every restart and will hit the CA's rate limit. On the encrypted disk. |
| `/config` | named volume `caddy-config` | Caddy's autosaved config |
| `/tmp` | tmpfs, 8m | scratch |

**Writable paths — Nginx:**

| Path | Kind | Why |
| --- | --- | --- |
| `/tmp` | tmpfs, 16m, `mode=1777` | `nginx.pid` lives here, and scratch. `pid /tmp/nginx.pid` on purpose: it is the one tmpfs compose mounts world-writable, so a UID-10005 master can actually create the file. **Nothing is written inside the image** |
| `/var/cache/nginx` | tmpfs, 16m, **needs `uid=10005,gid=10005`** | `client_body_temp` + `proxy/fastcgi/uwsgi/scgi_temp`, all redirected here. 16m suffices only because `proxy_request_buffering off` streams uploads straight through instead of spooling them |
| `/run`, `/var/run` | tmpfs | present in the image layer; nothing of ours writes there |

⚠️ **Open item for the compose worker:** `/var/cache/nginx` is currently mounted
`mode=0770` with no `uid`/`gid`, which makes it `root:root` — UID 10005 is not in group
root and cannot create the temp directories. It needs `uid=10005,gid=10005`. Same for
`/run` and `/var/run` if anything is ever pointed at them.

Nginx mounts: the whole `apps/edge-auth/nginx/` tree read-only at `/etc/nginx` (which is
why the config deliberately includes **no** `mime.types` — the bind hides the image's copy,
and a pure reverse proxy never needs it), **plus** the two host-rendered files bind-mounted
read-only over `/etc/nginx/nginx.conf` and `/etc/nginx/conf.d/docagent.conf`, plus the
certificate and key at `EDGE_TLS_CERT_PATH` / `EDGE_TLS_KEY_PATH`.
Caddy mounts: the whole `apps/edge-auth/caddy/` tree read-only at `/etc/caddy`; the
`import snippets/*.caddy` resolves relative to the Caddyfile, i.e. `/etc/caddy/snippets/`.

**Build dependency — Caddy.** `rate_limit` is **not** part of standard Caddy. The image
must be built with `github.com/mholt/caddy-ratelimit` via xcaddy. Without it Caddy fails to
start with an unknown-directive error — loud, which is the point: the login rate limit is
never silently absent.

**Health** is `GET /healthz` on `:8080`, unauthenticated, returning a literal `ok`. It must
not sit behind forward-auth: a probe that needed a session would make the container
restart-loop the moment Tinyauth hiccups. It is not access-logged — a probe every 30s would
bury real traffic. **Metrics** are on `:9113`, which is **never published** and so is
reachable only from `docagent-internal`. Scrape targets: Caddy `:9113/metrics`
(Prometheus), Nginx `:9113/nginx_status` (stub_status text — needs an exporter).

### 3.7 Rate limits and body cap

| Route | Limit (starting point) | Rejection |
| --- | --- | --- |
| `/api/login`, `/api/logout`, `/api/totp` (credentials) | 10 per 5 min per IP (Caddy) / `edge_login` `burst=5 nodelay` (Nginx) | `429` + `problem+json` + `Retry-After` |
| Tinyauth pages, `/assets/*`, icons, `/api/app`, `/api/user` | the web zone below | `429` + `problem+json` |
| `/api/v1/*` | 120/min per IP / `2r/s burst=40 nodelay` | `429` + `problem+json` |
| `/ws/*` | shares the API zone, `burst=10` | `429` + `problem+json` |
| `/` (web) | 300/min per IP / `20r/s burst=60 nodelay` | `429` + `problem+json` |
| any | `EDGE_MAX_BODY_SIZE` exceeded | `413` + `problem+json` |

Never a silent drop: every rejection is a typed RFC 9457 `application/problem+json` body
with a **static** payload. No client-supplied value is reflected — an unvalidated
`X-Request-Id` echoed into JSON would be a response-injection primitive — so correlation
comes back as the `X-Request-Id` **header**, carrying the proxy's own validated value.

Nginx uses `nodelay` on purpose: queuing excess requests would hold worker connections open
for a credential-stuffing client, turning a rate limit into a self-inflicted denial of
service. `limit_req_status` is 429, not Nginx's default 503, because 503 is
indistinguishable from an outage and would page the wrong runbook.

`EDGE_MAX_BODY_SIZE` is expressed in **plain bytes** so one value parses in both engines:
Caddy accepts `25MB` and Nginx does not; Nginx accepts `25m` and Caddy does not; both
accept a digit string. It must stay aligned with the tenant upload quota the API enforces.

### 3.8 `correlation_id`

A client-supplied `X-Request-Id` is honoured **only** if it matches
`^[A-Za-z0-9._-]{8,128}$`. Absent or malformed → a fresh server-side value
(`{http.request.uuid}` / `$request_id`). An unconstrained value would land in log lines and
in downstream metric labels: log injection and unbounded cardinality. It is propagated to
every upstream and returned to the client.

## 4. Implementation plan

> **Audit note (2026-12-03).** The 11 ticked P0 items are claims about *authorship* — "written",
> "defined", "published" — and each is satisfied by a config file in this folder. None of them is
> a claim that the config **runs**; only `caddy-dev/Caddyfile` has ever been adapted by a Caddy
> binary. No item changed state in this pass. Of the 14 open items, 12 need a deployed stack, a
> real certificate or a real Tinyauth and are marked [NEEDS-HOST]; one is now confirmed *failing*
> rather than merely unverified.

### P0
- [x] Two interchangeable implementations written: `caddy/` (default) and `nginx/`.
- [x] TLS policy: 1.2 minimum, 1.3 preferred, modern suites, HTTP→HTTPS redirect, HSTS,
      unknown-SNI refusal, HTTP/3 off.
- [x] Routes for `/auth/*`, `/api/v1/*`, `/ws/*` and `/`, with WebSocket upgrade and a 1h
      read timeout for the AG-UI stream.
- [x] Identity stripping applied **before** the auth sub-request on every route, in both
      implementations, with the ordering hazard documented in-file.
- [x] Fail-closed forward-auth, with the bypass patterns named so a future edit cannot
      introduce one by accident.
- [x] Privacy-safe access log format defined explicitly in both implementations.
- [x] Per-IP rate limits, body cap, typed `problem+json` rejections.
      Written in both (`caddy/snippets/rate-limit.caddy`, `nginx/conf.d/docagent.conf:117`,
      `nginx/snippets/errors.conf:40`). **But the Caddy half cannot start today:** confirmed by
      `caddy list-modules` in the pinned stock image — no rate-limit module. See the status banner
      and contradiction #6.
- [x] `X-Request-Id` seeding with a strict format check.
- [x] Trust-nothing default for forwarded identity, with the risk written down.
- [x] Session cookie policy: `Secure`, `HttpOnly`, `SameSite=Lax`, host-scoped, finite TTL,
      no "remember me".
- [x] Writable-path inventory published for the compose worker (3.6).
- [x] Post-login landing is a **fixed** route in both implementations.
      `/login?redirect_uri=https://<EDGE_PUBLIC_HOSTNAME>/workspace` (was `/auth/login…` until
      Tinyauth moved to root paths, 2026-12-05), built from the served
      hostname and never from the request. Caddy: `(forward_auth_browser)`; Nginx:
      `@login_redirect` reading `$post_login_url` from the rendered site file, with
      `absolute_redirect off` so the Location stays relative and `$host` cannot enter it.
      Verified 2026-12-03: `caddy adapt` emits
      `Location: /auth/login?redirect_uri=https://<host>/workspace`, and a live Nginx probe
      returns exactly the same string for `GET /runs/abc` **and** for a request carrying a
      forged `Host: evil.example.com`. Asserted in `apps/web/e2e/authenticated.spec.ts`.
- [ ] **`caddy validate` / `nginx -t` pass.**
      **Now known to FAIL, not merely unrun.** A Caddy 2.9.1 binary *is* available (inside the
      running `docagent-dev-edge` container) and `caddy validate` reports `Valid configuration`
      for `caddy-dev/Caddyfile` — but the **production** `caddy/Caddyfile` cannot adapt on the
      pinned stock image, because `caddy list-modules` there shows no rate-limit module and
      `caddy/Caddyfile:40` declares `order rate_limit before basicauth`. Blocked behind the
      xcaddy item below.

      **`nginx -t` now PASSES.** On 2026-12-03, `conf.d/docagent.conf` and `nginx.conf` were
      rendered with `envsubst` using the documented `NGINX_ENVSUBST_FILTER` and placeholder
      values, mounted with `snippets/` and a self-signed certificate into `nginx:1.27-alpine`,
      and `nginx -t` reported `syntax is ok` / `test is successful` — the only warning being
      `ssl_stapling ignored` for the self-signed test certificate. This is the first time the
      Nginx half of this unit has ever been parsed. It validates syntax and the
      `set`/named-location wiring with substituted values; it does **not** validate the pinned
      image, the operator certificate, or upstream reachability.
- [x] Tinyauth sub-request path confirmed against the pinned version.
      The path is **`/api/auth/nginx`**, and all three configs use that same string:
      `caddy-dev/Caddyfile:93`, `caddy/snippets/identity.caddy:100` and `:120`, and
      `nginx/conf.d/docagent.conf:154` (`proxy_pass $tinyauth_origin/api/auth/nginx`). The dev
      edge exercises it against a real Tinyauth container and the loop behaves correctly, verified
      live: `/workspace` → `302 /login?redirect_uri=…`, `/api/v1/documents` →
      `401 application/problem+json`, `/healthz` → `200` unauthenticated, `/login` → `200`. A
      wrong path would have returned 404 and denied everything, so the correct 401/302 split is
      the confirmation. The `TODO(verify)` at `nginx/conf.d/docagent.conf:152` can be retired —
      but note this confirms only the **path**. The Nginx file has since been parsed
      successfully; see the `nginx -t` item above.
- [ ] Caddy `handle_response`-inside-`forward_auth` confirmed against the pinned version
      (the highest-risk unvalidated construct in this unit — the fallback is documented in
      `caddy/snippets/identity.caddy`).
      Partial, and worth promoting: the dev edge exercises the same hazard and
      `caddy-dev/README.md` section 5 records the concrete finding — `redir` inside
      `handle_response` does **not** terminate the chain, so the request still reaches the
      upstream, which is an authentication bypass; `header Location` + `respond` is required.
      That finding is now folded into `caddy/snippets/identity.caddy`: both
      `handle_response` blocks use `header Location` + `respond`, and neither uses `redir`.

      Adaptation is also confirmed against Caddy 2.9.1 (2026-12-03): `snippets/identity.caddy`
      imported into a minimal site that uses `(forward_auth_browser)` and
      `(forward_auth_api)` gives `caddy validate` → `Valid configuration`, and `caddy adapt`
      shows the generated `reverse_proxy` keeping its 2xx `copy_headers` path alongside the
      `headers` + `static_response` handlers for 401/403 — so the documented fallback is not
      needed. Still unexercised at **runtime** on the production file, which cannot start until
      the rate-limit module is in the image.
- [ ] Caddy image built with `caddy-ratelimit`.
      **Hard blocker, now confirmed.** `infra/docker/edge-auth.Dockerfile` uses stock
      `caddy:2.9.1-alpine`, and `caddy list-modules` in that image lists no rate-limit module.
      Needs an xcaddy build stage for `github.com/mholt/caddy-ratelimit`, or the per-IP login
      rate limit is unmet. Until then the Caddy half of this unit will not start.
- [ ] Tinyauth served correctly under the `/auth` base path, or moved to its own hostname.
      **The question is now answered, and the answer is "no": the `/auth` base path is not
      achievable with the pinned Tinyauth.** `caddy-dev/Caddyfile:48-53` records the finding from
      a real instance — the login UI is a single-page app with **no base-path support**, its
      router reads `window.location.pathname` directly, so serving it under `/auth/` renders its
      not-found page; its own HTTP API (`/api/app`, `/api/login`, `/api/auth/*`) also lives at the
      root. The dev edge therefore routes it at top level (`/login`, `/logout`, `/continue`,
      `/totp`, `/forgot-password`, `/unauthorized`, `/error`, `/assets/*`) and works.
      **Resolved by adopting root paths.** The nginx edge was converted first; `caddy/Caddyfile`
      followed on 2026-12-05 with the same path list and a `/auth/*` → root 301. Still
      outstanding: `tinyauth/config.yml`'s base-path assumption. The Caddy change has **not**
      been run through `caddy adapt` yet. [NEEDS-HOST]
- [ ] **MFA enforcement verified** for `platform_admin` / `tenant_admin` against the pinned
      version, with evidence in `policy/mfa-requirements.md`. Until then the admin surface
      stays closed.
      Still unverified, and consistent with the rest of the repo: there is no admin route group
      in `apps/web` to protect yet. `policy/mfa-requirements.md` states the requirement and
      carries no evidence section. [NEEDS-HOST]
- [ ] Session revocation rehearsed end to end against a test account.
      `policy/session-revocation.md` documents the procedure; no rehearsal has been recorded, and
      the dev stack's Tinyauth does not use `tinyauth/config.yml`. [NEEDS-HOST]
- [ ] `tinyauth-db` on the encrypted disk, backed up with a distinct key, restore tested.
      The volume is declared (`infra/compose/compose.yaml:547`), but encryption-at-rest, the
      distinct backup key and a restore drill are all host facts. Note the fail-closed rule: no
      verified encryption at rest means no real documents. [NEEDS-HOST]
- [ ] Security headers verified to forbid every third-party resource — no tracker, no
      external font, no CDN.
      The *header* is written (`caddy/snippets/security-headers.caddy:21`: `default-src 'self'`,
      `connect-src 'self'`, no remote origin) and the equivalent header from the **web** unit is
      proven in a browser (`apps/web/e2e/shell.spec.ts:21,32`, passing). What is unverified is
      this unit's own response: the dev edge does not import the production snippet, so no test
      has ever read a header off `edge-auth`. [NEEDS-HOST]

### P1
- [ ] WebSocket upgrade validated through forward-auth, including heartbeat survival across
      a session that expires mid-stream.
      Config written (`caddy/snippets/upstream.caddy`, `nginx/snippets/websocket.conf`, 1h read
      timeout) but unexercised, and nothing speaks WebSocket yet: `apps/web` consumes run
      progress as SSE over `GET /runs/{run_id}/events`. Needs a deployed Realtime Gateway.
      [NEEDS-HOST]
- [ ] Per-account login lockout and alerting, on top of the per-IP limit.
      Not implemented in either proxy, and `tinyauth/config.yml` declares no lockout. The per-IP
      limit alone does not stop credential stuffing spread across addresses.
- [ ] Strip the Tinyauth session cookie before proxying to `api` — it is a bearer-equivalent
      the API has no use for. **Known gap:** Caddy can do it with a regex `header_up Cookie`
      rewrite, stock Nginx cannot do per-cookie removal cleanly, and an asymmetric
      implementation would break the parity contract. Needs one mechanism that works in
      both before it ships.
- [ ] Periodic access-review export: accounts, groups, tenants, last login.

### P3
- [ ] IAM migration assessment if Keycloak is ever reconsidered — an architecture change
      with its own ADR in `docs/adr/`.

## 5. Rules & constraints

- Only the proxy may assert identity. Any identity header on an inbound public request is
  deleted, never forwarded, never trusted — and deleted **before** the auth sub-request.
- Downstream units accept identity headers exclusively from `EDGE_TRUSTED_PROXY_CIDR`. A
  request arriving from anywhere else is unauthenticated by definition.
- Fail closed everywhere: unreachable or unexpected Tinyauth → refuse. No bypass mode, no
  "allow on auth timeout", no emergency open route.
- Changes land in **both** implementations in the same change, or the parity contract is
  broken and `EDGE_PROXY` becomes a hidden security toggle.
- MFA is mandatory for `platform_admin` and `tenant_admin`, and support must be **verified**
  against the pinned version before those roles are usable.
- `platform_admin` gets no tenant content access from this layer; it only grants a session.
- Strictly necessary cookies only. No analytics, no third-party resource, no external font,
  no CDN — the public surface loads from this origin alone.
- Never log API keys, cookie values, document content, prompts, user questions, filenames or
  emails. Not disableable in production.
- Group membership is an **input** to authorization, never a decision. The API re-checks ACL
  and tenant filter before and after every read, retrieval, export and approval.
- Keycloak is not part of this variant. No OIDC client config, realm import or token
  introspection here on the assumption it is "already planned".
- Secrets never appear in this folder. `.env.example` and `users.yml.example` carry names
  and structural shape only — not a key, not a hash, not a plausible placeholder credential,
  not a real hostname.

### Contradictions and gaps against the shared deployment conventions

Raised here rather than silently resolved:

1. **`TINYAUTH_FORWARD_AUTH_URL` is defined as an ORIGIN**, not a full URL with a path.
   Caddy's `forward_auth` takes an address and reads the path from `uri`, so a path in the
   variable would fail to parse. Both implementations now append the path in config. The
   conventions' wording ("forward-auth sub-request to `TINYAUTH_FORWARD_AUTH_URL`") permits
   either reading; this unit fixes it to "origin".
2. **`TINYAUTH_UPSTREAM_URL` is a new variable** not in the conventions list. The Tinyauth
   login **UI** must be routable at `/auth/*` for an unauthenticated user to reach a login
   page at all, and the forward-auth origin is not necessarily the same address. Add it to
   the shared list.
3. **`NGINX_ENVSUBST_FILTER` is a new variable**, Nginx-only. Nginx cannot read the
   environment, so `conf.d/docagent.conf` must be rendered; the filter stops the entrypoint
   from substituting Nginx's own `$variables`.
4. **`EDGE_MAX_BODY_SIZE` must be plain bytes.** The conventions do not state a unit, and
   Caddy's and Nginx's suffix syntaxes are mutually incompatible. Bytes is the only value
   both parse.
5. **Two env examples exist.** The conventions put env examples at
   `infra/env/<unit>.env.example`, while this folder's own spec requires
   `apps/edge-auth/.env.example`. Both now exist and **must list the same names**; a CI
   check should assert that, or they will drift. Known divergences today:
   `infra/env/` is missing `TINYAUTH_UPSTREAM_URL` and `NGINX_ENVSUBST_FILTER`; this
   folder's copy does not carry `LOG_LEVEL`, `TINYAUTH_PORT`, `OTEL_SERVICE_NAME` or
   `OTEL_EXPORTER_OTLP_ENDPOINT`, none of which either proxy config reads (the proxies log
   to stdout and alloy collects; neither emits OTLP directly).
6. **Caddy needs a non-stock build.** The conventions pin "Caddy 2 (alpine)"; the official
   image has no rate-limit module, and the per-IP login rate limit is a hard requirement.
   `infra/docker/edge-auth.Dockerfile` currently uses the stock `caddy:2.9.1-alpine`, so
   **as written, the Caddy implementation will refuse to start** on the `rate_limit`
   directive. Either the image gains an xcaddy stage, or the rate-limit requirement is
   unmet. Loud failure, not a silent gap — but it must be resolved before deploy.
7. **Nginx needs two host-rendered files, and two extra compose mounts.** Because the image
   deletes `/docker-entrypoint.d`, nothing can render an envsubst template inside the
   container, and the whole `apps/edge-auth/nginx/` tree arrives as one read-only directory
   bind. The deploy step must render `nginx.conf` and `conf.d/docagent.conf` on the host
   and compose must bind-mount both results over the directory bind (3.2). Without that,
   Nginx starts against raw `${…}` placeholders and fails to parse.
8. **`/var/cache/nginx` tmpfs ownership.** Mounted `mode=0770` with no `uid`/`gid`, so it
   is `root:root` and the UID-10005 worker cannot create its temp directories. Needs
   `uid=10005,gid=10005` (3.6).
9. **`EDGE_RATE_LIMIT_LOGIN_PER_MINUTE` / `EDGE_RATE_LIMIT_API_PER_MINUTE`** appear in
   `infra/env/edge-auth.env.example` but not in the shared conventions list. They are now
   honoured: Caddy reads them directly, Nginx gets them at render time. Add them to the
   shared list.
10. **`PRIVACY_LOG_REDACTION` is not implemented and should not be.** It also appears in
    `infra/env/edge-auth.env.example`. The log format in both implementations is
    structurally incapable of emitting personal data; there is nothing to toggle, and a
    variable that *looks* like it could turn redaction off contradicts "not disableable in
    production". Recommend removing it from the env example for this unit.

## 6. Definition of Done

### 6.1 Documentation and limits
- [x] Identity contract and forward-auth semantics documented and versioned in `policy/`.
- [x] Time, memory, retry and connection limits defined (3.6, 3.7, and per-snippet timeouts).
- [x] Writable-path and port-binding requirements published for the compose worker.
- [ ] Operator documentation and rollback procedure in `docs/runbooks/` — rollback is
      "previous proxy config + previous image digest", and needs writing by the runbook
      worker.

### 6.2 Tests — none written, none run
- [ ] Forward-auth accept and deny.
- [ ] **Auth service down → deny.** Stop Tinyauth; every authenticated route must refuse.
- [ ] Header-injection: client sends each header on the deny list; the upstream must see the
      proxy's value or no header, never the client's. Run against **both** implementations.
- [ ] Inter-tenant test: an identity for tenant A cannot reach tenant B's content.
- [ ] Log-leak test: drive traffic with a cookie, a query string, a filename and an email in
      the request; assert none appears in the access log. Run against **both**.
- [ ] Cookie flags, TLS policy (1.0/1.1 refused, unknown SNI refused), HSTS present on 4xx.
- [ ] Rate limit trips and returns `429` + `problem+json`; forged `X-Forwarded-For` does not
      evade it.
- [ ] `413` on an oversized body, with a clean typed response.
- [ ] WebSocket upgrade through forward-auth, with an idle period longer than 60s.
- [ ] Parity test: the same request set against Caddy and Nginx yields the same statuses and
      the same downstream headers.

### 6.3 Metrics and acceptance evidence
- [ ] Auth success/denial rate, P95 auth sub-request latency, active sessions, TLS handshake
      errors, 429 rate, peak RSS against the 192m limit — recorded as acceptance evidence.
      **No measurement has been taken.**

### 6.4 Privacy
- [ ] Retention and erasure tables updated for the two stores this unit introduces:
      Tinyauth **accounts/sessions** and **edge access logs**.
- [ ] End-to-end erasure test: deleting an account leaves no trace of it in Tinyauth, the
      session store, or any active store — and the erasure register is replayed against the
      latest `tinyauth-db` backup before it returns to service.
- [ ] DPIA screening updated. No new external data transfer is introduced by this unit: all
      upstreams are on `docagent-internal`, and the only outbound destination is the ACME
      CA under the Caddy implementation (certificate issuance; no personal data).

## 7. Related

- [`caddy/Caddyfile`](caddy/Caddyfile) · [`nginx/conf.d/docagent.conf`](nginx/conf.d/docagent.conf) — the two implementations
- [`policy/header-allowlist.md`](policy/header-allowlist.md) — the identity contract
- [`policy/trusted-proxies.md`](policy/trusted-proxies.md) — forwarded-identity trust
- [`policy/mfa-requirements.md`](policy/mfa-requirements.md) — the unticked MFA gate
- [`policy/session-revocation.md`](policy/session-revocation.md) — departure runbook
- [`../web/`](../web/README.md) — consumer of the identity headers asserted here
- [`../../services/api/`](../../services/api/README.md) — business authorization and ACL
- [`../../infra/docker/`](../../infra/docker/) — `edge-auth.Dockerfile`, image pins, scan policy
- [`../../infra/compose/`](../../infra/compose/) — networks, volumes, tmpfs, limits, encrypted disks
- [`../../docs/runbooks/`](../../docs/runbooks/) — revocation, certificate and rollback runbooks
- [`../../docs/adr/`](../../docs/adr/) — IAM decisions, including Tinyauth over Keycloak
- Spec sections: 08 (authentication, trusted proxies, MFA, isolation), 08A (cookies, notice,
  account deletion), 02A (Identity Edge service), 11 (Tinyauth on a constrained VPS)
