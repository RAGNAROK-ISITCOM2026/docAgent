# docs/architecture/diagrams — Reviewable text sources for every architecture diagram

> Deployment unit: n-a
> Spec sections: 01, 02, 02A, 07, 08
> Phase: P0 (updated whenever a boundary, unit or flow changes)

## 1. Responsibility

Holds the source of every diagram in `docs/architecture/`, as Mermaid text. A diagram is reviewed
as a diff, like code. A binary image alone is never accepted, and no image files are produced here.

**Owns**
- The `.mmd` source of each architecture diagram and its agreement with the document that cites it.

**Does not own**
- The prose that interprets a diagram — the numbered document that cites it.
- Rendering or publishing. Mermaid renders from these sources where it is supported.

## 2. Planned structure

```
diagrams/
  README.md              # this file
  context.mmd            # 01 — actors, external systems, what is off the VPS
  components.mmd         # 02 — component map
  flows.mmd              # 02 — F1..F7 as a chain of responsibilities
  deployment-units.mmd   # 04 — 14 logical services -> 7 groupings
  request-sequence.mmd   # 07 — the ordered sequence
  trust-boundaries.mmd   # 08 — B1..B8 and the untrusted-data zones
```

## 3. Interfaces & contracts

**Inbound** — the document that cites the diagram is authoritative for its content:
`01-system-context.md`, `02-components-and-flows.md`, `04-deployment-units.md`,
`07-request-job-run-sequence.md`, `08-trust-boundaries.md`.

**Outbound** — each `.mmd` is linked from exactly one document. A diagram nothing links to is
dead and gets deleted.

**Events** — none.

## 4. Implementation plan

### P0
- [x] `context.mmd`, `components.mmd`, `flows.mmd`, `deployment-units.mmd`,
      `request-sequence.mmd`, `trust-boundaries.mmd`.

### P1
- [ ] Extend `request-sequence.mmd` once the identity contract is fixed and the sequence has
      actually run.

### P2
- [ ] Add the RAG indexing and retrieval paths to `components.mmd` and `flows.mmd`.

### P3
- [ ] Add any extracted unit to `deployment-units.mmd` with the trigger that caused it.

## 5. Rules & constraints

- **An arrow is a logical relation, not a timeline.** Only `request-sequence.mmd` expresses time
  order, and it says so in its header comment. The animated arrows in the French source spec imply
  concurrency that does not exist; do not reproduce that here.
- Every file opens with a comment naming the document it serves and its status.
- A known defect drawn in a diagram is labelled as a defect, not drawn as if it worked.
- No personal data, no real tenant identifiers, no secrets. Synthetic names only.
- Text sources only. No `.png`, `.svg` or other binary output is committed here.

## 6. Definition of Done

- [ ] Every `.mmd` is cited by exactly one document in the parent folder.
- [ ] Every `.mmd` header states which document it serves and whether it is logical or ordered.
- [ ] A diagram showing a broken contract marks it broken.
- [ ] Renaming or deleting a diagram updates the citing document in the same change.

## 7. Related

- [`../README.md`](../README.md) — the folder index
- [`../01-system-context.md`](../01-system-context.md) · [`../02-components-and-flows.md`](../02-components-and-flows.md)
- [`../04-deployment-units.md`](../04-deployment-units.md) · [`../07-request-job-run-sequence.md`](../07-request-job-run-sequence.md)
- [`../08-trust-boundaries.md`](../08-trust-boundaries.md)
