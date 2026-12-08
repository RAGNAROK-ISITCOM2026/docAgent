# app — the modules inside the `api` deployment unit

> Deployment unit: api
> Spec sections: 02A, 12
> Phase: P0 → P2

## 1. Responsibility

One FastAPI process, several logical services. This folder is the seam: each subfolder is one of
the spec's logical services, kept separate in code and in permissions even though they share a
container today. That separation is what makes a later extraction cheap instead of a rewrite.

**Owns**
- The module layout and the import rules between modules.
- The shared app wiring: `main.py`, `factory.py`, `api_v1.py`, `errors.py`.

**Does not own**
- Any business rule — each lives in its own module.
- Worker execution — `../../worker-ocr/`, `../../worker-agent/`.
- Domain types and storage adapters — `../../shared/`.

## 2. Planned structure

```
app/
  main.py          # ASGI entrypoint and lifespan
  factory.py       # create_app(): middleware order, dependency wiring
  api_v1.py        # /api/v1 router aggregation
  internal_v1.py   # /internal/v1: worker callbacks, worker network + service allowlist only
                   #   GET  /runs/{id}/command      -> the stored run command
                   #   POST /runs/{id}/claim        -> {claimed}; 423 for a live lease
                   #   PATCH /runs/{id}             -> ledger finish OR callback report
                   #   PATCH /documents/{id}/versions/{vid}/ocr -> the OCR outcome
  assistant/       # the conversational assistant (ADR 0023): public routes, internal context +
                   #   reply routes, the assistant_messages repository, filtering rules
  internal_export_source.py # GET /internal/v1/exports/{id}/source -> the run's original PDF
                   #   for the `original` export theme, read as the requester (ADR 0022)
  composition.py   # the composition root: constructs every adapter, flags the provisional ones
  errors.py        # error envelope and exception handlers
  core/            # settings, context, logging, telemetry, clients
  policy/          # roles, ACL, quotas                      (logical service 3)
  documents/       # lifecycle, versions, provenance, ACL     (logical service 5)
  privacy/         # GDPR: retention, erasure, rights         (logical service 14, P0)
  realtime/        # WebSocket + AG-UI event stream           (logical service 4)
  llm/             # provider gateway and model registry      (logical service 10)
  jobs/            # job and run creation, idempotency, publisher
```

## 3. Interfaces & contracts

**Between modules** — a module is imported through its declared public interface only
(`<module>/service.py` or `<module>/__init__.py`), never through its internals. No module reaches
into another's repository layer or tables.

**Dependency direction** — `core` ← everything. `jobs` ← `policy`, `documents`, `privacy`.
Nothing imports `policy` in reverse to re-derive a permission. No cycles.

`internal_v1.py` is contracted **in its own module docstring**, not in
`../../../packages/contracts/openapi/api-v1.yaml`. That document describes the surface served
behind `edge-auth`; these four routes are a different trust domain and are excluded from it, so
publishing them there would create a second source of truth able to drift from the worker ports.
The authority is the `typing.Protocol` in each worker whose docstring names the route
(`worker-agent/orchestrator/ports.py`, `worker-ocr/worker_ocr/ports.py`), and the proof is that
the worker's client and this router agree. The four shapes are written out beside the code that
has to honour them.

`composition.py` is the one module allowed to import every other one, because constructing the
adapters is exactly what it is for. It is also the only module that imports a client library
(asyncpg, aio-pika, redis), and each of those imports sits inside the function that builds its
adapter — so `create_app()` builds, the OpenAPI document generates and the whole domain suite runs
with none of them installed, while `wire()` fails closed with `missing_driver` if a deployment
forgets them.

**Outbound** — PostgreSQL and Redis through `core` clients, RabbitMQ through `jobs` (durable routes
are declared from `jobs.routing.ROUTES` before readiness), object storage and domain types through
`../../shared/`.

## 4. Implementation plan

### P0
- [ ] `factory.py` with a fixed middleware order: request context → identity → logging → errors
      *(written and building; `app/factory.py` is still imported by no test, so the order is
      unproven at the transport seam.)*
- [ ] `api_v1.py` aggregation with the version pinned in one place
- [x] `errors.py` envelope, with no traceback or internal detail in the response
- [ ] Import-direction lint rule, failing CI on a cycle or a cross-module internal import
- [x] `jobs/` with idempotency keys and the RabbitMQ publisher *(`AmqpPublisher` with confirms;
      the idempotency key is derived from `(tenant_id, user_id, route, client_key)`.)*
- [x] `composition.py` wires all twenty adapters and records which are still provisional;
      production refuses to start while any of them is.
- [x] SQL repositories for `document_repository`, `job_repository`, `event_journal`,
      `idempotency_store`, `run_ledger` (`run_claims`), `run_documents` and
      `acl_version_registry` (`acl_versions`), selected by `settings.sql_repositories`.
      Default `False` so the suites run without a server; the stand-ins stay registered
      `provisional=True`, so production refuses to boot with the flag off rather than running on
      dicts. Every statement binds `tenant_id` in the statement and sets the RLS GUC per
      transaction — measured: as a non-superuser role with no GUC, every tenant table reads
      **zero rows**, so arming it is a correctness requirement, not a precaution. Arming it is
      half a paired change; connecting as a role RLS applies to is the other half and is a
      deployment concern.
- [ ] Two `jobs` values cannot be stored: `JobState.HELD` has no value in `jobs_state_known`
      (and it is the state that makes a withheld job auditable) and `JobKind.PRIVACY` has none
      either (the table splits it into `rights_request`/`retention_purge`). Refused by name at
      the boundary; needs a decision between the enum and the CHECK.
- [x] `internal_v1.py` for the three worker callbacks the worker ports already named.

### P1
- [ ] `llm/` wired as the only outbound language path
- [ ] Per-module permission boundaries asserted in the security test suite

### P2
- [ ] Extraction readiness note per module: what it would take to split it out

## 5. Rules & constraints

- Shared process, separate permissions. A module never widens another module's access.
- Identity headers are trusted only from the proxy network; the API re-derives authorization.
- Long work becomes a job. No module blocks a request on OCR, RAG batch, or a long generation.
- Nothing personal reaches a log line, from any module.

## 6. Definition of Done

- [ ] Module interface documented and versioned
- [ ] Unit, integration, security and edge-case tests
- [ ] Logs carry `correlation_id`/`run_id` and no personal data
- [ ] Time, memory, retry and budget limits defined
- [ ] Metrics and acceptance evidence recorded
- [ ] Operator documentation and rollback procedure
- [ ] Any new store listed in the retention and erasure tables
- [ ] Inter-tenant and log-leak tests pass

## 7. Related

- [`../README.md`](../README.md) — the `api` deployment unit
- [`../../README.md`](../../README.md) — logical service → deployment unit map
- [`../../shared/README.md`](../../shared/README.md) — domain types and adapters
- [`../../../packages/contracts/README.md`](../../../packages/contracts/README.md) — schemas
- Spec sections 02A (service catalogue), 12 (endpoint contracts)
