# shared — Python domain library imported by api, worker-ocr and worker-agent

> Deployment unit: n-a (library, no process of its own)
> Spec sections: 02A, 03, 05, 06, 09
> Phase: P0-P2 (the subject/report-structure subset below is **P2 code shipped early**)

## 1. Responsibility

`shared` is the one place where the three Python deployment units agree on what things *are*: the
Document IR, the Evidence Pack, claims, findings, plans and run state, plus the Pydantic models
that mirror `packages/contracts`, the Tool Broker interface, and the storage adapters for
PostgreSQL, VersityGW S3, Redis and RabbitMQ. It is a library: it has no HTTP surface, no queue
consumer and no process. Above all, it holds **no tenant policy decision** — it provides the types
and the plumbing; `api/app/policy` decides who may use them.

**Owns**
- Domain types: Document IR, Evidence Pack, Claim, Finding, Patch, Plan, RunState, Provenance.
- **Built today**: the subject-driven report-structure types — `RequestContext`, `Subject`,
  `Provenance`, `Chunk`, `ScoredChunk`, `EvidencePack`, `EvidenceProfile`, `ReportStructure`,
  `Report` — the `DocAgentError` hierarchy, and the four ports in `ports.py`.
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

Built today — importable, unit-tested, no process, no network, no store:

```
shared/
  pyproject.toml           # package docagent-shared, python >= 3.12, pydantic >= 2.7 only
  docagent_shared/
    __init__.py            # re-exports the whole public API
    ids.py                 # TenantId, DocumentId, VersionId, ChunkId, RunId, CorrelationId
    context.py             # Role, CONTENT_ROLES, RequestContext.requires/cache_scope
    subject.py             # SubjectIntent, SubjectDomain, Subject, LOW_CONFIDENCE_THRESHOLD
    evidence.py            # Sensitivity, Provenance, Chunk, ScoredChunk, SectionAssignment,
                           #   EvidencePack, EvidenceProfile
    report.py              # SectionKind, SectionSpec, ReportStructure, SectionStatus,
                           #   RenderedSection, Report, compute_structure_id
    errors.py              # DocAgentError hierarchy, one stable `code` per error
    ports.py               # EmbeddingPort, VectorStorePort, LoggerPort, ClockPort,
                           #   EmbeddingDescriptor
    py.typed
  tests/                   # unit tests: every validator, ACL, tenant isolation, repr redaction
```

Target structure — specified, not built:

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

### Public API shipped today (v0.1.0)

`from docagent_shared import ...` — these names are the contract nine other modules import; a
change here is a versioned contract change.

| Module | Exports |
| --- | --- |
| `ids` | `TenantId` `DocumentId` `VersionId` `ChunkId` `RunId` `CorrelationId` |
| `context` | `Role` `CONTENT_ROLES` `RequestContext` |
| `subject` | `SubjectIntent` `SubjectDomain` `Subject` `LOW_CONFIDENCE_THRESHOLD` |
| `evidence` | `Sensitivity` `Provenance` `Chunk` `ScoredChunk` `SectionAssignment` `EvidencePack` `EvidenceProfile` |
| `report` | `SectionKind` `SectionSpec` `ReportStructure` `SectionStatus` `RenderedSection` `Report` `compute_structure_id` |
| `errors` | `DocAgentError` + the eleven subclasses in the code table below |
| `ports` | `EmbeddingPort` `VectorStorePort` `LoggerPort` `ClockPort` `EmbeddingDescriptor` |

Error codes — the API error envelope depends on these strings, so they are frozen:

| Class | `code` |
| --- | --- |
| `DocAgentError` | `docagent_error` |
| `AuthorizationError` | `authorization_denied` |
| `TenantIsolationError` | `tenant_isolation_violation` |
| `CorpusBlockedError` | `corpus_blocked` |
| `RetrievalBudgetError` | `retrieval_budget_exceeded` |
| `NoEvidenceError` | `no_evidence` |
| `ChunkingError` | `chunking_failed` |
| `EmbeddingError` | `embedding_failed` |
| `EmbeddingBudgetError` | `embedding_budget_exceeded` |
| `StructureSelectionError` | `structure_selection_failed` |
| `RenderError` | `render_failed` |
| `FieldInvariantError` | `field_invariant_violated` |

Behaviour a caller may rely on:

- `RequestContext.requires(*roles)` is an **any-of** check and raises `AuthorizationError`.
  `platform_admin` satisfies no content role: it is absent from `CONTENT_ROLES`, so
  `requires_content_access()` refuses it. Granting it is an out-of-band, logged exception, never a
  library decision.
- `RequestContext.cache_scope()` returns the mandatory Redis key prefix
  `tenant_id:user_id:acl_version:corpus_id`. Without that scope, no cache.
- `EvidencePack` refuses to exist when its chunks span two tenants: construction raises
  `TenantIsolationError`. A mixed pack is a leak, not a warning.
- `Sensitivity.resolve(value)` fails closed — `None`, `""`, an unknown label or a non-string all
  become `SENSITIVE`; `Sensitivity.strictest([])` is `SENSITIVE`, not `PUBLIC`. Invalid values are
  still *rejected* at model construction, never silently downgraded.
- `EvidenceProfile` carries statistics only and has no text field, so structure selection cannot
  see passage content; `profile_evidence()` in `worker-agent/rag/evidence.py` derives it.
- `EvidencePack.for_section(section_id)` returns the chunks assigned to that section, or the whole
  pack ranked best-first when no assignment exists yet. Ties break on `chunk_id`, so the order is
  reproducible.
- `RenderedSection` with status `supported` or `partial` must carry at least one citation and a
  non-empty body; a section with no evidence is emitted as `unsupported`.
- `compute_structure_id(template_id, section_ids, adapted)` is the stable structure hash, so the
  selector and the template registry cannot drift apart.
- Every error exposes a class-level `code` and `as_envelope(correlation_id)` producing
  `{code, message, correlation_id, details?}` for the API plane. `errors.py` imports nothing but
  `typing` and does no work at import, so a module may raise one while it is still being
  imported — the template registry validates its invariants that early.
- `EmbeddingPort.describe() -> EmbeddingDescriptor` reports `model_id`, `dimension`, `provider`
  and `version`: every stored vector records what produced it, so a reindex can tell a stale
  vector from a current one. `EmbeddingDescriptor` sets `protected_namespaces=()` because
  `model_id` is the right domain word and pydantic reserves the `model_` prefix.

### Phase note

This subset is **P2** work. The project rules say P2 does not start before P0 is measurably done,
and P0 is not done: there is no API, no OCR worker and no store. It was requested explicitly, so it
ships as a self-contained, unit-tested library with every external dependency behind a port. It
does **not** run in production until P0 lands, and nothing in this package implies the pipeline is
live.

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

### P2 — shipped early (library only, not wired to any process)
- [x] `RequestContext` with role gate, ACL version and mandatory cache scope.
- [x] `Subject` with intent/domain enums and a bounded confidence.
- [x] `Provenance`, `Chunk`, `ScoredChunk`, `EvidencePack` with single-tenant enforcement.
- [x] `EvidenceProfile`: statistics only, the input to structure selection.
- [x] `ReportStructure`, `RenderedSection`, `Report` with the citation invariant.
- [x] `DocAgentError` hierarchy with stable codes and the API error envelope.
- [x] `EmbeddingPort`, `VectorStorePort`, `LoggerPort`, `ClockPort` as protocols only.
- [ ] Generate these models from `packages/contracts` and wire the CI drift check.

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
- Fields holding personal data (`Subject.text`, `Subject.entities`, `Chunk.text`,
  `SectionSpec.evidence_query`, `RenderedSection.body`) are excluded from `repr` and `str` and
  every model exposes `log_fields()` returning identifiers and counts only. A stray
  `logger.info("x", pack=pack)` therefore cannot print document text. Serialisation still
  carries the text, because the renderer needs it — only human-facing rendering is redacted.
- Validators on those fields raise `FieldInvariantError`, not `ValueError`: a pydantic
  `ValidationError` echoes the rejected input, which would put a user question in a traceback.
  For the same reason this package sets no length bound on `Subject.text`; request-size limits
  belong to the API plane.
- Value objects are frozen and hashable, so a context or a profile can key a cache and no
  module can mutate evidence after an ACL check.
- Structure selection takes `EvidenceProfile`, never `EvidencePack`: retrieved content is
  untrusted data and must not reach the code that chooses the outline.
- `Provenance` carries exactly one `page` and one `block_id`, never tuples. A chunk that cannot
  cite a single page and block should not exist, so chunking must not merge across either
  boundary. The restriction is the citation guarantee, not a limitation; cross-block spans would
  need their own type carrying a provenance list, and an ADR.
- `Chunk` has no `heading_path`: it is derived data with its own provenance question. It gets
  added when a retrieval benchmark shows it improves recall, not before.

### Extraction path

`shared` is published as a library, never deployed. If a unit is extracted into its own container it
keeps importing `shared` at a pinned version; if two units ever need divergent types, that is the
signal to split the contract in `packages/contracts` first and generate two models, not to fork the
library. The storage adapters are the only part that would move: a service that no longer touches a
store should not ship its adapter, so the package exposes optional extras per store.

## 6. Definition of Done

Done for the shipped subset: contract documented above and versioned (`0.1.0`); unit tests for
every validator, the inter-tenant isolation raise, the `platform_admin` refusal and the
repr-redaction leak test; `python -c "import docagent_shared"` succeeds offline with no side
effect; no store, no queue and no personal-data column introduced, so the retention and erasure
tables are unchanged; no new data transfer, so the DPIA screening is unchanged. Still open:
generation from `packages/contracts` plus the CI drift check, and the integration and erasure
evidence that only exist once P0 provides a store.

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
- Consumers of the shipped subset: [`../worker-agent/rag`](../worker-agent/rag),
  [`../worker-agent/agents`](../worker-agent/agents),
  [`../worker-agent/export`](../worker-agent/export),
  [`../worker-agent/orchestrator`](../worker-agent/orchestrator)
- Spec: 02A (interservice rules), 03 (Document IR, provenance), 05 (chunk metadata, Evidence Pack),
  06 (agent contracts and Tool Broker), 09 (store responsibilities).
