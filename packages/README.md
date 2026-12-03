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

Consumers and what they import:

```
apps/web          -> @docagent/contracts (types, validators), @docagent/ui (tokens, components)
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
- [x] Workspace wiring so `apps/web` resolves both packages by package name, not by path.
      `pnpm-workspace.yaml:1-3` globs `apps/*` and `packages/*`; `apps/web/package.json` declares
      `"@docagent/ui": "workspace:*"` and `"@docagent/contracts": "workspace:*"`. Every
      cross-package import is by name — `apps/web/app/layout.tsx:3`
      (`import "@docagent/ui/styles.css"`), `apps/web/components/ui.ts:25,35`
      (`from "@docagent/ui"`), `apps/web/lib/contracts.ts:17`
      (`from "@docagent/contracts/api-v1"`), `packages/ui/src/contracts.ts` (same subpath). A
      tree-wide grep finds no relative `../packages/…` import under `apps/` or `services/`.
      Resolution is proven, not assumed: `tsc --noEmit` reports 0 errors in both `apps/web` and
      `packages/ui`, and 17 Playwright tests render `@docagent/ui` components in a browser.
- [x] Each package carries its own `package.json`, exports map and version field.
      `packages/ui/package.json` — `version: 0.1.0`, `exports` for `.`, `./tokens.css`,
      `./styles.css`. `packages/contracts/package.json` — `version: 1.0.0`, `exports` for `.`,
      `./api-v1`, `./schemas/*`, `./queues/*`, `./openapi`, `./version`. Both maps are exercised:
      the subpaths above resolve under `tsc` and at runtime in the dev server.
- [ ] CI check: no file under `apps/` or `services/` imports `../../packages/...` directly.
      **The property holds today but nothing enforces it.** No such gate exists in
      `.github/workflows/*.yml` or `scripts/lint.sh` — grep finds no import-boundary check. The
      first relative import added will pass CI silently.
- [ ] CI check: `ui/` has no dependency on `contracts/` and no network-capable dependency.
      **The first clause is obsolete and must be rewritten, not enforced.**
      `packages/ui/package.json` declares `"@docagent/contracts": "workspace:*"` as a real
      dependency on purpose, so that `src/contracts.ts` is the single place a payload shape is
      read — `packages/ui/README.md` section 3 records that decision. Enforcing this item as
      written would break the package. The *second* clause is already gate-tested:
      `packages/ui/src/__tests__/conventions.test.ts:119` "performs no fetch, no logging and no
      storage access" passes over every source file. Split the item: keep the network ban, drop
      the contracts ban, and add a real check that `ui/` gains no third-party runtime dependency.
- [ ] Changelog file per package, with the version and the reason for every bump.
      Neither `packages/ui/CHANGELOG.md` nor `packages/contracts/CHANGELOG.md` exists;
      `find packages -name 'CHANGELOG*'` returns nothing. Both package READMEs already admit the
      entry is owed.
- [ ] Contract-drift gate: generated Python models and TypeScript types rebuilt in CI and the
      build fails if the committed output differs.
      **The gate is written but red.** It exists — `.github/workflows/ci.yml:317` job
      `contract-drift` runs `scripts/contracts-generate.sh --check`, which stages into a temp dir
      and never writes. Running it here, 3 of 7 generators fail and the drift comparison is
      therefore never reached: `generate[ts/api-v1]` crashes inside
      `openapi-typescript@7.13.0` (`ts.factory` is `undefined` — the package is incompatible with
      the repo's pinned `typescript@7.0.2`), and `generate[python/api_v1|python/schemas|
      python/queues]` fail with `ModuleNotFoundError: No module named 'datamodel_code_generator'`.
      Nothing was installed to make this pass. Until both generators run, drift is unprovable and
      "CI fails on drift" is a claim, not a control.

### P1
- [ ] Publish the AG-UI frame catalogue and pin the web client to a contracts version range.
      The catalogue exists as `packages/contracts/schemas/agui-event.json` and is consumed by
      `apps/web/lib/agui.ts` (`tests/agui.test.ts`, 15 passing), but the pin does not:
      `apps/web/package.json` uses `workspace:*`, which is "whatever is in the tree", not a range.
- [ ] Visual regression baseline for `ui/`, run on every change to tokens or components.
      No baseline, no snapshot runner. `packages/ui` has three test files and all are static
      gates (`conventions`, `contrast`, `redact`) — no component is ever rendered.

### P2
- [ ] Add retrieval and Evidence Pack schemas to `contracts/`, with the embedding profile
      fields (`embedding_model`, `embedding_version`, `dimension`, `embedding_provider`).
      **Half done.** `packages/contracts/schemas/evidence-pack.json` exists and carries the
      embedding profile as a nested object requiring `model_id`, `version`, `provider`,
      `dimension` (`:37,39`) — the four fields under shorter names. The **retrieval** schema is
      absent: no file matching `*retriev*` or `*rag*` exists under `packages/contracts/`.

### P3
- [ ] Deprecation policy enforcement: a removed field must have shipped as deprecated for at
      least one minor version before removal.
      The policy is stated in section 5; nothing enforces it. There is no `deprecated:` marker in
      any schema and no CI check comparing a schema against its previous published version.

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
- [ ] No logging inside either package; consumers verified to emit `correlation_id` without
      personal data.
- [ ] Build-time budget recorded: package size and its effect on the `web` bundle.
- [ ] Contract-drift and import-boundary CI gates green, with evidence stored in CI output.
- [ ] Operator-facing note on how to roll back a package bump (previous version pinned).
- [ ] Retention/erasure tables unaffected — confirmed, since neither package persists data.

## 7. Related

- [`contracts/`](./contracts/README.md) — shared REST, event and Document IR schemas (owner).
- [`../apps/web/`](../apps/web/README.md) — primary consumer of both packages.
- [`../services/api/`](../services/api/README.md) — consumer of the generated models.
- [`../services/shared/`](../services/shared/README.md) — Python-side shared helpers.
- [`../docs/adr/`](../docs/adr/) — breaking-change decisions for either package.
- Spec sections: 02A (service boundaries and contracts), 12 (application contracts),
  13 (quality engineering and measurable outputs).
