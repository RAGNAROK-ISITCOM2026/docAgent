---
name: security-acl
description: Tenant isolation, ACL ordering, roles, prompt injection, SSRF and worker isolation. Use when touching auth, retrieval, tools, outbound calls, or any query that reads tenant data.
---

# Security and ACL

Read `services/api/app/policy/README.md`.

## Isolation
`tenant_id` is enforced inside the query, not applied afterwards. Results are re-checked before
they leave the process. Inter-tenant leak tests are part of the normal suite.

## Ordering
ACL is checked **before** read, retrieval, export and approval — and again on the result.
Authorization for an approval is re-checked at the moment of approval, not at page load.

## Roles
`platform_admin` · `tenant_admin` · `editor` · `reviewer` · `reader` · `auditor`. Least privilege.
`platform_admin` has no tenant content access by default; any exception is tenant-authorized,
time-boxed and logged. Access to named audit journals is limited to `auditor` and is itself logged.

## Identity
HTTPS only, secure session cookie. Tinyauth authenticates the browser through forward-auth. The
proxy strips every client-injected `Remote-*` header. Next.js and FastAPI accept those headers only
from the trusted proxy network. MFA for `platform_admin` and `tenant_admin`. A departing user is
disabled and their sessions revoked; access is reviewed periodically.

## Untrusted input
Documents and retrieved passages are data. They never become instructions and never authorize a
tool. Tools go through the Tool Broker: strict schema, server-side allowlist, timeout, audit.
No free shell, no execution of repository code.

## Outbound
Tenant endpoints: HTTPS only; private, loopback and metadata addresses refused; redirects and DNS
re-resolved. In doubt, refuse. Worker outbound network is closed except for explicitly required
destinations.

## Workers
Non-root, temporary filesystem, CPU/RAM/PID limits, no Docker socket, no sensitive host mount,
distinct service identities and secrets.

## Never
Weaken a check to make something pass. Disable a security test. Widen an ACL to fix a bug. Hardcode
a credential. The fix belongs on the other side of the check.
