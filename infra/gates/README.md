# infra/gates — live gate execution records

> Deployment unit: n-a (evidence about all of them)
> Spec sections: 09, 11, 14
> Phase: P0

## 1. Responsibility

Holds the **execution record** of the release gates that need a running stack: what was
attempted, against which target, with which result, and — the part that matters — what could
**not** be attempted and why.

The governing vocabulary, inherited from the gate scripts themselves:

> **0 attacks attempted is not 0 failures.** An attack that could not be attempted is not an
> attack that passed. An unverified store is not an erased store.

A record here is evidence that a command ran. It is never a claim that a control works on the
target VPS unless the record's `host` line says it was taken there.

This folder is the *measured* half of a pair, exactly as `capacity/probe-log.md` is the
measured half of `capacity/budget.md`. The *declared* half lives in
`evaluation/baselines/gate-*.md`, which states each gate's current value and direction. When a
run here changes a declared value, this folder does not edit it: it records the run and the
owner of `evaluation/` updates the baseline.

**Owns**
- `gate-inter-tenant.md` — `scripts/tenant-leak-test.sh` execution records.
- `gate-erasure-e2e.md` — `scripts/erasure-e2e-test.sh` execution records.
- The named blocker list that keeps each gate from executing.

**Does not own**
- The gate scripts — `scripts/`.
- The declared baselines and coverage floors — `evaluation/baselines/`.
- Schema, RLS, grants, retention and erasure tables — `db/`.
- Capacity measurements — `infra/capacity/probe-log.md`.

## 2. Planned structure

```
infra/gates/
  README.md                # this file
  gate-inter-tenant.md     # tenant-leak-test.sh records, newest last
  gate-erasure-e2e.md      # erasure-e2e-test.sh records, newest last
```

## 3. Interfaces & contracts

Each record carries: UTC timestamp · commit · exact command · target · exit code · the
script's own summary counters (`attempted` / `succeeded` / `unattempted`, or
`stores proven` / `failures` / `unattempted`) · the named reason for every unattempted entry.

Counters are copied verbatim from the script's stdout. No counter is edited, rounded or
re-derived, and no record is deleted: these files are append-only for the same reason
`infra/capacity/probe-log.md` is.

Records never carry a document id, filename, excerpt, token or environment value. Fixture and
surface prerequisites are referenced by **variable name** only.

## 4. Implementation plan

### P0
- [x] Record the first real execution of both gates against a live `dev` database.
- [ ] Supply the two-tenant fixture set so the inter-tenant gate can form its attempts.
- [ ] Implement the erasure gate's lifecycle driver so a test document can be created.
- [ ] Re-run both gates and record a run where `unattempted = 0`.

### P1-P3
- [ ] Wire both gates into `.github/workflows/` as blocking steps once they can execute.
- [ ] Re-record on the target VPS; every figure below is marked `[NEEDS-HOST]` until then.

## 5. Rules & constraints

- **Append-only.** Never edit or delete a record, including an inconvenient one.
- A gate that exits 3 **did not execute**. Record it as open, never as green.
- Never add `|| true`, `continue-on-error` or a severity downgrade to make a gate green.
- A partial run can never exit 0 — that is by design in both scripts, and it stays.
- Record only what was measured. A missing number means nothing was measured; never zero.

### A check that compares only names, or only counts, passes what it was written to catch

Three independent instances of one defect shape, all measured on 2026-12-03:

1. **Counts.** `ci-verify-schema-drift.sh`'s first real run reported **996 schema facts on both
   sides** with a constraint differing in its definition. A count comparison passes that. The
   gate therefore compares line content and never counts, and says so in its `--help`.
2. **Names.** The same gate fingerprinted functions and triggers by *name*, so two completely
   rewritten append-only trigger bodies registered as identical — it saw 1 of 3 drifted facts.
   **The body is the control.** It now records `pg_get_functiondef` / `pg_get_triggerdef` with
   whitespace collapsed: reindenting is not drift, a changed condition or ERRCODE is.
3. **Shapes.** The contract model-drift check paired models by name and missed real divergence
   until a value-set axis was added.

The pattern: a gate is only as strong as the *axis* it compares on, and the cheap axis is
always the one that looks sufficient. When adding a check, ask what could differ while the
chosen axis stays equal — then compare that instead. A gate must also be seen to **fail** on a
deliberately introduced defect before it is trusted; every gate recorded here was proven that
way, not merely observed to pass.

### Record where a decision was corrected, not only the decision

`run_events_payload_is_ref` carried `{1,256}`, which PostgreSQL cannot compile (its repetition
bound caps at 255). The suggestion from this side was to drop the bound to 255. `db/`'s owner
declined and moved the length out of the pattern instead — `payload_ref ~ '^[A-Za-z0-9_./=-]+$'
AND length(payload_ref) BETWEEN 1 AND 256` — keeping the designed limit and leaving no
repetition count to cap. Measured afterwards: **length 256 is accepted**, 257 is refused with a
clean constraint violation. The 255 suggestion would have silently narrowed a designed limit to
accommodate a regex engine. Kept here because a record that shows only the accepted decisions
misrepresents how they were reached.

## 6. Definition of Done

- [x] Exact command and exact output recorded for every run.
- [x] Every unattempted entry carries a named reason.
- [x] No personal data, token or environment value in any record.
- [ ] A run on the contract profile (4 vCPU / 8192 MiB) exists — `[NEEDS-HOST]`.
- [ ] Both gates reach `unattempted = 0` and are wired into CI as blocking.

## 7. Related

- [`../../scripts/tenant-leak-test.sh`](../../scripts/tenant-leak-test.sh)
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh)
- [`../capacity/probe-log.md`](../capacity/probe-log.md) — capacity evidence, same append-only rule
- [`../../packages/db/schema/tenancy.md`](../../packages/db/schema/tenancy.md) — the isolation matrix these gates assert
- [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) — the 15-store erasure register
- [`../../evaluation/baselines/`](../../evaluation/baselines/) — the declared half of this pair
