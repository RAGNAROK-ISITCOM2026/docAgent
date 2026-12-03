# 0019 - Resource ids are opaque prefixed strings, not UUIDs
Status: accepted
Date: 2026-12-03
Deciders: backend, web, contracts
Spec sections: 03, 09, 12
Phase: P0

## Context

The contract and the code disagreed about the shape of a job id and a run id, and the
disagreement was load-bearing: it refused traffic.

*Specified:* [`../../packages/contracts/openapi/api-v1.yaml`](../../packages/contracts/openapi/api-v1.yaml)
declared `job_id` and `run_id` as `{ type: string, format: uuid }`, both as path parameters and
inside the `Job` and `Run` schemas. Four schema files carried the same declaration:
[`agui-event.json`](../../packages/contracts/schemas/agui-event.json) (four occurrences),
[`evidence-pack.json`](../../packages/contracts/schemas/evidence-pack.json),
[`export-manifest.json`](../../packages/contracts/schemas/export-manifest.json) and
[`privacy.erasure.json`](../../packages/contracts/queues/privacy.erasure.json).

*Implemented:* the API mints `job-<32 hex>` and `run-<32 hex>`
([`jobs/router.py`](../../services/api/app/jobs/router.py) lines 66, 67, 152;
[`documents/router.py`](../../services/api/app/documents/router.py) line 81). Thirty-one Python
files reference the prefixed form, including unit-test fixtures that pass `"run-1"` and
`"job-1"`. The hand-written Pydantic models never enforced `uuid`, because no service imports
the generated models. The contract was therefore aspirational and the code diverged freely.

The web plane, meanwhile, implemented the contract faithfully, and that is what made the
divergence expensive. `isUuid` required the dashed 8-4-4-4-12 form and was used at **eleven**
call sites, not the six the audit counted. Five were worse than a refused route: `lib/agui.ts`
validated `run_id` before accepting an AG-UI frame, so every real frame was discarded and the
run timeline was permanently empty; `app/api/exports/route.ts` rejected every real `run_id`; and
`tests/agui.test.ts` asserted that a non-UUID *must* be refused, encoding the superseded
contract as a passing test. Document ids were never affected: `DocumentId` is already declared
as an opaque bounded string and those routes already used `isId`.

*Deployed:* nothing. This decision is taken before the first deployment, not after one.

## Decision

Job, run and rights-request ids are **opaque prefixed strings** matching the shape the
repository already uses for a tenant id — `{ type: string, minLength: 1, maxLength: 64,
pattern: "^[A-Za-z0-9_-]+$" }` — and the contract moves to match the code.

A client must treat every resource id as opaque: parse nothing out of it, and never derive a
second value from it.

## Options rejected

- **Change the API to mint UUIDs.** It would have left the contract untouched, which is the
  normally correct instinct under contracts-first. It lost on two counts. Blast radius: 31
  Python files and a large share of the API test suite assert the prefixed form, against 5
  contract files and 11 web call sites on the other side. Information: a bare UUID in a log line
  or an audit record cannot be told apart from any other UUID, and the project rules require
  `job_id`, `run_id` and `correlation_id` on every call for audit, so a self-describing prefix
  makes that trail readable without a join.
- **Accept both shapes — a union of `uuid` and the opaque pattern.** Rejected because a contract
  that permits two shapes delegates the choice to whichever component writes first, which is
  exactly how this divergence arose. Two shapes also mean every consumer carries two branches
  forever.
- **Loosen the web check to accept anything.** Rejected outright: it removes a validation that
  refuses a malformed id before any upstream call is made. `isId` still validates.
- **Leave it and document the mismatch.** Rejected: the mismatch is not cosmetic. It refused
  every BFF read of a run, job, report or rights request, and silently emptied the run timeline.

## Consequences

Easier: the API keeps its minting and its tests; the web plane adopts the `isId` that already
sat beside `isUuid`; generated models can finally be adopted by a service without an immediate
pattern failure.

Harder: a reader can no longer assume an id is a UUID, so nothing may store one in a `uuid`
column. Postgres columns for these ids must be `text` with a check constraint — watched by
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md), whose per-table queries name the id
columns, and by `scripts/migrate-check.sh`.

To watch: the drift gate. `scripts/contracts-generate.sh --check` is the only mechanical guard
that the contract and the generated models still agree, and until this change it had never once
reported on the Python side — it failed for an unrelated reason, byte-compiled artefacts under
`generated/`, and was repaired in the same change as this ADR. A second guard now exists on the
web side: a test pins the set of id shapes `isId` refuses.

## Compliance impact

None directly: no store is added, no data moves off the VPS, and no sub-processor is involved.

One indirect obligation is reinforced. An opaque id must stay non-identifying: a prefix plus
random hex carries no personal data, and this ADR forbids deriving an id from a filename, an
email address or any document content, which would turn an identifier into personal data and
pull it into the retention and erasure tables.

## Verification

- `bash scripts/contracts-generate.sh --check` — passes for TypeScript *and* Python; exit 1 on
  any drift between these schemas and the generated models.
- `cd packages/contracts && pytest` — schema parsing, `$ref` resolution and strictness.
- `cd apps/web && bun test tests/` — a `run-<32 hex>` id must reach the upstream call, a
  malformed id must still be refused, and an AG-UI frame carrying a real `run_id` must be
  accepted rather than discarded.
- The transport tests under `services/api/tests/` must round-trip a minted id through
  `GET /jobs/{job_id}` and `GET /runs/{run_id}`.

## Related

- [`README.md`](README.md) - the ADR rules and lifecycle
- [`index.md`](index.md) - the decision index
- [`../contracts/versioning-and-deprecation.md`](../contracts/versioning-and-deprecation.md) - why a shape change is a contract change
- [`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md) - the column-type consequence lands here
