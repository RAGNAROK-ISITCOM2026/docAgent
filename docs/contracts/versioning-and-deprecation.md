# Versioning and deprecation — SemVer rules, support window, migration notes

> Deployment unit: n-a
> Spec sections: 12
> Phase: P0

**Status: the rules are in force from the first endpoint; no deprecation has yet been issued.**
The normative text is `../../packages/contracts/README.md` section 5. This document **restates**
it and adds the review procedure around it. Where the two differ, that README wins and this
document is a bug.

Current package version: `VERSION` = **1.0.0**. The HTTP surface is `/api/v1`.

## 1. What is versioned, and separately

| Thing | Versioned by | Changes when |
| --- | --- | --- |
| The contract package | `packages/contracts/VERSION` (SemVer) | any schema or OpenAPI change |
| The HTTP surface | the `/api/v1` path prefix | only on a breaking change to the REST surface |
| The OpenAPI document | `info.version` in `api-v1.yaml` (currently `1.0.0`) | tracks the package |
| A Document IR payload | `ir_version`, a required root field | the IR shape changes |
| A workflow | `workflow_version` in `execution-plan.json` and `invocation`, `^\d+\.\d+\.\d+$` | the workflow changes |
| A ruleset | `version` in `auditor.in.json#/properties/ruleset` | the rules change |
| An export manifest | `contract_version`, required | the package version at export time |

Two of these deserve emphasis. `ir_version` means a stored IR can be read years later against the
rules that produced it. `export-manifest.contract_version` means an exported artifact records which
contract validated it, so an export is auditable after the contract has moved on.

## 2. SemVer rules for the contract package

**MAJOR** — a breaking change:
- a field removed;
- a type narrowed (a widened `maxLength` is additive; a reduced one is breaking);
- an enum value removed from a closed enum;
- a **required** field added;
- `additionalProperties` tightened on a shape a producer already populates;
- a new `not`/`anyOf` guard that rejects a payload previously accepted.

**MINOR** — backward compatible:
- an optional field added;
- a new value in an open enum;
- a new endpoint, a new event name, a new error code;
- a new schema file.

**PATCH** — documentation and `description` changes only.

**Backward compatibility.** A consumer built against `X.Y` must keep working against `X.Y+n`.
**Unknown fields are ignored by consumers, never rejected** — which is a rule about *consumers*,
not about schemas: the schemas themselves stay strict (`additionalProperties: false` on inputs the
server validates) so an injected field cannot smuggle an instruction or a tool request.

## 3. The two rules that are easy to get wrong

- **Tightening a guard is MAJOR, even when it is a security fix.** Adding a name to
  `_queue-envelope.json#/$defs/noContentFields`, or to
  `execution-plan.json#/$defs/grantsNothing`, rejects messages that previously validated. It is
  still the right change; it is still MAJOR, and it still needs a migration note. A security fix
  is not exempt from being announced — it is the change most worth announcing.
- **Adding a required field to an *output* is as breaking as to an input.** `structurer.out.json`
  requires `fallback_used` and `outcome`; a producer that does not emit them is broken by the
  schema. See [`agent-contracts.md`](agent-contracts.md) section 9 for the live case.

## 4. Deprecation

1. **Mark** the field or operation `deprecated: true`, with the **date** and the **replacement**.
2. **Keep** it for at least one MINOR cycle *and* the documented support window.
3. **Remove** it only in a MAJOR version, with a migration note.

**Support window.** One MINOR cycle minimum, and never shorter than the longest retention window
of the data the field carries — a field referenced by a stored export manifest or a journal row
cannot be removed while something still has to be able to read it. A removal that would make an
existing stored artifact unreadable is not a deprecation, it is data loss.

**No silent change of meaning.** Reusing a field name for a different meaning, changing a unit,
changing a default, or changing which provider or region a value implies is a MAJOR change even
when the JSON type is identical. Specifically: no silent change of region or retention policy, and
no automatic fallback to a provider the tenant has not activated.

## 5. Procedure for a contract change

1. Change the schema in `packages/contracts/`. Not the code first — the schema is the source of
   truth, and `apps/` or `services/` duplicating a shape is a review rejection.
2. Decide MAJOR / MINOR / PATCH against section 2 and bump `VERSION`.
3. Regenerate and commit `generated/ts/` and `generated/python/`. Never hand-edit either; CI
   regenerates and fails on any diff.
4. Write a **review note** in [`review-notes/`](review-notes/) — one per change, with a named
   reviewer and a compatibility verdict. `../../packages/contracts/README.md` line 15 makes the
   note a requirement of the change, not a follow-up.
5. Update the affected document in this folder **in the same change**, and the retention and
   erasure tables in [`../compliance/`](../compliance/) if a new data category is carried.
6. For a deprecation, add the dated entry to
   [`deprecation-notices.md`](deprecation-notices.md).
7. Confirm the `contract-drift` gate is green.

A change that lands without steps 4 and 5 is incomplete regardless of whether CI passed.

## 6. State of the gate

`.github/workflows/ci.yml` runs the `contract-drift` job, conditional on the presence of
`packages/contracts/openapi*`; it executes `scripts/contracts-generate.sh --check`, which stages
and diffs without writing, and `gate-summary` counts a non-success result as a failure and
exits 1. A hand edit under `generated/` is caught by the same gate: the edit makes the regenerated
output differ.

**One thing is still only a repository setting.** Branch protection has to be extended to
*require* the `contract-drift` gate. Until it is, the gate reports and does not block, and this
document must not claim otherwise.

## 7. Gaps

- **`/api/v1` has no documented sunset policy for the prefix itself.** The rules above cover
  fields and operations; nothing yet states how long `v1` is served once `v2` exists.
- **The package version is not asserted anywhere at runtime.** `export-manifest.json` has
  `contract_version` and `document-ir.json` has `ir_version`, but no request, response or queue
  message carries the contract version, so a producer and a consumer on different versions cannot
  detect it on the wire.
- **Three live divergences are already version decisions waiting to be taken**, not tidy-ups:
  the AG-UI event's three definitions ([`sse-and-agui-events.md`](sse-and-agui-events.md)
  section 5), `structurer.out.json` versus `ReportStructure`
  ([`agent-contracts.md`](agent-contracts.md) section 9), and the error enum versus the exception
  hierarchy ([`error-model.md`](error-model.md) section 5). Each needs a MAJOR/MINOR verdict before
  it can be fixed.

## 8. Related

- [`../../packages/contracts/README.md`](../../packages/contracts/README.md) — section 5, the normative rules
- [`contract-register.md`](contract-register.md) · [`deprecation-notices.md`](deprecation-notices.md) · [`review-notes/`](review-notes/)
- [`error-model.md`](error-model.md) — codes are the part a client branches on, so the part least free to change
- [`../adr/README.md`](../adr/README.md) — decisions behind protocol and provider choices
- [`../compliance/`](../compliance/) — retention windows that bound a support window
