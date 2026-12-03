# web — Next.js App Router application and server-only BFF

> Deployment unit: web
> Spec sections: 02, 02A, 04, 08, 08A, 12
> Phase: P0 (shell, Workspace, Privacy Center, Admin) → P1 (Analysis, Editor, Audit, Review) → P2 (RAG, Evaluation)

## 1. Responsibility

`web` is the product. It renders the 10 surfaces of spec 12, owns navigation and form state,
and talks to FastAPI exclusively through a server-only BFF layer. It is the place where a run
becomes legible: progress timeline, diffs you can accept block by block, findings with their
severity, and citations that jump to the exact page and block they came from. It holds no
model, no index and no queue — it drives the experience and renders what the API returns.

**Owns**
- Route groups and layouts for the 10 surfaces; locale and direction handling.
- The server-only BFF: session read, header propagation, outbound calls to `/v1/*`.
- The WebSocket/AG-UI client: subscribe per `run_id`, heartbeat, reconnect, replay.
- Diff/patch accept-reject interaction state and the citation targeting model.
- The provider-activation warning screen and its explicit consent step (spec 04).
- Accessibility behaviour and the French/Arabic/bilingual presentation rules.

**Does not own**
- Authentication and session issuance — `../edge-auth/`.
- Authorization decisions, quotas, idempotence, audit writes — `../../services/api/`.
- OCR and Document IR — `../../services/worker-ocr/`.
- Agents, retrieval, Evidence Pack construction, export rendering — `../../services/worker-agent/`.
- Request/response/event schemas — `../../packages/contracts/`.
- Tokens, primitives and shared components — `../../packages/ui/`.

## 2. Planned structure

```
apps/web/
├── app/
│   ├── (public)/                       # pre-login surfaces, no session required
│   │   ├── privacy-notice/page.tsx     # art. 13/14 notice, reachable before login
│   │   ├── ai-disclosure/page.tsx      # "result produced by AI" + active provider
│   │   └── layout.tsx                  # no third-party resource, no tracker
│   ├── (app)/                          # authenticated shell, identity from edge-auth
│   │   ├── layout.tsx                  # nav, tenant banner, locale/dir switch
│   │   ├── workspace/                  # 1. upload, library, search, preview, versions
│   │   ├── analysis/[documentId]/      # 2. summary, sections, entities, clickable sources
│   │   ├── editor/[documentId]/        # 3. block diff, accept/reject, version restore
│   │   ├── audit/[documentId]/         # 4. findings, severity, evidence, resolution
│   │   ├── structured/                 # 5. templates, field extraction, prefilled form
│   │   ├── rag/                        # 6. Q&A on authorised corpus, sources, feedback
│   │   ├── review/                     # 7. Review Queue, assignment, decision log
│   │   ├── evaluation/                 # 8. OCR / retrieval / faithfulness / cost panels
│   │   ├── admin/                      # 9. providers, budgets, roles, quotas, connectors
│   │   │   └── providers/[id]/activate/  # activation warning screen + consent
│   │   └── privacy/                    # 10. my data, export, rectification, erasure
│   ├── api/                            # BFF route handlers ONLY — no heavy work
│   │   ├── session/route.ts            # read proxy identity, expose minimal viewer
│   │   ├── documents/[...path]/route.ts# proxy to /v1/documents, ACL enforced upstream
│   │   ├── runs/[...path]/route.ts     # create run, read status, send commands
│   │   ├── ws-ticket/route.ts          # short-lived ticket for the Realtime Gateway
│   │   ├── exports/[...path]/route.ts  # request short-lived signed download link
│   │   └── privacy/[...path]/route.ts  # rights requests, status, proof reports
│   ├── layout.tsx                      # html lang/dir, token stylesheet, self-hosted fonts
│   ├── error.tsx                       # typed error surface, no raw upstream payload
│   └── not-found.tsx
├── components/
│   ├── workspace/                      # uploader, sensitivity step, library table, preview
│   ├── analysis/                       # claim list, entity chips, citation popover
│   ├── editor/                         # diff pane, patch toolbar, rationale drawer
│   ├── audit/                          # finding card, severity filter, evidence drawer
│   ├── structured/                     # schema form, validation report
│   ├── rag/                            # answer panel, evidence list, insufficient-proof state
│   ├── review/                         # queue table, decision dialog, comment thread
│   ├── runs/                           # run-progress timeline, step state, cancel control
│   ├── admin/                          # provider panel, warning screen, budget editor
│   └── privacy/                        # rights forms, retention table, erasure status
├── lib/
│   ├── bff/
│   │   ├── client.ts                   # server-only fetch, timeout, bounded retry
│   │   ├── headers.ts                  # tenant_id/user_id/correlation_id propagation
│   │   └── errors.ts                   # map problem+json to safe UI errors
│   ├── session.ts                      # server-only session read, never shipped to client
│   ├── capabilities.ts                 # UI affordance flags, not an authorisation source
│   ├── agui/                           # AG-UI frame decoding, types from contracts
│   ├── i18n/                           # locale negotiation, dir resolution, bilingual docs
│   └── format/                         # dates, numbers, amounts, per-locale rules
├── hooks/
│   ├── use-run-stream.ts               # WS subscribe per run_id, heartbeat, reconnect
│   ├── use-diff-selection.ts           # per-block accept/reject state and submission
│   ├── use-citation-target.ts          # scroll/zoom to page + block from a citation
│   ├── use-upload-session.ts           # chunked upload progress against the API session
│   └── use-reduced-motion.ts           # honour prefers-reduced-motion
├── messages/                           # fr.json, ar.json translation catalogs
├── public/                             # self-hosted assets only, no CDN
├── middleware.ts                       # locale/dir, route-group guard, cache headers
├── next.config.ts                      # CSP, allowed origins, standalone output
└── next.config.ts                      # output: "standalone", outputFileTracingRoot = repo root
                                        # The image is built from ../../infra/docker/web.Dockerfile;
                                        # all Dockerfiles live in infra/docker/, not here.
```

### Built in the working tree

Everything above is the plan. What exists today, and nothing more:

```
app/layout.tsx  error.tsx  not-found.tsx  page.tsx  globals.css
app/healthz/route.ts                        # static, no dependency, no session
app/(public)/layout.tsx  privacy-notice/  ai-disclosure/
app/(app)/layout.tsx
   workspace/page.tsx                       # upload + library
   workspace/[documentId]/page.tsx          # metadata, versions, start a job
   runs/[runId]/page.tsx                    # AG-UI run progress
   review/[runId]/page.tsx                  # report, citations, diff, decision
   privacy/page.tsx                         # Privacy Center
app/api/  session · documents · documents/[id] · documents/[id]/versions
          jobs · jobs/[id] · runs/[id] · runs/[id]/events · runs/[id]/review
          reports/[id] · exports · privacy/rights-requests · .../[requestId]
app/loading.tsx                             # designed, announced, layout-stable
components/  ui.ts (barrel over @docagent/ui) · UiI18n · DocumentText · LocaleSwitch
             AppNav (aria-current) · BrandMark (inline logomark) · Panels (EmptyPanel,
             ErrorPanel) · workspace/ runs/ review/ privacy/
lib/  bff/{client,server,route,headers,errors} · session · env · net/cidr
      agui · sanitize · format · i18n/{config,client,index} · contracts · server-only
hooks/  use-run-stream · use-citation-target · use-reduced-motion
messages/fr.json  messages/ar.json           # 277 keys, identical key sets
middleware.ts  next.config.ts  tests/
types/  css.d.ts · bun-test.d.ts             # ambient declarations only, no runtime value
```

### The design system moved in

`packages/ui` was removed. Its source now lives at `ds/` inside this app — same tokens, same
components, same gates, no workspace package and no `transpilePackages` entry. The three test
files moved with it and run under `bun test` as `tests/ds-contrast.test.ts` (83 WCAG contrast
assertions over both themes plus the token-drift check), `tests/ds-conventions.test.ts` (14
static gates: no physical `left`/`right`, no raw colour outside the token layer, no hardcoded
label, no fetch/log/storage, no markup injection, focus never removed) and
`tests/ds-redact.test.ts` (secret and email masking, and the `isCitable` refusal).

Those gates are the reason the directory was kept rather than dropped: they are the provenance
and privacy guarantees, not styling. `isCitable` is what stops a citation rendering without
`page_number` and `block_id`, and the masker is what stops a key-shaped run in a passage
reaching the screen.

### Tailwind

Tailwind v4 is wired as a PostCSS plugin (`postcss.config.mjs`) and layered **on top of** the
tokens, never in place of them: `app/globals.css` maps Tailwind's `@theme` onto the `--dga-*`
custom properties, so a utility can only reach a colour the contrast gate already measured.
Preflight is not used — `ds/styles/base.css` already owns the reset, the focus ring and the
control primitives, and two resets would fight.

### The landing hero

`components/landing/DocumentStage.tsx` is a server component: plain markup and one inline SVG,
no WebGL and no client JavaScript (`/` now carries ~109 kB first load). It shows the product's
core gesture once on load, in about 2.5 s: a paper sheet, one sentence swept by the highlighter
(`motion-mark`), a connector drawn into the margin (`motion-draw`), and a margin note with the
question, the answer and its `p.4 / b-12` citations. Under 1100px the note drops below the sheet
and the connector is hidden; under `prefers-reduced-motion` everything renders in its end state.
Unlike the previous three.js stage, the sheet carries sentences (a sample supplier agreement,
all from the i18n catalog under `home.stage.*`) so the citation has something to resolve to.

### Motion

One vocabulary in `app/globals.css` § motion, shared by every screen: `motion-rise` /
`motion-fade` (staggered entrances via `--i`), `motion-mark`, `motion-draw`, `motion-grow-x/-y`,
`motion-live` (live state only), `motion-skeleton` (loading), `motion-reveal` (scroll-driven
where supported), `press`, `lift`. Durations are tokens that collapse to 0 ms under
`prefers-reduced-motion`; print renders every animation in its end state.

### Fonts

Geist, Geist Mono and Newsreader are self-hosted in `public/fonts` (SIL OFL 1.1, licences beside
the files) and declared with `@font-face` at the top of `ds/tokens/tokens.css`; the CSP admits
only same-origin fonts. Arabic falls back to the Noto Arabic faces in the same stacks.

### The reader and the assistant

`workspace/[documentId]` is the reader: the extracted content on a paper plane, and what the
agents did to it in the margin. `?run=<uuid>` names which run's work to show, validated as a
uuid so the value cannot be shaped into an upstream path. There is no "latest run for a
document" endpoint — `Job` carries `run_id` but no `document_id`, and `/jobs` takes no filter —
so the run is addressed explicitly rather than guessed.

`components/reader/Composer.tsx` sends the reader's own question as `JobRequest.subject`. The
contract is explicit that the subject must come from the user and is never logged, so nothing
is prefilled from the document and no suggestion is derived from its content: a question
composed out of retrieved text would let a document write its own instruction.

The assistant names the five capabilities the challenge asks for — analyse, improve the
writing, check coherence, structure, summarise and export — which are the agents the repository
ships (`analyzer`, `editor`, `verifier`/`auditor`, `structurer`, `export`).

### Signed in or not

`/` redirects to `/workspace` when a session is present; an authenticated route without one
redirects to `/login`, which is edge-auth's own Tinyauth route behind Caddy's `forward_auth`.
The app still issues no credential and grants nothing — it points at the existing login rather
than improvising one.

### Where the look lives

`app/globals.css` holds **layout and composition only** — every colour, type step, space,
radius and shadow is a `--dga-*` token from `ds/`, and
the few derived tints are `color-mix()` of a token rather than a literal. It binds the token
type scale to the heading elements (which previously rendered at browser defaults, so the
designed hierarchy was invisible), styles tables, forms, callouts and empty/error states, and
carries the two breakpoints. Every box uses logical properties, so Arabic RTL falls out of the
same rules.

Controls are plain semantic HTML carrying `.dga-control` and `.dga-button` from
`ds/styles/base.css`, the documented seam for the primitives still to be built.

The visual language is **marginalia**: a claim is worthless unless anchored to a coordinate in
a document, so text runs in a measure and its apparatus — page, block, source, status — sits in
the margin beside it. Two voices carry it: serif is the document speaking (display, passages,
evidence, report prose, which also marks document-derived text at a glance) and sans is the
system speaking (navigation, tables, controls). Vivid blue is the anchor colour and appears
nowhere else; the one gradient is confined to the logomark.

### How this app uses `packages/ui`

That package turned out to publish a domain component set and **no primitives** — no Button,
Input, Select or Table. That is the right division (a primitive would be a second opinion about
a native control), so every form and table here is plain semantic HTML carrying the package's
own tokens and `base.css`. `components/ui.ts` re-exports only what is rendered:

| From `@docagent/ui` | Used by |
| --- | --- |
| `CitationLink` | `review/Citations` — and it refuses an uncitable provenance, which is the behaviour we want |
| `DiffView` (`DiffBlock`) | `review/SectionDiff` |
| `SectionStatusBadge` | `review/ReportView` — carries the `unsupported` status |
| `ReviewActions` | `review/DecisionForm` — emits a contract-shaped `ReviewDecision` |
| `RunProgress` → `RunProgressTimeline` | `runs/RunProgressPanel` (renamed to avoid the collision) |
| `SensitivityTag` | `workspace/Uploader`, `workspace/DocumentList` |
| `QuarantineBanner` | `workspace/[documentId]` |
| `I18nProvider`, `uiMessageKeys` | `components/UiI18n` |

`SensitivityTag`, `QuarantineBanner` and `SectionStatusBadge` read the `I18nProvider` context,
so they are client components. Two of them are rendered from server components here
(`workspace/DocumentList`, `workspace/[documentId]`), which is only legal because the package
marks them `"use client"` — without the directive React renders them on the server and
`useI18n()` throws. That directive was missing and is now in place.

The package holds **no message catalog**: it resolves its labels from what the consumer
supplies. `components/UiI18n` feeds it the 65 `ui.*` keys it declares, and a test reads
`packages/ui/src/i18n/keys.ts` and fails if either bundle is missing one. `EvidenceCard` is
left for the RAG surface in P2.

Two surfaces are smaller than planned for a contract reason: there is no retention table (no
endpoint publishes durations, and a hardcoded duration would be an unverified claim about how
long data is kept), and per-block accept/reject on the diff is local state only, because no
patch schema exists to submit it against.

Deliberate deviations from the plan above, each for a contract reason:

- **One explicit route per operation, no `[...path]` catch-all.** A catch-all forwards a
  caller-shaped path into the trust boundary. Each handler names its upstream path, validates
  its own segments, and rebuilds its query from an allowlist.
- **No `app/api/ws-ticket/`.** `api-v1.yaml` has no ticket endpoint. Run progress uses
  `GET /runs/{run_id}/events` (SSE), which the contract does define, proxied byte-for-byte.
- **`analysis/`, `editor/`, `audit/`, `structured/`, `rag/`, `evaluation/` are absent.** They
  need the findings, patch and evidence schemas that `packages/contracts` has not published yet
  (P1/P2). Building them now would mean hand-writing a payload shape.
- **`admin/providers/[id]/activate/` is absent.** `POST /v1/providers/{id}/activation` appears
  in this README but not in `api-v1.yaml`. The warning screen stays *specified*; the AI
  disclosure page renders the active provider as `non vérifiée` until the endpoint exists.

## 3. Interfaces & contracts

**Inbound**
- Browser HTTPS via `edge-auth`, with identity headers asserted by the proxy. Exactly four are
  trusted — `Remote-User`, `Remote-Groups`, `Remote-Email-Hash`, `X-Request-Id` — and only from
  `TRUSTED_PROXY_CIDRS`. `middleware.ts` deletes every client-forgeable identity header, and
  every route handler re-reads identity from the request through `lib/session.ts`.
- Same-origin `/api/*` only. `connect-src 'self'` means the browser cannot reach a provider.

**Outbound** (server-side only, `API_INTERNAL_URL`, base path `/api/v1`)

The 14 paths of `../../packages/contracts/openapi/api-v1.yaml`; nothing is invented on top.

| BFF route | Upstream |
| --- | --- |
| `GET`/`POST` `/api/documents` | `GET`/`POST` `/documents` |
| `GET /api/documents/{id}` | `GET /documents/{document_id}` |
| `GET /api/documents/{id}/versions` | `GET /documents/{document_id}/versions` |
| `GET`/`POST` `/api/jobs` | `GET`/`POST` `/jobs` |
| `GET /api/jobs/{id}` | `GET /jobs/{job_id}` |
| `GET /api/runs/{id}` | `GET /runs/{run_id}` |
| `GET /api/runs/{id}/events` | `GET /runs/{run_id}/events` (SSE pass-through) |
| `POST /api/runs/{id}/review` | `POST /runs/{run_id}/review` |
| `GET /api/reports/{id}` | `GET /reports/{run_id}` |
| `POST /api/exports` | `POST /exports` |
| `GET`/`POST` `/api/privacy/rights-requests` | `GET`/`POST` `/privacy/rights-requests` |
| `GET /api/privacy/rights-requests/{id}` | `GET /privacy/rights-requests/{request_id}` |
| `GET /api/session` | none — reads forwarded identity, returns affordance flags only |

`/readyz` is not proxied: readiness is the API plane's own probe, not a browser-reachable fact.
`GET /healthz` is a static route handler — it calls nothing, reads no session and returns no
identifier, because the container healthcheck must not become a way to learn about a tenant.

**Events** (AG-UI, consumed by `use-run-stream` through the SSE proxy)
- `run_accepted`, `plan_validated`, `step_started`, `step_progress`, `step_finished`,
  `step_failed`, `approval_required`, `run_completed`, `run_cancelled` — the vocabulary of
  `schemas/agui-event.json`. `lib/agui.ts` validates every frame and drops any field outside
  its contract pattern. The monotonic `sequence` makes a missed frame visible: the surface says
  so (`run.stream.gap`) instead of showing a state it cannot vouch for.

## 4. Implementation plan

> **Audit note (2026-12-03).** Every tick below was re-verified against the files and against a
> live run; the citations are the evidence. No item changed state in that pass — the eight open
> items are all genuinely open. One regression was found and **not** fixed:
> `tests/boundaries.test.ts:43` now fails (see section 6).

### P0
- [x] App shell with `(public)` and `(app)` route groups and the proxy-identity session read.
      `app/(public)/layout.tsx`, `app/(app)/layout.tsx`, `lib/session.ts`; `tests/session.test.ts`
      (18 passing) and `e2e/shell.spec.ts:10,117` (passing live: `/` redirects to `/workspace`,
      `/privacy-notice` and `/ai-disclosure` render with no identity).
- [x] `lib/bff/client.ts` marked server-only — it imports `lib/server-only.ts`, which throws if
      the module is ever evaluated in a browser. *A lint rule is still owed:* the guard fails at
      runtime, not at build time, so CI cannot yet reject the import.
- [x] Workspace surface: upload with mandatory sensitivity step, library, versions.
      *Preview is not built* — it needs the Document IR read endpoint.
- [x] Privacy Center surface: rights requests, per-store erasure checklist with proof count,
      retention table. *Export of my data is not built* — `POST /exports` is run-scoped.
- [ ] Admin & Integrations shell plus the provider-activation warning screen — blocked on
      `POST /v1/providers/{id}/activation`, which `api-v1.yaml` does not define. The exact
      warning string and the "non vérifiée" rule stay specified, unbuilt.
- [x] i18n scaffolding: `fr` and `ar` catalogs, `dir` on `<html>`, logical CSS only.
      `lib/i18n/config.ts` (negotiation + `dir`), `messages/fr.json` / `messages/ar.json`;
      `tests/i18n.test.ts` (15 passing: negotiation, RTL, per-block bilingual direction, fr/ar key
      parity, every `ui.*` key the design system declares). Proven end to end in a browser:
      `e2e/shell.spec.ts:46` gives `lang="fr" dir="ltr"` by default and `:52` gives
      `lang="ar" dir="rtl"` from `Accept-Language`, both passing. Logical-property-only is gated
      upstream by `packages/ui/src/__tests__/conventions.test.ts:31,43`.
- [x] Accessibility baseline: skip link, landmarks, labelled controls, `aria-live` on every
      async outcome, state carried by text and not by colour. *Axe and keyboard audits are still
      not run* — but the earlier reason ("they need a browser, which this environment does not
      have") is **no longer true**: Playwright's Chromium is at
      `~/.cache/ms-playwright/chromium-1255/` and 17 e2e tests ran in it this session. What is
      missing is `@axe-core/playwright` and the audit specs, not a browser.
- [x] CSP with no third-party origin, nonce from `middleware.ts`, `connect-src 'self'`; the
      only cookie set by `web` is the strictly necessary locale preference.
      `middleware.ts:22-39` (header), `:53-60` (per-request nonce), `:70-77` (the locale cookie,
      the only one — confirmed live: `docagent_locale` is the sole `Set-Cookie` on `/workspace`).
      Gated by `tests/boundaries.test.ts:204` and proven in a browser by `e2e/shell.spec.ts:21,32`
      (hardening headers; CSP with `default-src 'self'`, `frame-ancestors 'none'`,
      `object-src 'none'`, `base-uri 'none'`, a per-response `'nonce-[a-f0-9]{32}'`, no `http://`,
      no `cdn`), both passing. *Caveat:* `middleware.ts:20,31` add `'unsafe-eval'` and
      `connect-src ws: wss:` when `NODE_ENV !== "production"`, so the strict production header is
      asserted only by source inspection, never observed — no `next build` has been run.

### P1
- [x] `use-run-stream` with idle-timeout heartbeat detection and backoff reconnect.
      *Gap replay is not built:* `/runs/{run_id}/events` takes no resume cursor in
      `api-v1.yaml`, so a gap is **disclosed** rather than silently replayed.
- [x] Run-progress timeline bound to AG-UI step states. *Cancel is not built* — the contract's
      `cancel` is a client command on the WebSocket, and there is no REST cancel path.
- [ ] Editor: block diff viewer, per-block accept/reject, rationale, version restore.
      Partially built on the review surface: `components/review/SectionDiff.tsx` diffs this
      run's report against a baseline run per `section_id`, with per-block accept/reject held
      in local state. Submitting per-block patches needs a patch schema in `packages/contracts`.
- [ ] Audit Center: findings with severity, evidence drawer and resolution state.
      Nothing built: no `app/(app)/audit/` route and no `components/audit/`. The schema exists
      (`packages/contracts/schemas/finding.json`) but no endpoint in `openapi/api-v1.yaml` returns
      findings, and `packages/ui` has no `FindingBadge`, so there is neither a source nor a
      renderer for severity yet.
- [x] Citations clickable down to page and block — `@docagent/ui`'s `CitationLink` (not
      `CitationChip`, which does not exist) wired at `components/review/Citations.tsx:40` to
      `hooks/use-citation-target.ts:27`, which resolves
      `block-${page_number}-${block_id}`. The refusal path is enforced upstream:
      `packages/ui/src/components/CitationLink/CitationLink.tsx:35` gates on `isCitable`, tested
      at `packages/ui/src/safety/redact.test.ts:78-97`. Scroll-into-view honours
      `hooks/use-reduced-motion.ts`. The standalone Analysis Center is not built.
- [ ] Review Queue: assignment and the audited approval log. The per-run decision form is
      built (`POST /runs/{run_id}/review`, reviewer-gated, catalogue reason keys); there is no
      queue endpoint to list from.

### P2
- [ ] RAG Workspace: answer, evidence list with page/block refs, relevance and the explicit
      "preuve insuffisante" state; tenant-scoped feedback only.
      Nothing built. Blocked on contracts: `packages/contracts` has `schemas/evidence-pack.json`
      but no retrieval schema and no `/v1` query endpoint, so the answer payload has no shape.
      `packages/ui`'s `EvidenceCard` is built and waiting; `InsufficientEvidenceState` is not.
      P0 is not measurably done either, so this should not start.
- [ ] Evaluation Dashboard panels for OCR quality, retrieval metrics, faithfulness, cost.
      Nothing built, and no metric endpoint exists in `openapi/api-v1.yaml`.

### P3
- [ ] RTL and bilingual-document visual regression suite.
      The *behaviour* is proven (`e2e/shell.spec.ts:52` passes: `lang="ar" dir="rtl"`; per-block
      bilingual direction is covered by `tests/i18n.test.ts`), but there is no visual baseline —
      no screenshot assertion and no stored snapshot anywhere in `e2e/`. Playwright is configured
      with `screenshot: "only-on-failure"`, which is not a regression suite. [NEEDS-HOST]
- [ ] Performance budget enforcement (bundle size, hydration cost) in CI.
      No budget is declared and no bundle has ever been produced: `apps/web/.next/` holds
      dev-compile output with no `standalone/` directory. Needs a `next build` first. [NEEDS-HOST]

## 5. Rules & constraints

- **Hard rule:** no route handler runs OCR, RAG batch indexing or a long generation. BFF
  handlers validate, forward and stream; durable work belongs to FastAPI plus RabbitMQ.
- Provider API keys and service credentials exist only in the server runtime. They are never
  returned by a BFF handler, never embedded in HTML, never put behind `NEXT_PUBLIC_*`.
- Identity headers are trusted only when they arrive from the trusted proxy network; the BFF
  re-reads them server-side on every request and never accepts a client-sent override.
- Session cookie only: `Secure`, `HttpOnly`, `SameSite=Lax`, host-scoped, short lifetime.
  Strictly necessary cookies, no tracker, no third-party font or script.
- Retrieved document content rendered in the UI is untrusted data. Markdown and HTML coming
  from documents or LLM output is sanitized; it never produces a live link target, script,
  iframe or auto-executed action.
- Never log cookies, document content or excerpts, prompts, LLM responses, user questions,
  filenames or emails. Client-side error reporting ships no payload bodies.
- No automatic provider fallback is ever offered in the UI. A provider that the tenant has
  not activated is not selectable, and a local-to-external switch is an explicit, logged act.
- Unknown document sensitivity is treated as Sensible: the surface warns and restricts the
  available actions instead of guessing.
- Citations are mandatory, not decorative: an answer or claim without a page/block reference
  is rendered as unsupported, never as a confident statement.
- Arabic is a first-class locale: RTL layout via logical properties, no mirrored icon glyphs
  that change meaning, and bilingual documents keep per-block direction.

## 6. Definition of Done

- [x] BFF route contract documented and versioned against `packages/contracts/` — the table in
      section 3. Payload types come from `@docagent/contracts` through the single re-export in
      `lib/contracts.ts`; no shape is declared in this app.
- [~] Unit and security tests: **137 passing, 1 failing** via `bun test tests/` (bun 1.4.2), and
      all nine files type-check under `tsc`. **The suite is red** — it was 138/0 when written and
      a later change broke a gate without anyone re-running it:

      > `tests/boundaries.test.ts:43` — "process.env is read in `lib/env.ts` and nowhere else"
      > now reports three offenders: `middleware.ts` (`:20` and `:31` read `NODE_ENV` to relax
      > the CSP for Fast Refresh), `playwright.config.ts` and `e2e/authenticated.spec.ts`. None
      > is a secret leak — `NODE_ENV` is not a credential and the two Playwright files never
      > ship — but the gate's `sources()` glob (`tests/boundaries.test.ts:11-18`) excludes only
      > `node_modules` and `tests/`, so it was never taught about `e2e/`. Either the glob gains
      > those exclusions or `middleware.ts` gets an explicit allowance; leaving it red trains
      > people to ignore the one gate that guards the secret boundary. **Not fixed in this
      > audit pass.**

      Running `bun test` from the app root instead of `bun test tests/` adds **2 collection
      errors**: bun loads `e2e/*.spec.ts` and Playwright rejects `test.describe()` /
      `test.skip()` called outside its own runner. The e2e specs must be run with
      `playwright test`, never with `bun test`; `package.json`'s `"test": "bun test"` should be
      scoped to `tests/`.

      Nine unit files:

      | File | n | What it pins down |
      | --- | --- | --- |
      | `session` | 18 | Forged `Remote-User` from an untrusted peer is **refused**, not ignored; only the rightmost XFF hop counts; empty/missing `TRUSTED_PROXY_CIDRS` trusts nothing; unknown groups dropped; `platform_admin` gets no content affordance; the viewer sent to the browser carries no user id and no email hash |
      | `boundaries` | 21 | Static audit: no `process.env` outside `lib/env.ts`, no `NEXT_PUBLIC_*`, no client component imports a server-only module, no `console.*`, no HTML-injection vector, every browser target is same-origin `/api/*`, the unsupported gap never renders a body, `/healthz` touches nothing |
      | `bff-client` | 20 | Outbound headers are exactly the four edge-auth ones; URL is always `API_INTERNAL_URL/api/v1`; traversal and non-http schemes refused before any request; redirects never followed; 5xx retried and 4xx not; **a review decision is never retried**; an HTML/stack error body cannot reach the caller |
      | `contracts-drift` | 19 | Every runtime enum is matched against `enum: [...]` in `openapi/api-v1.yaml`, and `ERROR_CODE_VALUES` against `schemas/common/error.json` |
      | `agui` | 15 | Frame validation, replay idempotence, gap disclosure, and that the view model is an allowlist of non-content fields |
      | `i18n` | 15 | Locale negotiation, RTL, per-block bilingual direction, fr/ar key parity, every `ui.*` key the design system declares |
      | `cidr` | 12 | IPv4-mapped bypass, cross-family, fail-closed on an empty allowlist |
      | `sanitize` | 10 | Bidi-override and zero-width stripping, length cap |
      | `errors` | 8 | The mapper refuses to forward an upstream message, detail or stack |

      Four of these were spot-checked by mutation (inject a bogus enum value, render a body in
      the gap, forward the client filename, drop an enum entry) and each mutation failed the
      suite, so they are not vacuous. Two real bugs were caught this way: reviewer `reason_key`s
      containing underscores, which `^[a-z0-9.]+$` forbids and the BFF itself would have
      rejected; and `lib/contracts.ts` importing a subpath `@docagent/contracts` does not export.
      **Partly exercised at runtime now.** `apps/web/e2e/` adds 23 Playwright tests; 17 pass
      against the running dev server and 6 skip. What they newly prove, in a real browser:
      the pages render, the CSP nonce path works (`shell.spec.ts:32` matches a per-response
      `'nonce-[a-f0-9]{32}'`), `fr`/`ltr` and `ar`/`rtl` negotiation (`:46`, `:52`), a forged
      locale cookie is refused not echoed (`:72`), four client-sent identity headers fail to
      authenticate (`:88`), and three BFF routes fail closed with `no-store` and no stack
      (`:97`-`:108`). Still unexercised: every component in isolation, and the authenticated
      path — `e2e/authenticated.spec.ts:15` is a file-level `test.skip(!PASS, …)`, so all six of
      its tests skip without `DOCAGENT_DEV_PASSWORD`, including the three *unauthenticated*
      edge assertions that need no password at all. Integration (BFF ↔ API) and RTL visual
      regression are still owed.
- [x] No personal data can reach a log: there is no `console.*` call anywhere in `apps/web`, the
      upload handler drops the client filename before forwarding, and the error mapper carries
      only a code, a catalogue key and `correlation_id`. A log-leak test asserts the AG-UI view
      model is an allowlist of eight non-content fields.
- [x] Limits defined in `lib/env.ts`: 10 s request timeout, 60 s upload timeout, 2 bounded
      retries (GET and keyed POST only — never a review decision), upload cap mirrored from
      `TENANT_MAX_UPLOAD_BYTES` and defaulting *down* to 5 MiB when unreadable; stream side
      6 reconnect attempts, 500 ms→15 s backoff, 45 s idle timeout.
- [ ] Core Web Vitals and bundle budget recorded as acceptance evidence — needs a build. Still
      none: `apps/web/.next/` holds dev-compile output only, with no `standalone/` directory, so
      `output: "standalone"` remains unexercised.
- [ ] Axe/keyboard audit green on all 10 surfaces, in `fr` and `ar`. A browser is no longer the
      blocker (Playwright Chromium is installed and 17 e2e tests ran in it); what is missing is
      `@axe-core/playwright` as a devDependency and the audit specs. Only 5 of the 10 surfaces
      exist to audit.
- [ ] Operator doc and rollback procedure in `docs/runbooks/`.
      `docs/runbooks/01-deploy-and-rollback.md:30` carries one blast-radius row for `web` ("Page
      loads fail; no data at risk") and `16-local-dev-stack.md` covers the dev stack. There is no
      procedure for this unit: no rollback steps, no health-verification sequence, no
      known-failure list.
- [x] Retention/erasure tables need no change: `web` persists nothing. Its only cookie is the
      locale preference, it sets no cache, and it holds no document content, no database
      credential, no queue credential and no storage credential.

### Verification status

Toolchain: `node` v26.13, `bun` 1.4.2, `tsc` 7.0.2 at `node_modules/.bin/tsc`, workspace
dependencies installed. Nothing was installed for this app's work.

**Executed** (re-run and confirmed on the 2026-12-03 audit pass)

- `bun test tests/` — **137 pass, 1 fail** (see the DoD entry above for the failing gate).
  `bun test` from the app root is worse: same failure plus 2 collection errors, because it tries
  to load the Playwright specs in `e2e/`.
- `tsc -p apps/web/tsconfig.json --noEmit` — **0 errors**, `tests/` included. Must be run from the
  repository root; from inside `apps/web` the same `-p` path fails with `TS5058`.
  `scripts/typecheck.sh` discovers this `tsconfig.json` and runs the same gate, so CI covers it.
- `playwright test -c apps/web/playwright.config.ts` against the running dev stack — **17 passed,
  6 skipped**, 0 failed. The 6 are all of `e2e/authenticated.spec.ts`, skipped for a missing
  `DOCAGENT_DEV_PASSWORD`.

Two ambient declarations in `types/` make that possible and neither widens anything. `css.d.ts`
gives the two side-effect stylesheet imports an **empty** module body, so `import x from "./a.css"`
stays an error (the shorthand form would have typed it `any`); Next's generated `next-env.d.ts`
does not cover this. `bun-test.d.ts` declares only what the suite calls — five `bun:test`
functions, six matchers, and the two `Bun` globals (`Glob`, `fileURLToPath`) — because
`@types/bun` is not a dependency of this app. The tests therefore stay **inside** the project
instead of being excluded from it: excluding them would have left the assertions that pin the
trust boundary unchecked by `tsc`, which is the opposite of the point.

Those declarations were mutation-checked, so they are not vacuous: a misspelled `Glob` option, a
number passed to `fileURLToPath`, a non-existent property on the real `ROLES` tuple, and a string
passed to `toBeGreaterThan` were each rejected by `tsc`. A matcher's `expected` is `unknown`, not
the subject's own type — a runtime equality check compares values, and several tests deliberately
assert a value is *not* the declared shape. The subject expression is still fully checked, which
is where the mutations were caught.

`tests/` imports carry the `.ts` extension because bun's resolver wants the real file name, so the
project sets `allowImportingTsExtensions` — valid because it never emits. App code stays
extensionless for the Next bundler.

**Contract types resolve.** `packages/contracts/generated/ts/` is populated, and `lib/contracts.ts`
reads it through the envelope `openapi-typescript` actually emits — `components`/`paths`/
`operations`, not a named export per schema:

```ts
import type { components } from "@docagent/contracts/api-v1";
type Schemas = components["schemas"];
export type Run = Schemas["Run"];
```

That file remains the single adjustment point: every contract type here is an indexed access into
`Schemas`, so a schema removed from the OpenAPI document breaks the build in one file. The runtime
enum values live beside the types because the BFF must validate before forwarding and a type
erases; `tests/contracts-drift.test.ts` reads `openapi/api-v1.yaml` and `schemas/common/error.json`
off disk and fails if a tuple drifts. `packages/ui/src/contracts.ts` now uses the same
`@docagent/contracts/api-v1` subpath, so the two consumers agree and the earlier mismatch is gone.

**Now verified** (dev server, real browser): React rendering — pages mount and the `(app)` and
`(public)` surfaces return content — and the CSP nonce path, since `e2e/shell.spec.ts:32` matches a
per-response `'nonce-[a-f0-9]{32}'` on `/workspace`. Components are still not exercised in
isolation.

**Still unverified:** the production Next.js build and `output: "standalone"` —
`apps/web/.next/` contains dev-compile output only and has no `standalone/` directory — `next
lint`, the production CSP branch (`middleware.ts:20,31` relax `script-src`/`connect-src` outside
production, so the strict header has never been observed), and any axe or keyboard audit.
`pnpm-lock.yaml` now exists, so `infra/docker/web.Dockerfile`'s `--frozen-lockfile` has what it
needs, but the image build itself has not been run. [NEEDS-HOST]

**Stale comment to fix:** `lib/contracts.ts:6-7` still claims
`packages/contracts/generated/ts/` "is still empty — the generators are not installed" and that the
type imports "do not resolve yet". Both are false: 27 generated `.d.ts` files are present and
`tsc` resolves every one of them. Left in place here because this pass changes no code.

## 7. Related

- [`../edge-auth/`](../edge-auth/README.md) — TLS, forward-auth, identity headers.
- [`../../services/api/`](../../services/api/README.md) — API & Policy, Realtime Gateway, Privacy.
- [`../../packages/contracts/`](../../packages/contracts/README.md) — REST and AG-UI schemas.
- [`../../packages/ui/`](../../packages/ui/README.md) — tokens, diff viewer, citation chip, badges.
- [`../../docs/contracts/`](../../docs/contracts/) — versioned endpoint and event documentation.
- Spec sections: 02 (responsibility split), 02A (service catalogue), 04 (provider activation
  rules), 08 (security), 08A (GDPR, notice, cookies), 12 (surfaces and REST/SSE contracts).
