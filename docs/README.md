# docs — Documentation map for DocAgent: specification, decisions, contracts, compliance, operations

> Deployment unit: n-a
> Spec sections: 00, 01, 02A, 08, 08A, 11, 12, 13, 14
> Phase: P0 (created in P0, maintained in every phase)

## 1. Responsibility

`docagent.html` at the repository root is the **original design source**, written in French. It is
the canonical input for everything in this folder: sections `00`..`14` of that file (and of the
text extract used while authoring) are the reference anchors cited throughout `docs/`.

That file is a **SPECIFICATION**. It is not proof that any component is built, running, deployed,
measured, or compliant. It describes a target architecture for a single Linux VPS (8 GB RAM,
4 vCPU, 0 GPU) and the rules that architecture must respect. Every document under `docs/` must
therefore mark, per statement, whether it describes something **specified**, **implemented**, or
**actually deployed and verified** — and say who verified it and when. A sentence that cannot be
attributed to one of those three states does not belong in a document here.

**Owns**
- The documentation map and the specified / implemented / deployed vocabulary used repo-wide.
- Living architecture documents (`architecture/`).
- Architecture Decision Records (`adr/`).
- The human-readable contract register and review notes (`contracts/`).
- The GDPR compliance dossier as a set of requirements (`compliance/`).
- Operator runbooks (`runbooks/`).
- Translation of French source terminology into the English documentation language.

**Does not own**
- Machine-readable schemas and the OpenAPI document — `packages/contracts/`.
- Quality metrics, datasets and the evaluation runner — `evaluation/`.
- Deployment manifests, compose files, dashboards — `infra/`.
- Database schema and migrations — `packages/db/migrations/`.
- Application and service code — `apps/`, `services/`.
- The French design source itself — `docagent.html` is read-only history, never edited to match
  a later decision; a later decision becomes an ADR instead.

## 2. Planned structure

```
docs/
  README.md                  # this map
  glossary.md                # Document IR, Evidence Pack, Decision Maker, Privacy Center, quarantine
  status.md                  # specified / implemented / deployed per capability, with date + verifier
  spec-index.md              # section 00..14 -> where each is expanded in this repo
  architecture/              # living architecture: context, components, services, flows, capacity
  adr/                       # one file per decision, numbered, immutable once accepted
  contracts/                 # REST/SSE table, AG-UI events, queue + agent contracts, versioning
  compliance/                # GDPR dossier: requirements to implement, not a compliance claim
  runbooks/                  # operator procedures, one incident or task per file
```

## 3. Interfaces & contracts

**Inbound**
- `docagent.html` sections 00..14 — the source of every requirement restated here.
- Merged pull requests touching `packages/contracts/`, `packages/db/migrations/`, `infra/` — each must say
  which document under `docs/` it updates, or state explicitly that none applies.

**Outbound**
- `docs/status.md` is the single place the team and the operator read to learn what is really
  deployed; release notes and the Evaluation Dashboard narrative both cite it.
- `docs/compliance/` feeds the Privacy Center texts and the provider-activation screen wording.
- `docs/contracts/` is the review surface for `packages/contracts/` changes.

**Events**
- No runtime events. Documentation changes are reviewed through pull requests only.

## 4. Implementation plan

### P0
- [x] Write `glossary.md` with every proper noun kept from the French source and its English gloss.
- [x] Write `spec-index.md` mapping each spec section 00..14 to the folders that expand it.
- [x] Write `status.md` with one row per capability and the three states, all starting at
      "specified"; add the verifier and date columns and leave them empty until verified.
- [x] Add a pull-request checklist item: "document updated, or explicitly not applicable".
- [x] Seed `architecture/`, `adr/`, `contracts/`, `compliance/`, `runbooks/` with their own READMEs.
- [x] State the documentation language rule (English prose, French proper nouns preserved).

### P1
- [x] Flip `status.md` rows to "implemented" only with a test or run reference attached.
- [ ] Add a per-document front matter block: spec sections, status, owner, last review date.
- [ ] Link each ADR from the architecture document it changes.

### P2
- [ ] Add the RAG documents to `architecture/` and the retrieval metrics narrative to `status.md`.

### P3
- [ ] Review every document for drift; archive anything superseded instead of deleting it.
- [ ] Add a periodic review date to each document and a stale-document report in CI.

## 5. Rules & constraints

- **Specification is not deployment.** No document may claim a component works without naming the
  test, benchmark, or production run that shows it. "Measured on this VPS" requires a date.
- **No personal data in documentation.** No real document names, no excerpts, no emails, no
  tenant identities, no API keys or endpoints that reveal a customer. Examples are synthetic.
- **No credentials or values.** Environment variable NAMES only, never values.
- Compliance documents state requirements; they never state that DocAgent is GDPR-compliant.
- **Documentation language is English prose; French and domain proper nouns are preserved** —
  Document IR, Evidence Pack, Decision Maker, Privacy Center, quarantine, and the component names
  (OCRia-nano-1, LiteParse, Tinyauth, VersityGW). Renaming them in translation would break the link
  back to the French source, which stays French. `glossary.md` carries each term's English gloss.
- Terminology is fixed by `glossary.md`; a new term needs a glossary entry in the same change.
- Architecture claims about the VPS budget (>= 1 GB free RAM, OCR concurrency 1, CPU priority to
  the API, back-pressure above the queue threshold) are quoted from the source, not invented.
- The 14 logical services describe boundaries, not containers: 6-8 deployment units at launch.

## 6. Definition of Done

- [x] Every folder under `docs/` has a README following the shared skeleton.
- [x] `status.md` exists and distinguishes specified / implemented / deployed per capability.
- [x] `spec-index.md` covers all sections 00..14 with no gap.
- [x] `glossary.md` covers every preserved French proper noun.
- [x] No document contains personal data, secrets, or a compliance claim.
- [x] Every cross-reference resolves to an existing relative path.
- [x] Operator-facing documents are listed from `runbooks/README.md`.
- [ ] Retention and erasure tables in `compliance/` are referenced by every storage document.

## 7. Related

- [architecture/](./architecture/) — system context, services, flows, capacity (spec 01, 02, 02A, 11)
- [adr/](./adr/) — decisions already made or deferred by the spec
- [contracts/](./contracts/) — human-readable contract register (spec 12)
- [compliance/](./compliance/) — GDPR dossier (spec 08A)
- [runbooks/](./runbooks/) — operator procedures (spec 11, 14)
- [../packages/contracts/](../packages/contracts/) — machine-readable schemas
- [../evaluation/](../evaluation/) — quality engineering (spec 13)
- `../docagent.html` — original French design source (spec sections 00..14)
