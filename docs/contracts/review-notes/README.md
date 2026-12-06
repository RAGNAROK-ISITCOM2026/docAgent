# docs/contracts/review-notes — One note per reviewed contract change, linked from the pull request

> Deployment unit: n-a
> Spec sections: 12
> Phase: P0

## 1. Responsibility

A contract change is not a code change. Changing a shape that crosses a process boundary changes
what every other component may rely on, and the only durable record of *why* is a note written at
review time. This folder holds those notes: one per change, numbered, dated, with a named reviewer
and a compatibility verdict.

`../../../packages/contracts/README.md` makes the note part of the change: "A change to a schema
is a contract change: it needs a version bump, a compatibility verdict, and a review note in
`../../docs/contracts/review-notes/`." A contract change that merges without one is incomplete
however green CI was.

**Owns**
- The numbered note per reviewed contract change.
- The compatibility verdict of record (MAJOR / MINOR / PATCH) and the reasoning behind it.
- The list of consumers checked, and the migration note where one is needed.

**Does not own**
- The schemas themselves — `../../../packages/contracts/`.
- The rules the verdict applies — [`../versioning-and-deprecation.md`](../versioning-and-deprecation.md).
- The dated deprecation register — [`../deprecation-notices.md`](../deprecation-notices.md).
- The current state of each contract — [`../contract-register.md`](../contract-register.md).

## 2. Planned structure

```
docs/contracts/review-notes/
  README.md                            # this file
  0001-pass-2-contract-register.md     # the register written; the gaps it found
  NNNN-<slug>.md                       # one per subsequent contract change
```

Numbers are sequential and never reused. A note is never deleted or rewritten after merge: a
later correction is a new note that links back.

## 3. Interfaces & contracts

**Inbound** — a pull request that touches `packages/contracts/`: a schema, the OpenAPI document, a
queue message, `VERSION`, or a generator script.

**Outbound** — the note is linked from the pull request, from
[`../deprecation-notices.md`](../deprecation-notices.md) when it announces a deprecation, and from
the affected document in [`../`](../).

**Note template** — every note carries these headings, in this order:

```
# NNNN - <what changed>
Date: YYYY-MM-DD
Reviewer: <role or name>
Verdict: MAJOR | MINOR | PATCH
VERSION: <before> -> <after>

## What changed
## Why
## Compatibility
## Consumers checked
## Privacy and security review
## Migration note
## Follow-up
```

`Compatibility` must cite the specific rule from
[`../versioning-and-deprecation.md`](../versioning-and-deprecation.md) section 2 that produced the
verdict. `Privacy and security review` is not optional: it states whether the change touches a
field that could carry content or personal data, and whether a guard
(`noContentFields`, `grantsNothing`) was widened or tightened.

## 4. Implementation plan

### P0
- [x] Establish the note template and the numbering rule (this file).
- [x] Write the first note, covering the register itself — `0001-pass-2-contract-register.md`.
- [x] Record the tenant legal-basis administration operations — `0003-tenant-legal-basis-admin.md`
- [x] Record the report editor operations and the findings envelope — `0004-report-editor-and-findings.md`
      (independent maintainer review remains pending).
- [ ] Add a pull-request checklist item requiring the note link for any diff under
      `packages/contracts/`.
- [ ] Add a CI check that a diff touching `packages/contracts/` also adds a file here. Not a
      substitute for a reviewer: it proves a note exists, never that it is true.

### P1
- [ ] Note for the Tool Broker allowlist entry schema, when written.
- [ ] Note for the Evaluator and Human Reviewer contracts, when written.

### P2
- [ ] Note for the retrieval request schema and the `rag.index` queue contract.

### P3
- [ ] Note accompanying the first deprecation notice.

## 5. Rules & constraints

- **One note per change**, numbered sequentially, never renumbered.
- **A named reviewer.** "Reviewed" with no name is not reviewed. The author may not be the
  reviewer of record for their own contract change.
- **The verdict cites a rule**, not a feeling. MAJOR for a field removed, a type narrowed, an enum
  value removed from a closed enum, a required field added, a guard tightened. MINOR for an
  optional field, a new open-enum value, a new endpoint or schema. PATCH for description only.
- **A note contains no document content, no excerpt, no prompt, no LLM response, no filename, no
  email, and no real data.** Examples are synthetic. A note explaining a privacy field refers to
  the field **name**, never to a value that motivated it.
- **No secrets.** Provider keys, tokens and connection strings are referred to by variable name.
- **Immutable after merge.** A mistake is corrected by a new note that links to the old one.
- **The note records the state at review time**, including what was *not* checked. "Consumers
  checked: none — nothing imports this yet" is a useful sentence; silence is not.

## 6. Definition of Done

- [ ] Note added, numbered, dated, with a named reviewer who is not the author.
- [ ] Verdict stated and justified against a specific versioning rule; `VERSION` bump matches it.
- [ ] Consumers checked listed explicitly, including "none".
- [ ] Privacy and security section completed; any guard change named in all its mirror sites.
- [ ] Migration note present for a MAJOR verdict, or its absence justified.
- [ ] Linked from the pull request and from the affected document in [`../`](../).
- [ ] Any new data category carried is added to the retention and erasure tables in
      [`../../compliance/`](../../compliance/).
- [ ] `contract-drift` gate green on the change the note describes.

## 7. Related

- [`../`](../) — the prose register these notes support
- [`../contract-register.md`](../contract-register.md) — current state and gap list
- [`../versioning-and-deprecation.md`](../versioning-and-deprecation.md) — the rules a verdict applies
- [`../deprecation-notices.md`](../deprecation-notices.md) — the dated register a note may feed
- [`../../../packages/contracts/README.md`](../../../packages/contracts/README.md) — where the note requirement is stated
- [`../../adr/README.md`](../../adr/README.md) — a decision that changes a contract belongs there, not here
