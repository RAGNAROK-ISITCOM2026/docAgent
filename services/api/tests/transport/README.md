# tests/transport — the ASGI seam, exercised over real HTTP

> Deployment unit: api
> Spec sections: 08, 08A, 10, 12
> Phase: P0

## 1. Responsibility

Proof that the rules `../unit/` and `../security/` verify are actually **reached** by a request.

Before this directory existed, all 761 tests in the package called domain functions with a
hand-built `RequestContext`. Nothing imported `create_app`, a router, or an HTTP client, so
`factory.py`, `api_v1.py`, `core/health.py`, every `*/router.py`, `ws_router.py` and `llm/keys.py`
sat at **0% coverage** and a route that hard-500s with `missing_adapter` passed the entire suite.
Six routes were in that state. A correct rule that no route calls is not an enforced rule.

**Owns**
- `create_app`: middleware registration, the three exception handlers, the router mount.
- The middleware order, and the two early exits (`PUBLIC_PATHS`, `/internal/v1`).
- Identity at the boundary: peer trust, the forwarded/dropped header split, tenant resolution.
- That every mounted route resolves to a handler and no route answers `missing_adapter`.
- `/healthz` and `/readyz`, which are mounted outside `/api/v1`.
- `Idempotency-Key` as a transport concern, and the replay post-check.
- The `/internal/v1` trust boundary, tested as a security boundary.
- The WebSocket loop and the SSE generator.

**Does not own**
- The rules themselves. This layer asserts a status, an error code and a `reason_code`; the
  semantics are `../unit/`'s. Restating a rule here would create a second, weaker copy.
- Real drivers. The asyncpg pool and the AMQP/Redis clients are substituted, so this proves the
  seam and never the driver. Driver round-trips belong to `tests/integration/`, which does not
  exist yet.

## 2. Planned structure

```
tests/transport/
  conftest.py   # fixtures only: app, client, worker_client, outside_client
  README.md     # this file
```
plus `../transport_harness.py`, which holds the builders. It lives one level up because
`pythonpath` includes `tests/`, so a module there is importable bare — the same idiom
`factories.py` already uses for the unit suite.

| module | tests | what it pins |
| --- | --- | --- |
| `test_error_handlers.py` | 19 | The three exception handlers, the envelope shape, and `_safe_details` as the allowlist that reaches the wire. |
| `test_every_route_answers.py` | 36 | Every mounted route answers; none returns 500 `missing_adapter`. Two guards keep the tables exhaustive against the OpenAPI document and the internal router. |
| `test_health_endpoints.py` | 14 | `/healthz` touches nothing; `/readyz` probes, times out, and reports a code rather than a stack trace. |
| `test_idempotency.py` | 21 | `Idempotency-Key` required, honoured on retry, and re-checked against the caller after the store answers. |
| `test_identity_boundary.py` | 24 | The per-header trust table in `core/identity.py`: what the edge may assert, from where, and what stays dropped. |
| `test_internal_surface.py` | 37 | `/internal/v1` as a security boundary: peer CIDR, per-surface service allowlist, no `Remote-User`. |
| `test_middleware_order.py` | 18 | correlation id -> header trust -> tenant resolution -> context binding -> logging, each hop proved by what would break if it moved. |
| `test_realtime_transport.py` | 15 | The WebSocket loop and the SSE generator, over a real connection. |

**184 tests** (178 passing plus 6 declared defects), measured 2026-12-03.

## 3. Interfaces & contracts

`transport_harness.attach_adapters` calls the **real** `composition.wire()` and substitutes only
`open_pool`, `AmqpPublisher`, `AmqpQueueDepth`, `RedisFanout` and `RedisUsageCounter`, then
replaces the two pool-backed repositories. This is deliberate and it is the most important design
decision in the directory: a hand-written adapter list goes stale the moment somebody registers a
new adapter, and "the harness forgot to wire it" is indistinguishable from "production forgot to
wire it" — which is the exact defect this layer exists to detect.

Three peer networks, and they are not arbitrary:

| network | meaning |
| --- | --- |
| `10.0.0.0/24` | the edge — `API_TRUSTED_PROXY_CIDRS` |
| `10.9.0.0/24` | the workers — `API_INTERNAL_PEER_CIDRS` |
| `203.0.113.0/24` | neither. TEST-NET-3 (RFC 5737), so a leak would be unmistakable |

`Settings.__post_init__` refuses to start when the first two overlap, which is what makes
"the edge cannot reach `/internal/v1`" structural rather than a matter of configuration
discipline.

`TestClient` is never entered as a context manager: `__enter__` runs the lifespan, and this app's
lifespan is `wire()`, which opens a PostgreSQL pool. `raise_server_exceptions=False` is required
rather than convenient — with it True, Starlette re-raises instead of letting the `Exception`
handler answer, and that handler is one of the things under test.

## 4. Implementation plan

### P0
- [x] Every mounted route answers, with exhaustiveness guards against the OpenAPI document
- [x] The three exception handlers and the error envelope on the wire
- [x] Middleware order, both early exits, and the request/security log lines
- [x] `/healthz` and `/readyz`, including timeout and probe-failure paths
- [x] Identity: peer trust, `FORWARDED_HEADERS`, `DROPPED_HEADERS`, tenant resolution
- [x] `Idempotency-Key` required, replayed, and scoped; the `replay_not_scoped` post-check
- [x] `/internal/v1`: three gates, each alone and combined
- [x] WebSocket and SSE
- [ ] `app/main.py` (4 statements) is still 0%: it reads the real environment at import time.
      Covering it means importing the module under a patched environment, which is worth doing
      and is not done here.
- [ ] `app/llm/keys.py` is still 0% and is **not** a transport module — it has no test anywhere.
      It is provider-key custody, so it should not stay uncovered. Raised with teammate A.

## 5. Rules & constraints

- A defect is recorded with `@pytest.mark.xfail(strict=True)` naming the owner, the file and the
  reason — never by softening an assertion. `strict=True` turns the suite red when the defect is
  fixed, so the marker cannot silently become a permanent pin. Five are open; see `../README.md`
  section 6.
- Assert the status, the `code` and the `reason_code`. A test matching an error *message* breaks
  on a wording change and passes on a wrong refusal.
- No test asserts on document content, a filename, or personal data. The canaries
  (`CANARY-FILENAME`, `CANARY-QUESTION`, `CANARY-CONTENT`) are synthetic markers asserted to be
  **absent** from logs and responses.
- Never weaken a security control to make a route answer. If a gate refuses, that is the result.

## 6. Definition of Done

- [x] Input/output contract documented — the route tables are the contract, and two guards keep
      them equal to the mounted route set
- [x] Security and edge-case tests: untrusted peer, spoofed tenant, cross-surface worker, replay
      from another tenant, oversized and malformed input
- [x] Logs asserted to carry `correlation_id` and no personal data
- [x] Time and memory limits exercised: `readiness_timeout_ms`, the upload cap, `attempt` bounds
- [x] Metrics recorded: application-only coverage of `services/api` 78% -> 90%
- [x] No new store, so the retention and erasure tables are unchanged
- [ ] The end-to-end erasure, inter-tenant and log-leak gates are `evaluation/`'s, not this
      directory's; see `evaluation/baselines/`

## 7. Related

- [`../README.md`](../README.md) — the suite as a whole and the open defect table
- [`../unit/README.md`](../unit/README.md) — the same rules, as functions
- [`../../app/core/identity.py`](../../app/core/identity.py) — the per-header trust table
- [`../../app/core/middleware.py`](../../app/core/middleware.py) — the documented order
- [`../../app/internal_v1.py`](../../app/internal_v1.py) — the worker surface
- [`../../../../packages/contracts/schemas/common/error.json`](../../../../packages/contracts/schemas/common/error.json)
