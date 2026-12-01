---
name: frontend
description: DocAgent web conventions — Next.js App Router, the BFF boundary, run-progress streaming, citation and diff UI, FR/AR/RTL. Use when building or reviewing anything in apps/web.
---

# Frontend

Read `apps/web/README.md` for the screen plan. These are the rules that decide reviews.

## The BFF boundary
- Server components and route handlers may hold secrets. The browser bundle may not.
- A route handler creates a job and returns; it never waits on OCR, RAG batch, or a long
  generation.
- The browser talks to Next.js. Next.js talks to FastAPI. The browser never calls a provider.

## Run progress
- Subscribe to the authenticated WebSocket per run, render AG-UI events as they arrive.
- Handle heartbeat, disconnect, and resume. A reload must not lose a running job.
- Show step state and errors honestly; "pending" is a real state, not a spinner forever.

## Showing results
- Every claim, finding and answer links to its source down to page and block.
- Diffs are per block, with accept and reject per patch; the original is always viewable.
- Severity is shown with shape and text, never colour alone.
- An AI-produced result says so, and names the provider in use.

## Provider activation screen
Show provider, endpoint, region, retention, training use, and a link to the terms. An unknown
field reads "non vérifiée". The consent warning appears before activation, and the confirmation is
recorded.

## Languages
French and Modern Standard Arabic, including right-to-left and bilingual documents. No layout may
depend on text direction. Dates, numbers and currencies are localized.

## Always
- Types come from `packages/contracts`. Never hand-write a payload shape.
- Components come from `packages/ui`. Extend it rather than restyling locally.
- Document text is untrusted: escape it, and never let it trigger an action.
- Respect `prefers-reduced-motion` and keep the print stylesheet working.
