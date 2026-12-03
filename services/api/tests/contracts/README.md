# tests/contracts — the hand-written models, compared against the contract

> Deployment unit: api
> Spec sections: 12, 08
> Phase: P0

## 1. Responsibility

CLAUDE.md §7: `packages/contracts/` is the single source of truth, and Pydantic models are
generated from it. For the models the API actually validates requests against, that was **not
true** — `app/*/schemas.py` is hand-written — and nothing checked them.

`scripts/contracts-generate.sh --check` diffs the **generated** modules against the contract. It
cannot see a hand-written model, so the document and the code could disagree in either direction
while the drift gate stayed green. It did: `JobRequest.kind` was narrowed to `enum: [agent]` in
the contract and left as the 4-member `JobKind` in the API, and `POST /api/v1/jobs` answered
**500 `missing_reference`** for three of its four documented kinds until a transport test called
the route. Teammate A then measured the general shape of the gap: **44 hand-written models, 27
with a same-named generated class, and exactly 1 carrying its own validator** — so these are
overwhelmingly plain shape declarations, which is what a generated model is.

This directory is the check A costed and the lead adopted, landed **before** any conversion, so
the disagreements are known per model rather than discovered one 500 at a time.

**Owns**
- The comparison of every hand-written pydantic model against its generated counterpart.
- The explicit classification of every model that is *not* compared, with the reason.
- The register of real disagreements that exist today, each with an owner.

**Does not own**
- Generated-vs-contract drift — `scripts/contracts-generate.sh --check`.
- Whether a route behaves correctly — `../transport/`.
- The rules the models feed — `../unit/`.

## 2. Planned structure

```
tests/contracts/
  README.md                     # this file
  test_contract_model_drift.py  # 35 tests + 1 decided-not-applied (strict xfail)
```

## 3. Interfaces & contracts

### What is compared, and what is deliberately not

Three axes, each carrying meaning a client can observe:

| axis | why |
| --- | --- |
| field **names** | an app-only field is a response field no client is told about; a contract-only field is a promise the API does not keep |
| the **required** set | which fields a caller must send |
| the admissible **value set** of every enum / `Literal` field | the axis that catches an enum narrowing |

**The third axis is the one that matters, and it is why this module does not stop at the first
two.** `JobRequest.kind` had the same name and the same required-ness on both sides throughout
the defect; only its value set differed. A check comparing names and required-ness alone would
have been **green across the exact defect it was built for**. Two tests state this directly, so
the module cannot be simplified back without them failing.

Two axes are excluded, both as measurements rather than preferences:

- **Raw annotation identity.** Of 122 fields shared between a model and its counterpart, **85
  differ and 37 match** — and the 85 are representational: plain `str` against the generated
  `ResourceId` NewType, `StringConstraints` on one side only, `datetime` against `AwareDatetime`,
  distinct enum classes with equal members. A gate that is 70% noise is a gate somebody deletes.
- **Nullability.** 15 fields are non-optional in the app and `X | None` in the generated model.
  The hypothesis that this is a generator artefact was tested: **0 of the 15 are required in the
  contract**, so the axis is fully determined by the required set and would double-count it.
  `datamodel-code-generator` renders every non-required field as `Optional[...]`.

### Nothing is silently skipped

Every hand-written model lands in exactly one bucket, and a model in none of them **fails**:

| bucket | meaning |
| --- | --- |
| compared | a generated counterpart exists; the three axes must agree |
| `API_ONLY` | no counterpart, correctly — reason recorded per model |
| `NAME_COLLISION` | a generated class shares the name but not the concept |
| `KNOWN_DIFFERENCES` | a real disagreement, recorded with an owner |

A check that passes over what it cannot match would reproduce the blind spot that let the
`JobRequest` defect survive, so `test_every_hand_written_model_is_classified` is the assertion
that makes the rest of the module trustworthy.

`UNIMPORTABLE_MODULES` holds `app.main` alone — it calls `load_settings()` at import time and
declares no model. The entry is **verified**, not trusted: a test asserts it genuinely does not
import and that its reason says it declares no model.

### The one name collision

`app.internal_v1.ClaimVerdict` is a run-**lease** verdict — did this delivery claim the run.
`docagent_contracts.schemas.agents.verifier_out.ClaimVerdict` is the verifier agent's verdict on a
factual **claim** extracted from a document. Unrelated concepts colliding on an English word.
Recorded rather than skipped, so the coincidence stays visible to the next reader.

## 4. Implementation plan

### P0
- [x] Compare names, required set and enum value sets for all 26 matched models
- [x] Total classification, with the unclassified case failing
- [x] `KNOWN_DIFFERENCES` compared for **equality**, so a fix turns this red too
- [x] Verified the check bites, in four ways: the original defect reintroduced (caught), a new
      unclassified model (caught), a recorded difference marked fixed while still real (caught),
      a stale allowlist entry (caught)
- [ ] The seven recorded differences resolved. Not this directory's work — each names its owner.
- [ ] `AguiEvent` moved to the contract's shape. **Decided, not applied** — see below.
- [ ] Conversion of the 27 substitutable models to generated bases. A's three prerequisites: this
      gate first (done), a decision on `frozen=True` in the generated output, and `internal_v1`
      excluded from scope.

### Not in scope
`AclRecord`, `UploadDeclaration`, `DocumentListQuery` and the eight `internal_v1` models should
stay hand-written. A's assessment and the lead's decision on `/internal/v1` both say so, and the
reasons are recorded in `API_ONLY`.

### Generated `RootModel` wrappers are unwrapped, not excluded

`datamodel-code-generator` emits a `RootModel` for a schema that is a `$ref` or a union, so
`docagent_contracts.api_v1.AguiEvent` is `RootModel[ServerEvent]` — a wrapper whose only field is
`root`. Comparing a flat hand-written model against that reports `root` as contract-only and
every real field as app-only, which is noise shaped like catastrophic drift. **This module did
exactly that on its first run**, and it is why the first recorded `AguiEvent` entry claimed the
difference was `sequence` alone.

`_unwrap` resolves the wrapper to its member before comparing. Unwrapping rather than excluding
was the deliberate choice: excluding would have hidden the largest real divergence in the
repository. A wrapper over a union of several models cannot be resolved to one shape and is left
alone, where the `root` mismatch then shows up as an explicit classification rather than a pass.

`AgUiEventAndClientCommand` needs no entry, and the reason is worth stating so nobody adds a dead
one: it exists **only** in `docagent_contracts.schemas.agui_event` and has no hand-written
counterpart. Both allowlists here are keyed on hand-written models, so a generated-only class is
never looked at — and `test_the_allowlists_describe_models_that_exist` would fail on an entry for
a model that does not exist on the app side.

### The one item that is deliberately not passing

`AguiEvent` diverges from `schemas/agui-event.json` by ten contract-only fields:

```
app-only                 : step
contract-only            : agent, emitted_at, job_id, metrics, reason_key, retryable,
                           review_record_id, review_required, state, step_id
required only in contract: correlation_id, sequence
```

**Decision (the lead, 2026-12-03): the contract wins and the app moves.** `step` becomes
`step_id`, `emitted_at` becomes required, `correlation_id` and `sequence` stop being optional.
Reasons: `agui-event.json` is what the generated TypeScript derives from, so `apps/web` and
`lib/agui.ts` already expect that shape; `step_id` matches the repo's `*_id` convention; and
`emitted_at`, `review_required` and `review_record_id` are what a reviewer's audit trail needs.

Not applied, and not for lack of time: `AguiEvent` is `extra="forbid"` and sits on the journal
row, the SSE frame, both WebSocket paths, the command executor and both `/internal/v1` callbacks.
It needs its own change with its own verification.

It is held by **two** mechanisms, because they catch different things:

| mechanism | catches |
| --- | --- |
| the `KNOWN_DIFFERENCES` entry, compared for equality | a **partial** application — fixing `step` alone breaks equality |
| `test_agui_event_..._once_the_decision_is_applied`, `xfail(strict=True)` | the **full** application — it XPASSes, which `strict` makes a hard failure, forcing both the marker and the entry to be deleted together |

Both were verified by simulating the applied decision.

**Why a strict xfail rather than a hard-red suite**, since the instruction was to keep it red:
`scripts/test-unit.sh` gates the per-package coverage floor on this package, so a hard-red
`services/api` would take the floor gate down with it — and, more importantly, would make any
**new** drift invisible, because a second failure in an already-red suite changes nothing on the
console. The gate would stop working in order to remember one item. A strict xfail keeps the
signal, is listed by name in every run's summary, and self-destructs on the fix. If a hard red is
wanted anyway, deleting the marker is a one-line change.

## 5. Rules & constraints

- **Recording a difference is not excusing it.** Every `Drift` carries an owner and a reason over
  80 characters, and the entry must describe a difference that is still real — a fixed one must be
  deleted, not left behind. The count is asserted, so it can go down without ceremony and not up.
- A recorded reason explains the **design** disagreement, not just the fields. `CommandAck` looks
  like six field differences and is one: the contract models both socket reply frames in a single
  schema, while the API types the acknowledgement and leaves the rejection an inline dict. Six
  local field fixes would satisfy this check and leave the rejection frame untyped.
- No model is excluded because it is inconvenient to compare. The only exclusion reasons are "it
  has no schema by design" and "the name collides".
- This module imports `docagent_contracts`, so unlike `../unit/` it is not dependency-free. It
  needs no database, no broker and no network.

## 6. Definition of Done

- [x] Input/output contract documented — the three axes and the two exclusions, with the
      measurements behind each
- [x] Unit tests; the security-relevant case is the enum narrowing, which is covered twice
- [x] Negative controls: four reintroduced failures, each verified to turn the suite red
- [x] No personal data: the module reads field names and enum members, never a value
- [x] Metrics recorded — 26 compared, 14 `API_ONLY`, 1 `NAME_COLLISION`, 7 `KNOWN_DIFFERENCES`
- [x] Runs in CI with no list to update: `pyproject.toml` sets `testpaths = ["tests"]`, and G's
      `tests` job discovers every `pyproject.toml`
- [x] No new store, so the retention and erasure tables are unchanged

## 7. Related

- [`../README.md`](../README.md) — the suite and its four layers
- [`../transport/README.md`](../transport/README.md) — where the `JobRequest` defect was found
- [`../../../../packages/contracts/`](../../../../packages/contracts/) — the source of truth
- [`../../../../scripts/contracts-generate.sh`](../../../../scripts/contracts-generate.sh) — the generated-vs-contract half
