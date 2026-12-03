# security — leak and refusal tests for the api unit

> Deployment unit: api
> Spec sections: 08, 08A, 10
> Phase: P0

## 1. Responsibility

The tests that exist to catch a leak: 404-not-403 on `app.documents.service.read_document`,
inter-tenant access through `app.policy.tenant` and `app.policy.acl`, identity spoofing against
`app.core.identity.forwarded_identity`, the log field allowlist in `app.core.logging`, the SSRF
corpus against `app.llm.endpoints`, the no-fallback proof for
`app.llm.gateway.resolve_target`, and the break-glass rules in `app.policy.breakglass`
(`platform_admin` holds no standing tenant-content access; a grant is time-boxed and logged).

## 2. Planned structure

```
security/
  test_404_not_403.py           # existence must not leak across a tenant boundary
  test_inter_tenant.py          # read, list, versions, privacy, realtime
  test_identity_spoofing.py     # Remote-* headers from outside the proxy network
  test_log_allowlist.py         # no content field can be emitted
  test_ssrf.py                  # https-only, private/metadata refusal, rebinding, redirects
  test_no_provider_fallback.py  # no second provider, region or retention policy
  test_breakglass.py            # time-boxed, logged; no standing platform_admin content access
```

## 3. Interfaces & contracts

Pure-Python imports only. The SSRF suite injects a resolver, so no DNS query is made, and the
documents suite injects a deliberately tenant-blind repository so the service's own scoping is
what is being proven.

## 4. Implementation plan

### P0
- [x] All seven areas above (break-glass added 2026-12-03: 17 tests, mutation-verified)
- [ ] Header-spoofing test through the real ASGI stack (needs an ASGI test client)

## 5. Rules & constraints

These tests are blocking in CI and are never skipped, marked xfail, or relaxed.

## 6. Definition of Done

- [x] Green, and each one fails if its check is removed

## 7. Related

- [`../README.md`](../README.md) · [`../../app/policy/README.md`](../../app/policy/README.md)
