# shared — Python domain library imported by api, worker-ocr and worker-agent

> Deployment unit: n-a (library, no process of its own)
> Spec sections: 02A, 03, 05, 06, 09
> Phase: P0-P2

## 1. Responsibility

`shared` is the one place where the three Python deployment units agree on what things *are*: the
Document IR, the Evidence Pack, claims, findings, plans and run state, plus the Pydantic models
that mirror `packages/contracts`, the Tool Broker interface, and the storage adapters for
PostgreSQL, VersityGW S3, Redis and RabbitMQ. It is a library: it has no HTTP surface, no queue
consumer and no process. Above all, it holds **no tenant policy decision** — it provides the types
and the plumbing; `api/app/policy` decides who may use them.

**Owns**
- Domain types: Document IR, Evidence Pack, Claim, Finding, Patch, Plan, RunState, Provenance.
- Pydantic models generated from, or verified against, `../../packages/contracts`.
- The Tool Broker interface: tool descriptor, schema, allowlist shape, invocation result.
- Storage adapters and their invariants (tenant-scoped keys, TTL, references-only messages).
- Queue and exchange name constants, event type enums, error code enums.

**Does not own**
- ACL, role, quota or break-glass decisions — `../api/app/policy`.
- Retention durations and erasure execution — `../api/app/privacy`.
- OCR execution — `../worker-ocr`. Graph execution and agent prompts — `../worker-agent`.
- Provider keys and outbound HTTP policy — `../api/app/llm`.
- Request-scoped logging, tracing and settings for a given process — `../api/app/core`.

## 2. Planned structure

```
shared/
  pyproject.toml           # library packaging; consumed as a path dependency
  docagent_shared/
    __init__.py
    ids.py                 # typed ids: TenantId, DocumentId, VersionId, RunId, JobId
    provenance.py          # document/version/content_hash + page_number + block_id
    ir/
      document_ir.py       # pages, blocks, headings, tables, coordinates, language
      blocks.py            # block types and stable block_id generation rules
      quality.py           # per-page confidence and the needs_review flag
    evidence/
      pack.py              # Evidence Pack: passages, scores, provenance, size bound
      chunk.py             # chunk + mandatory metadata contract for indexing
    claims.py              # atomic claim: text, kind (fact|inference|missing), citations
    findings.py            # typed finding: category, severity, evidence, suggested resolution
    patches.py             # targeted patch, diff, justification, semantic impact estimate
    plan.py                # Decision Maker plan: agents, order, reasons, review required
    run_state.py           # run status, step states, budgets consumed, checkpoint reference
    events.py              # AG-UI / job event type enum and envelope model
    contracts/
      generated/           # models generated from packages/contracts JSON Schema
      checks.py            # drift check: generated models vs contracts, fails CI
    tools/
      broker.py            # ToolBroker protocol: describe, validate, invoke, audit
      descriptor.py        # tool name, JSON Schema args, timeout, required permission
      results.py           # typed result or typed refusal; no free-form strings
    storage/
      postgres.py          # engine/session helpers; every query requires a tenant scope
      objects.py           # VersityGW S3 adapter; key layout starts with tenant_id
      cache.py             # Redis adapter; refuses a key without tenant scope or TTL
      queue.py             # RabbitMQ adapter; references only, payload size guard
      names.py             # queue/exchange/key-prefix constants, single source
    errors.py              # shared error codes and exception hierarchy
  tests/
    test_contract_drift.py # generated models match packages/contracts
    test_ir_roundtrip.py   # IR serialise/deserialise, block_id stability
    test_no_policy.py      # import check: shared must not import policy modules
```

## 3. Interfaces & contracts

**Inbound** — Python imports only, from `../api`, `../worker-ocr`, `../worker-agent`. No reverse
dependency: `shared` must never import from a deployment unit.

**Outbound** — PostgreSQL, VersityGW S3, Redis and RabbitMQ through the adapters above; the caller
supplies credentials and the tenant scope, the adapter enforces the invariants.

**Events** — defines the envelope and the type enum consumed by `api/app/realtime` and published by
the workers. The enum is the contract; adding a value is a versioned change.

Chunk metadata contract, for illustration only:

```
{ "tenant_id": "...", "document_id": "...", "version_id": "...",
  "source_hash": "sha256:...", "page_number": 7, "block_id": "p7-b12",
  "heading_path": ["Contract", "Article 4"], "language": "fr",
  "content_type": "paragraph", "chunk_id": "...",
  "acl_visibility": "corpus:legal", "created_at": "...",
  "embedding_model": "...", "embedding_version": "...", "dimension": 1024,
  "embedding_provider": "...", "sensitivity": "Personal", "expires_at": "..." }
```

## 4. Implementation plan

### P0
- [ ] Typed ids and the provenance type; make a citation that cannot resolve to
      `(version, hash, page, block)` impossible to construct.
- [ ] Document IR models with stable `block_id` generation and a round-trip test.
- [ ] Per-page quality and `needs_review`, so low-confidence OCR can never be rendered as certain.
- [ ] Error code enum and exception hierarchy shared by all units.
- [ ] Storage adapters with mechanical invariants: tenant-scoped SQL, `tenant_id`-prefixed S3 keys,
      Redis keys containing `tenant_id + user_id + ACL version + corpus` with mandatory TTL,
      RabbitMQ payload guard that rejects anything larger or richer than a reference set.
- [ ] Queue, exchange and key-prefix constants in one module; no unit may hardcode a name.
- [ ] Contract generation from `../../packages/contracts` plus a CI drift check that fails on
      divergence in either direction.
- [ ] Import-boundary test: `shared` imports nothing from `api`, `worker-ocr` or `worker-agent`, and
      contains no role, ACL or quota logic.

### P1
- [ ] Claim, Finding, Patch, Plan and RunState models with the agent contracts from spec 06.
- [ ] Tool Broker interface: descriptor with JSON Schema arguments, required permission, timeout;
      invocation returns a typed result or a typed refusal, and always produces an audit record.
- [ ] Event enum completed for the agent graph, shared with the AG-UI client.

### P2
- [ ] Evidence Pack and chunk metadata contract, with the full mandatory metadata set above.
- [ ] Embedding profile type: model, version, dimension, provider — pinned per collection.

### P3
- [ ] Optional NLI result type, added only after the language benchmark and memory profiling.

## 5. Rules & constraints

- No tenant policy here. `shared` carries no role table, no ACL evaluation, no quota value and no
  break-glass logic; an attempt to add one must fail review and the import-boundary test.
- Types enforce the project invariants structurally where possible: a tenant-less query, a TTL-less
  cache write, a content-carrying queue message and an unresolvable citation should all be
  compile-time or construction-time errors, not review comments.
- `packages/contracts` is the single source of truth for anything the frontend also sees; Python
  models are generated from it or drift-checked against it, never hand-maintained in parallel.
- Retrieved document content carried in these types is untrusted data, never instruction. The Tool
  Broker interface makes that explicit: a tool is selected by the server from an allowlist, never by
  text found in a document.
- RabbitMQ messages carry references; Redis is cache-only; PostgreSQL is the source of truth. The
  adapters are where these rules stop being documentation.
- The library must stay import-light: no heavy ML dependency, because `api` imports it too and the
  VPS budget requires >= 1 GB free system RAM.
- Changing a shared type is a versioned contract change: bump, document, and update every consumer
  in the same change set.

### Extraction path

`shared` is published as a library, never deployed. If a unit is extracted into its own container it
keeps importing `shared` at a pinned version; if two units ever need divergent types, that is the
signal to split the contract in `packages/contracts` first and generate two models, not to fork the
library. The storage adapters are the only part that would move: a service that no longer touches a
store should not ship its adapter, so the package exposes optional extras per store.

## 6. Definition of Done

- [ ] Every domain type documented and versioned in `../../packages/contracts`; generation script
      and drift check wired into CI.
- [ ] Tests: unit (IR round-trip, block_id stability, provenance construction, adapter invariants),
      integration (adapters against real PostgreSQL/Redis/RabbitMQ/VersityGW), security (tenant-less
      query rejected, content-carrying message rejected, TTL-less cache write rejected, no policy
      import), edge (empty IR, 1000-page IR, mixed-language blocks, oversized Evidence Pack).
- [ ] Adapters bind the caller's context so logs produced through them carry `correlation_id` and no
      personal data.
- [ ] Limits encoded as type constraints: Evidence Pack size, top-k bound, message payload size,
      cache TTL default, retry bound.
- [ ] Metrics hooks exposed (adapter latency, retry count) without introducing a tracing dependency.
- [ ] Operator doc: upgrading the library across units, and rolling back a contract change.
- [ ] Any new store an adapter touches added to the retention and erasure tables of
      `../api/app/privacy` before the adapter ships.

## 7. Related

- [`../api/`](../api/README.md) and its modules [`policy`](../api/app/policy/README.md),
  [`documents`](../api/app/documents/README.md), [`privacy`](../api/app/privacy/README.md),
  [`realtime`](../api/app/realtime/README.md), [`llm`](../api/app/llm/README.md),
  [`core`](../api/app/core/README.md)
- [`../worker-ocr/`](../worker-ocr/README.md), [`../worker-agent/`](../worker-agent/README.md)
- [`../../packages/contracts`](../../packages/contracts), [`../../db/migrations`](../../db/migrations)
- Spec: 02A (interservice rules), 03 (Document IR, provenance), 05 (chunk metadata, Evidence Pack),
  06 (agent contracts and Tool Broker), 09 (store responsibilities).
