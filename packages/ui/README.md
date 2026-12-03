# ui — DocAgent shared design system (tokens and components)

> Deployment unit: n-a
> Spec sections: 02A, 03, 04, 08A, 12
> Phase: P0 tokens + evidence/review set **built** · P0 primitives pending · P2 (RAG and evaluation views)

## 1. Responsibility

`ui` is the single visual vocabulary of DocAgent. The 10 surfaces of spec 12 are different
screens over the same material — documents, evidence, findings, runs, decisions — so the
elements that carry that material must look and behave identically everywhere. This package
owns the design tokens and the components that express the product's domain; it owns no data,
no fetching and no routing.

The visual identity is fixed by spec 02A: off-white background, white surfaces, midnight-blue
typography, vivid blue and pale blue inspired by the Quicky Prime identity, with a
violet/blue accent taken from the DocAgent logo. Light is the primary theme. The palette is
calm on purpose: colour is reserved for severity, status and evidence, so a red badge means
something.

**Owns**
- Design tokens: colour, typography, spacing, radius, elevation, motion — as CSS custom
  properties plus typed exports.
- Interaction primitives (button, input, select, dialog, popover, tabs, table, toast).
- The domain component inventory listed in section 2.
- Reduced-motion behaviour, print styles, and the contrast/accessibility contract.
- Direction-aware styling so Arabic RTL works without a parallel stylesheet.

**Does not own**
- Payload shapes and enum values — `../contracts/`.
- Data fetching, session, routing, surface composition — `../../apps/web/`.
- Business rules behind a badge or a warning (what counts as critical, what must be
  reviewed) — `../../services/api/` and `../../services/worker-agent/`.

## 2. Structure

Built (`src/`), light **and** dark themes, every pair contrast-verified:

```
packages/ui/
├─ package.json                  # @docagent/ui, exports map, react as a peer
├─ tsconfig.json
└─ src/
   ├─ index.ts                    # public surface
   ├─ contracts.ts                # the ONLY import point for contract types
   ├─ tokens/
   │  ├─ tokens.css               # :root light + [data-theme="dark"]; the only hex in the package
   │  ├─ palette.ts               # typed mirror of those hexes, for the contrast gate
   │  ├─ color.ts                 # semantic var() references
   │  └─ scale.ts                 # type, space, radius, elevation, motion, layers
   ├─ components/
   │  ├─ EvidenceCard/            # cited passage: document ref, version, page, block, hash
   │  ├─ CitationLink/            # <button>, emits a locator; never an <a href>
   │  ├─ DiffView/                # per-block before/after, accept/reject, arrow-key nav
   │  ├─ SectionStatusBadge/      # supported | partial | unsupported; unknown -> unsupported
   │  ├─ RunProgress/             # run state, progress, steps, polite live region
   │  ├─ QuarantineBanner/        # fail-closed hold, reason as an enum
   │  ├─ SensitivityTag/          # unknown level renders as `sensitive`
   │  └─ ReviewActions/           # approve | reject | request_changes + reason_key + note
   ├─ i18n/                       # I18nProvider, useI18n, direction, key catalogue
   ├─ safety/                     # secret/email masking, document-reference formatting
   ├─ a11y/                       # VisuallyHidden, contrast maths, contrast + drift gate
   ├─ icons/                      # inline SVG, all direction-neutral
   ├─ styles/                     # base.css, rtl.css, print.css, index.css barrel
   └─ __tests__/                  # static convention gates
```

Still to build: the interaction primitives (Button, Input, Select, Dialog, Popover, Tabs, Table,
Toast, Pagination), `FindingBadge`, `ProviderActivationPanel`, `SensitivitySelector`,
`RetentionTable`, `EmptyState`/`ErrorState`/`InsufficientEvidenceState`, `SkeletonBlock`, and the
stories. The components above inline the few primitive styles they need (`.dga-button`,
`.dga-control`) in `styles/base.css`; those classes are the seam the primitives will adopt.

Naming note: this package ships `CitationLink`, `DiffView` and `RunProgress` where earlier drafts
of this README said `CitationChip`, `DiffViewer` and `RunTimeline`. Same roles, current names.

Token naming (semantic only; a surface never references a raw hue), all prefixed `--dga-`:

```
--dga-color-bg                 # off-white app background
--dga-color-surface            # white card/panel
--dga-color-ink                # midnight blue
--dga-color-ink-muted          # midnight blue, reduced emphasis
--dga-color-accent             # vivid blue (primary action)
--dga-color-accent-soft        # pale blue (selection, evidence highlight)
--dga-color-brand-accent       # violet/blue logo accent, sparing use
--dga-color-focus              # focus indicator, >=3:1 on bg and surface
--dga-color-border-subtle      # decorative divider only
--dga-color-border             # meaningful component boundary, >=3:1
--dga-color-severity-*         # info | low | medium | high | critical
--dga-color-status-*           # queued | running | awaiting-review | completed | failed | cancelled
--dga-color-support-*          # supported | partial | unsupported (ink, bg, and fill)
--dga-color-sensitivity-*      # public | internal | confidential | sensitive
--dga-color-diff-*             # added | removed
```

## 3. Interfaces & contracts

**Inbound**
- Props only. Every component is pure presentation: it receives already-authorized,
  already-shaped data from the consuming surface.

**Outbound**
- `@docagent/ui/styles.css` — tokens, base, component, RTL and print styles in one import, for
  the web root layout. `@docagent/ui/tokens.css` is the tokens alone.
- The package is published as source and typed through its `exports` map, so the consumer adds
  `transpilePackages: ["@docagent/ui"]` to `next.config`. There is no build step to drift.
- Contract types are re-exported from `src/contracts.ts` only. No component redefines a payload
  shape, and `@docagent/contracts` is a real dependency, not a type-only convenience.
- `openapi-typescript` emits a single `components` interface, not one named export per schema, so
  `src/contracts.ts` unwraps `components["schemas"][...]` once and re-exports each type under its
  contract name. That envelope is the only place that knows the generator's output shape.
- Component exports plus their prop types via the package exports map.
- Callback props for user intent (`onAcceptBlock`, `onRejectBlock`, `onActivate`,
  `onCitationSelect`) — the component never performs the action itself.

**Events**
- None emitted outward. A component raises a callback; the surface turns it into a BFF call.
- `CitationLink` emits a target `{ document_id, version_id, page_number, block_id }`; the
  surface decides how to navigate. Enum values for section status, sensitivity, run state and the
  review decision come from `../contracts/` and are not redefined here.
- `ReviewActions` emits a `ReviewDecision` whose `reason_key` is chosen from an allowlist the
  surface passes in — an i18n key, never free text that could echo document content.

## 4. Implementation plan

### P0
- [x] Token files and `styles/index.css` with the full light palette as the primary theme,
      plus the dark variant derived from the same semantic names.
- [x] Contrast test asserting 4.5:1 for body text and 3:1 for UI boundaries and the focus
      indicator, for every token pair that ships, in **both** themes. It also checks `palette.ts`
      against `tokens.css` in both directions, so the gate can never measure a colour the browser
      does not render.
- [ ] Primitives with keyboard support, visible focus, correct roles and labelled controls.
- [ ] `SensitivitySelector` with the three levels and an explicit note that an unknown level
      is treated as Sensible.
- [ ] `ProviderActivationPanel`: provider, endpoint, region, retention duration, training use
      and terms link; any unknown field renders the literal "non vérifiée"; the pre-activation
      warning and the explicit confirmation control are part of the component, not optional.
- [ ] `RetentionTable`, `EmptyState`, `ErrorState`, `SkeletonBlock`.
- [x] `styles/rtl.css` plus a gate test forbidding physical `left`/`right` in CSS and inline styles.
- [x] `styles/print.css` so findings and evidence print legibly in black and white.
- [x] Reduced-motion: handled at the token layer, so durations collapse to `0ms` under
      `prefers-reduced-motion: reduce` and no component has to remember. The indeterminate
      progress fill is a static stripe, not an animation.

### P1
- [x] `DiffView` with per-block accept/reject, arrow-key navigation between changed rows, and
      three non-colour carriers of direction (glyph, `+`/`−`/`±` marker, and the word).
- [ ] `FindingBadge` with severity conveyed by label and shape, not colour alone.
- [x] `EvidenceCard` and `CitationLink` with mandatory page/block reference rendering: incomplete
      provenance renders a refusal, never a citation.
- [x] `RunProgress` with live step states, announced politely, and legible as text with all
      motion disabled.
- [x] `SectionStatusBadge`, `SensitivityTag`, `QuarantineBanner`, `ReviewActions`.

### P2
- [ ] `InsufficientEvidenceState` for the RAG Workspace "preuve insuffisante" case.
- [ ] Chart-free metric tiles for the Evaluation Dashboard; any chart added later must have a
      table equivalent.

### P3
- [ ] Visual regression suite over `fr` and `ar` (RTL) at mobile and desktop widths.
- [ ] Optional dark theme, derived from the same semantic tokens, only after the light theme
      has shipped and passed contrast review.

## 5. Rules & constraints

- Light theme is primary. The dark theme reuses the same semantic token names and passes the
  same contrast gate; no component hardcodes a hue, and the only hex literals in the package are
  in `tokens/tokens.css` (plus pure black/white in `print.css`), enforced by a gate test.
- Contrast is a hard gate: 4.5:1 for body text, 3:1 for large text, UI component boundaries
  and focus indicators. A token pair that fails the contrast test does not merge.
- Colour is never the only carrier of meaning. Severity, run status and diff direction each
  carry a text label or shape in addition to colour.
- Every animation respects `prefers-reduced-motion`. Progress states remain readable with all
  motion disabled — a run timeline must be legible as text.
- No third-party resource: fonts, icons and styles are self-hosted. No CDN, no analytics, no
  external stylesheet — the public surface must stay tracker-free.
- No data fetching, no secret, no provider key, no API base URL in this package. A component
  that needs data takes props.
- Evidence components refuse to render a citation without `page_number` and `block_id`;
  provenance is part of the contract, not a nice-to-have.
- A citation is a `<button>`, never an `<a href>`: document-derived data must not be able to
  choose a navigation target. The component emits a locator and the surface decides.
- Untrusted text is wrapped in `<bdi>` with `unicode-bidi: isolate`, so a mixed-script passage
  cannot visually reorder the UI around it.
- Key-shaped and email-shaped runs in a passage are masked before display. The server should
  never send them; the UI refuses to be the component that discloses them.
- Document-derived text is rendered as text. Components never interpret document content as
  markup, link target or executable instruction.
- No logging from this package; the consuming surface logs, under the never-log rule for
  document content, prompts, LLM responses, questions, filenames and emails.
- Arabic is first class: logical CSS properties throughout, Arabic numerals and date
  formatting left to the consumer's locale layer, and no icon whose mirrored form changes
  meaning.
- Keep the dependency footprint small. A heavy component library would enlarge the `web`
  image and eat into the VPS memory margin.

## 6. Definition of Done

- [x] Public component and token surface documented (this file) and versioned at `0.1.0`.
      Changelog entry still owed.
- [x] Contrast assertions (39 pairs × 2 themes = 78), token drift, and 14 static convention
      gates (RTL, raw colour, i18n keys, no fetch/log/storage, no markup injection, focus never
      removed, reduced motion, print) — written and verified.
- [ ] Still owed: render tests with Testing Library, axe runs, RTL and print snapshots, and
      visual regression baselines. These need the toolchain installed (see section 7).
- [x] No logging, no network call, no storage access, no `dangerouslySetInnerHTML` — gate-tested
      over every source file.
- [ ] Bundle-size budget per component recorded, with the effect on the `web` bundle.
- [ ] Accessibility acceptance evidence stored (axe reports, keyboard walkthrough notes).
- [ ] Operator-irrelevant by design; rollback is pinning the previous package version.
- [x] Retention/erasure tables unaffected — the package persists nothing and has no store.


### Verification status


Run with `pnpm --filter @docagent/ui test` and `... typecheck` once the workspace is installed.

Verified in place, without installing anything:
- 78/78 contrast assertions pass; tightest margin is 4.11:1 for `color-border` on `color-bg`
  against a 3:1 floor.
- `palette.ts` and `tokens.css` agree in both directions, 42 tokens per theme.
- All 14 convention gates pass over 14 stylesheets and 35 source files.
- All 38 `.ts`/`.tsx` files parse (Bun transpiler, syntax only).

Verified with the toolchain installed (2026-12-03):
- `tsc -p packages/ui/tsconfig.json --noEmit` reports 0 errors, from 11 before.
- `bun test ./src` in `packages/ui`: 121 pass, 0 fail, 317 assertions across 3 files.

All 11 earlier errors shared one root cause: `src/contracts.ts` imported named members that
`openapi-typescript` does not emit. Because that made `SectionStatus` and `Sensitivity` error
types, `Record<SectionStatus, ...>` degraded to an index signature and `noUncheckedIndexedAccess`
then reported the `PRESENTATION` and `LABEL_KEYS` lookups as possibly `undefined`. Reading the
generated envelope correctly restored the finite unions and cleared all three sites.

Those `Record<Union, ...>` tables are the compile-time drift guard: adding a value to
`SectionStatus` or `Sensitivity` in the OpenAPI document fails this package's type-check until the
label and icon for it exist.

**Not** verified: `vitest`-specific render tests with Testing Library, axe runs, and RTL/print
snapshots. The current suite runs under Bun; the component render layer is still owed.

## 7. Related

- [`../README.md`](../README.md) — packages index and the versioning/consumption rule.
- [`../contracts/`](../contracts/README.md) — severity, status and sensitivity enums, IR refs.
- [`../../apps/web/`](../../apps/web/README.md) — the only consumer of this package.
- [`../../docs/architecture/`](../../docs/architecture/) — visual identity and surface decisions.
- Spec sections: 02A (visual identity, Quicky Prime palette, logo accent), 03 (provenance,
  page/block references, needs_review), 04 (provider activation screen and warning),
  08A (AI disclosure, cookies, retention tables), 12 (the 10 product surfaces).
