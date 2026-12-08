# core — cross-cutting runtime: settings, request context, redacted logging, tracing, DI, clients

> Deployment unit: api
> Spec sections: 02A, 08, 08A, 09, 10, 11
> Phase: P0

## 1. Responsibility

`core` is the plumbing every other module in the `api` unit depends on and that none of them may
reimplement: typed settings and secret loading, the request context that carries the audit
identifiers, structured JSON logging with a field allowlist and a redaction filter, OpenTelemetry
wiring, the error envelope, the dependency-injection surface, and the PostgreSQL / Redis / RabbitMQ
clients. It also owns the automated test that injects fake personal data through the stack and
**fails the build** if that data appears in logs or traces.

**Owns**
- `Settings` (typed, validated at startup) and secret loading by reference.
- `RequestContext` and its contextvar propagation, including into background tasks.
- JSON log formatter, field allowlist, redaction filter; log sampling policy.
- OpenTelemetry tracer/meter providers, exporters and span attribute allowlist.
- Error envelope and exception handlers.
- DB session lifecycle, Redis client with TTL enforcement, RabbitMQ publisher with confirms.
- The log/trace personal-data leak test.

**Does not own**
- Any business rule, ACL decision or quota value — `../policy`.
- Provider keys and outbound HTTP policy — `../llm`.
- Retention durations and erasure steps — `../privacy`.
- Collector, Loki, Prometheus and Grafana deployment — `../../../../infra/observability`.

## 2. Planned structure

```
core/
  __init__.py
  settings.py              # typed Settings, validated at startup, fail fast on missing value
  secrets.py               # load by reference (file/env name), never log or echo a value
  context.py               # RequestContext + contextvars; propagated into tasks and publishes
  identity.py              # the trust boundary: forwarded_principal (browser plane) and
                           #   internal_principal (worker plane); neither invents a tenant
  middleware.py            # correlation id, identity trust, context binding, timing;
                           #   /internal/v1 takes the worker branch and binds no tenant
  logging/
    config.py              # JSON formatter, levels, sampling, one handler
    allowlist.py           # the only log fields permitted; everything else is dropped
    redaction.py           # pattern + key based scrubbing applied before the handler
  tracing/
    otel.py                # tracer/meter providers, OTLP exporter, resource attributes
    attributes.py          # span attribute allowlist mirroring the log allowlist
  errors.py                # error envelope, exception handlers, no internal leakage
  deps.py                  # FastAPI dependency providers (db, redis, broker, context)
  db.py                    # engine, reduced pool, session scope, statement timeout
  cache.py                 # Redis client; refuses a key without tenant scope or without TTL
  broker.py                # Publisher port + the bus guard, validated against the generated
                           #   queue model for the routing key; no content at any depth
  qdrant_points.py         # [built] the one Qdrant adapter: delete + exact count of one
                           #   document's points (erasure only), filter always tenant + document
  health.py                # /healthz liveness, /readyz dependency readiness
  tests/
    test_log_allowlist.py  # unknown field dropped, allowed field kept
    test_redaction.py      # key, cookie, email, filename, excerpt patterns scrubbed
    test_no_pii_leak.py    # injects fake personal data end to end; FAILS if it surfaces
```

## 3. Interfaces & contracts

**Inbound** — in-process only: `get_settings()`, `get_context()`, `get_session()`, `get_cache()`,
`get_broker()`, `log = get_logger(__name__)`, plus the ASGI middleware stack.

**Outbound** — PostgreSQL (reduced pool), Redis, RabbitMQ, OTLP endpoint of the local collector.

**Events** — none of its own; it stamps every log line, span and published message with the context.

Request context, for illustration only:

```
{ "tenant_id": "...", "user_id": "pseudonymised",   # service_id instead for internal callers
  "job_id": "...", "run_id": "...",                 # absent on non-job requests
  "correlation_id": "..." }                         # generated at the edge, echoed in errors
```

Env var **names** only: `API_ENV`, `API_LOG_LEVEL`, `API_LOG_SAMPLING_RATE`,
`API_TRUSTED_PROXY_CIDRS`, `API_DB_DSN_REF`, `API_DB_POOL_SIZE`, `API_DB_MAX_OVERFLOW`,
`API_DB_STATEMENT_TIMEOUT_MS`, `API_REDIS_URL_REF`, `API_REDIS_DEFAULT_TTL_SECONDS`,
`API_RABBITMQ_URL_REF`, `API_OTLP_ENDPOINT`, `API_WEB_CONCURRENCY`, `API_WORKER_MAX_REQUESTS`.

## 4. Implementation plan

> **Status (verified 2026-12-03)** — implemented **and tested**: `settings.py`, `secrets.py`
> (redacted `SecretRef`), `context.py` (contextvar + `RequestContext` from the shared library),
> `identity.py` (trusted proxy rule), `logging/` allowlist + redaction via the pure `log_line()`,
> `cache.py` (scoped key + TTL), `broker.py` (payload guard).
>
> Implemented but **imported by no test** — the correction to the previous status block, which
> listed these as simply "implemented": `middleware.py` (the whole context-binding and
> identity-refusal path, including its security-audit log line), `health.py` (`/healthz`,
> `/readyz`), `deps.py` (the only fastapi file), and `StructuredLogger`/`configure_logging` in
> `logging/config.py` (the sampling policy and the one-handler rule).
>
> **`broker.py` could not publish anything, on any queue.** The guard held a hand-written
> `ALLOWED_PAYLOAD_KEYS` and rejected every nested value, while all four queue contracts nest the
> audit identifiers under `identity` — so `guard_payload` raised `payload_not_a_reference` for
> every contract-shaped message. 13 declared keys were refused and 12 allowed keys appeared in no
> contract. It was invisible only because `LoggingPublisher` discarded the message before the
> guard ran; the real AMQP publisher would have been the first thing to expose it. The guard now
> **validates against `docagent_contracts.queues.*` for the routing key**, so the bus guard and
> the contract cannot drift again — and this is the first consumer of the generated Python models
> anywhere in the repo, which closes the P1 "generated models actually used by a service" item.
> The three properties a model does not give are kept on top: no content field *at any depth*
> (recursive, mirroring `_queue-envelope.json#/$defs/noContentFields`, with a test asserting the
> mirror is exact), a per-value reference cap on the no-contract path, and a bounded message.
> `jobs/messages.py` is the other half: it builds each queue's shape, so `identity` is assembled
> once and `plan_ref`/`result_ref`/`object_ref` are references rather than inlined content.
>
> **Corrections for wave 1.** The broker publisher, the quota counter and the readiness probes
> are no longer missing — but they live in `../composition.py`, not here, because `core` owns the
> *rules* and the composition root owns the *clients*: `core/broker.py` keeps the `Publisher`
> Protocol and `guard_payload`, and `composition.AmqpPublisher` implements it with publisher
> confirms, persistence and a bounded 3-attempt retry. Likewise the Redis quota counter
> `../policy/quotas.py` assumed now exists as `composition.RedisUsageCounter` behind
> `../policy/usage.py`'s port. `core/deps.py` gained the providers that read them
> (`get_usage_counter`, `get_scanner`, `get_fanout`, `get_run_repository`,
> `get_legal_basis_registry`), and `get_queue_depth` became a coroutine so it can await a real
> broker probe per request instead of reading a constant.
>
> `identity.py` gained `internal_principal` for the `/internal/v1` surface — a second trust rule,
> deliberately not a relaxation of the first: it requires the peer inside
> `API_INTERNAL_PEER_CIDRS`, a `Remote-Service` in that surface's allowlist, and the *absence* of
> `Remote-User`. `Settings` refuses to start if that network overlaps `API_TRUSTED_PROXY_CIDRS`,
> so the browser plane cannot reach the worker routes even with a missing proxy rule. The
> browser-plane rule is untouched: `Remote-Tenant` and `Remote-Acl-Version` remain in
> `DROPPED_HEADERS`, and the tenant is still resolved server-side through `TenantMembershipPort`.
> 35 assertions in `../../tests/unit/test_internal_surface.py`.
>
> Still not implemented: `db.py` (the pool is opened by `../composition.py:open_pool`; there is no
> per-request session scope because this plane uses asyncpg directly, not a session), `tracing/`,
> the span-side leak test, and the dead-letter path. `middleware.py` and `health.py` are still
> imported by no test — including the new internal branch, whose *rule*
> (`identity.internal_principal`) is proven but whose ASGI wiring is not.

### P0
- [x] `Settings` validated at import time; a missing or malformed required value aborts startup
      rather than defaulting to something permissive.
- [x] Secrets loaded by reference (file path or env var name) and wrapped in a type whose `repr`
      and `str` are redacted, so an accidental format string cannot print one.
- [ ] `RequestContext` built in middleware from the correlation id header (generated if absent) and
      the trusted identity headers; stored in a contextvar and copied into background tasks and
      RabbitMQ message headers. *(written, and `message_headers` carries it onto the bus; the
      middleware itself is still untested. On `/internal/v1` **no** context is built from a
      header — the tenant comes from the job row the worker names, re-read under a tenant-scoped
      query, because a worker holds no membership and no role.)*
- [x] JSON logging with exactly one handler; every record passes the allowlist filter first, then
      the redaction filter. A field not on the allowlist is dropped, not truncated.
- [x] Redaction patterns for API keys and bearer tokens, cookies, emails, filenames, document
      excerpts, prompts and completions; applied to message, args and extras.
- [x] User identifiers pseudonymised in logs; the mapping lives in PostgreSQL, never in a log line.
- [ ] OpenTelemetry: trace id propagated from the request through the job to the worker spans; span
      attributes restricted to the same allowlist. LLM spans carry ids, model, token counts,
      duration, cost and error code only.
- [x] Error envelope `{code, message, correlation_id, details?}`; handlers map domain errors to
      stable codes and never include a stack trace, SQL or provider body in the response.
- [ ] DB session scope per request with a statement timeout and a reduced pool sized for the VPS;
      assert pool size against `API_WEB_CONCURRENCY` at startup.
- [x] Redis client that raises when a key lacks a tenant scope or when no TTL is given.
- [x] RabbitMQ publisher with publisher confirms, bounded retry and a payload guard that rejects
      anything that looks like content rather than a reference. *(the guard is
      `broker.guard_payload`, now derived from the queue contracts; the confirms and the retry are
      `../composition.AmqpPublisher`.)*
- [~] `/healthz` and `/readyz`; readiness checks DB, Redis and broker with short timeouts.
      *(both routes exist and `readiness` is bounded by `API_READINESS_TIMEOUT_MS`; the probe set
      is `database` + `broker` — a passive queue declare, so an instance whose broker is
      unreachable is correctly unready. There is no Redis probe yet, and `health.py` is still
      imported by no test.)*
- [ ] **The leak test**: a test injects a fake personal dataset (name, email, filename, excerpt,
      national id pattern) through upload, run, event and error paths, captures all log records and
      exported spans, and fails if any injected value appears. Runs in CI on every commit.

### P1
- [ ] Trace continuity across the RabbitMQ hop into `worker-ocr` and `worker-agent`.
- [ ] Log sampling for high-volume success paths; errors and security events never sampled.

### P2
- [ ] Retrieval spans with candidate counts and scores, no passage text.

## 5. Rules & constraints

- The no-logging rule is absolute and not disableable in production: never log API keys, cookies,
  document content or excerpts, prompts, LLM responses, user questions, filenames or emails.
- Allowlist first, redaction second. Redaction alone is a best-effort net; the allowlist is the
  guarantee.
- Secret **names** appear in documentation and configuration; secret **values** appear nowhere
  except the process memory that needs them.
- Every log line, span and published message carries `tenant_id`, `correlation_id` and, when
  applicable, `job_id` and `run_id`. A log line without a correlation id is a bug.
- Redis is cache-only: TTL mandatory, key includes `tenant_id + user_id + ACL version + corpus`.
  Without that key shape, the client refuses the write.
- RabbitMQ carries references, never content; the payload guard enforces it mechanically.
- Memory budget: bounded web workers, worker recycling after `API_WORKER_MAX_REQUESTS`, reduced DB
  pool, so the VPS keeps >= 1 GB system RAM free.
- Fail fast at startup over degrade silently at runtime.

### Extraction path

`core` is a library, not a service, and is never extracted. If the `api` unit is ever split, `core`
either moves into `../../../shared` or is duplicated per unit with the allowlist, redaction filter
and leak test kept identical — the leak test is the thing that must not fork, because it is the
only mechanical proof of the logging rule. Note the deliberate split today: generic plumbing lives
here, domain types live in `../../../shared`, so that a future extraction has a clean seam.

## 6. Definition of Done

- [ ] Settings table (names, types, defaults, required-ness) and the error envelope documented and
      versioned in `../../../../packages/contracts`.
- [ ] Tests: unit (allowlist, redaction patterns, context propagation, secret repr), integration
      (DB/Redis/broker lifecycle, trace propagation across the queue hop), security (the fake
      personal-data leak test, spoofed correlation id, oversized payload), edge (Redis down, broker
      down, DB statement timeout, startup with a missing secret).
- [ ] CI gate: the leak test is blocking; log level and sampling cannot disable redaction.
- [ ] Limits: statement timeout, pool size, TTL default, publish retry bound, worker recycling.
- [ ] Metrics: request duration P95/P99, error rate by code, pool saturation, publish failures,
      dropped-log-field counter, RSS per worker.
- [ ] Operator doc: changing log level safely, rotating a secret reference, draining and rollback.
- [ ] Logs (30 days), traces (30 days) and the audit journal (12 months) listed in the retention and
      erasure tables of `../privacy`.

## 7. Related

- [`../policy/`](../policy/README.md), [`../documents/`](../documents/README.md),
  [`../privacy/`](../privacy/README.md), [`../realtime/`](../realtime/README.md),
  [`../llm/`](../llm/README.md)
- [`../../../shared/`](../../../shared/README.md),
  [`../../../../infra/observability`](../../../../infra/observability)
- Spec: 10 (logs, metrics, traces, the leak test), 09 (store roles and Redis key rule),
  11 (VPS sizing), 08/08A (what must never be logged), 02A (governance identifiers).
