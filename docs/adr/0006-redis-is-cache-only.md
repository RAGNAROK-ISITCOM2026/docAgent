# 0006 - Redis is cache-only, with a mandatory TTL and an ACL-scoped key
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, backend lead, security reviewer, privacy officer
Spec sections: 02A, 05, 08, 09, 11
Phase: P0

## Context

Section 09 gives Redis a narrow role and an unusually prescriptive key contract: query and retrieval
cache, rate limits, small TTL locks and a progress cache, with *"Clé obligatoire : tenant_id +
user_id + version ACL + corpus ; TTL toujours défini ; invalidation si l'ACL change. Sans cette clé,
pas de cache."* The "do not store here" column is equally explicit: *"Jobs durables, historique
officiel ou session d'identité en clair."*

The key composition is a security control, not a naming convention. A cache keyed only by query and
tenant will serve one user's authorised result to another user in the same tenant, and a cache that
survives an ACL change will serve a result the caller may no longer read — a cross-user leak
produced by an optimisation. Including the ACL version is what makes a permission change invalidate
the cache by construction: the old key is simply never asked for again.

The "no durable jobs" rule is the counterpart of section 02A's communication contract, where
RabbitMQ carries long durable work and *"Redis accélère les notifications mais n'est pas la source
de vérité"*. Redis is memory-capped on this host per section 11, so anything in it must be
survivable loss.

This is one of the places where the repository is *implemented* rather than merely specified.
[`../../services/api/app/core/cache.py`](../../services/api/app/core/cache.py) enforces both halves
in code: the module docstring states that without `tenant_id + user_id + ACL version + corpus` in
the key there is no caching at all, `scoped_key()` refuses to build a key without a namespace and a
suffix, and `MAX_TTL_SECONDS` is 3600 — the one-hour ceiling the retention table sets for the cache.
Enforcing the shape in the cache module rather than in each caller is what stops the twentieth
call site from being the one that forgets.

## Decision

Redis is used only as an ephemeral cache, rate limiter and short-lock store, with every key composed
of `tenant_id`, `user_id`, the ACL version and the corpus, and every entry carrying a TTL of at most
one hour; anything durable, authoritative or identity-bearing in plaintext goes elsewhere.

## Options rejected

- **Redis as a job queue** — would make durability depend on a memory-capped cache under an eviction
  policy. Section 02A assigns durable work to RabbitMQ with ack, bounded retry and a DLQ; a job lost
  to an eviction is a document that was never processed and nobody was told about.
- **Redis as the run-event log or approval history** — section 09 names *"historique officiel"* as
  forbidden. Approvals and run state are audit material and belong in PostgreSQL
  ([`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md)),
  where they can be retained for the audit period and pseudonymised on erasure.
- **Plaintext identity sessions in Redis** — forbidden by section 09 in the same column. Session
  handling belongs at the identity edge
  ([`0001-tinyauth-over-keycloak.md`](0001-tinyauth-over-keycloak.md)).
- **A simpler key without the ACL version** — the cheap version of this decision, and the one that
  leaks. An ACL change would leave authorised-looking entries addressable by exactly the key a later
  request computes. Cache invalidation on permission change is not reliably retrofittable; keying it
  in is.
- **A key without `user_id`, scoped to the tenant only** — leaks within a tenant, which is the leak
  people forget to test for. Corpus-level and document-level grants differ between an `editor` and a
  `reader` in the same tenant.
- **Entries with no TTL, evicted under memory pressure instead** — makes the retention period of a
  personal-data cache depend on traffic. Section 08A-F caps the cache at one hour; eviction is a
  backstop, not a retention mechanism.

## Consequences

**Easier.** Redis can be sized small and flushed at will: losing the entire cache costs latency and
nothing else, which keeps an incident response simple
([`../runbooks/06-redis-eviction.md`](../runbooks/06-redis-eviction.md)). A permission change needs
no cache sweep, because the new ACL version simply addresses different keys.

**Harder.** Cache hit rates are lower than a coarser key would give, since the cache is partitioned
per user and per ACL version. That is the price of the control and it is not negotiable downwards.
Every new cached value also has to justify its key and its TTL, which is friction by design.

**Must now be watched.**
- Memory usage against the cap, and eviction counts, which signal that something is caching more
  than it should: [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md).
- That no call site bypasses `scoped_key()`. A direct Redis client call with a hand-built key is the
  realistic failure mode of this ADR.
- TTLs actually set, bounded by one hour.
- Cache behaviour across an ACL change, as a test rather than as reasoning.

## Compliance impact

Cached query and retrieval results contain personal data, so Redis is a store in its own right: it
appears in the retention table with a maximum of one hour and in the erasure table with *"Suppression
des clés du document, TTL en secours"* — a deliberate ordering, since explicit key deletion is the
action and TTL is only the fallback. See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

The one-hour ceiling is what keeps the cache from quietly becoming a second, unerasable copy of the
corpus. It also bounds the window in which a restriction request under section 08A-H (*"Document
gelé : ni LLM, ni RAG, ni export"*) could still be served from cache — which is why freezing a
document deletes its keys rather than waiting for them to expire.

Redis runs on the VPS, so this decision adds **no sub-processor, no transfer and no DPIA screening
change**. Encryption at rest applies to its volume per section 09.

## Verification

- [`../../services/api/app/core/cache.py`](../../services/api/app/core/cache.py) — the key shape and
  the TTL ceiling, enforced in one place.
- [`../../services/api/tests/unit/`](../../services/api/tests/unit/) and
  [`../../services/api/tests/security/`](../../services/api/tests/security/) — key composition, TTL
  bounds and the behaviour of a stale ACL version, run by
  [`../../scripts/test-unit.sh`](../../scripts/test-unit.sh) and
  [`../../scripts/test-security.sh`](../../scripts/test-security.sh).
- [`../../scripts/tenant-leak-test.sh`](../../scripts/tenant-leak-test.sh) — the inter-tenant check
  that a cache must not undo.
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — no trace of the test
  document in any active store, the cache included.
- [`../runbooks/06-redis-eviction.md`](../runbooks/06-redis-eviction.md) — the operational response.

## Related

- [`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md) —
  where durable state and official history live
- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — the other store that is never authoritative
  for ACL
- [`../../services/api/app/core/README.md`](../../services/api/app/core/README.md) — cache, context
  and settings
- [`../../db/README.md`](../../db/README.md) — the role of each store (spec 09)
