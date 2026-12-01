# ui — DocAgent shared design system (tokens and components)

> Deployment unit: n-a
> Spec sections: 02A, 03, 04, 08A, 12
> Phase: P0 (tokens + primitives) → P1 (evidence, diff, run timeline) → P2 (RAG and evaluation views)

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

## 2. Planned structure

```
packages/ui/
├── tokens/
│   ├── color.ts                 # off-white bg, white surface, midnight-blue text
│   ├── color.brand.ts           # vivid blue, pale blue, violet/blue logo accent
│   ├── color.semantic.ts        # severity, run status, sensitivity, evidence roles
│   ├── typography.ts            # Latin + Arabic stacks, scale, line-height
│   ├── space.ts                 # 4px base scale
│   ├── radius.ts                # soft radii for white cards
│   ├── elevation.ts             # low-contrast shadows, surfaces only
│   ├── motion.ts                # durations, easing, reduced-motion fallbacks
│   └── index.css                # :root custom properties, light theme
├── primitives/
│   ├── Button/ Input/ Textarea/ Select/ Checkbox/ Radio/ Switch/
│   ├── Dialog/ Popover/ Tooltip/ Tabs/ Table/ Toast/ Pagination/
│   └── SkipLink/ VisuallyHidden/ FocusRing/
├── components/
│   ├── EvidenceCard/            # passage, score, page/block ref, source hash
│   ├── FindingBadge/            # severity: info low medium high critical
│   ├── DiffViewer/              # block-level original vs proposal, accept/reject
│   ├── RunTimeline/             # agent steps, state, retries, duration, cancel slot
│   ├── CitationChip/            # clickable ref to document/version/page/block
│   ├── ProviderActivationPanel/ # provider, endpoint, region, retention, training use
│   ├── SensitivitySelector/     # Standard | Personnel | Sensible, with consequences
│   ├── RetentionTable/          # durations and end-of-life per data category
│   ├── EmptyState/ ErrorState/ InsufficientEvidenceState/
│   └── SkeletonBlock/           # layout-stable loading, no spinner storm
├── icons/                       # self-hosted SVG set, direction-safe
├── styles/
│   ├── rtl.css                  # logical properties, direction-aware exceptions
│   └── print.css                # findings, evidence and diffs printable
├── a11y/
│   ├── contrast.test.ts         # asserts every token pair used for text
│   └── axe.setup.ts             # shared axe config for component tests
├── stories/                     # one story per state, incl. RTL and reduced motion
├── package.json                 # @docagent/ui, version, exports map
└── tsconfig.json
```

Token naming sketch (semantic names only; surfaces never reference a raw hue):

```
--color-bg            # off-white app background
--color-surface       # white card/panel
--color-text          # midnight blue
--color-text-muted    # midnight blue, reduced emphasis
--color-accent        # vivid blue (primary action, focus)
--color-accent-soft   # pale blue (selection, evidence highlight)
--color-brand-accent  # violet/blue logo accent, sparing use
--color-severity-*    # info | low | medium | high | critical
--color-status-*      # queued | running | needs_review | passed | failed
```

## 3. Interfaces & contracts

**Inbound**
- Props only. Every component is pure presentation: it receives already-authorized,
  already-shaped data from the consuming surface.

**Outbound**
- `@docagent/ui/tokens.css` — the custom-property stylesheet imported once by the web root
  layout.
- Component exports plus their prop types via the package exports map.
- Callback props for user intent (`onAcceptBlock`, `onRejectBlock`, `onActivate`,
  `onCitationSelect`) — the component never performs the action itself.

**Events**
- None emitted outward. A component raises a callback; the surface turns it into a BFF call.
- `CitationChip` emits a target `{ document_id, version_id, page_number, block_id }`; the
  surface decides how to navigate. Enum values for severity, status and sensitivity come
  from `../contracts/` and are not redefined here.

## 4. Implementation plan

### P0
- [ ] Token files and `index.css` with the full light palette as the primary theme.
- [ ] Contrast test asserting at least 4.5:1 for body text and 3:1 for large text, UI
      boundaries and focus indicators, for every token pair that ships.
- [ ] Primitives with keyboard support, visible focus, correct roles and labelled controls.
- [ ] `SensitivitySelector` with the three levels and an explicit note that an unknown level
      is treated as Sensible.
- [ ] `ProviderActivationPanel`: provider, endpoint, region, retention duration, training use
      and terms link; any unknown field renders the literal "non vérifiée"; the pre-activation
      warning and the explicit confirmation control are part of the component, not optional.
- [ ] `RetentionTable`, `EmptyState`, `ErrorState`, `SkeletonBlock`.
- [ ] `styles/rtl.css` plus a rule forbidding physical `left`/`right` properties in CI.
- [ ] `styles/print.css` so findings and evidence print legibly in black and white.
- [ ] Reduced-motion: every animation has a no-motion path under
      `prefers-reduced-motion: reduce`; no parallax, no auto-playing motion.

### P1
- [ ] `DiffViewer` with per-block accept/reject, keyboard navigation between changes, and a
      non-colour indication of added/removed content.
- [ ] `FindingBadge` with severity conveyed by label and shape, not colour alone.
- [ ] `EvidenceCard` and `CitationChip` with mandatory page/block reference rendering.
- [ ] `RunTimeline` with live step states, announced to assistive technology politely.

### P2
- [ ] `InsufficientEvidenceState` for the RAG Workspace "preuve insuffisante" case.
- [ ] Chart-free metric tiles for the Evaluation Dashboard; any chart added later must have a
      table equivalent.

### P3
- [ ] Visual regression suite over `fr` and `ar` (RTL) at mobile and desktop widths.
- [ ] Optional dark theme, derived from the same semantic tokens, only after the light theme
      has shipped and passed contrast review.

## 5. Rules & constraints

- Light theme is primary and is the one that must pass review. A dark theme, if it ever
  lands, reuses the same semantic token names; no component hardcodes a hue.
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

- [ ] Public component and token surface documented and versioned, with a changelog entry.
- [ ] Tests: unit behaviour, axe accessibility, contrast assertions, RTL rendering, print
      snapshot, reduced-motion path, and visual regression baselines.
- [ ] No logging and no network call in the package — verified by a dependency lint rule.
- [ ] Bundle-size budget per component recorded, with the effect on the `web` bundle.
- [ ] Accessibility acceptance evidence stored (axe reports, keyboard walkthrough notes).
- [ ] Operator-irrelevant by design; rollback is pinning the previous package version.
- [ ] Retention/erasure tables unaffected — confirmed, the package persists nothing.

## 7. Related

- [`../README.md`](../README.md) — packages index and the versioning/consumption rule.
- [`../contracts/`](../contracts/README.md) — severity, status and sensitivity enums, IR refs.
- [`../../apps/web/`](../../apps/web/README.md) — the only consumer of this package.
- [`../../docs/architecture/`](../../docs/architecture/) — visual identity and surface decisions.
- Spec sections: 02A (visual identity, Quicky Prime palette, logo accent), 03 (provenance,
  page/block references, needs_review), 04 (provider activation screen and warning),
  08A (AI disclosure, cookies, retention tables), 12 (the 10 product surfaces).
