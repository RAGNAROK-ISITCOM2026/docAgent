# 08 — Trust boundaries

> Spec sections: 08, 02A
> Status: **specified; worker hardening and network segmentation exist as compose configuration
> only — never brought up, never verified.**
> Phase: P0

## The boundaries

Source: [`diagrams/trust-boundaries.mmd`](diagrams/trust-boundaries.mmd).

| # | Boundary | Rule |
|---|---|---|
| B1 | Internet → Identity Edge | Only ingress. TLS terminates here. Rate limits here. |
| B2 | Edge → API | The edge **deletes every `Remote-*` header from the client** on every route, *before* the forward-auth sub-request, then sets the trusted set from the forward-auth response. The API believes identity headers only from a trusted peer address. |
| B3 | API → workers | RabbitMQ references only. A worker re-checks the tenant filter; it never trusts the message to have done so. |
| B4 | Workers → outside | Egress closed except explicitly required destinations. |
| B5 | Agent ↔ retrieved content | Document text and RAG passages are **untrusted data, never instructions**. |
| B6 | Agent → tools | Everything passes the Tool Broker. |
| B7 | Tenant ↔ tenant | Tenant filter and ACL before and after every access. |
| B8 | Operator → tenant content | `platform_admin` has none by default; only a tenant-authorized, time-boxed, logged break-glass exception. |

## Why the edge strips `Remote-*` before the auth sub-request

The sub-request inherits the client's headers. A forged `Remote-User` that survived to that point
could influence the authorization decision itself — the worst possible place to leak it to. So the
deny list is applied on every inbound request, on every route, ahead of forward-auth. It covers
`Remote-User`, `Remote-Groups`, `Remote-Name`, `Remote-Email`, `Remote-Email-Hash`,
`X-Forwarded-User`, `X-Forwarded-Groups`, the `Remote-*` prefix catch-all, `X-Real-IP`,
`X-Correlation-Id`, and the forwarded host/proto/port headers.

⚠️ That same deny list is where defect 3 of the identity contract comes from: `X-Correlation-Id` is
stripped and nothing the API reads replaces it. Stripping is correct; failing to re-set a
correlation header the API reads is the defect. See
[`06-interservice-rules.md`](06-interservice-rules.md).

## Worker isolation

Workers run non-root, with a temporary filesystem, CPU / RAM / PID limits, no Docker socket, and
no sensitive host mount. Outbound network is closed except for explicitly required destinations.
Compose declares three networks — `docagent-internal`, `docagent-edge`, `docagent-egress` — so
that only the units that need egress have it. **This is configuration, not a verified property:
nothing has been brought up.**

## Untrusted-data zones

Three zones where input must never be able to act:

1. **Uploaded bytes.** Validated, antivirus-gated, quarantined. Antivirus unavailable ⇒ the
   document stays in quarantine. Unknown sensitivity ⇒ treated as Sensitive.
2. **Document IR and retrieved passages.** Fed to agents as data. A document cannot grant a
   permission, select a tool, or remove a review.
3. **Tenant-supplied endpoints.** HTTPS only; private, loopback and metadata addresses refused;
   redirects and DNS re-resolved. In doubt, refuse.

## Secrets

Provider API keys are server-side only — never in the browser, a log, or a prompt. LLM traces
carry identifiers, model, token count, duration, cost and error code, nothing else. No log line
may contain an API key, a cookie, document content or an excerpt, a prompt, an LLM response, a
user question, a filename, or an email. Not disableable in production.

## Fail closed

No antivirus ⇒ quarantine. Unknown sensitivity ⇒ Sensitive. No legal basis and purpose ⇒ corpus
blocked. No verified encryption at rest ⇒ no real documents. Untrusted identity ⇒ refuse the
request.

## Known gaps

- The identity contract between B1/B2 and the API does not hold — three defects, documented in
  [`06-interservice-rules.md`](06-interservice-rules.md). Deployment blocker.
- No inter-tenant or log-leak test has been run against a live stack; the suites exist at source
  level only.
- Worker isolation, network segmentation and egress closure are unverified: no image is built.

## Related

- [`05-data-boundaries.md`](05-data-boundaries.md) · [`06-interservice-rules.md`](06-interservice-rules.md)
- [`../compliance/README.md`](../compliance/README.md) · [`../runbooks/README.md`](../runbooks/README.md)
- [`../../infra/README.md`](../../infra/README.md)
