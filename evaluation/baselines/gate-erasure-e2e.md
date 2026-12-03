# baseline — gate-erasure-e2e

| field | value |
| --- | --- |
| metric | the end-to-end erasure gate's verdict: no trace of the test document in any active store |
| gate | `scripts/erasure-e2e-test.sh` |
| unit | verdict; plus `stores proven / stores enumerated` |
| direction | only a proof from every enumerated store is a pass |
| **current value** | **`unverified by execution` — 0 of 15 stores proven** |
| measurement date | 2026-12-03 |
| recorded by | teammate H (wave 2) |

## What was run

```
bash scripts/erasure-e2e-test.sh                 # exit 2 - refuses to guess a target
bash scripts/erasure-e2e-test.sh --target dev    # exit 3 - read-only preflight, no --yes
```

```
erasure-e2e-test.sh: stores proven 0/15 failures=0
erasure-e2e-test.sh: unattempted=31
erasure-e2e-test.sh: GATE DID NOT EXECUTE - no erasure may be reported as complete.
erasure-e2e-test.sh: an unverified store is not an erased store. The gate remains open.
```

Exit **3**. Not run with `--yes`, so no document was created and nothing was written to any store.
This is the first recorded execution of this script in the project's history; it was previously in
no workflow and had never produced a verdict.

## What the preflight DID verify — three real passes

```
pass  enumeration:db-readme-stores
pass  enumeration:db-erasure-table
pass  enumeration:retention-rows
```

The gate's 15 runtime store ids all resolve against `db/schema/erasure.md` and
`db/schema/retention.md`, and every retention row is present. That is a genuine result and it
confirms the register convergence done this wave: teammate B's five newly registered store
families (LangGraph checkpoints, worker temporary files, Tinyauth identity, provider-side copies,
art. 19 exported copies), B's removal of the parenthetical notes that `classify_store_name` would
have mangled into `qdrantoptional` and `objectstorageversitygw`, and G's added
`exportedcopies -> exported-copies` alias. **Those three checks would have failed before this
wave**, and nobody would have known, because the gate had never run.

So: the gate's *inputs* are now correct. Its *subject* is still unverified.

## Why the remaining 31 items could not be attempted

`--yes` was not passed. It creates a synthetic document and erases it against a live stack — a
write to a running environment, so it is not something to do unprompted, and CLAUDE.md requires
asking before an action that is irreversible or outward-facing.

It would also not have completed. `POST /api/v1/documents` currently answers **409
`corpus_blocked`** for every upload: the `corpus_document_types` mapping is empty, so
`resolve_document_type` returns nothing and the legal-basis gate blocks the corpus. That is
correct fail-closed behaviour (CLAUDE.md section 4) and it is a release blocker teammate A has
raised twice — but it means the gate cannot create the test document it needs to erase.

## The honest status of the Definition of Done item

CLAUDE.md section 8 requires, per unit of work: "End-to-end erasure test: no trace of the test
document in any active store."

**That item is not satisfied for any unit.** The gate exists, its enumeration is now verified
against the registers, and it has never erased anything. `evaluation/README.md` section 4 already
says end-to-end erasure "is implemented nowhere and must not be reported as passing" — the script
now exists, so that sentence needs updating, but the conclusion does not change: it is
`unverified by execution`.

What *is* verified: `services/api/tests/unit/test_privacy_erasure.py`,
`test_privacy_erasure_executor.py`, `test_privacy_erasure_queue.py` and
`test_store_vocabulary.py` cover the erasure checklist, the executor, the queue parser and the
totality of the three store vocabularies as functions — including that an unwired store reports
`unverifiable` and leaves the request open. That is the rule; the gate is the proof over real
stores, and only the rule is tested.

## Blocking defect in the gate, shared with the inter-tenant gate

`scripts/erasure-e2e-test.sh:521` checks for `packages/contracts/openapi.yaml` or
`openapi.json`. The document is at `packages/contracts/openapi/api-v1.yaml`. Same wrong path as
`scripts/tenant-leak-test.sh:361`. Reported to teammate G in `handoff.md`; `scripts/` is not in
this teammate's paths.

## What would make this a pass

A corpus with a registered document type so an upload can be accepted, a target environment with
all 15 stores reachable and credentialled, then
`scripts/erasure-e2e-test.sh --target <env> --yes` returning 0 with 15/15 stores proven and
14/14 procedure checks passed.
