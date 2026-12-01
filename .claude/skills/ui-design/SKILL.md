---
name: ui-design
description: DocAgent visual language and the shared component set — tokens, light-first theme, evidence and review components, accessibility. Use when designing or changing UI appearance.
---

# UI design

Read `packages/ui/README.md` before changing anything visual.

## Identity
Off-white background, white surfaces, midnight-blue type, vivid blue and pale blue, with a
violet-to-blue accent from the DocAgent logo. Light theme is primary. Calm, dense, document-first —
this is a tool people read in for hours.

## Tokens
Colour, spacing, radius, type scale and elevation live as tokens. No raw hex in a component.
Semantic names only: `--surface`, `--ink`, `--accent`, `--severity-high` — not `--blue-500`.

## Core components
Evidence card · finding and severity badge · diff viewer · run-progress timeline · citation chip ·
provider-activation panel · data-sensitivity selector · review queue row · empty and error states.

## Accessibility
Text contrast 4.5:1 and UI contrast 3:1 as a floor. Never colour alone to carry meaning. Full
keyboard path through upload, review, accept/reject and export. Focus is always visible. Honour
`prefers-reduced-motion`. Print keeps the content legible without the chrome.

## Rules
- A component holds no business rule and no ACL decision.
- A loading state is designed, not an afterthought.
- Density over decoration. Animation only where it explains a change.
