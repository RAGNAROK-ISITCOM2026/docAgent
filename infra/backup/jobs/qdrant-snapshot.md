# infra/backup/jobs/qdrant-snapshot.md — only when the `qdrant` profile is enabled

> Status: **method specified, executable not written.** `scripts/backup-run.sh` dispatches to
> `infra/backup/jobs/qdrant.sh`, which does not exist. The scope is **optional and off by
> default**. **[NEEDS-HOST]** to execute. Phase: **P2**.

## Contract

| Field | Value |
| --- | --- |
| Scope | `qdrant` — optional, `qdrant` compose profile only |
| Captures | collections, points, payload filters |
| Method | snapshot API |
| Tools | `curl` |
| Env (names) | `QDRANT_URL` |
| Personal data | **yes — vectors are personal data** |
| Size floor | 1024 B |
| Window | daily 03:30 UTC, last, only while the profile is on |

## Vectors are personal data

Not "derived data", not "just numbers". A vector is produced from document content and can be
attacked to approximate that content, so it carries **the same ACL, retention and erasure** as
the document it came from. Everything in this file follows from that:

- the scope is subject to the **erasure replay** on restore;
- a point must be deletable by `tenant_id` + `document_id`, and the replay verifies it with a
  control search expected to return **0** points;
- only documents whose RAG the tenant **enabled** may be indexed, so only those appear here.

## Why it is skipped, not failed, when off

`qdrant` is `SCOPE_OPTIONAL=yes`. With the profile off there is no store to read, and
`backup-run.sh` records the scope as **not applicable** — distinct from both "passed" and
"failed". A scope that does not exist cannot be backed up, and pretending otherwise would put a
false green next to an absent store.

Note the inverse trap: enabling the profile **silently adds a personal-data store that nothing
backs up** until this job exists. Enabling `qdrant` without this job is a retention and erasure
gap, not just a capacity one.

## Capacity gate — read before enabling

Enabling the `qdrant` profile **breaks the free-RAM floor**: base + `qdrant` commits 7360m of
8192m, leaving 832m against a 1024m floor (`../../capacity/budget.md` §3). The profile is not a
flag to flip; it requires a documented re-budget, and the expected answer is to **move Qdrant
off-VPS** — which is itself gated on the off-VPS checklist including **proven erasure**
([`../../observability/offvps-checklist.md`](../../observability/offvps-checklist.md)).

## Verification

1. Parse the snapshot manifest.
2. Compare **point count per collection** against the manifest.
3. Record per-collection counts for `verify-counts` (restore step 10).

## P2 acceptance — not met

The plan item is *"verify point deletion survives a restore plus erasure replay."* That means:
erase a document, restore an archive taken **before** the erasure, replay, then confirm the
control search returns 0 points. Never run until the P0 drill passes. **[NEEDS-HOST]**

## Logging

`correlation_id`, scope, duration, archive bytes, collection name, point count, outcome.
**Never** a vector, a payload value, a document id tied to content, or a chunk of text.

## Related

- [`../scope.md`](../scope.md) · [`../retention.md`](../retention.md) · [`../restore/erasure-replay.md`](../restore/erasure-replay.md)
- [`../restore/runbook.md`](../restore/runbook.md) step 8 · [`../../capacity/budget.md`](../../capacity/budget.md) §3
- [`../../../docs/runbooks/14-move-qdrant-or-observability.md`](../../../docs/runbooks/14-move-qdrant-or-observability.md)
