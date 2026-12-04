# assets — brand and documentation images

> Deployment unit: n-a
> Spec sections: 02A (visual identity)
> Phase: P0

## 1. Responsibility

Source-of-truth brand files used by the documentation. Small, versioned, and referenced by
relative path.

**Owns**
- The DocAgent logo and any derived documentation image.

**Does not own**
- Runtime UI assets — those ship with `../apps/web/` and `../packages/ui/`.
- Design tokens and components — `../packages/ui/`.

## 2. Planned structure

```
assets/
  docagent-logo.png              # full lockup: mark + wordmark + tagline        636x632
  docagent-logo-dark.png         # same, recoloured for dark backgrounds
  docagent-lockup.png            # mark + wordmark, no tagline                   636x579
  docagent-lockup-dark.png
  docagent-horizontal.png        # mark left, wordmark + tagline right           848x251
  docagent-horizontal-dark.png   # used by the root README in dark mode
  docagent-mark.png              # owl + document, no text                       304x397
  docagent-mark-dark.png
  docagent-wordmark.png          # "DocAgent" text only                          610x124
  docagent-wordmark-dark.png
  docagent-icon-512.png          # square, padded mark - app icon, social card
  docagent-icon-256.png          # square - package and registry listings
  docagent-icon-128.png          # square - compact UI placements
  docagent-icon-64.png           # square - avatars, toolbar
  favicon-32.png                 # browser tab
  favicon-16.png                 # browser tab, small
  docagent-logo.svg              # to add: vector master, preferred for any resize
  diagrams/                      # to add: exported architecture diagrams used in docs/
  screenshots/                   # product screenshots used by the root README    1440x900
    landing.png                  # public landing page
    ai-disclosure.png            # public AI disclosure page
    login.png                    # Tinyauth sign-in, served by edge-auth
    workspace.png                # workspace: document list and deposit form
    review-queue.png             # review queue
    evaluation-metric.png        # one evaluation baseline (ocr-cer, unmeasured)
    privacy-center.png           # Privacy Center: data-subject rights requests
    admin.png                    # admin: corpus mapping and provider activation
```

### Which file to use

| Context | File |
|---|---|
| README header, docs hero | `docagent-horizontal.png` + the `-dark` variant in a `<picture>` |
| Vertical or square space | `docagent-logo.png` |
| Tight header, no tagline | `docagent-lockup.png` |
| Icon, avatar, app shortcut | `docagent-icon-<size>.png` |
| Browser tab | `favicon-32.png`, `favicon-16.png` |
| Mark beside existing text | `docagent-mark.png` |
| Text beside an existing mark | `docagent-wordmark.png` |

Every variant ships in a light and a dark version except the square icons and favicons, whose
padded mark reads on both. Pair them in markdown with `<picture>` and a
`prefers-color-scheme` source so the logo follows the reader's theme.

### Screenshots

Captured from the local developer stack (`docs/runbooks/16-local-dev-stack.md`) at commit
`146dd09`, signed in as the synthetic `docagent-dev` account, with synthetic documents only. Each
is the top 16:10 viewport of the page, downscaled from a 2x capture to 1440x900. They are
light-theme only: unlike the logo, a screenshot documents one state of the product rather than a
brand mark. Screens that rendered an error or an empty placeholder at capture time (document
detail, analysis, editor, review run, run detail, audit) are deliberately not included. Re-capture
them once those pages render real data.

### How they were produced

All variants are derived from the single master embedded in `../docagent.html`: the three content
bands (mark, wordmark, tagline) are cropped and recomposed, and the dark versions remap the navy
ink `#273142` to a light slate while leaving the accent blue `#575ED9` untouched — it carries
enough contrast on both themes. Regenerate rather than hand-edit, so the set stays consistent.

## 3. Interfaces & contracts

Referenced from markdown by relative path only — never a remote URL, so the documentation stays
readable offline and in a fork. The logo is also embedded as a base64 data URI inside
`../docagent.html`; `docagent-logo.png` is that same image extracted.

## 4. Implementation plan

### P0
- [x] Extract the master logo from `docagent.html` to a real file
- [x] Derive the light and dark variants: full lockup, horizontal, mark, wordmark
- [x] Derive the square icon set and the favicons
- [ ] Obtain the vector master (`.svg`) from the designer and make it the primary reference
- [ ] Regenerate every raster variant from the vector master once it lands
- [x] Add product screenshots for the root README (`screenshots/`)
- [ ] Re-capture the six screens left out (document detail, analysis, editor, review run, run
      detail, audit) once they render real data

### P1
- [ ] Export the architecture diagrams here and reference them from `../docs/architecture/`
- [ ] Align the `packages/ui` colour tokens with the mark's navy and accent blue

## 5. Rules & constraints

- Keep files small; a documentation image over roughly 500 KB belongs somewhere else.
- One master, many derivatives. Never hand-retouch a variant — change the master and regenerate,
  or the set drifts apart.
- A new variant ships with its dark counterpart, or it is unusable in half the contexts.
- No screenshot containing real document content, a real tenant name, or personal data — the
  no-personal-data rule applies to images too.
- Prefer vector for anything that will be resized.
- Confirm usage rights before adding a third-party asset.

## 6. Definition of Done

- [ ] File committed at a stable path, referenced by relative link
- [ ] Alt text written wherever it is used
- [ ] No personal data and no real tenant content in the image
- [ ] Source and usage rights known

## 7. Related

- [`../packages/ui/README.md`](../packages/ui/README.md) — the visual identity and tokens
- [`../docs/architecture/README.md`](../docs/architecture/README.md) — diagrams that live here
