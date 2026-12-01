# packages — shared cross-app code (contracts and design system)

> Deployment unit: n-a
> Spec sections: 02A, 12, 13
> Phase: P0

## 1. Responsibility

`packages/` holds code that more than one deployment unit consumes but no deployment unit
owns. There are exactly two packages, and they exist for different reasons: `contracts/` so
that the API, the BFF and the workers cannot drift apart on payload shapes, and `ui/` so that
the 10 product surfaces look and behave like one application. Nothing here ships as a
container, nothing here opens a socket, and nothing here reads a datastore. If a change
belongs to one unit only, it does not belong in `packages/`.

**Owns**
- The boundary rule: shared code is versioned and published, never imported by relative path
  across unit boundaries.
- The consumption and compatibility policy described in section 5.

**Does not own**
- The contract content itself — schemas, event types and IR shapes live in and are owned by
  [`contracts/`](./contracts/README.md).
- Tokens and components — owned by [`ui/`](./ui/README.md).
- Any runtime behaviour, endpoint or job. Those belong to `../apps/` and `../services/`.
- Python-side shared helpers for the API and workers — `../services/shared/`.

## 2. Planned structure

```
packages/
├── README.md            # this index and the versioning/consumption rule
├── contracts/           # shared REST, AG-UI event and Document IR schemas
│   └── README.md        # owned by that folder — see its own README
└── ui/                  # shared design system: tokens + components
    └── README.md        # visual identity, component inventory, a11y rules
```

Consumers and what they import:

```
apps/web          -> @docagent/contracts (types, validators), @docagent/ui (tokens, components)
services/api      -> contracts (generated Python models / JSON Schema), never ui
services/worker-* -> contracts (event + IR schemas), never ui
evaluation/       -> contracts (result and metric schemas)
```

## 3. Interfaces & contracts

**Inbound**
- Nothing at runtime. Both packages are build-time dependencies, resolved by the workspace.

**Outbound**
- `@docagent/contracts` publishes: TypeScript types, runtime validators, JSON Schema files
  and generated Python models. It is the single source for payload keys such as
  `tenant_id`, `user_id`, `document_id`, `version_id`, `job_id`, `run_id`,
  `correlation_id`, `page_number`, `block_id`, `source_hash`, `severity`.
- `@docagent/ui` publishes: a CSS custom-property stylesheet (design tokens), React
  components and their types. No data fetching, no secret, no network call.

**Events**
- AG-UI frame names and payloads are declared once in `contracts/` and consumed by the
  web WebSocket client and by every event producer. A frame that is not in `contracts/`
  does not exist.
- A breaking change to either package is announced in `docs/adr/` before it is merged.

## 4. Implementation plan

### P0
- [ ] Workspace wiring so `apps/web` resolves both packages by package name, not by path.
- [ ] Each package carries its own `package.json`, exports map and version field.
- [ ] CI check: no file under `apps/` or `services/` imports `../../packages/...` directly.
- [ ] CI check: `ui/` has no dependency on `contracts/` and no network-capable dependency.
- [ ] Changelog file per package, with the version and the reason for every bump.
- [ ] Contract-drift gate: generated Python models and TypeScript types rebuilt in CI and the
      build fails if the committed output differs.

### P1
- [ ] Publish the AG-UI frame catalogue and pin the web client to a contracts version range.
- [ ] Visual regression baseline for `ui/`, run on every change to tokens or components.

### P2
- [ ] Add retrieval and Evidence Pack schemas to `contracts/`, with the embedding profile
      fields (`embedding_model`, `embedding_version`, `dimension`, `embedding_provider`).

### P3
- [ ] Deprecation policy enforcement: a removed field must have shipped as deprecated for at
      least one minor version before removal.

## 5. Rules & constraints

**Versioning and consumption rule.** Both packages are versioned with semantic versioning
and consumed by package name. A consumer pins a version range; it never reaches across the
repository with a relative import. Adding an optional field is a minor bump; renaming,
removing or narrowing a field, or changing an enum's meaning, is a major bump and requires an
ADR. When `contracts/` majors, the API and the BFF must ship compatible versions in the same
release — the versioned `/v1/*` REST surface stays stable for clients, so a contract major
either lands behind a new API version or is additive at the wire level.

- `contracts/` is the only place a payload shape is defined. Duplicating a shape inside
  `apps/web` or a service, "just for typing", is forbidden — that is how tenant filters and
  provenance fields quietly disappear.
- `ui/` contains presentation only. No secret, no API base URL, no fetch, no telemetry, no
  third-party resource. A component receives data as props; it never retrieves it.
- Neither package logs anything. They are libraries: errors are thrown or returned, and the
  consuming unit decides what to log — under the rule that cookies, document content,
  prompts, LLM responses, user questions, filenames and emails are never logged.
- Security fields are not optional conveniences. A schema that carries document references
  keeps `tenant_id`, `document_id`, `version_id`, `source_hash`, `page_number` and
  `block_id` required wherever provenance is claimed, so a citation cannot be rendered
  without its target.
- Nothing in `packages/` runs OCR, retrieval, or a model call. No heavy dependency is added
  here: these packages must not enlarge the `web` image beyond the VPS memory budget.

## 6. Definition of Done

- [ ] Each package's public surface documented and versioned, with a changelog entry.
- [ ] Tests: schema round-trip and validation tests for `contracts/`; unit, accessibility and
      visual regression tests for `ui/`.
- [ ] No logging inside either package; consumers verified to emit `correlation_id` without
      personal data.
- [ ] Build-time budget recorded: package size and its effect on the `web` bundle.
- [ ] Contract-drift and import-boundary CI gates green, with evidence stored in CI output.
- [ ] Operator-facing note on how to roll back a package bump (previous version pinned).
- [ ] Retention/erasure tables unaffected — confirmed, since neither package persists data.

## 7. Related

- [`contracts/`](./contracts/README.md) — shared REST, event and Document IR schemas (owner).
- [`ui/`](./ui/README.md) — design tokens and shared components.
- [`../apps/web/`](../apps/web/README.md) — primary consumer of both packages.
- [`../services/api/`](../services/api/README.md) — consumer of the generated models.
- [`../services/shared/`](../services/shared/README.md) — Python-side shared helpers.
- [`../docs/adr/`](../docs/adr/) — breaking-change decisions for either package.
- Spec sections: 02A (service boundaries and contracts), 12 (application contracts),
  13 (quality engineering and measurable outputs).
