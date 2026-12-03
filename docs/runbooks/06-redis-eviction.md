# 06 - Redis eviction and cache-miss storms
Status: untested
Severity: SEV3

> Deployment unit: redis, api
> Spec sections: 09, 11
> Phase: P0

**State: written, never executed.** No cache key has ever been written on this stack.

Start from the right premise: **eviction is expected behaviour, not data loss.** Redis is
**cache-only**; it holds nothing that is a source of truth, which is exactly why
`REDIS_MAXMEMORY_POLICY` is `allkeys-lru`. An eviction alert is a capacity signal. The two real
incidents hiding behind it are different and more serious:

1. **A key with no TTL** — then it is not a cache, and something is treating Redis as storage.
2. **A key whose name is missing part of the composite** — the key must include
   `tenant_id` + `user_id` + **ACL version** + corpus. Without that, a cache hit across an ACL
   change is an **inter-tenant leak**, and this stops being SEV3.

## Symptoms

- `evicted_keys` rising in the Redis metrics; `used_memory` pinned at the ceiling.
- A cache-miss storm: API latency up, PostgreSQL connection count up, no change in request rate.
- Redis restarting — at a 192m `mem_limit` with swap disabled, that is a clean OOM kill.
- A user reports seeing stale data after a permission change — **treat that as symptom 2 above and
  go to [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) first.**

## Impact

| Setting | Variable | In force |
| --- | --- | --- |
| Container limit | — | 192m (16m of it tmpfs), swap disabled |
| Cache ceiling | `REDIS_MAXMEMORY` | 128mb |
| Eviction policy | `REDIS_MAXMEMORY_POLICY` | `allkeys-lru` |

128mb inside a 192m limit leaves room for the process and the tmpfs. Eviction costs latency, not
correctness: every miss is a read from PostgreSQL, which has `POSTGRES_MAX_CONNECTIONS` 60 and an
`api` pool of 20. A full flush at peak therefore moves the problem to the database, not away from
it. That is the whole risk of this runbook's main action.

## Checks

Read-only and ordered. **Two prohibitions apply to every command here.**

- **Never run `KEYS *`** — it blocks the single-threaded server. Use `SCAN`.
- **Never run `GET`, `HGETALL`, `LRANGE` or `--bigkeys` output inspection on a real key.** A
  cached read result *is* document content. You can diagnose this entire incident from key
  **names**, TTLs and counters.

1. **Memory and eviction counters.**
   ```
   docker compose -p docagent exec redis redis-cli INFO memory
   docker compose -p docagent exec redis redis-cli INFO stats | grep -E 'evicted_keys|keyspace_'
   ```
   `keyspace_hits` vs `keyspace_misses` tells you whether this is a storm or a quiet eviction.
2. **Confirm the ceiling and the policy are what the contract says.**
   ```
   docker compose -p docagent exec redis redis-cli CONFIG GET maxmemory
   docker compose -p docagent exec redis redis-cli CONFIG GET maxmemory-policy
   ```
   Anything other than `allkeys-lru` here is a misconfiguration: `volatile-*` policies can refuse
   writes when nothing is evictable, which turns a cache into an outage. `noeviction` would do
   the same.
3. **Check the TTL discipline — the first real defect.** Sample key names and their TTLs; a `-1`
   is a key with no expiry.
   ```
   docker compose -p docagent exec redis redis-cli --scan --count 100 | head -50
   # for a sampled NAME:
   docker compose -p docagent exec redis redis-cli TTL '<key-name>'
   ```
   Every key must have a TTL. A `-1` is a bug in the caller, not a Redis setting.
4. **Check the key shape — the second real defect.** The composite is
   `tenant_id` + `user_id` + ACL version + corpus; `scripts/erasure-e2e-test.sh` expects the
   pattern `docagent:{tenant_id}:*:{document_id}:*`. Read the **names** and confirm every segment
   is present. A key missing `tenant_id`, `user_id` or the **ACL version** is a leak vector:
   escalate to [`08`](08-suspected-cross-tenant-leak.md) rather than tuning memory.
5. **Measure the blast radius on the database side.**
   ```
   scripts/vps-capacity-probe.sh --json
   ```
   If `postgres` is also near its 1024m row, a flush will make things worse before better:
   [`04-api-memory-pressure.md`](04-api-memory-pressure.md).
6. **Check for an ACL-version bump.** A legitimate permission change invalidates a whole key
   family at once and *looks* like a miss storm. That is the design working.

## Actions

Smallest reversible step first.

1. **If eviction is steady and hit rate is acceptable, do nothing and record it.** This is a
   calibration data point for `infra/capacity/thresholds.md`, not an incident.
2. **If a key has no TTL, fix the caller.** The rule is absolute: TTL always set, and without the
   composite key the code **must not cache at all**. Deleting the offending keys by prefix is the
   stop-gap; the fix is a tracked change in the caller. Expected observation: after redeploy, no
   sampled key returns TTL `-1`.
   ```
   # targeted, by prefix, never FLUSHALL
   docker compose -p docagent exec redis redis-cli --scan --pattern 'docagent:<tenant_id>:*' \
     | xargs -r -n 100 docker compose -p docagent exec -T redis redis-cli DEL
   ```
3. **Engage back-pressure before any bulk invalidation.** A flush at peak sends every read to a
   pool of 20 connections. Shed first, flush second. Expected observation: queue refusals are
   typed, API latency stabilises before the flush.
4. **Flush the smallest scope that restores correctness.** Per tenant prefix, then per database,
   then — last — the whole instance.
   ```
   docker compose -p docagent exec redis redis-cli FLUSHDB    # scope of last resort
   ```
   Expected observation: `used_memory` drops, `keyspace_misses` spikes then settles, PostgreSQL
   connection count stays under its ceiling. If connections hit 60, you flushed too wide.
5. **Do not raise `REDIS_MAXMEMORY` to stop eviction.** 128mb was chosen to fit inside 192m with
   the process and tmpfs. Raising it OOM-kills the container instead of evicting — strictly worse.
   Any change updates `infra/capacity/thresholds.md` and the compose file in the same change, and
   must be re-summed against the 1024m host floor.
6. **Never switch the policy to `noeviction` or a `volatile-*` policy** to "preserve" cache
   entries. Nothing in Redis is worth preserving, and both choices can make writes fail.
7. **Never widen a key to improve the hit rate.** Dropping the ACL version or the `user_id` from a
   key will raise hit rate and create a cross-tenant leak. There is no acceptable trade here.

## Rollback

| Action | How to undo |
| --- | --- |
| 2 — keys deleted by prefix | Nothing to undo; the cache repopulates from PostgreSQL. |
| 3 — back-pressure | Disengages as queue depth falls below 200. |
| 4 — `FLUSHDB` | **Nothing to undo, and nothing is lost** — but the miss storm it causes cannot be recalled. |
| 5 — ceiling change | Revert the compose file and `infra/capacity/thresholds.md` together. |

**Point of no return: there is none for the data** — that is the whole point of a cache-only store,
and it is worth saying plainly so nobody hesitates to flush out of fear of data loss.

The point of no return is for **availability**: a `FLUSHALL` during peak load can saturate the
PostgreSQL pool and cascade into an API outage that you cannot undo by re-warming. Flush narrow,
with back-pressure engaged, and never during an active OCR drain.

One real irreversible mistake exists here: **TTL expiry is not erasure.** If an erasure request is
in flight, cache entries must be **deleted by key prefix**, and waiting for a TTL is not a proof.
See [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md) and store `redis` in
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| A key name lacks `tenant_id`, `user_id`, the ACL version or the corpus | security + DPO, **SEV1** | the key **pattern**, never a key value: [`08-suspected-cross-tenant-leak.md`](08-suspected-cross-tenant-leak.md) |
| A user saw data after losing access to it | security + DPO, **SEV1** | the ACL version in play, the request `correlation_id` |
| Keys with TTL `-1` found | platform owner, SEV2 | the key prefix and the owning service; the caller is the defect |
| Flush caused a PostgreSQL connection saturation | platform owner, SEV2 | pool counters, `vps-capacity-probe.sh --json` |
| Redis OOM-killed repeatedly | platform owner, SEV2 | `INFO memory`, the compose row, [`04-api-memory-pressure.md`](04-api-memory-pressure.md) |
| Cache entries survive an erasure | DPO, **SEV1** | [`10-erasure-job-stuck.md`](10-erasure-job-stuck.md); never report erased without proof |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- `INFO memory` and `INFO stats` at onset and recovery: `used_memory`, `evicted_keys`,
  `keyspace_hits`, `keyspace_misses`.
- Hit rate before and after any flush, and the scope flushed.
- **Key patterns** observed, with the segments present or missing — never a key value, never a
  cached value. A sampled key name can itself contain a `document_id`; that is an identifier and
  is allowed. Anything beyond identifiers is not.
- TTL findings: how many sampled keys returned `-1`, and which service owns them.
- PostgreSQL connection count and API P95 during the miss storm.
- Any config change with file, old value, new value, author.

Retention: 12 months with the incident record; a key-shape defect is retained with the security
finding it produced. **Names, counts and identifiers only** — never a cached value, which is
document content by definition.
