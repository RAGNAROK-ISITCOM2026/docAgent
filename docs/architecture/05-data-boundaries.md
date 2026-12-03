# 05 — Data boundaries

> Spec sections: 09, 08A
> Status: **specified; schema and client code exist. No store has been brought up, and no
> encryption at rest has been verified** — which by the fail-closed rule means no real documents.
> Phase: P0 (Qdrant in P2)

## Source of truth

**PostgreSQL, for everything.** Every other store is derived and must be rebuildable from it plus
the object store. If a store disagrees with PostgreSQL, PostgreSQL is right.

## Per-store rules

| Store | Source of truth for | Must **never** hold |
|---|---|---|
| **PostgreSQL** | Tenants, users, roles, ACL and ACL version, documents, versions, provenance, sensitivity, jobs, runs, run events, audit trail, rights requests, retention state | Document bytes. Provider API keys in plaintext. Any column holding personal data that is absent from the retention and erasure tables. |
| **VersityGW** (object) | Document bytes and rendered exports | Anything needed to answer an authorization question. ACL decisions are never read from object metadata. |
| **Redis** | Nothing. **Cache only.** | Any value without a TTL. Any entry whose key omits `tenant_id` + `user_id` + ACL version + corpus — without that key, no cache. Document content as a durable record. |
| **RabbitMQ** | Nothing. Durable handoff only. | Document content or excerpts. Personal data of any kind. **References only.** |
| **Qdrant** (optional, P2) | Nothing — a derived index | ACL truth. Version truth. Vectors for a corpus whose RAG the tenant has not enabled. |

## Redis key rule

A cache key must contain `tenant_id`, `user_id`, the ACL version, and the corpus. An entry that
would survive an ACL change is an inter-tenant leak waiting to happen; including the ACL version
makes the old entry unreachable instead of wrong. TTL is always set — there is no indefinite entry.

## Vectors are personal data

An embedding derived from a document inherits that document's ACL, retention period, and erasure
obligation. Index only corpora whose RAG the tenant enabled. An erasure that removes the document
and leaves the vectors is not an erasure.

## Adding a store or a column

Every new store or column holding personal data is added to the retention and erasure tables in
[`../compliance/`](../compliance/README.md) **in the same change**. A change that adds personal
data without that entry is incomplete, and the end-to-end erasure test is what proves it: after
erasure, no trace of the test document in any active store.

Never report "erased" without proof. A failed store leaves the request open and access blocked.

## Migration ownership

`packages/db/migrations/` owns the PostgreSQL schema. This document is the reference for which store owns
what; the migration files are the reference for how the owned schema is shaped. They must agree,
and the agreement is checked in the same change.

## Fail closed

No verified encryption at rest ⇒ no real documents. **This condition is unmet today**: nothing has
been brought up, so nothing has been verified. Any store holding real tenant documents before that
verification violates the rule.

## Related

- [`06-interservice-rules.md`](06-interservice-rules.md) · [`08-trust-boundaries.md`](08-trust-boundaries.md)
- [`09-capacity-model.md`](09-capacity-model.md) — what each store costs in the 8 GB envelope
- [`../compliance/README.md`](../compliance/README.md) · [`../../infra/README.md`](../../infra/README.md)
