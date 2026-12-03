# Deprecation notices — the dated register

> Deployment unit: n-a
> Spec sections: 12
> Phase: P0 (the register) · P3 (the first notice)

**Status: no deprecation has been issued. The register below is empty, and that is the correct
state.** `VERSION` is `1.0.0`, the surface is `/api/v1`, and nothing has yet been marked
deprecated.

This file exists before the first notice on purpose: a deprecation register created at the moment
it is first needed is a register whose earliest entries were never written.

## 1. Open notices

*None.*

| Deprecated | Kind | Field / operation | Replacement | Announced | Earliest removal | Note |
| --- | --- | --- | --- | --- | --- | --- |
| — | — | — | — | — | — | — |

## 2. Completed removals

*None.*

| Removed in | Field / operation | Announced | Migration note |
| --- | --- | --- | --- |
| — | — | — | — |

## 3. How a row gets here

Follow the procedure in [`versioning-and-deprecation.md`](versioning-and-deprecation.md) section 5.
A notice needs all seven columns before it is announced:

1. **Deprecated** — the ISO date the `deprecated: true` marker landed in
   `packages/contracts/`. A notice with no date is not a notice.
2. **Kind** — `field`, `operation`, `event`, `error code`, `enum value`, `queue`, or `schema`.
3. **Field / operation** — the exact path, e.g. `api-v1.yaml#/components/schemas/Run/properties/x`.
4. **Replacement** — what a consumer should use instead, or the explicit word *none* with the
   reason. "None" is a legitimate answer and a worse one to discover by surprise.
5. **Announced** — where the announcement is visible to consumers: the OpenAPI `deprecated` flag,
   the schema `description`, and the review note.
6. **Earliest removal** — the later of (one MINOR cycle after the announcement) and (the end of
   the longest retention window of the data the field carries). A field still referenced by a
   stored export manifest or a journal row cannot be removed while something has to read it:
   that is data loss, not deprecation.
7. **Note** — the link to the entry in [`review-notes/`](review-notes/).

Removal itself is a MAJOR version bump with a migration note. The row then moves to section 2;
it is never deleted, because an audit of a stored artifact may need to know a field once existed.

## 4. What is *not* a deprecation

Recorded here so the register is not used to launder a breaking change:

- **Reusing a field name for a new meaning.** MAJOR, immediately, with no deprecation path — the
  old meaning cannot coexist with the new one.
- **Changing a unit, a default, or the provider/region a value implies.** MAJOR, even when the
  JSON type is identical.
- **Tightening a guard** — adding a name to `noContentFields` or to `grantsNothing`. MAJOR with a
  migration note; it is the change most worth announcing, not least.
- **Fixing one of the three live divergences** recorded in
  [`contract-register.md`](contract-register.md) section 7. None of them is a deprecation: each is
  a disagreement between a contract and the code, needing a MAJOR/MINOR verdict first.

## 5. Related

- [`versioning-and-deprecation.md`](versioning-and-deprecation.md) — the rules and the procedure
- [`review-notes/`](review-notes/) — the note each notice links to
- [`contract-register.md`](contract-register.md) — the current state of every contract
- [`../../packages/contracts/README.md`](../../packages/contracts/README.md) — section 5, normative
- [`../compliance/`](../compliance/) — the retention windows that bound a removal date
