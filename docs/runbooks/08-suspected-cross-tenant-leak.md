# 08 - Suspected cross-tenant leak
Status: untested
Severity: SEV1

> Deployment unit: api, edge-auth, redis, qdrant, worker-agent
> Spec sections: 08A, 09, 12
> Phase: P0

**State: written, never executed.** No stack has been started and
`scripts/tenant-leak-test.sh` has never run against anything. This procedure is unproven; rehearse
it on a non-production target before you need it.

**Order is the whole runbook: freeze, preserve, scope, then remediate.** A restart, a redeploy, a
`FLUSHDB` or a log purge destroys the only record of what was read by whom — and without that
record you cannot tell a tenant whether their documents were exposed. Remediating first turns a
containable incident into an unquantifiable one.

**You never need document content to investigate this.** The finding is an identifier mismatch: a
`document_id` belonging to tenant A was returned to a session belonging to tenant B. Reading the
document to "confirm the leak" is a second unauthorised access, performed by you, and it is
recorded in the audit log as such.

## Symptoms

- A user reports seeing a document, a search result, an Evidence Pack passage or an export that is
  not theirs.
- `security-audit` dashboard: an ACL-refusal or auth-denied spike, or — worse — a drop where
  refusals were expected.
- `scripts/tenant-leak-test.sh` goes red in CI.
- A Redis key observed without `tenant_id`, `user_id`, the ACL version or the corpus
  ([`06-redis-eviction.md`](06-redis-eviction.md) check 4).
- A retrieval result whose `document_id` does not belong to the requesting `tenant_id`.
- A DLQ message or a replayed job referencing another tenant
  ([`05-rabbitmq-dlq-triage.md`](05-rabbitmq-dlq-triage.md)).

## Impact

Assume the worst until scoped: a confirmed cross-tenant read is a **personal-data breach** and
starts the clock in [`11-data-breach-response.md`](11-data-breach-response.md). Treat *suspected*
as SEV1 too — the cost of freezing wrongly is an outage; the cost of not freezing is more exposure.

Surfaces that can leak, all of which are checked **before** read / retrieval / export / approval
and re-checked **after**:

| Surface | How it leaks |
| --- | --- |
| API read / list | missing tenant filter on a query, or an ACL check only before the read |
| Retrieval / RAG | a vector search without the `tenant_id` filter; Qdrant is never the ACL source of truth |
| Export | an export link that outlives the ACL that authorised it |
| Approval / review | a reviewer queue assembled without the tenant filter |
| Cache | a Redis key missing `tenant_id`, `user_id` or the **ACL version** — a hit across an ACL change |
| Identity | `edge-auth` accepting forged `Remote-*` headers, so the caller chooses their own tenant |

## Checks

Read-only and ordered. **Do not skip to Actions, and do not restart anything.**

1. **Pin the claim to identifiers.** From the report, establish: the reader's `tenant_id` and
   `user_id`, the `document_id` seen, the `correlation_id` of the request, and the time. Ask the
   reporter for the document **identifier**, not a screenshot and not the content. If they already
   sent content, do not forward it, do not paste it into the ticket, and record only that content
   was received and where it is held.
2. **Resolve ownership from the source of truth.** Counts only:
   ```
   select count(*) from documents where document_id = :document_id and tenant_id = :reader_tenant_id;
   select tenant_id from documents where document_id = :document_id;
   ```
   Count 0 on the first query with a different `tenant_id` on the second is the confirmation. That
   is the whole proof — no content required.
3. **Read the audit trail for that `correlation_id`.** `audit_log` carries `actor_pseudonym` and
   `source_ip_prefix_hmac`. Resolving a pseudonym to a person needs the **`auditor`** role and is
   itself logged; request it, do not improvise.
4. **Establish whether the ACL check ran at all.** Look for the pre-check and the post-check
   results on the request path. A read with a pre-check pass and no post-check is a code defect; a
   read with no check is a missing filter.
5. **Check the identity layer.** If `edge-auth` accepted client-supplied identity headers, every
   other control downstream was working on a lie.
   ```
   scripts/smoke-test.sh --json
   ```
   The assertion that matters: an anonymous request forging `Remote-User` / `Remote-Groups` on the
   protected route is **denied**. If that fails, this is also an authentication bypass — SEV1 to
   security immediately, and stop serving documents.
6. **Check the cache key shape.** Names only, never values
   ([`06-redis-eviction.md`](06-redis-eviction.md)):
   ```
   docker compose -p docagent exec redis redis-cli --scan --count 100 | head -50
   ```
7. **Check the vector store if RAG is enabled.** Vectors are personal data with the same ACL,
   retention and erasure as their document. Confirm the search filter carries `tenant_id` and that
   point payloads are scoped. Qdrant is **never** the source of truth for ACL or versions, so a
   correct Qdrant answer does not exonerate the API, and a wrong one does not excuse it.
8. **Reproduce the class of defect — on a non-production target only.**
   ```
   scripts/tenant-leak-test.sh --list-attacks
   scripts/tenant-leak-test.sh --list-surfaces
   scripts/tenant-leak-test.sh --list-controls
   scripts/tenant-leak-test.sh --target <staging> --yes --json
   ```
   The list modes are introspection: they assert nothing and emit no result object. Narrow with
   `--category read|list|retrieval|export|approval|...`. Running it against production requires
   `--yes` **and** `--i-understand-production`, and it attacks **real tenant data** — so do not,
   during an active incident, add a second set of unauthorised access attempts to the audit log you
   are trying to read. Reproduce on staging.

## Actions

Smallest reversible step first — but step 1 comes before every other consideration.

1. **Freeze the affected scope. Fail closed.** Block read / retrieval / export / approval for the
   implicated tenants or the implicated route. An outage is recoverable; further exposure is not.
   Expected observation: requests on the affected surface are refused, and the refusals appear in
   the audit log.
2. **Preserve evidence before touching a container.** Capture, in this order, into a location that
   survives a restart:
   - `audit_log` rows for the window (identifiers and pseudonyms as stored — do not resolve them
     into the ticket);
   - container logs for `api`, `edge-auth`, `worker-agent` over the window;
   - the request/response **metadata** for the leaking call: route, status, `correlation_id`,
     header **names**;
   - Redis key **patterns** and Qdrant filter definitions;
   - the deployed digest set and the merged compose configuration.

   Container logs rotate and Alloy ships continuously. **Capture before remediating** — this is the
   step people skip, and it is the one that decides whether the breach assessment is possible.
3. **Revoke anything that is already out.** Export links for the affected documents, and the
   sessions of the implicated reader. Expected observation: the export link returns a refusal, not
   a stale object.
4. **Invalidate the cache, narrowly.** Delete by tenant prefix; bump the ACL version so no
   pre-change key can hit. Do **not** `FLUSHALL` during peak — see
   [`06-redis-eviction.md`](06-redis-eviction.md) for why that can cascade into an API outage.
5. **Scope the exposure, in counts.** How many `document_id`s, from how many `tenant_id`s, read by
   how many `user_id`s, over what window. Counts and identifier sets are the deliverable; content
   is never part of the scope report.
6. **Fix the defect in a tracked change, with a test.** The inter-tenant test is part of the suite,
   not an extra: the regression goes into `scripts/tenant-leak-test.sh`'s attack matrix so this
   class cannot return silently. Deploy through
   [`01-deploy-and-rollback.md`](01-deploy-and-rollback.md).
7. **Release the freeze only when the test proves the fix.** Expected observation:
   `scripts/tenant-leak-test.sh --target <staging> --yes --json` green including the new case,
   `scripts/smoke-test.sh --json` green, and the audit log showing refusals where refusals belong.
8. **Never remediate by widening access, disabling a check, or deleting the audit rows that
   embarrass you.** No runbook here may disable a privacy or security control to restore service.

## Rollback

| Action | How to undo |
| --- | --- |
| 1 — freeze | Release — but only after step 7 passes, never because a tenant asked |
| 3 — links and sessions revoked | Re-issue normally; a revoked export link is never reinstated |
| 4 — cache invalidated / ACL version bumped | Nothing to undo; the cache repopulates. The version bump is one-way by design |
| 6 — code fix | Roll back the digest set; the freeze must go back on if you do |

**Point of no return: remediating before the evidence is captured.** Once `api` or `edge-auth` is
restarted or redeployed, the in-memory and un-shipped log state is gone and the scope of the read
becomes unknowable. An unknowable scope must be reported as the **worst plausible** scope in
[`11-data-breach-response.md`](11-data-breach-response.md) — you will have made the notification
larger, not smaller.

Second point of no return: **confirming a confirmed leak.** Once a cross-tenant read is established
on identifiers, this is a breach and the 72-hour assessment in [`11`](11-data-breach-response.md)
has started. You cannot un-start it by finding that the exposure was small.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| Suspicion raised at all | security + DPO, **immediately, SEV1** | reader `tenant_id`/`user_id`, `document_id`, owning `tenant_id`, `correlation_id`, time window |
| Confirmed cross-tenant read | DPO, SEV1 | [`11-data-breach-response.md`](11-data-breach-response.md); the 72-hour clock runs from awareness |
| Forged identity headers accepted at the edge | security, SEV1 — stop serving documents | the forged header **names**, the proxy variant, the config revision |
| A Redis key missing a composite segment | security, SEV2 → SEV1 if a hit is evidenced | the key **pattern** only |
| Qdrant returning unscoped points | security + DPO, SEV1 | the collection, the filter used, the point **count** |
| Pseudonym resolution needed | `auditor` | the access is itself logged; record why it was needed |
| Affected tenants must be told | `tenant_admin` of each tenant, via the DPO | counts and identifiers; never the content that leaked |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- The identifier triple that proves or disproves the leak: `document_id`, owning `tenant_id`,
  reading `tenant_id`/`user_id` — plus `correlation_id` and the UTC window.
- `audit_log` rows for the window, **as stored** (pseudonymised). Do not write a resolved identity
  into the incident file; reference the `auditor` access that resolved it.
- Container logs for `api`, `edge-auth`, `worker-agent` over the window, captured before any
  restart, with the capture time recorded.
- `scripts/smoke-test.sh --json` and `scripts/tenant-leak-test.sh --json` (staging) before and
  after the fix.
- Redis key **patterns** and the ACL version before and after the bump.
- The exposure scope as **counts**: documents, tenants, readers, duration.
- The deployed digest set, the defect, the fix commit, and the new test case.

Retention: with the breach register in [`../compliance/`](../compliance/) — minimum 36 months
alongside the `erasure_register` evidence horizon; the audit log itself is retained 12 months under
the legal-obligation basis.

**Evidence carries identifiers only.** Never the leaked document, never an excerpt, never a
filename, never an email, never a screenshot of a document. A runbook that tells an operator to
paste the leaked value into a ticket creates a second leak — in a system that usually has a longer
retention and a wider audience than the one that leaked. If you believe the incident cannot be
understood without content, say that in the escalation and stop.
