# tests — the suite that proves the api unit's rules, without a web framework

> Deployment unit: api
> Spec sections: 08, 08A, 10, 12
> Phase: P0

## 1. Responsibility

Executable evidence for the rules the `api` unit claims to enforce: role enforcement, the tenant +
ACL predicate, 404-not-403, upload caps, the quarantine fail-closed gate, the log field allowlist,
erasure proof, and SSRF refusal.

The suite has four layers, and the split is deliberate. `unit/` and `security/` import only
`app/*` plain-Python modules and `docagent_shared`, so every security rule is testable with no
database, no broker and no HTTP client — that is why the rules live in plain Python. `transport/`
exercises the ASGI app itself, because a rule that is correct in a function and never reached by a
route is not enforced. `contracts/` compares the hand-written pydantic models against the
generated ones, because a model that disagrees with the contract is a route that lies about what
it accepts — which is how `POST /jobs` came to answer 500 for three of its four documented kinds.

**Owns**
- `unit/` — policy matrix, ACL predicate, caps, quarantine gate, error envelope, idempotency.
- `security/` — inter-tenant leaks, 404-not-403, header spoofing, log allowlist, SSRF corpus.
- `transport/` — `create_app`, middleware order, identity at the boundary, every mounted route,
  the three exception handlers, `/healthz` and `/readyz`, `Idempotency-Key`, the `/internal/v1`
  trust boundary, RabbitMQ topology provisioning before readiness, and the WebSocket and SSE
  streams.
- `contracts/` — every hand-written model against its generated counterpart: field names, the
  required set and enum value sets, with a total classification of what is not compared.
- The fixtures in `conftest.py` that build a `RequestContext` and an `AclRecord`, and
  `transport_harness.py`, which builds the real app with only the drivers substituted.

**Does not own**
- Database and broker round-trips against real servers: they need testcontainers and belong to
  `tests/integration/` — a directory that does not exist yet. `transport/` replaces the asyncpg
  pool and the AMQP/Redis clients, so it proves the seam, never the driver.

## 2. Planned structure

```
tests/
  conftest.py            # context and ACL-record factories
  factories.py           # make_context / make_record, imported bare under importlib mode
  transport_harness.py   # build_app / make_client / edge_headers — same import idiom
  unit/                  # rules: roles, caps, quarantine, envelope, idempotency, retention
  security/              # leaks: 404-not-403, inter-tenant, log allowlist, SSRF, spoofed identity
  contracts/             # hand-written models vs the generated ones
    test_contract_model_drift.py  # names, required set, enum value sets; nothing skipped
  transport/             # the ASGI seam, over real HTTP
    test_every_route_answers.py   # every mounted route answers; none 500s `missing_adapter`
    test_identity_boundary.py     # the per-header trust table in core/identity.py
    test_middleware_order.py      # correlation id -> trust -> tenant -> context -> logging
    test_error_handlers.py        # the three handlers and the `_safe_details` allowlist
    test_health_endpoints.py      # /healthz touches nothing; /readyz probes and reports codes
    test_idempotency.py           # the header is required, replays, and is scoped to the caller
    test_internal_surface.py      # /internal/v1 as a security boundary: three gates
    test_realtime_transport.py    # the WebSocket loop and the SSE generator
```

`transport_harness.attach_adapters` calls the **real** `composition.wire()` and substitutes only
`open_pool`, `AmqpPublisher`, `AmqpQueueDepth`, `RedisFanout` and `RedisUsageCounter`. That is the
point: a hand-written adapter list goes stale the moment somebody registers a new adapter, and
"the harness forgot to wire it" is indistinguishable from "production forgot to wire it" — which
is the exact defect this layer exists to detect.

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
- [x] Router tests with `TestClient` — `transport/`, 184 tests. `httpx` 0.29.0 is installed, so
      the blocker recorded here is gone. Measured effect on application-only coverage
      (`pytest --cov=app`), 2026-12-03: **78% -> 91%**, with `factory.py` 0 -> 90%,
      `core/health.py` 0 -> 98%, `core/middleware.py` 23 -> 92%, `core/deps.py` 48 -> 88%,
      `jobs/router.py` 0 -> 97%, `privacy/router.py` 0 -> 100%, `ws_router.py` 0 -> 93%,
      `documents/router.py` 0 -> 80%, `llm/router.py` 0 -> 53%, `api_v1.py` 0 -> 67%,
      `internal_v1.py` -> 90%. Still 0%: `app/main.py` (reads the real environment at import)
      and `app/llm/keys.py` (not a transport module and untested anywhere — raised with A).

## 5. Rules & constraints

- A security test is never weakened to make a change pass; the fix belongs on the other side of the
  check.
- Fixtures carry no real personal data; the log-leak test uses obvious synthetic markers.
- A defect found by a test is recorded as `@pytest.mark.xfail(strict=True)` with the owner, the
  file and the reason — never by softening the assertion. `strict=True` means the marker turns the
  suite **red** when the defect is fixed, so it cannot quietly become a permanent pin. Five are
  open; they are listed in section 6 and were raised with their owners in `handoff.md`.
- `transport/` asserts the status, the error code and the `reason_code` — not prose. A test that
  matched an error message would break on a wording change and pass on a wrong refusal.

## 6. Definition of Done

- [x] Unit and security tests green with `pydantic` and `pytest` only
- [x] Transport tests green over a real ASGI client, with the drivers substituted
- [ ] Integration tests green once testcontainers are available — `tests/integration/` does not
      exist, so no DB or broker round-trip is covered anywhere in this unit
- [x] The log-leak assertion is blocking, not advisory

### Open defects pinned by a strict xfail

| test | owner | defect |
| --- | --- | --- |
| `test_posting_a_documented_job_kind_must_not_500[ocr\|export\|privacy]` | A | `jobs/router.py::_references_for` omits the references the ocr / export / privacy queue contracts require, so three of the four documented `JobKind` values 500 with `missing_reference`. Only `agent` works. |
| `test_a_retried_rights_request_does_not_open_a_second_one` | A / B | `privacy/router.py::open_request` takes `IdempotencyKeyDep` and never calls `replay_or_reserve` / `remember`, so a retry opens a second rights request. Same defect F reported for `POST /exports`, fixed there and not here. |
| `test_a_websocket_frame_is_validated_like_an_sse_frame` | A | `realtime/ws_router.py` subscribe branch sends the raw journal row; the SSE generator validates through `AguiEvent` and strips `tenant_id`. The socket ships `tenant_id` and bypasses the field allowlist the module docstring claims it enforces. |

## 7. Related

- [`../README.md`](../README.md) · [`../app/README.md`](../app/README.md)
- [`../../../packages/contracts/schemas/common/error.json`](../../../packages/contracts/schemas/common/error.json)
