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
- Tokens, primitives and shared components — `ds/`, in this app.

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
app/(public)/layout.tsx  privacy-notice/  ai-disclosure/  rag-preview/ (development-only)
app/(app)/layout.tsx
   workspace/page.tsx                       # upload + library; RAG column is permission, not index state
   workspace/[documentId]/page.tsx          # metadata, versions, start a job
   runs/[runId]/page.tsx                    # AG-UI run progress
   review/page.tsx                          # Review Queue: awaiting-decision list
   review/[runId]/page.tsx                  # report, citations, diff, decision
   admin/page.tsx                           # Admin & Integrations: corpora, registry, providers
   privacy/page.tsx                         # Privacy Center
app/api/  session · documents · documents/[id] · documents/[id]/versions
          documents/[id]/versions/[version]/original
          admin/models · admin/corpora · admin/corpora/[id] · admin/providers/[id]
          jobs · jobs/[id] · assistant/messages · assistant/messages/[id] · runs/[id] · runs/[id]/events · runs/[id]/review
          reports/[id] · exports · exports/[id] · exports/[id]/manifest
          privacy/rights-requests · .../[requestId]
app/loading.tsx                             # designed, announced, layout-stable
components/  ui.ts (barrel over ds/) · UiI18n · DocumentText · LocaleSwitch
             AppNav (aria-current) · BrandMark (inline logomark) · Panels (EmptyPanel,
             ErrorPanel) · workspace/ runs/ review/ admin/ privacy/ reader/ landing/
             assistant/ (floating agent dot) · review/ExportThemePicker
lib/  bff/{client,server,route,headers,errors} · session · env · net/cidr
      agui · sanitize · format · i18n/{config,client,index} · contracts · server-only
hooks/  use-run-stream · use-citation-target · use-reduced-motion · use-write-key
messages/en.json  fr.json  ar.json           # 1007 keys, identical key sets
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
agents did to it in the margin. `?run=<run id>` names which run's work to show, shape-validated
so the value cannot be shaped into an upstream path. Without it, the newest agent run on the
document is shown: `lib/bff/runs.ts` reads `GET /jobs?document_id=` (tenant-scoped and gated on
the document being readable upstream). The Editor resolves its run the same way.

After an upload is accepted the uploader opens the document, and `RefreshWhilePending` refreshes
the server-rendered page every 4 s while the document is quarantined, scanning, accepted or
extracting (paused while the tab is hidden, stopped after 10 minutes). "Run analysis" and the
Composer both return to the document with `?run=` set, because `Run` has no `document_id` and
`/runs/{id}` cannot link back.

`components/reader/Composer.tsx` sends the reader's own question as `JobRequest.subject`. The
contract is explicit that the subject must come from the user and is never logged, so nothing
is prefilled from the document and no suggestion is derived from its content: a question
composed out of retrieved text would let a document write its own instruction.

The assistant names the five capabilities the challenge asks for — analyse, improve the
writing, check coherence, structure, summarise and export — which are the agents the repository
ships (`analyzer`, `editor`, `verifier`/`auditor`, `structurer`, `export`).

When a document is opened with `?run=`, the reader listens for that run's terminal AG-UI event and
refreshes its server-rendered report so completed findings appear without a manual reload. If a
job submission cannot reach the BFF, the action shows the translated error and unlocks for retry;
the same idempotency key is retained so retrying cannot enqueue duplicate work.

### The floating assistant (agent dot)

`components/assistant/AgentDot.tsx` is mounted once by `app/(app)/layout.tsx`, so every
authenticated page carries a round button at the end corner (`inset-inline-end`: bottom-right in
French and English, bottom-left in Arabic, with no direction-specific rule). It opens a non-modal
dialog: focus moves to the input on open, Escape closes it from anywhere inside, closing returns
focus to the button, and every control is a native button, select or radio. The panel is hidden in
print and its motion collapses under `prefers-reduced-motion` like every other entrance.

It is a conversational AI chat (api-v1.yaml 1.7.0), with the written guide and guided actions
around it:

1. **Every typed message goes to the AI.** `useAssistantConversation.send` posts it to
   `POST /api/assistant/messages` (`message`, the panel's `conversation_id`, `locale`, and
   `document_id` when it was typed on `/workspace/{documentId}` — read in the same submit event,
   so a message is only ever about the page it was typed on), then polls
   `GET /api/assistant/messages/{id}` from 1 s with ×1.5 back-off to a 4 s ceiling, and stops on
   `answered`, `failed` or `unavailable`, on a refused read, when the panel unmounts, or after
   60 s with a translated timeout. A typing indicator (a polite `role="status"` with hidden text)
   stands in for the reply. `chatProtocol.ts` holds these rules as pure functions.
2. **Replies are text, labelled "AI · not reviewed".** `reply.text` passes through
   `asDisplayText` and is rendered as React text inside the design system's isolating `bdi`:
   paragraphs, line breaks and `-`/`*`/`•` bullet lists, no markdown and no markup. Citations are
   the existing `CitationLink` chips (which refuse an uncitable provenance), and the model id is
   shown small.
3. **A reply's `action` is a proposal.** `parseAssistantAction` maps it onto the assistant's own
   guided actions and drops it whole on an unknown `kind` or `target`, a malformed id, a run named
   but malformed, an export without a concrete `run_id`, any document other than the one the
   message was typed on, or a right the user lacks (`can.run`, `can.export`, `can.admin`). What
   survives becomes a confirm card like any chip's; nothing runs without the confirm click.
4. **The guide is optional and instant.** The seven topics (`helpTopics.ts`,
   `agentDot.topic.<id>.{title,answer,keywords}`) are chips answered on the client; typed text is
   never matched against them. When the AI answers `unavailable` the chat says so — for
   `provider_not_activated`, that an admin can turn it on in Admin → Providers — and then offers
   the guide: the topic matching the question (keyword matching per locale) and every topic as a
   chip. Guide replies are labelled **Guide**.
5. **Guided actions, behind a confirm click.** Start an analysis of the open document (a full,
   human-reviewed run, followed with `useRunStream`; labelled **AI analysis — requires human
   review**), open the review of its newest run or of a run a reply named, open the document's
   Editor, export a run (format plus PDF theme), or navigate to Workspace, Review, Privacy and
   (for `can.admin`) Admin. `confirmProposal` in `guidedActions.ts` is the only function that
   hands an action out to run, once, for a pending (or failed, on an explicit retry click)
   proposal. An export's run is resolved *before* its card is shown — the run page's own run; on
   a document page, the document's job list (its `?run=` only if that list confirms it is an
   agent run of this document, otherwise the newest); else the run last started in the chat — the
   card shows the short run id, and the confirm exports exactly that run. The only routes the
   assistant calls are `POST`/`GET /api/assistant/messages`, `POST /api/jobs`,
   `GET /api/jobs?document_id=` and `POST /api/exports` — the action vocabulary cannot express
   approving or rejecting a review, an admin write, or a provider change. A refusal (a 403
   included) shows the BFF's `message_key` translated; upstream text never reaches the screen.

In the browser, chat history is React state only: this app never stores or logs it. What leaves
the browser is each message the user sends, and the writes of actions the user confirmed. The API
stores chat messages server-side for up to 7 days, covered by access and erasure requests; the
in-chat notice, the AI disclosure and the privacy notice state this, and that chat replies are
not human-reviewed and come from the organisation's activated provider with no fallback. Each conversation entry is
one logical write for `useWriteKey`: a retry of the same entry keeps its idempotency key, a new
entry rotates it. The conversation id is scoped to the document page and never persisted: moving
to another `/workspace/{documentId}`, or off a document page and back, starts a new conversation
(`rescope` in `chatProtocol.ts`) — fail closed, so the AI's thread never carries one document's
context into another. A divider ("New conversation — different document") marks the change;
earlier messages stay visible but are never sent. An answer still in flight when the page changed
cannot hand its old conversation id to the new scope (`adoptConversation` checks the scope's
epoch).

### The original PDF beside what was extracted

On `/workspace/{documentId}` the extraction is shown, by default, on the **original PDF**:
`components/reader/ExtractedDocument.tsx` holds a two-way switch ("Original PDF" / "Extracted
text"); the text view is the reading view it replaced (`TextPages`, `SelectableBlock` →
`DocumentText`).

- **Bytes.** `OriginalViewer` reads `GET /api/documents/{id}/versions/{version}/original` with
  `fetch()`; the route streams `GET /documents/{id}/versions/{version}/original` (api-v1.yaml
  1.8.0) through without buffering. It serves only a fetch (`Sec-Fetch-Dest: empty`, or no
  header): `document`, `iframe`, `embed`, `object` or any other destination is refused (403)
  before the upstream call, so a crafted PDF cannot be opened top-level on our origin in the
  browser's own PDF viewer. The response is `application/pdf` only (anything else is cancelled,
  415), `Content-Disposition: attachment` with no filename, `Content-Security-Policy: sandbox;
  default-src 'none'`, `nosniff`, `no-store, private`. Errors pass through the existing mapping,
  plus the upstream `details.reason_code` as a top-level `reason_code` when it is one of
  `original_not_pdf`, `original_too_large`, `original_not_available`, `document_restricted`.
- **Fallback.** `originalLoader.ts` reads the body as a stream and cancels it the moment it passes
  60 MB; after every await it checks whether the viewer unmounted, and destroys a pdf.js loading
  task that exists by then. When the original cannot be shown the parent switches to the text
  view with a note per reason — restricted at a data subject's request, too large, not available
  yet, not a PDF — or, for 403, 404 and an unexplained 409 or failure, a generic one (a 409 is not
  assumed to mean "not a PDF"), and disables the original option.
- **pdf.js, locked down.** `pdfjs-dist` **5.4.624** (exact pin, published 2026-02-01; the newest
  release at least two weeks old whose `engines` still admits this repo's Node 22.12 — 5.5 and
  later require Node ≥ 22.13). The legacy build is loaded lazily from an effect
  (`components/reader/pdfDocument.ts`), so no server code and no other page evaluates it. The
  worker is a bundled asset of this app (`new URL("pdfjs-dist/legacy/build/pdf.worker.min.mjs",
  import.meta.url)` → `/_next/static/media/pdf.worker.min.<hash>.mjs`, served as
  `application/javascript` from our own origin), which the existing CSP `worker-src 'self'`
  already admits — **the CSP is unchanged**. `PDF_LOAD_OPTIONS` (`originalOverlay.ts`) passes the
  bytes with `isEvalSupported: false`, `enableXfa: false`, `useWasm: false`, range/stream/auto-fetch
  off and no `cMapUrl`/`standardFontDataUrl`/`wasmUrl`/`iccUrl`, so nothing is fetched on the
  PDF's behalf. PDF JavaScript has nothing to run in: only the core API is used — no `pdf.sandbox`,
  no `web/pdf_viewer`, no annotation or text layer, so no link or form action is live.
- **Pages.** Rendered only near the viewport and released when far away; the backing store is
  `devicePixelRatio`-aware but capped at ≈ 4096² device pixels per canvas; at most 300 pages are
  drawn (the text view has them all). Zoom: fit width, 100 %, ±25 % (50–300 %); previous/next
  page; a sticky toolbar.
- **Blocks.** Each `DocumentTextBlock.bbox` (fractions of the page, 0 = left/top) is validated in
  `overlayRect`: a malformed, inverted or far out-of-range box is dropped, one slightly past an
  edge (≤ 2 %) is clamped. Boxes are native buttons in reading order (`reading_index`), coloured
  **and** border-patterned by kind with a legend (text, heading, table, figure, signature, stamp,
  handwriting, other). Hover or focus shows the extracted text (plain text via `asDisplayText`,
  bidi-isolated in `dga-untrusted-text`) and the confidence; Escape dismisses it. Click or Enter
  selects the block in the same `blockScope` store the text view uses, so "ask about this block"
  works from either view. A page whose blocks have no position says "Positions not available for
  this page". The page itself is a picture and never mirrors; the chrome around it follows the
  interface direction.

### PDF themes in the export form

`ExportRequest.theme` (api-v1.yaml `ExportTheme`: `classique`, `moderne`, `rapport`, `original`,
default `classique`) is picked in `components/review/ExportThemePicker.tsx`: four radio cards in a
fieldset, each with a drawn page preview (tokens only, never document content), a name and one
line. It is shown only while the format is PDF — the review rail's `ExportForm` and the
assistant's export proposal both use it. `exportRequestBody` in `ExportForm.tsx` is the one place
the body is built, and it adds `theme` only for `pdf`. The BFF route forwards `theme` only with
`pdf`, and refuses a value outside the enum with 400 before any upstream call, rather than
silently rendering a look the reader did not choose. PDF is offered in every locale, Arabic
included: the worker renders RTL PDF with embedded fonts since ADR 0022.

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

### How this app uses `ds/`

That package turned out to publish a domain component set and **no primitives** — no Button,
Input, Select or Table. That is the right division (a primitive would be a second opinion about
a native control), so every form and table here is plain semantic HTML carrying the package's
own tokens and `base.css`. `components/ui.ts` re-exports only what is rendered:

| From `ds/` | Used by |
| --- | --- |
| `CitationLink` | `review/Citations` — and it refuses an uncitable provenance, which is the behaviour we want |
| `DiffView` (`DiffBlock`) | `review/SectionDiff` |
| `SectionStatusBadge` | `review/ReportView` — carries the `unsupported` status |
| `ReviewActions` | `review/DecisionForm` — emits a contract-shaped `ReviewDecision` |
| `RunProgress` → `RunProgressTimeline` | `runs/RunProgressPanel` (renamed to avoid the collision) |
| `SensitivityTag` | `workspace/Uploader`, `workspace/DocumentList` |
| `QuarantineBanner` | `workspace/[documentId]` |
| `I18nProvider`, `uiMessageKeys` | `components/UiI18n` |
| `EvidenceCard` | development-only synthetic `/rag-preview`; live RAG Workspace remains P2 |

`SensitivityTag`, `QuarantineBanner` and `SectionStatusBadge` read the `I18nProvider` context,
so they are client components. Two of them are rendered from server components here
(`workspace/DocumentList`, `workspace/[documentId]`), which is only legal because the package
marks them `"use client"` — without the directive React renders them on the server and
`useI18n()` throws. That directive was missing and is now in place.

The package holds **no message catalog**: it resolves its labels from what the consumer
supplies. `components/UiI18n` feeds it the 65 `ui.*` keys it declares, and a test reads
`ds/i18n/keys.ts` and fails if a bundle is missing one.

`components/ui.ts` now re-exports **all eight** components, not just the seven a surface
renders. `EvidenceCard` was built, styled and covered by the contrast and redaction gates while
being impossible to import, so nothing could exercise it and the omission read as an absence
rather than as a deferral. `tests/ds-conventions.test.ts` holds the barrel and `ds/components/
index.ts` in step. The development-only `/rag-preview` route exercises the card with a
contract-typed synthetic fixture; it makes no API, index, embedding or provider request and does
not claim the live P2 RAG Workspace exists. Open `http://localhost:3000/rag-preview` in a local
development server; production returns 404.

Two surfaces are smaller than planned for a contract reason: there is no retention table (no
endpoint publishes durations, and a hardcoded duration would be an unverified claim about how
long data is kept), and per-block accept/reject on the review page's diff is local state only;
decisions are recorded in the Editor, through the patch contract (api-v1.yaml 1.4.0).

Deliberate deviations from the plan above, each for a contract reason:

- **One explicit route per operation, no `[...path]` catch-all.** A catch-all forwards a
  caller-shaped path into the trust boundary. Each handler names its upstream path, validates
  its own segments, and rebuilds its query from an allowlist.
- **No `app/api/ws-ticket/`.** `api-v1.yaml` has no ticket endpoint. Run progress uses
  `GET /runs/{run_id}/events` (SSE), which the contract does define, proxied byte-for-byte.
- **Live `rag/` remains absent.** `/rag-preview` is development-only and renders one synthetic
  contract-typed card without API, index, embedding or provider requests. It is not an indexing
  test; live RAG remains blocked on P0 privacy and storage readiness.
- **`analysis/`, `editor/`, `audit/`, `structured/`, `evaluation/` are absent.** They
  need the findings, patch and evidence schemas that `packages/contracts` has not published yet
  (P1/P2). Building them now would mean hand-writing a payload shape.
- **There is no `admin/providers/[id]/activate/` route; the warning screen is built inline.**
  `POST /v1/providers/{id}/activation` appears in older revisions of this README but not in
  `api-v1.yaml`, and it is not the endpoint the surface needs: activation is
  `PUT /admin/providers/{provider_id}`. A dedicated route would also be a URL you could reach
  without having been shown the warning, so the consent step lives in the panel that submits it
  and the BFF refuses an activation that arrives without the acknowledgement. The AI disclosure
  page still renders the active provider as `non vérifiée`, because nothing reads an activation
  back (handoff W6-3).
- **`analysis/`, `editor/`, `audit/`, `structured/` and `evaluation/` are still absent**, and
  `review/` is a list rather than the full Spec-12 Review surface. See §4 for which of these is
  blocked on a contract and which is simply not started.

## 3. Interfaces & contracts

**Inbound**
- Browser HTTPS via `edge-auth`, with identity headers asserted by the proxy. Exactly four are
  trusted — `Remote-User`, `Remote-Groups`, `Remote-Email-Hash`, `X-Request-Id` — and only from
  `TRUSTED_PROXY_CIDRS`. `middleware.ts` deletes every client-forgeable identity header, and
  every route handler re-reads identity from the request through `lib/session.ts`.
- Same-origin `/api/*` only. `connect-src 'self'` means the browser cannot reach a provider.

**Outbound** (server-side only, `API_INTERNAL_URL`, base path `/api/v1`)

The 14 paths of `../../packages/contracts/openapi/api-v1.yaml`; nothing is invented on top.

A read carries exactly the four edge-auth headers plus `Accept`. A **write** additionally
carries `Idempotency-Key`, which the API requires on `POST /jobs`, `POST /exports` and
`POST /privacy/rights-requests` and refuses the request without. `lib/bff/client.ts` sets it for
every JSON `POST` so a handler cannot forget it; `writeIdempotencyKey` in `lib/bff/headers.ts`
derives it from `user id + route + (surface key | canonical body)`, which makes it stable across
a retry of one write and distinct between two different writes. It is **not** set by
`outboundIdentity`, which also serves every GET. The key never travels in the body: the API
stores a hash of the payload beside the key, so a key inside the body makes two identical
submissions hash differently and turns the safety mechanism into a second job or a 409.

Resource ids are **opaque prefixed strings** (ADR 0019) — `job-<32hex>`, `run-<32hex>`. Every
segment, query id and AG-UI `run_id` is validated for shape and length and nothing is parsed out
of it. A uuid-shaped check used to sit in eleven places and refused every id the API issues.

| BFF route | Upstream |
| --- | --- |
| `GET`/`POST` `/api/documents` | `GET`/`POST` `/documents` |
| `GET /api/documents/{id}` | `GET /documents/{document_id}` |
| `GET /api/documents/{id}/versions` | `GET /documents/{document_id}/versions` |
| `GET /api/documents/{id}/versions/{version}/original` | `GET /documents/{document_id}/versions/{version_id}/original` — fetch only (`Sec-Fetch-Dest` other than `empty` → 403); PDF streamed byte-for-byte, `application/pdf` only (else 415), `attachment` with no filename, `CSP: sandbox; default-src 'none'`, `nosniff`, `no-store, private`; errors through the existing mapping plus an allowlisted `reason_code` |
| `GET`/`POST` `/api/jobs` | `GET`/`POST` `/jobs` |
| `POST /api/assistant/messages` | `POST /assistant/messages` — forwards only `message` (1–2000, non-blank), `conversation_id`, `document_id` (contract `ResourceId`), `locale` (`fr`/`ar`/`en`); a malformed optional field is refused (400) rather than dropped; the key travels as `Idempotency-Key`, never in the body |
| `GET /api/assistant/messages/{id}` | `GET /assistant/messages/{message_id}` — id checked against `ResourceId` first |
| `GET /api/jobs/{id}` | `GET /jobs/{job_id}` |
| `GET /api/runs/{id}` | `GET /runs/{run_id}` |
| `GET /api/runs/{id}/events?last_sequence=N` | `GET /runs/{run_id}/events?last_sequence=N` (SSE pass-through) |
| `POST /api/runs/{id}/review` | `POST /runs/{run_id}/review` |
| `GET /api/reports/{id}` | `GET /reports/{run_id}` |
| `POST /api/exports` | `POST /exports` — called from `components/review/ExportForm` and the floating assistant; refuses `include_citations: false` (400) before any upstream call; forwards `theme` only with `format: pdf` and refuses a theme outside `ExportTheme` (400). The form writes the job id into `?export=` and `ExportArtifact` polls the manifest with back-off while it answers a retryable 409 |
| `GET`/`POST` `/api/privacy/rights-requests` | `GET`/`POST` `/privacy/rights-requests` |
| `GET /api/privacy/rights-requests/{id}` | `GET /privacy/rights-requests/{request_id}` |
| `GET /api/admin/models` | `GET /admin/models` |
| `GET /api/admin/corpora` | `GET /admin/corpora` |
| `PUT`/`DELETE` `/api/admin/corpora/{id}` | `PUT`/`DELETE` `/admin/corpora/{corpus_id}` |
| `PUT`/`DELETE` `/api/admin/providers/{id}` | `PUT`/`DELETE` `/admin/providers/{provider_id}` |
| `GET /api/exports/{id}` | `GET /exports/{export_id}` (artefact, streamed byte-for-byte) |
| `GET /api/exports/{id}/manifest` | `GET /exports/{export_id}/manifest` |
| `GET /api/session` | none — reads forwarded identity, returns affordance flags only |

The four admin rows are the first `PUT`/`DELETE` in this app, and they carry **no**
`Idempotency-Key`: the contract is explicit that the caller names the resource, so the outcome is
the same however many times the request arrives and the API requires no key. They are also not
retried — `idempotent` defaults to `method === "GET"` and neither opts in. Idempotent *in effect*
is not the same as safe to replay: the API appends an audit row naming who changed a corpus's
governance or who confirmed an activation, so a transport retry would write a second line in that
journal for one human decision.

`PUT /api/admin/providers/{id}` forwards a deliberately **narrower** body than `Activation`
declares. `active`, `confirmed_by`, `confirmed_at` and `displayed_text_hash` are the audit trail
of the instruction and the API assigns all four; a browser asserting who confirmed an activation,
or a hash of what it claims to have displayed, would be the record attesting to itself. The
surface's `acknowledged` flag is consumed by the BFF and never forwarded — the API has no field
for it. There is no API-key field anywhere on this path because the contract has none
(`Activation` is `additionalProperties: false`, and the API model is `extra="forbid"`), so the UI
collects no credential and this route could not forward one.

`GET /api/exports/{id}` is the only route that returns **document bytes** to a browser, so its
response headers are its security surface and all three are this app's own rather than the
upstream's. The `Content-Type` is *matched against* a four-entry allowlist keyed by the contract's
`format` enum and an unrecognised value fails closed with a 415 and the body cancelled — echoing
an upstream `Content-Type` is how a stored CSV becomes stored XSS by arriving as `text/html`. The
filename is a constant per media type, the same rule the upload handler follows in the other
direction. `Content-Disposition: attachment` plus `X-Content-Type-Options: nosniff` means the
artefact is handed to the operating system and never rendered in the app's origin. The body is
streamed through `openArtifact` and never buffered, so the web process is not a place document
content rests. Four mutations of those rules each fail `tests/export-artifact.test.ts`.

`/readyz` is not proxied: readiness is the API plane's own probe, not a browser-reachable fact.
`GET /healthz` is a static route handler — it calls nothing, reads no session and returns no
identifier, because the container healthcheck must not become a way to learn about a tenant.

**Events** (AG-UI, consumed by `use-run-stream` through the SSE proxy)
- `run_accepted`, `plan_validated`, `step_started`, `step_progress`, `step_finished`,
  `step_failed`, `approval_required`, `run_completed`, `run_cancelled` — the vocabulary of
  `schemas/agui-event.json`. `lib/agui.ts` validates every frame and drops any field outside
  its contract pattern. Reconnects carry the last applied `sequence` through the BFF, and the API
  replays from that cursor. A sequence gap is still disclosed if the journal cannot supply every
  missed frame.

## 4. Implementation plan

> **Audit note (2026-12-03).** Every tick below was re-verified against the files and against a
> live run; the citations are the evidence.
>
> **Implementation pass, same day.** Four things that made the surface non-functional against
> the real API were fixed and are now proven against a production build: every BFF write was
> being refused for a missing `Idempotency-Key`; eleven uuid-shaped id checks refused every
> `job-`/`run-` id the API mints, including the one in `lib/agui.ts` that discarded *every* AG-UI
> frame and the one on the review page itself; `POST /api/exports` had no caller; and
> `tests/boundaries.test.ts:43` was red. The suite was **293 passing, 0 failing** at that point,
> and `next build` had been run for the first time.
>
> **Admin & Integrations and Review Queue pass, same day.** Two of the seven missing Spec-12
> surfaces are built, over four new BFF routes; the other five are untouched and are listed as
> such below, plus the export download finished. Suite now **326 passing, 0 failing**. Two
> defects were found and fixed on the way,
> neither introduced by this pass: the AG-UI enum left `api-v1.yaml` for a `$ref` and took the
> drift gate with it, and `lib/agui.ts` was silently discarding any frame whose
> `correlation_id` exceeded 64 characters — the contract allows 128.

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
- [x] Admin & Integrations surface plus the provider-activation warning screen.
      `app/(app)/admin/page.tsx` with `components/admin/{CorpusPanel,ModelRegistry,ProviderPanel}`
      over four new BFF routes. **The earlier "blocked" note was wrong about which endpoint this
      needs:** it waited on `POST /v1/providers/{id}/activation`, which indeed does not exist —
      but the contract publishes `PUT`/`DELETE /admin/providers/{provider_id}`,
      `GET /admin/models` and `GET`/`PUT`/`DELETE /admin/corpora`, and `services/api` implements
      all of them (`app/llm/router.py`, `app/documents/corpora.py`). The surface was buildable the
      whole time.

      The corpus panel is the part that matters most: an unmapped corpus makes
      `resolve_document_type` raise `corpus_blocked`, so **every upload is refused until a mapping
      exists**, and `PUT /admin/corpora/{corpus_id}` is what lifts it. The panel names the corpus
      uploads actually use (`defaultCorpusId()`, a server decision) so the operator can see which
      row has to exist, and it says plainly that "configured" and "permitted" are two facts — a
      mapped corpus still accepts nothing until a legal basis is registered, active, and covers
      the purpose. The empty state states that consequence instead of reading as "nothing here".

      The activation screen carries the consent step: the three custody modes and no fourth, no
      automatic fallback, the warning naming what leaves and where it goes and for how long, and
      an acknowledgement that must be ticked before submit enables. Both authorisation flags
      (`dpa_on_file`, `external_sensitive_authorised`) default to false and are only raised by an
      explicit act — unknown sensitivity is treated as Sensitive, so the safe default is that
      Sensitive content does not leave.

      Three things it does **not** claim, each for a contract reason (all three raised in
      `scratchpad/handoff.md` as W6-1 and W6-3):
      *no provider list exists*, so the providers offered are the distinct `provider_id` values in
      the model registry and a provider with no registered model is unreachable; *no endpoint reads
      an activation back*, so the state renders as "activation state not readable" rather than
      guessed, and `/ai-disclosure` still says `non vérifiée`; and `Activation.tenant_id` is
      `required` in a body the caller must not fill, so a documented constant is sent and a
      client-supplied value is discarded.
- [x] i18n scaffolding: `fr` and `ar` catalogs, `dir` on `<html>`, logical CSS only.
      `lib/i18n/config.ts` (negotiation + `dir`), `messages/fr.json` / `messages/ar.json`;
      `tests/i18n.test.ts` (15 passing: negotiation, RTL, per-block bilingual direction, fr/ar key
      parity, every `ui.*` key the design system declares). Proven end to end in a browser:
      `e2e/shell.spec.ts:46` gives `lang="fr" dir="ltr"` by default and `:52` gives
      `lang="ar" dir="rtl"` from `Accept-Language`, both passing. Logical-property-only is gated
      upstream by `tests/ds-conventions.test.ts`.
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
      Reconnects resume from the last applied sequence through the authenticated BFF, and changing
      runs resets the cursor so one run cannot skip another run's events. Worker failure state is
      rendered from AG-UI where present and re-read from the API when a failure arrives via journal
      replay, whose stored shape intentionally omits the live-only state field.
- [x] Run-progress timeline bound to AG-UI step states. *Cancel is not built* — the contract's
      `cancel` is a client command on the WebSocket, and there is no REST cancel path.
- [x] Editor: block diff viewer, per-section accept/reject, report version restore.
      `components/editor/PatchWorkbench.tsx` saves decisions (`POST /reports/{run_id}/patch`) and
      restores versions (`/restore`); the diff against `?baseline=` reuses `SectionDiff`.
      Rationale is a catalogue `reason_key`; the free-text `note` is not offered in the UI yet.
- [ ] Audit Center: findings with severity, evidence drawer and resolution state.
      Nothing built: no `app/(app)/audit/` route and no `components/audit/`. The schema exists
      (`packages/contracts/schemas/finding.json`) but no endpoint in `openapi/api-v1.yaml` returns
      findings, and `ds/` has no `FindingBadge`, so there is neither a source nor a
      renderer for severity yet.
- [x] Citations clickable down to page and block — `@docagent/ui`'s `CitationLink` (not
      `CitationChip`, which does not exist) wired at `components/review/Citations.tsx:40` to
      `hooks/use-citation-target.ts:27`, which resolves
      `block-${page_number}-${block_id}`. The refusal path is enforced upstream:
      `ds/components/CitationLink/CitationLink.tsx` gates on `isCitable`, tested
      at `tests/ds-redact.test.ts`. Scroll-into-view honours
      `hooks/use-reduced-motion.ts`. The standalone Analysis Center is not built.
- [~] Review Queue: the list is built, assignment and the approval log are not — because no
      endpoint backs either. `app/(app)/review/page.tsx` with `components/review/QueueTable.tsx`.

      There is still no queue endpoint, so the list is assembled from what the contract does
      publish: `GET /jobs` (which takes no filter), narrowed to `kind: "agent"` jobs carrying a
      `run_id`, then `GET /runs/{run_id}` per job to find `awaiting_review`. That is N+1 by
      construction, so it is **bounded at 20 run reads** and the surface discloses when it
      truncated rather than presenting a partial list as the whole queue. Job state and run state
      are two columns, not one: a *succeeded* job whose run is still *awaiting_review* is exactly
      the row a reviewer wants, and collapsing them would hide it. A run whose state could not be
      read renders as "not readable" and keeps its row — a run you cannot see is worse than one
      you cannot classify.

      **Assignment and the journal are stated as absent, not stubbed.** Nothing assigns a run to a
      named reviewer, and although the API records every decision, nothing reads one back. A
      control that appeared to assign without recording it would be worse than its absence, so the
      page says so in both cases. A queue endpoint is requested in `scratchpad/handoff.md`.
- [x] Export, end to end: request, manifest, download. `components/review/ExportForm.tsx` plus
      `components/review/ExportArtifact.tsx` over `GET /api/exports/{id}` and
      `.../manifest`.

      **The earlier entry said "`api-v1.yaml` publishes no download path", and that is no longer
      true** — the contract now has `GET /exports/{export_id}` and
      `GET /exports/{export_id}/manifest`, so the journey that previously stopped at "queued"
      finishes. The form keeps what it had (format, citations opt-out defaulting on with the help
      text naming what turning it off costs, the reader's own locale, `can.export` as an
      affordance only) and now keeps the queued job's id, because the contract defines
      `export_id` as the id of the job `POST /exports` returned. It used to discard the response
      body, which is why the surface could start a render and then never name it again.

      The **manifest is fetched before the download link appears**, and that order is the point:
      the manifest is what makes the file checkable — the exact document versions the export
      rests on, and the hash of the stored bytes — so a download offered without one would be a
      file nobody could verify. `unsupported_section_ids` is rendered *first*, as a gap, because
      the schema keeps those "disclosed, never dropped from the manifest to make an export look
      clean" and a surface that buried them would undo that. `include_citations: false` is spelled
      out as what it costs rather than as a bare "No".

      Four manifest fields are deliberately **not** rendered: `artifact_ref` (an object-storage
      key — the schema is explicit that it is never a URL, because "a URL stored in a manifest is
      a credential stored in a manifest"), `download.reference` (a grant, and a grant on a screen
      is a grant in a screenshot), `tenant_id` (never given to the browser), and
      `review.reviewer_id` (a pseudonymous id; the decision and its date are what a reader needs,
      and who specifically is an audit question answered in the journal). The download affordance
      is gated on a reference that is present, not revoked and not expired, and an unparseable
      expiry fails closed — an unbounded link is the thing the schema forbids.

      **Honest limit:** no sink writes artefacts yet. `artifact_store` is registered provisional
      and empty upstream, so in practice the manifest answers 404 and the panel says "not written
      yet". That is the correct render, not a placeholder: 404 is "not written yet" and 409 is
      "still rendering", and neither is shown as an error. When the object-store sink lands this
      surface works with no change here — and that sink owes a retention and an erasure row in the
      same change, which is the upstream note this depends on and does not resolve.

      Nothing polls. A worker writes on its own schedule, and an interval here would be this
      surface pretending to supervise work it does not own.

### P2
- [ ] RAG Workspace: answer, evidence list with page/block refs, relevance and the explicit
      "preuve insuffisante" state; tenant-scoped feedback only.
      No live query surface is built. `/rag-preview` only exercises the card with synthetic data.
      Blocked on contracts: `packages/contracts` has `schemas/evidence-pack.json`
      but no retrieval schema and no `/v1` query endpoint, so the answer payload has no shape.
      `ds/`'s `EvidenceCard` is built and now reachable through `components/ui.ts`;
      `InsufficientEvidenceState` does not exist.
      P0 is not measurably done either, so this should not start.
- [ ] Evaluation Dashboard panels for OCR quality, retrieval metrics, faithfulness, cost.
      Nothing built, and no metric endpoint exists in `openapi/api-v1.yaml`. **Not started**, and
      worth saying what it would have to show if it were: the repository holds exactly one
      measured baseline — `intent_accuracy = 0.9333`, n=45, pinned to a commit and a config hash —
      and sixteen files that read `unmeasured`. A dashboard here must render `unmeasured` as
      `unmeasured`. Sixteen panels showing a plausible number would be worse than no dashboard,
      because a fabricated metric is indistinguishable from a measured one once it is on a screen.

### The five surfaces still missing, stated plainly

Of the seven Spec-12 surfaces that were absent, two are now built (Admin & Integrations; the
Review Queue list — see P0 and P1 above). The other five were **not started** in this pass, and
each is a different kind of not-started:

| Surface | Why not |
| --- | --- |
| **Analysis Center** | No endpoint returns entities, dates or amounts, and no document Q&A endpoint exists. `components/reader/Assistant.tsx` is the partial surrogate and stays that way. |
| **Editor** (per-section accept/reject, report version restore) | Built: `editor/[documentId]` reads `GET /reports/{run_id}/versions` and the head version, and `components/editor/PatchWorkbench.tsx` saves decisions through the BFF routes `app/api/reports/[runId]/patch` and `/restore` (api-v1.yaml 1.4.0). A save appends a version; a stale base is a 409 shown as "the report moved on". The decision vocabulary has no text field. The review page's own diff marks stay local and say so. |
| **Audit Center** | Built: `audit/[runId]` reads `GET /runs/{run_id}/findings` (`FindingPage { items, counts }`, declared in api-v1.yaml 1.4.0, served by `services/api/app/jobs/findings.py`). Items are still shape-checked before rendering. Findings only appear once agent runs persist their outputs. |
| **Structured Data** | No template, field-extraction or JSON-schema endpoint. The whole surface would be hand-written payload shapes. |
| **Evaluation Dashboard** | No metric endpoint; see P2 above for the honesty constraint that matters more than the absence. |

The Editor and the Audit Center are now built against declared contracts; the remaining rows
are blocked on a contract, not on effort.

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
- **Every write carries an idempotency key, and the key is never random per attempt.** A key
  minted inside a submit handler makes a double-clicked approve two approvals. Surfaces mint one
  per *pending submission* (`hooks/use-write-key.ts`) and rotate it only after the write has
  succeeded; the BFF derives the outbound header from it and scopes it to the caller.
- **A resource id is opaque.** Validate its shape and length, interpolate it, and parse nothing
  out of it — not a version, not a type, not a tenant (ADR 0019).
- Arabic is a first-class locale: RTL layout via logical properties, no mirrored icon glyphs
  that change meaning, and bilingual documents keep per-block direction.

## 6. Definition of Done

- [x] BFF route contract documented and versioned against `packages/contracts/` — the table in
      section 3. Payload types come from `@docagent/contracts` through the single re-export in
      `lib/contracts.ts`; no shape is declared in this app.
- [x] Unit and security tests: **326 passing, 0 failing** via `bun test tests/` (bun 1.4.2), and
      every file type-checks under `tsc`. The gate that had been red is green on its own merits,
      not by relaxation — see the two entries below.

      > **`process.env` is read in `lib/env.ts` and nowhere else.** Fixed as two separate
      > things, because it was two separate things. `middleware.ts` was a *genuine* finding: it
      > read `NODE_ENV` twice to relax the CSP for Fast Refresh, and it now asks
      > `lib/env.ts: allowDevCspRelaxation()` instead, so the single-read-point invariant
      > actually holds. That helper is deliberately not `!isProduction()` — `isProduction()`
      > prefers `APP_ENV`, so `APP_ENV=development` with `NODE_ENV=production` would have
      > relaxed the CSP of a production build; it fails closed on a production signal from
      > either variable. `playwright.config.ts` and `e2e/authenticated.spec.ts` were a glob
      > defect: neither is reachable by any build, and `sources()` now excludes `node_modules/`,
      > `tests/`, `e2e/` and `playwright.config.ts`. That exclusion is a **deny** list, not an
      > allow list, so a new application directory is audited by default; `next.config.ts`
      > stays in, because it shapes the bundle. A companion test pins the scan to still cover
      > `middleware.ts`, `next.config.ts`, `lib/env.ts`, `lib/session.ts` and the five source
      > roots, so the deny list cannot be widened into the blanket exemption it was tempting to
      > write. The assertion itself is unchanged.

      `package.json`'s `"test"` is now `bun test tests/`. Unscoped, bun also loads
      `e2e/*.spec.ts` and Playwright rejects `test.describe()` / `test.skip()` called outside
      its own runner — 2 collection errors that are a runner artefact, not a failure, and that
      trained people to read a red suite as normal. `"test:e2e": "playwright test"` is the other
      half.

      Thirteen unit files:

      | File | n | What it pins down |
      | --- | --- | --- |
      | `session` | 20 | Forged `Remote-User` from an untrusted peer is **refused**, not ignored; only the rightmost XFF hop counts; empty/missing `TRUSTED_PROXY_CIDRS` trusts nothing; unknown groups dropped; `platform_admin` gets no content affordance *and no configuration affordance*; an `editor` can upload but cannot decide which legal basis governs the corpus it uploads into; the viewer sent to the browser carries no user id and no email hash |
      | `export-artifact` | 8 | The only route that returns document bytes: the `Content-Type` is this app's allowlist and never the upstream's (`text/html`, `image/svg+xml`, `application/xhtml+xml`, `text/plain` and a missing type all fail closed with 415 **and the body cancelled**, so a refused download does not hold the upstream connection open); a `charset` parameter still matches the right essence; each format gets its own constant filename; `attachment`, `nosniff` and `no-store` are present; a malformed `export_id` makes no upstream call; a traversal never leaves in an upstream path; an upstream body never reaches the caller. Four mutations — echoing the upstream type, dropping `nosniff`, deriving the filename from the media type, and forgetting to cancel — each failed the suite |
      | `admin-routes` | 23 | The four admin handlers driven end to end against a stubbed upstream: the body is rebuilt from an allowlist so an unpublished field cannot ride along; the four audit-trail fields (`active`, `confirmed_by`, `confirmed_at`, `displayed_text_hash`) are **never** forwarded even when the client sends them, and neither is the `acknowledged` flag; a client-chosen `tenant_id`, `provider_id` or `corpus_id` is discarded in favour of the path; an activation with no acknowledgement is refused **before any upstream call**; a non-HTTPS or credential-bearing endpoint never reaches the SSRF gate; a corpus id outside the API's own alphabet (including `dot.separated`, which the looser `isId` would pass) is refused; `PUT`/`DELETE` carry no `Idempotency-Key` and are never retried; an upstream `message`/`detail` cannot reach the caller. Five mutations were injected — dropping the acknowledgement gate, allowing `http://`, forwarding the audit fields, spreading the caller's body, and widening the corpus-id check — and each failed the suite |
      | `boundaries` | 22 | Static audit: no `process.env` outside `lib/env.ts`, no `NEXT_PUBLIC_*`, no client component imports a server-only module, no `console.*`, no HTML-injection vector, every browser target is same-origin `/api/*`, the unsupported gap never renders a body, `/healthz` touches nothing — plus a guard that the scan still covers every file that can reach a runtime or a bundle |
      | `bff-client` | 20 | Outbound headers are exactly the four edge-auth ones; URL is always `API_INTERNAL_URL/api/v1`; traversal and non-http schemes refused before any request; redirects never followed; 5xx retried and 4xx not; **a review decision is never retried**; an HTML/stack error body cannot reach the caller |
      | `bff-writes` | 17 | A `run-`/`job-` prefixed id is accepted and reaches the upstream URL unchanged; a malformed one is refused; `..` passes the shape check and is still stopped by `upstreamUrl`; an AG-UI frame with a prefixed `run_id` decodes; `Idempotency-Key` is on every JSON write and on no read; the key survives the client's own retry, is equal for one logical write regardless of body key order, differs between two writes, is not derived from the session alone, cannot collide across two users, and leaks nothing readable from the body; a multipart upload gets no constant key |
      | `contracts-drift` | 20 | Every runtime enum is matched against `enum: [...]` in `openapi/api-v1.yaml` — now including `PROVIDER_MODE_VALUES`, so the activation form cannot offer a mode the API would refuse. `ERROR_CODE_VALUES` is matched against `schemas/common/error.json`, and `AGUI_EVENT_VALUES` against `schemas/agui-event.json` (see the note below: it moved out of the OpenAPI document mid-wave) |
      | `agui` | 17 | Frame validation, replay idempotence, gap disclosure, that the view model is an allowlist of non-content fields, and that `correlation_id` is accepted to the **full length the event schema allows** — the bound is read off the schema file rather than hardcoded, because the defect it pins was a narrower local copy of a contract rule |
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
- [~] Core Web Vitals and bundle budget recorded as acceptance evidence. `next build` has now
      been **run and observed**: 29 routes, `output: "standalone"` produced `.next/standalone/`,
      105 kB shared First Load JS, middleware 32.5 kB, and the heaviest surface is
      `/review/[runId]` at 6.18 kB / 146 kB first load. The two new surfaces cost little:
      `/admin` is 4.06 kB / 138 kB, and `/review` is 178 B / 109 kB because the queue ships no
      client JavaScript at all. That is a *measurement*, not yet a budget: no threshold is
      declared and nothing fails CI on a regression. Core Web Vitals still need a real client.
- [ ] Axe/keyboard audit green on all 10 surfaces, in `fr` and `ar`. A browser is no longer the
      blocker (Playwright Chromium is installed and 17 e2e tests ran in it); what is missing is
      `@axe-core/playwright` as a devDependency and the audit specs. Only 7 of the 10 surfaces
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

**Executed** (2026-12-08, original PDF viewer against contract 1.8.0)

- `bun run test` from the repo root — exit 0; `@docagent/web` **547 pass, 0 fail**, 27 files
  (`tests/original-viewer.test.ts` is new: 29 tests, after the security/privacy review fixes).
- `bash scripts/lint.sh --js-only` — exit 0. `bash scripts/typecheck.sh --ts-only` — exit 0.
- `bun x next build` in `apps/web` — exit 0; the worker is emitted as
  `.next/static/media/pdf.worker.min.<hash>.mjs` and, served by `next start`, answers
  `Content-Type: application/javascript`.
- Not verified: no live `/original` backend was called and no PDF was rendered in a browser;
  pdf.js rendering is not exercised by the tests.

**Executed** (2026-12-08, conversational assistant against contract 1.7.0)

- `bun run test` from the repo root — exit 0; `@docagent/web` **518 pass, 0 fail**, 26 files
  (`tests/assistant-chat.test.ts` is new; `tests/agent-dot.test.ts` lost the tests of the removed
  forced-choice and typed-question-as-run paths).
- `bash scripts/lint.sh --js-only` — exit 0. `bash scripts/typecheck.sh --ts-only` — exit 0.
- Not verified: no call was made to a live `/assistant/messages` backend; the chat is coded and
  tested against the contract only, with stubbed upstream answers.

**Executed** (2026-12-08, floating assistant and PDF theme picker)

- `bun run test` from the repo root — exit 0; `@docagent/web` **485 pass, 0 fail**, 25 files
  (449 before this change; the 36 new tests are `tests/agent-dot.test.ts`,
  `tests/export-theme.test.ts` and one drift case for `EXPORT_THEME_VALUES`).
- `bash scripts/lint.sh --js-only` — exit 0, no ESLint warnings or errors.
- `bash scripts/typecheck.sh --ts-only` — exit 0, no type error for `apps/web/tsconfig.json`.
- `bun x next build` in `apps/web` — exit 0.
- `scripts/lint.sh --package apps/web` and `scripts/typecheck.sh --package apps/web` exit 2 with
  "no services/apps/web/pyproject.toml": `--package` names a Python package under `services/`, so
  it cannot select this app. That was already the case before this change.
- Not verified: the assistant and the theme cards have not been looked at in a browser against a
  live API.

**Executed** (2026-12-03 implementation pass; every line below was run and its result read)

- `bun test tests/` — **326 pass, 0 fail**, 15 files, 808 assertions. Baseline at the start of the
  Admin/Review pass was 293 pass / 0 fail, and it did not stay that way on its own: see the
  `AguiEvent` note below.
- `bun run lint` (`next lint`) — **no ESLint warnings or errors**.
- `tsc -p apps/web/tsconfig.json --noEmit` — **0 errors**.
- `bun run build` — **succeeded**. 29 routes, `output: "standalone"`. `/admin` is 4.06 kB /
  138 kB first load; `/review` is 178 B / 109 kB, i.e. no client JavaScript at all, because the
  queue is a server component and only the admin panels need state.

> **The suite went red from a change outside this app, and the fix followed the `$ref` rather
> than deleting the assertion.** `tests/contracts-drift.test.ts` scans `api-v1.yaml` for
> `enum: [...]` literals; mid-wave the inlined `AguiEvent` schema was replaced with
> `$ref: "../schemas/agui-event.json#/$defs/serverEvent"`, so the nine-value event enum left the
> document and `AGUI_EVENT_VALUES` matched nothing. The tuple moved out of the fingerprint table
> into a dedicated **exact-equality** assertion against `schemas/agui-event.json`, which is
> stricter than what it replaced — a tenth event now fails here instead of silently matching a
> same-shaped enum elsewhere. Dropping the case would have left `lib/agui.ts`'s frame validation,
> which decides what reaches the run timeline, unguarded.

> **A live defect in `lib/agui.ts` was found while checking that same change.** Its local
> `correlation_id` pattern was `^[A-Za-z0-9_.:-]{8,64}$`; the schema says
> `^[A-Za-z0-9._-]{8,128}$`. Too narrow on length and too wide on alphabet, so a contract-legal
> id of 65-128 characters made `decodeAguiFrame` return `null`, the frame was discarded, and the
> run timeline stayed empty with nothing logged anywhere — the same failure as the uuid check that
> preceded it, one field over. Fixed, and the regression test reads the bound **off the schema
> file** so a narrower local copy fails loudly next time.
- **The production CSP branch is no longer unobserved.** With `NODE_ENV=production`, a real
  `next start` returns `script-src 'self' 'nonce-<32 hex>' 'strict-dynamic'` with **no**
  `'unsafe-eval'`, and `connect-src 'self'` with **no** `ws:`/`wss:` — the first time the
  shipped header has been read rather than inferred from source, and the evidence that routing
  `NODE_ENV` through `lib/env.ts` did not change behaviour.
- **The write path was exercised end to end** against the production build with a
  header-recording stand-in on `API_INTERNAL_URL`. `POST /api/exports` with
  `run-a1b2…` returned 202 where it previously returned 400; the same logical write twice sent
  the *identical* `Idempotency-Key`, a different format sent a different one, a malformed run id
  returned `validation_failed` and produced **no** upstream request at all, and the forwarded
  body carried no `idempotency_key` — which is what keeps the API's payload hash stable across a
  retry. `POST /api/jobs` and `POST /api/privacy/rights-requests` behaved the same way.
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
`@types/bun` is not a dependency of this app (`toBeUndefined` was added for `admin-routes`, whose
point is that a field the BFF declines to forward is *absent* from the outbound body — a
different assertion from it being present and null). The tests therefore stay **inside** the project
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
off disk and fails if a tuple drifts. `ds/contracts.ts` uses the same
`@docagent/contracts/api-v1` subpath, so the two consumers agree and the earlier mismatch is gone.

**Now verified** (dev server, real browser): React rendering — pages mount and the `(app)` and
`(public)` surfaces return content — and the CSP nonce path, since `e2e/shell.spec.ts:32` matches a
per-response `'nonce-[a-f0-9]{32}'` on `/workspace`. Components are still not exercised in
isolation.

**Still unverified:** any axe or keyboard audit, and the container image. The BFF has been
exercised against a stand-in upstream, not against the real FastAPI service, so the contract is
proven at the wire-shape level and not yet against live `services/api` behaviour. [NEEDS-HOST]

**Package manager: bun, and only bun.** The root declares `"packageManager": "bun@1.4.2"` and
the tree ships a single root `bun.lock`; there is no `pnpm-lock.yaml`, no
`pnpm-workspace.yaml` and no per-app lockfile, and `infra/docker/web.Dockerfile` installs with
`bun install --frozen-lockfile`. An earlier revision of this file claimed a `pnpm-lock.yaml`
existed — it never did.

**Tailwind is pinned to an exact `4.3.3`, not a caret.** `@tailwindcss/node@4.3.4` moved
`magic-string` from `^0.30.21` to `^1.1.0`, and the whole `magic-string` 1.x line is ESM-only
(`"type": "module"`, one `./dist/index.mjs` export, no `require` condition), so a CJS
`require()` of it fails with `ERR_REQUIRE_ESM` during `next build` in the image. Pinning
`magic-string` cannot fix it — every 1.x is ESM — so the pin has to be on Tailwind. Both
`@tailwindcss/postcss` and `tailwindcss` carry the exact version together, because
`@tailwindcss/postcss@4.3.3` depends on `tailwindcss@4.3.3` exactly and a caret on the
top-level entry would install a second, skewed copy for the `@import "tailwindcss"` in
`app/globals.css`. The pin costs nothing: a from-scratch build on 4.3.3 emits CSS
byte-for-byte identical to 4.3.5 apart from the version string in the banner comment (30 640
bytes both ways), and every route's bundle size is unchanged. Do not re-widen this to `^`
without checking `@tailwindcss/node`'s `magic-string` range first.

**Fixed in this pass:** `lib/contracts.ts` no longer claims
`packages/contracts/generated/ts/` "is still empty — the generators are not installed". It was
false; the generated files are present and `tsc` resolves every one of them.

## 7. Related

- [`../edge-auth/`](../edge-auth/README.md) — TLS, forward-auth, identity headers.
- [`../../services/api/`](../../services/api/README.md) — API & Policy, Realtime Gateway, Privacy.
- [`../../packages/contracts/`](../../packages/contracts/README.md) — REST and AG-UI schemas.
- `ds/` (in this app) — tokens, diff viewer, citation link, evidence card, badges. It used to be
  `packages/ui`, which no longer exists.
- [`../../docs/adr/0019-opaque-prefixed-resource-ids.md`](../../docs/adr/0019-opaque-prefixed-resource-ids.md)
  — why job/run/rights-request ids are opaque prefixed strings rather than uuids.
- [`../../docs/contracts/`](../../docs/contracts/) — versioned endpoint and event documentation.
- Spec sections: 02 (responsibility split), 02A (service catalogue), 04 (provider activation
  rules), 08 (security), 08A (GDPR, notice, cookies), 12 (surfaces and REST/SSE contracts).
