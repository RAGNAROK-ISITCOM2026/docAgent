# packages/contracts — Machine-readable, language-neutral contracts shared by the Next.js app and the Python services

> Deployment unit: n-a (build-time package consumed by web, api, worker-ocr, worker-agent)
> Spec sections: 02, 02A, 03, 05, 06, 07, 12
> Phase: P0-P2 (API and IR schemas in P0, agent schemas in P1, retrieval schemas in P2)

## 1. Responsibility

This package is the single source of truth for every shape that crosses a process boundary. The
schemas are written once, in a language-neutral format, and both consumers are **generated** from
them: TypeScript types for Next.js and the BFF, Pydantic models for FastAPI, the workers and the
agents. Nobody hand-writes a type that also exists here.

A change to a schema is a contract change: it needs a version bump, a compatibility verdict, and a
review note in `../../docs/contracts/review-notes/`.

**Owns**
- `openapi/` — the OpenAPI document for `/api/v1`.
- `schemas/` — JSON Schemas for Document IR, Evidence Pack, claims, findings, the execution plan,
  agent inputs and outputs, export manifests, and AG-UI events.
- `queues/` — the queue message schemas.
- The generation pipeline, the version file, and the drift check run in CI.

**Does not own**
- Prose explanation, the spec 12 action table, review notes — `../../docs/contracts/`.
- Endpoint implementation — `../../services/api/`.
- Agent implementation — `../../services/worker-agent/`.
- Database schema — `../../db/migrations/` (a schema here is a wire contract, not a table).
- UI components — `../ui/`.

## 2. Planned structure

```
packages/contracts/
  README.md                       # this file
  VERSION                         # semantic version of the contract package
  openapi/
    api-v1.yaml                   # the only OpenAPI document; /api/v1 operations
    components/                   # reusable parameters, responses, error model
  schemas/
    common/
      identity.json               # tenant_id, user_id/service_id, job_id, run_id, correlation_id
      error.json                  # stable error codes, retryable flag, client-safe message
      provenance.json             # document_id, version_id, source_hash, page_number, block_id
    document-ir.json              # pages, blocks, headings, paragraphs, tables, language, coordinates
    evidence-pack.json            # passages with score, page/block reference and source hash
    claim.json                    # atomic claim with citations and extracted/inferred/missing marker
    finding.json                  # typed finding, severity, evidence, suggested resolution, status
    execution-plan.json           # Decision Maker output: agents, order, reasons, review needed
    agents/
      _agent-envelope.json        # invocation, imposed limits, usage, outcome, subject, section spec
      analyzer.in.json            # one in/out pair per agent, mission-scoped
      analyzer.out.json           # ...
      auditor.in.json   auditor.out.json
      editor.in.json    editor.out.json
      verifier.in.json  verifier.out.json
      structurer.in.json structurer.out.json
    export-manifest.json          # artifact ref, format, schema validation report, version
    review-decision.json          # human decision payload; a person is not an agent
    agui-event.json               # run lifecycle events and client commands
  queues/
    _queue-envelope.json          # shared noContentFields guard; the event stream applies it too
    ocr.jobs.json                 # references only: object_ref, document_id, version_id, ocr profile
    agent.runs.json               # run_id, plan ref, budgets
    export.jobs.json              # validated result ref, format, export settings
    privacy.erasure.json          # subject or document scope, per-store checklist
    rag.index.json                # reference-only request to index one authorized version
  generated/                      # created by scripts/generate; absent until it has run once
    ts/                           # generated TypeScript types, committed, never edited by hand
    python/                       # generated Pydantic models, committed, never edited by hand
  scripts/
    generate                      # wraps ../../scripts/contracts-generate.sh; exit 2 on a missing generator
    check-drift                   # same pass with --check; writes nothing, non-zero on any diff
  tests/                          # structural tests over the contracts themselves
  package.json                    # @docagent/contracts: home and exports of generated/ts
  pyproject.toml                  # docagent-contracts: generated/python as the package body
```

## 3. Interfaces & contracts

**Inbound**
- Spec 12 for the REST/SSE surface, 03 for Document IR and provenance, 05 for the Evidence Pack and
  the mandatory chunk metadata, 06 for the per-agent contracts, 07 for the run sequence.
- Accepted ADRs that change a protocol, a payload, or a provider capability.

**Outbound**
- `generated/ts/` is imported by `../../apps/web/` and the BFF.
- `generated/python/` is imported by `../../services/api/`, `../../services/worker-ocr/` and
  `../../services/worker-agent/`.
- `openapi/api-v1.yaml` is served as the API reference and drives client generation.

**Events**
- `schemas/agui-event.json` defines the WebSocket/AG-UI vocabulary: run accepted, plan validated,
  step started/progress/finished/failed, approval required, run completed, run cancelled, plus the
  client commands start, approve, reject, cancel.

### Generation flow

```
schemas/*.json + openapi/api-v1.yaml     # hand-written, reviewed, versioned
      -> scripts/generate ts             # -> generated/ts/
      -> scripts/generate python         # -> generated/python/
      -> scripts/check-drift             # regenerate into a temp dir and diff; non-zero on any diff
```

## 4. Implementation plan

### P0
- [x] Create `VERSION` (now `1.3.0`) and the compatibility rules in this README's section 5.
- [x] Write `schemas/common/identity.json`, `error.json`, `provenance.json`.
- [x] Write `document-ir.json` with page, block, heading path, table, language and coordinates, plus
      the `needs_review` page state for doubtful OCR.
- [x] Write `queues/ocr.jobs.json`, `export.jobs.json`, `privacy.erasure.json` — references only.
- [x] Write `openapi/api-v1.yaml` for upload, document read, run creation, SSE events and export.
- [x] Add tenant-admin legal-basis register read, immutable registration and withdrawal operations;
      see [`../../docs/contracts/review-notes/0003-tenant-legal-basis-admin.md`](../../docs/contracts/review-notes/0003-tenant-legal-basis-admin.md).
- [x] Write `schemas/agui-event.json` for the P0 lifecycle events.
- [x] Add `scripts/generate` and `scripts/check-drift`; wire the drift check into CI as a blocking job.
      `scripts/contracts-generate.sh --check` stages and diffs without writing; the
      `contract-drift` gate runs it (`.github/workflows/ci.yml`), and `gate-summary` counts a
      non-success result as a failure and exits 1. Branch protection still has to be extended to
      *require* this gate — a repository setting, not a file. **The gate is wired but currently
      red**: the generators themselves fail (see the next item), so it blocks correctly rather
      than passing falsely.
- [ ] Add a CI job that rejects a hand edit under `generated/`. The `contract-drift` gate is the
      intended mechanism — a hand edit makes the regenerated output differ, so the diff fails — but
      it cannot do that job today: measured 2026-12-03, `scripts/contracts-generate.sh --check`
      fails 4 of 7 generators and exits 1 having written nothing, so drift is **unproven** for
      `ts/api-v1`, `python/api_v1`, `python/schemas` and `python/queues`. A hand edit in those four
      outputs would currently go undetected. Causes: `datamodel-codegen` is unavailable to the
      active interpreter (see below), and `openapi-typescript@7.13.0` crashes against the
      installed `typescript@7.0.2` (`Cannot read properties of undefined (reading
      'createKeywordTypeNode')`). Fix the toolchain, then this ticks with the gate already wired.

### P1
- [x] Write `execution-plan.json`, `claim.json`, `finding.json`, `export-manifest.json`.
- [ ] Keep runtime-agent schemas aligned with registered actors. Analyzer, Auditor, Editor,
      Verifier and Structurer pairs exist; the registered Retriever still lacks its pair, and its
      output cannot be safely published until `evidence-pack.json` matches the runtime model.
      Ingestion/OCR is a separate service (`ocr.jobs.json` + Document IR), Evaluator is the offline
      harness, and Human Reviewer is a person—not agent contracts.
- [x] Publish the Human Review decision as a reusable schema; `api-v1.yaml` references it.
- [ ] Reconcile the stale `evaluator` value accepted by `execution-plan.json` and `agui-event.json`
      with the runtime role ledger, which intentionally does not register it. Removing an accepted
      enum value is breaking and requires a MAJOR contract version.
- [x] Write `queues/agent.runs.json` with budget and limit fields.
- [ ] Add the Tool Broker allowlist entry schema with strict argument validation.

### P2
- [x] Publish `queues/rag.index.json` as a reference-only message. No indexing consumer exists yet;
      the worker must re-check current authorization and privacy policy before processing.
- [ ] `evidence-pack.json` is written with the mandatory chunk metadata below; the retrieval
      **request** schema is still open:
      `tenant_id`, `document_id`, `version_id`, `source_hash`, `page_number`, `block_id`,
      `heading_path`, `language`, `content_type`, `chunk_id`, ACL/corpus visibility, `created_at`,
      `embedding_model`, `embedding_version`, dimension, `embedding_provider`, sensitivity, expiry.
- [ ] Add the embedding profile identity so a dimension mismatch fails fast.

### P3
- [ ] Add optional GitHub documentation subgraph schemas, excluding author names and emails.
- [ ] Publish the first deprecation window per the documented policy.

## 5. Rules & constraints

- **Single source of truth**: a shape that crosses a process boundary exists here exactly once.
  Duplicating it in `apps/` or `services/` is a review rejection.
- **Generated artefacts are committed and never hand-edited.** CI regenerates and fails on drift.
- **Semantic versioning** of the package: MAJOR for a breaking change (field removed, type
  narrowed, enum value removed, required field added), MINOR for a backward-compatible addition
  (optional field, new enum value in an open enum, new endpoint), PATCH for documentation and
  description changes only.
- **Backward compatibility**: a consumer built against version `X.Y` must keep working against
  `X.Y+n`. Unknown fields are ignored by consumers, never rejected.
- **Deprecation**: mark the field or operation deprecated with a date and the replacement, keep it
  for at least one MINOR cycle and the documented support window, then remove it in a MAJOR version
  with a migration note.
- Every request and message schema includes the identity block: `tenant_id`, `user_id`/`service_id`,
  `job_id`, `run_id`, `correlation_id` — for security and audit only.
- Queue schemas carry references, never document content, excerpts, or personal data. A field that
  could hold free document text is rejected at review.
- Error schemas forbid content, prompts, LLM responses, filenames and emails; the client-safe
  message is a fixed catalogue entry, not a formatted internal error.
- Export link fields describe a short-lived, user-bound, revocable reference only.
- Schemas are strict: `additionalProperties` false on inputs the server validates, so an injected
  field cannot smuggle an instruction or a tool request.
- No example in this package uses real data; examples are synthetic and contain no personal data.

## 6. Definition of Done

- [ ] Schema added, `VERSION` bumped per the compatibility rules, changelog entry written.
- [ ] Generated TypeScript and Pydantic artefacts regenerated and committed.
- [ ] CI drift check green; CI rejects hand edits under `generated/`.
- [ ] Contract documented and reviewed in `../../docs/contracts/` with a review note.
- [ ] Unit tests validate at least one valid and one invalid payload per schema.
- [ ] Security tests prove tenant identity fields are required and strictness rejects extra fields.
- [ ] Queue schema proven to carry references only.
- [ ] Deprecations dated, with a replacement and a migration note.
- [ ] Any new data category carried is added to the retention and erasure tables in
      `../../docs/compliance/`.

## 7. Related

- [../../docs/contracts/](../../docs/contracts/) — prose register and review notes (spec 12)
- [../../docs/adr/](../../docs/adr/) — decisions that change a contract
- [../../services/api/](../../services/api/) — generated Pydantic consumer
- [../../apps/web/](../../apps/web/) — generated TypeScript consumer
- [../../services/worker-agent/](../../services/worker-agent/) — agent and queue consumers
- [../../evaluation/](../../evaluation/) — schema-validity metrics (spec 13)
