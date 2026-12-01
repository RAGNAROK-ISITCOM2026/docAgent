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

**Outbound** — PostgreSQL and Redis through `core` clients, RabbitMQ through `jobs`, object storage
and domain types through `../../shared/`.

## 4. Implementation plan

### P0
- [ ] `factory.py` with a fixed middleware order: request context → identity → logging → errors
- [ ] `api_v1.py` aggregation with the version pinned in one place
- [ ] `errors.py` envelope, with no traceback or internal detail in the response
- [ ] Import-direction lint rule, failing CI on a cycle or a cross-module internal import
- [ ] `jobs/` with idempotency keys and the RabbitMQ publisher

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
