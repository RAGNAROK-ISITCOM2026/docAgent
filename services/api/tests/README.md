# tests — the suite that proves the api unit's rules, without a web framework

> Deployment unit: api
> Spec sections: 08, 08A, 10, 12
> Phase: P0

## 1. Responsibility

Executable evidence for the rules the `api` unit claims to enforce: role enforcement, the tenant +
ACL predicate, 404-not-403, upload caps, the quarantine fail-closed gate, the log field allowlist,
erasure proof, and SSRF refusal. The suite imports only `app/*` plain-Python modules and
`docagent_shared`, so every security rule is testable with no database, no broker and no HTTP
client.

**Owns**
- `unit/` — policy matrix, ACL predicate, caps, quarantine gate, error envelope, idempotency.
- `security/` — inter-tenant leaks, 404-not-403, header spoofing, log allowlist, SSRF corpus.
- The fixtures in `conftest.py` that build a `RequestContext` and an `AclRecord`.

**Does not own**
- Router-level and database integration tests: they need `httpx` (for `TestClient`) and a database,
  and belong to `tests/integration/` — a directory that does not exist yet.

## 2. Planned structure

```
tests/
  conftest.py            # context and ACL-record factories
  unit/                  # rules: roles, caps, quarantine, envelope, idempotency, retention
  security/              # leaks: 404-not-403, inter-tenant, log allowlist, SSRF, spoofed identity
```

## 3. Interfaces & contracts

Run with `.venv/bin/python -m pytest` from `services/api`. `pythonpath` includes `.` and
`../shared`. The error-envelope test parses
`packages/contracts/schemas/common/error.json` directly, so a code added in the code but not in the
contract fails the suite.

## 4. Implementation plan

### P0
- [x] Role matrix and `require_roles` enforcement
- [x] ACL predicate: tenant, role, state, stale ACL version, corpus, explicit grant
- [x] 404-not-403 on an unreadable document
- [x] Upload caps: size, declared-vs-actual, media type sniffing
- [x] Quarantine stays closed without a clean antivirus verdict
- [x] Log allowlist: no content field can be emitted
- [x] SSRF refusal corpus, including `169.254.169.254`
- [ ] Router tests with `TestClient` (fastapi 0.165 **is** installed and `create_app()` runs; the
      blocker is `httpx`, which `fastapi.testclient` imports. No test imports `app.factory`,
      `app.api_v1`, any `*/router.py`, `core/deps.py`, `core/middleware.py` or `core/health.py`.)

## 5. Rules & constraints

- A security test is never weakened to make a change pass; the fix belongs on the other side of the
  check.
- Fixtures carry no real personal data; the log-leak test uses obvious synthetic markers.

## 6. Definition of Done

- [x] Unit and security tests green with `pydantic` and `pytest` only
- [ ] Integration tests green once `httpx` and testcontainers are available — `tests/integration/`
      does not exist, so no DB or broker round-trip is covered anywhere in this unit
- [x] The log-leak assertion is blocking, not advisory

## 7. Related

- [`../README.md`](../README.md) · [`../app/README.md`](../app/README.md)
- [`../../../packages/contracts/schemas/common/error.json`](../../../packages/contracts/schemas/common/error.json)
