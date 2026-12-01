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
└── Dockerfile                          # non-root, read-only rootfs, no build secrets
```

## 3. Interfaces & contracts

**Inbound**
- Browser HTTPS via `edge-auth`, with identity headers asserted by the proxy.
- WebSocket upgrade for `/ws/runs/{run_id}` proxied to the Realtime Gateway.

**Outbound** (server-side only, `DOCAGENT_API_BASE_URL`)
- `POST /v1/uploads` → `{ document_id, object_ref, validation_report }`.
- `POST /v1/documents/{id}/runs` → `{ run_id, job_status, execution_plan }`.
- `GET /v1/documents/{id}/findings` → findings with `severity`, `evidence`, `diff`, `status`.
- `POST /v1/runs/{run_id}/decisions` → audited accept/reject, new version reference.
- `POST /v1/exports` → artifact ref plus a short-lived, user-bound, revocable link.
- `POST /v1/privacy/requests` → rights request id, deadline, per-storage status.
- `POST /v1/providers/{id}/activation` → records provider, author, timestamp and the exact
  warning text displayed, as the tenant's documented instruction.

**Events** (AG-UI over WebSocket, consumed by `use-run-stream`)
- `run.started`, `step.state`, `progress`, `evidence.ready`, `patch.proposed`,
  `approval.required`, `run.error`, `run.completed`. Payload keys always include
  `tenant_id`, `run_id`, `correlation_id`; never document text beyond what the surface
  already has authorisation to render.

## 4. Implementation plan

### P0
- [ ] App shell with `(public)` and `(app)` route groups and the proxy-identity session read.
- [ ] `lib/bff/client.ts` marked server-only; a lint rule fails the build if it is imported
      from a client component.
- [ ] Workspace surface: upload with mandatory sensitivity step, library, preview, versions.
- [ ] Privacy Center surface: notice, my data, export, rectification, erasure, retention table.
- [ ] Admin & Integrations shell plus the provider-activation warning screen: provider,
      endpoint, region, retention duration, training use and terms link, each unknown field
      rendered as "non vérifiée", and the pre-activation warning "Le contenu des documents
      sera envoyé à ce fournisseur. Vérifiez votre contrat et vos obligations."
- [ ] i18n scaffolding: `fr` and `ar` catalogs, `dir` on `<html>`, logical CSS only.
- [ ] Accessibility baseline: keyboard reachability, visible focus, landmarks, skip link.
- [ ] CSP with no third-party origin; no cookie beyond the session cookie.

### P1
- [ ] `use-run-stream` with heartbeat, backoff reconnect and gap replay from the API journal.
- [ ] Run-progress timeline bound to AG-UI step states, including cancel.
- [ ] Editor: block diff viewer, per-block accept/reject, rationale, version restore.
- [ ] Audit Center: findings with severity, evidence drawer and resolution state.
- [ ] Analysis Center with citations clickable down to page and block.
- [ ] Review Queue: assignment, decision dialog, audited approval log.

### P2
- [ ] RAG Workspace: answer, evidence list with page/block refs, relevance and the explicit
      "preuve insuffisante" state; tenant-scoped feedback only.
- [ ] Evaluation Dashboard panels for OCR quality, retrieval metrics, faithfulness, cost.

### P3
- [ ] RTL and bilingual-document visual regression suite.
- [ ] Performance budget enforcement (bundle size, hydration cost) in CI.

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

- [ ] BFF route contract documented and versioned against `packages/contracts/`.
- [ ] Unit (hooks, formatters), integration (BFF ↔ API), security (secret leakage, header
      injection, sanitization, CSP) and edge-case tests (empty, error, offline, RTL).
- [ ] Logs carry `correlation_id` and `run_id`, with no personal data; automated test injects
      fictitious personal data and fails if it surfaces in logs.
- [ ] Request timeout, bounded retry, payload size cap and WS reconnect limits defined.
- [ ] Core Web Vitals and bundle budget recorded as acceptance evidence.
- [ ] Axe/keyboard audit green on all 10 surfaces, in `fr` and `ar`.
- [ ] Operator doc and rollback procedure in `docs/runbooks/`.
- [ ] Retention/erasure tables updated (session state only; no document content cached).

## 7. Related

- [`../edge-auth/`](../edge-auth/README.md) — TLS, forward-auth, identity headers.
- [`../../services/api/`](../../services/api/README.md) — API & Policy, Realtime Gateway, Privacy.
- [`../../packages/contracts/`](../../packages/contracts/README.md) — REST and AG-UI schemas.
- [`../../packages/ui/`](../../packages/ui/README.md) — tokens, diff viewer, citation chip, badges.
- [`../../docs/contracts/`](../../docs/contracts/) — versioned endpoint and event documentation.
- Spec sections: 02 (responsibility split), 02A (service catalogue), 04 (provider activation
  rules), 08 (security), 08A (GDPR, notice, cookies), 12 (surfaces and REST/SSE contracts).
