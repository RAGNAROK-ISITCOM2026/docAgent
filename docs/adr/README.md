# docs/adr — Architecture Decision Records: when to write one, how to number it, what the spec already decided

> Deployment unit: n-a
> Spec sections: 00, 01, 02A, 04, 05, 08, 09, 11, 12, 14
> Phase: P0-P3 (ADR 0001 onwards; the backlog below is seeded in P0)

## 1. Responsibility

An ADR records one decision, the context that forced it, the options rejected, and the
consequences accepted. The French design source already made a number of choices and explicitly
deferred others; those are listed in section 4 as the seed backlog so that each becomes a real,
reviewable record instead of folklore.

An ADR is immutable once accepted. A changed mind produces a new ADR that supersedes the old one;
the old file stays in place with its status updated and a link forward.

**Owns**
- The ADR lifecycle, numbering, file naming, and template.
- One file per decision, including decisions to defer or to keep something optional.
- The index of accepted and superseded decisions.

**Does not own**
- The architecture those decisions produce — `../architecture/`.
- Contract shapes — `../contracts/` and `../../packages/contracts/`.
- Legal analysis — `../compliance/` (an ADR may cite it, never replace it).
- Operational procedures — `../runbooks/`.

## 2. Planned structure

```
docs/adr/
  README.md                                  # this file: rules, lifecycle, template, seed backlog
  template.md                                # copy this to start a new ADR
  index.md                                   # number, title, status, date, superseded-by
  0001-tinyauth-over-keycloak.md             # accepted, from the source spec
  0002-versitygw-over-minio-aistor.md        # accepted, from the source spec
  ...                                        # one file per decision, four-digit, kebab-case title
  archive/                                   # nothing is deleted; superseded files stay linked
```

**File naming**: `NNNN-short-kebab-case-title.md`, `NNNN` a zero-padded four-digit number,
allocated in merge order, never reused, never renumbered. The title in the filename matches the
H1 of the file.

## 3. Interfaces & contracts

**Inbound**
- A pull request that changes a boundary, a store, a provider, a protocol, a deployment unit, a
  security control, or a retention rule must link an ADR or create one.
- Spec sections 00 (what the source already decided) and 14 (phase ordering).

**Outbound**
- `index.md` is the entry point used by `../architecture/` and by onboarding.
- An accepted ADR obliges an update of the affected architecture document and, where a payload or
  endpoint changes, of `../contracts/` and `../../packages/contracts/` in the same change.

**Events**
- None at runtime. Lifecycle transitions happen only through merged pull requests.

### Lifecycle

`proposed` -> `accepted` | `rejected`; an `accepted` ADR may later become `superseded`.

- **proposed** — open for review; may be edited freely while in this state.
- **accepted** — frozen. Content is not edited except to add the `superseded-by` link.
- **rejected** — kept, with the reason; prevents the same proposal returning without new facts.
- **superseded** — replaced by a newer ADR, named in the header of both files.

### Template

```
# NNNN - <decision in one line>
Status: proposed | accepted | rejected | superseded by NNNN
Date: YYYY-MM-DD        # decision date, not drafting date
Deciders: <roles>       # roles, never personal data
Spec sections: <00..14>
Phase: <P0..P3>

## Context          # the forces: VPS budget, GDPR, licences, team size, measured numbers
## Decision         # one sentence, in the active voice
## Options rejected # each with the reason it lost
## Consequences     # what becomes easier, harder, and what must now be monitored
## Compliance impact# retention, erasure, sub-processor, transfer, DPIA consequences
## Verification     # the test, benchmark, or runbook that proves the decision holds
```

## 4. Implementation plan

### P0
- [ ] Add `template.md` and `index.md`.
- [ ] `0001` Tinyauth behind a reverse proxy with forward-auth, **not** Keycloak, in the VPS variant;
      a later move to Keycloak is an IAM architecture change, not an included component.
- [ ] `0002` VersityGW as the S3-to-POSIX gateway, **not** MinIO/AIStor.
- [ ] `0003` OCRia-nano-1 via LiteParse for CPU OCR, with native PDF text extraction preferred, and
      the licence of both to be validated separately for the intended use.
- [ ] `0004` No generative LLM weights on the VPS by default: a local LLM runs on another machine.
- [ ] `0005` Qdrant optional: activate only when the RAG need and the operating capacity are validated;
      externalise it if memory or disk become constrained.
- [ ] `0006` Redis is cache-only, mandatory TTL, key includes tenant + user + ACL version + corpus;
      never the source of truth, never durable jobs, never a plaintext identity session.
- [ ] `0007` Three LLM provider modes: A local endpoint, B the tenant's own provider and contract,
      C the platform key (disabled by default, operator becomes a controller of a sub-processor
      chain, requiring a DPA, tenant authorisation and transfer guarantees before activation).
- [ ] `0008` Group the 14 logical services into 6-8 deployment units at launch; extract a service
      only on an independent scaling, security, availability, or release-cadence need.
- [ ] `0009` English as the documentation language; French proper nouns preserved (Document IR,
      Evidence Pack, Decision Maker, Privacy Center, quarantine).
- [ ] `0010` PostgreSQL as the single source of truth; RabbitMQ carries references only.

### P1
- [ ] `00xx` LiteLLM optional: adopt only if multi-provider governance genuinely requires it,
      otherwise keep the internal LLM Adapter.
- [ ] `00xx` Deterministic Decision Maker, with a structured LLM planning call optional and never
      able to grant a permission or remove a mandatory human review.
- [ ] `00xx` Human review mandatory whenever a result can affect a person.

### P2
- [ ] `00xx` Chunking strategy and embedding profile versioning, with the reindexing procedure.
- [ ] `00xx` Hybrid search and reranking only after a benchmark justifies them.

### P3
- [ ] `00xx` NLI optional until a multilingual benchmark and a memory profile exist.
- [ ] `00xx` GitHub documentation subgraph disabled by default; read-only, isolated worker, no code
      execution, author names and emails excluded from import, prompts and index.
- [ ] `00xx` Externalise the Grafana/Loki stack if the VPS budget is tight (DPA, region, encryption,
      restricted access and proven erasure required first).

## 5. Rules & constraints

- An ADR is required for: a new or removed store, a protocol change, a new provider or
  sub-processor, a change of deployment unit, a change to an authentication or authorisation
  control, a retention or erasure change, enabling an optional component (Qdrant, LiteLLM, NLI,
  GitHub subgraph), and any decision that moves data off the VPS.
- No ADR may weaken a security or privacy control to make something pass. Record the constraint;
  do not record a bypass.
- No credentials, endpoints, tenant identities, or personal data in an ADR — names of environment
  variables only.
- An accepted ADR is never edited in place; supersede it.
- A decision that is "still open" is itself recorded, as a `proposed` ADR with the open questions.
- An ADR that changes data flows must state its compliance impact and trigger a DPIA screening review.

## 6. Definition of Done

- [ ] ADR exists, numbered, named per the convention, listed in `index.md`.
- [ ] Status, date, deciders (roles), spec sections and phase are filled in.
- [ ] Options rejected are named with their reasons.
- [ ] Consequences include what must now be monitored, and by which metric or runbook.
- [ ] Compliance impact assessed: retention, erasure, sub-processor list, transfers, DPIA.
- [ ] Affected architecture and contract documents updated in the same change.
- [ ] Verification named: the test, benchmark, or runbook that will show the decision still holds.
- [ ] Superseded ADRs link forward and the replacement links back.

## 7. Related

- [../architecture/](../architecture/) — the architecture these decisions shape
- [../contracts/](../contracts/) — contract consequences of a decision (spec 12)
- [../compliance/](../compliance/) — legal consequences of a provider or storage decision (spec 08A)
- [../runbooks/](../runbooks/) — activation and deactivation procedures for optional components
- [../../packages/contracts/](../../packages/contracts/) — schemas that a contract ADR changes
