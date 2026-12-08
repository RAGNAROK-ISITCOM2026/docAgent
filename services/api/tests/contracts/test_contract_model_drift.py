"""Every hand-written pydantic model is compared against its generated counterpart.

CLAUDE.md section 7 says `packages/contracts/` is the single source of truth and that Pydantic
models are generated from it. For the models the API actually validates against, that was not
true: `app/*/schemas.py` is hand-written, and `scripts/contracts-generate.sh --check` diffs only
the GENERATED modules under `packages/contracts/generated`. So the document and the code could
disagree in either direction, silently, and the drift gate stayed green while they did.

That is not hypothetical. `JobRequest.kind` was narrowed to `enum: [agent]` in the contract and
left as the 4-member `JobKind` in the API, and `POST /api/v1/jobs` answered 500 for three of its
four documented kinds until a transport test called the route. This module is the general form of
that one guard.

WHAT IS COMPARED, and why it is not "annotations"
-------------------------------------------------
Three axes, each chosen because it carries meaning a client can observe:

1. **field names** — an app-only field is a response field no client is told about, and a
   contract field the app lacks is a promise the API does not keep.
2. **the required set** — which fields a caller must send.
3. **the admissible value set** of every enum / `Literal` field.

Axis 3 is the one that matters most, and it is the reason this module does not stop at names and
required-ness: `JobRequest.kind` has the same NAME and the same REQUIRED-ness on both sides. Only
its value set differed (`{agent, ocr, export, privacy}` against `{agent}`). A check comparing
names and required-ness alone would have been green across the exact defect it was built for.
Measured: `values(JobKind) != values(contract JobRequest.kind)` is True.

Raw annotation identity is deliberately NOT compared. Measured on 2026-12-03: of 122 fields
shared between a hand-written model and its counterpart, **85 have differing annotations and 37
match** — and the 85 are representational, not semantic: plain `str` against the generated
`ResourceId` NewType, `StringConstraints` present on one side, `datetime` against
`AwareDatetime`, and distinct enum classes with equal members. A gate that is 70% noise is a gate
somebody deletes, so this one compares the three things that mean something instead.

**Nullability is also not compared, and that is a measurement rather than a preference.** There
are 15 fields where the app type is non-optional and the generated type is `X | None`. All 15 are
in the same direction and **0 are required in the contract** — the hypothesis was tested. It is
`datamodel-code-generator` rendering every non-required field as `Optional[...]`, so the axis is
fully determined by axis 2 and would double-count it.

NOTHING IS SILENTLY SKIPPED
---------------------------
Every hand-written model lands in exactly one bucket, and a model in none of them **fails**:

* compared against its counterpart;
* `API_ONLY` — no generated counterpart and correctly so, with the reason recorded per model;
* `NAME_COLLISION` — a generated class shares the name but not the concept, recorded with the
  module it comes from so the coincidence is visible rather than compared;
* `KNOWN_DIFFERENCES` — a real disagreement that exists today, recorded per model with its owner.

A check that quietly skips what it cannot match is how the `JobRequest` defect survived, so the
unclassified case is a failure and not a pass.
"""

from __future__ import annotations

import enum
import importlib
import inspect
import pkgutil
import typing
from dataclasses import dataclass, field
from types import ModuleType

import pytest
from pydantic import BaseModel, RootModel

# --- what cannot be imported, and why -----------------------------------------------------------

# `app.main` calls `load_settings()` at import time, which reads the real environment and raises
# `validation_failed` when a required variable is absent. It declares no model. Listed rather
# than caught-and-ignored: an import error anywhere else is a failure, not a skip.
UNIMPORTABLE_MODULES: dict[str, str] = {
    "app.main": "calls load_settings() at import time; declares no model",
}


# --- models with no generated counterpart, correctly ---------------------------------------------

API_ONLY: dict[str, str] = {
    # Bases, not wire shapes.
    "_Model": "shared base carrying model_config; not a schema",
    "_WorkerIdentity": "shared base for the internal callbacks; not a schema",
    # An internal authorization fact, deliberately never serialised.
    "AclRecord": "internal authorization fact; never on any wire, so it has no schema",
    # The OpenAPI document expresses these as parameters, not as component schemas.
    "UploadDeclaration": "multipart form shape; the contract expresses it as parameters",
    "DocumentListQuery": "query-string shape; the contract expresses it as parameters",
    # `Governance` was here until 2026-12-03 and has been REMOVED: the lead's contract fix
    # added `ModelEntry.governance`, so a generated `Governance` now exists and the model is
    # compared like any other. `test_no_api_only_model_has_quietly_gained_a_counterpart` is what
    # caught that, which is the case it was written for.
    #
    # `Verification` followed it out on the same day and by the same route. It was excused here
    # as "the contract declares no schema for it", and that excuse expired: the contract now
    # declares `Verification`, which is also why the recorded `Governance` drift
    # (`app_only_fields={"verification"}`) stopped being real. One contract change resolved both,
    # and the same guard caught both — an allowlist entry whose reason has quietly become false
    # is indistinguishable from a deliberate exemption unless something checks.
    # The internal surface. The lead's decision (handoff A->LEAD 1): `/internal/v1` is a
    # different trust domain, its routes are `include_in_schema=False`, and it is NOT published
    # in api-v1.yaml. These therefore have no generated source BY DESIGN. If a separate
    # `openapi/internal-v1.yaml` ever lands, they move out of this list and into the comparison.
    "CallbackAccepted": "/internal/v1 surface; not published in api-v1.yaml by design",
    "ClaimRequest": "/internal/v1 surface; not published in api-v1.yaml by design",
    "OcrCallback": "/internal/v1 surface; not published in api-v1.yaml by design",
    "OcrResult": "/internal/v1 surface; not published in api-v1.yaml by design",
    "RunCallback": "/internal/v1 surface; not published in api-v1.yaml by design",
    "RunCommandEnvelope": "/internal/v1 surface; not published in api-v1.yaml by design",
    "EvidenceBlock": "/internal/v1 surface (internal_runs.py); not published by design",
    "EvidenceBlocks": "/internal/v1 surface (internal_runs.py); not published by design",
    "RunOutputs": "/internal/v1 surface (internal_runs.py); validates Report/Analysis/Finding",
    "OutputsAccepted": "/internal/v1 surface (internal_runs.py); not published by design",
    "ClaimBody": "/internal/v1 surface (internal_exports.py); not published by design",
    "ClaimAnswer": "/internal/v1 surface (internal_exports.py); not published by design",
    "ArtifactBody": "/internal/v1 surface (internal_exports.py); not published by design",
    "ArtifactAnswer": "/internal/v1 surface (internal_exports.py); not published by design",
    "FinishBody": "/internal/v1 surface (internal_exports.py); not published by design",
    "FinishAnswer": "/internal/v1 surface (internal_exports.py); not published by design",
    "RunLedgerFinish": "/internal/v1 surface; not published in api-v1.yaml by design",
    "RunProgress": "/internal/v1 surface; not published in api-v1.yaml by design",
    "AssistantContext": "/internal/v1 surface (assistant/internal.py); not published by design",
    "AssistantAnswerIn": "/internal/v1 surface (assistant/internal.py); not published by design",
    "AssistantRefusalIn": "/internal/v1 surface (assistant/internal.py); not published by design",
    "ContextTurn": "/internal/v1 surface (assistant/internal.py); not published by design",
    "ContextBlock": "/internal/v1 surface (assistant/internal.py); not published by design",
    "ReplyStored": "/internal/v1 surface (assistant/internal.py); not published by design",
    "_Spend": "shared base for the internal reply bodies' usage counts; not a schema",
    # The findings envelope and the report patch surface were declared in api-v1.yaml 1.4.0
    # (review note docs/contracts/review-notes/0004-report-editor-and-findings.md) and are now
    # compared like every other model.
}


# --- a shared name that is not a shared concept ---------------------------------------------------

NAME_COLLISION: dict[str, tuple[str, str]] = {
    "ClaimVerdict": (
        "docagent_contracts.schemas.agents.verifier_out",
        # Parenthesised so the pair stays a 2-tuple: an implicit concatenation here would read
        # as a forgotten comma, which is exactly what ISC004 is for.
        (
            "app.internal_v1.ClaimVerdict is a run-LEASE verdict (did this delivery claim the "
            "run). "
            "The generated class of the same name is the verifier agent's verdict on a factual "
            "CLAIM extracted from a document. Unrelated concepts colliding on an English word; "
            "comparing them would report drift that is not drift. Recorded rather than skipped "
            "so the coincidence stays visible."
        ),
    ),
}


# --- real disagreements that exist today ----------------------------------------------------------


@dataclass(frozen=True)
class Drift:
    """One recorded disagreement. Compared for EQUALITY, so a fix turns this module red too."""

    owner: str
    reason: str
    app_only_fields: frozenset[str] = field(default_factory=frozenset)
    contract_only_fields: frozenset[str] = field(default_factory=frozenset)
    required_only_in_app: frozenset[str] = field(default_factory=frozenset)
    required_only_in_contract: frozenset[str] = field(default_factory=frozenset)
    value_set_differences: frozenset[str] = field(default_factory=frozenset)


KNOWN_DIFFERENCES: dict[str, Drift] = {
    "CommandAck": Drift(
        owner="LEAD (schemas/agui-event.json) + A (app/realtime/commands.py)",
        reason=(
            "ONE design disagreement, not the six field differences it looks like. The "
            "contract's `CommandAck` models BOTH socket reply frames in a single schema: `type` "
            "admits `command_ack` AND `command_rejected`, which is why `command`, "
            "`correlation_id` and `run_id` are optional there (a rejection carries none of them) "
            "and why `error_code` and `retryable` exist (a rejection carries both). The API "
            "splits the two: `CommandAck` is a typed model for the acknowledgement, and the "
            "rejection is an inline dict literal in `ws_router.websocket_endpoint`'s except "
            "branch -- so the frame that reports a refusal is the one frame on the socket with "
            "no model behind it. Same shape of finding as the raw-journal-row subscribe branch "
            "in the same file. Resolve by deciding whether the contract keeps one union schema "
            "(the API then needs a `CommandRejected` model and a discriminated union) or splits "
            "into two (the contract then gains a second schema and `type` narrows on both "
            "sides). Six local field fixes would satisfy this check and leave the rejection "
            "frame still untyped, which is why the reason is recorded and not just the fields."
        ),
        contract_only_fields=frozenset({"error_code", "retryable"}),
        required_only_in_app=frozenset({"command", "correlation_id", "run_id"}),
        required_only_in_contract=frozenset({"type"}),
        value_set_differences=frozenset({"type"}),
    ),
    "RightsRequestState": Drift(
        owner="LEAD (openapi/api-v1.yaml RightsRequestState) + B (app/privacy/schemas.py)",
        reason=(
            "Three disagreements on an art. 15-22 response. `deadline_at` is app-only (the "
            "statutory one-month deadline, which is the field a data subject most needs). "
            "`access_blocked` and `opened_at` are required by the API and optional in the "
            "contract -- and `access_blocked` is the art. 18 restriction flag, so a generated "
            "client may treat 'the field was absent' as 'access is not blocked'."
        ),
        app_only_fields=frozenset({"deadline_at"}),
        required_only_in_app=frozenset({"access_blocked", "opened_at"}),
    ),
    "StoreErasureState": Drift(
        owner="B (app/privacy/schemas.py)",
        reason=(
            "`state` is required by the contract and defaults to `pending` in the API. The "
            "default is the fail-closed direction, so this is the least urgent of the eight; it "
            "is recorded because a per-store erasure row that omits its state is a row that "
            "reads as 'not yet proven' rather than as malformed."
        ),
        required_only_in_contract=frozenset({"state"}),
    ),
    "Report": Drift(
        owner="A (app/jobs/schemas.py)",
        reason=(
            "`sections` is required by the contract and defaults to `()` in the API, so the API "
            "would accept a Report the contract forbids."
        ),
        required_only_in_contract=frozenset({"sections"}),
    ),
    "ReportSection": Drift(
        owner="A (app/jobs/schemas.py)",
        reason=(
            "`citations` is required by the contract and defaults to `()` in the API. Same shape "
            "as Report.sections; an uncited section is a finding, so the contract is right that "
            "the field must be present even when empty."
        ),
        required_only_in_contract=frozenset({"citations"}),
    ),
}


# --- discovery ------------------------------------------------------------------------------------


def _walk(root: ModuleType, prefix: str, keep: str) -> dict[str, type[BaseModel]]:
    """Every pydantic model defined under `root`, keyed by class name."""
    found: dict[str, type[BaseModel]] = {}
    for module in pkgutil.walk_packages(root.__path__, prefix):
        if module.name in UNIMPORTABLE_MODULES:
            continue
        imported = importlib.import_module(module.name)
        for obj in vars(imported).values():
            if (
                inspect.isclass(obj)
                and issubclass(obj, BaseModel)
                and obj is not BaseModel
                and obj.__module__.startswith(keep)
            ):
                found.setdefault(obj.__name__, obj)
    return found


def _hand_written() -> dict[str, type[BaseModel]]:
    import app

    return _walk(app, "app.", "app.")


def _generated() -> dict[str, type[BaseModel]]:
    import docagent_contracts

    return _walk(docagent_contracts, "docagent_contracts.", "docagent_contracts")


def _value_set(annotation: object) -> frozenset[object] | None:
    """The admissible values of an enum / `Literal` field, or None if unconstrained.

    Walks into `Optional[...]`, unions and containers, so `X | None` and a bare `X` answer alike.
    """
    seen: set[object] = set()
    constrained = False

    def walk(node: object) -> None:
        nonlocal constrained
        if inspect.isclass(node) and issubclass(node, enum.Enum):
            constrained = True
            seen.update(member.value for member in node)
            return
        if typing.get_origin(node) is typing.Literal:
            constrained = True
            for value in typing.get_args(node):
                seen.add(value.value if isinstance(value, enum.Enum) else value)
            return
        for sub in typing.get_args(node):
            walk(sub)

    walk(annotation)
    return frozenset(seen) if constrained else None


def _unwrap(generated: type[BaseModel]) -> type[BaseModel]:
    """Resolve a generated `RootModel[X]` wrapper to `X`, when `X` is itself a model.

    `datamodel-code-generator` emits a `RootModel` for a schema that is a `$ref` or a union, so
    `docagent_contracts.api_v1.AguiEvent` is `RootModel[ServerEvent]` — a wrapper with exactly
    one field, `root`. Comparing a flat hand-written model against that reports `root` as a
    contract-only field and every real field as app-only, which is noise that looks like
    catastrophic drift. This module did exactly that until 2026-12-03.

    Unwrapping rather than excluding, deliberately. Excluding would have hidden the `AguiEvent`
    divergence, which is the largest real one in the repository. A wrapper whose member is a
    union of several models cannot be unwrapped to one shape and is left alone — the comparison
    then reports the `root` mismatch, which `test_a_generated_union_wrapper_is_not_compared`
    turns into an explicit classification rather than a silent pass.
    """
    if not issubclass(generated, RootModel):
        return generated
    inner = generated.model_fields["root"].annotation
    if inspect.isclass(inner) and issubclass(inner, BaseModel) and not issubclass(inner, RootModel):
        return inner
    return generated


def _compare(app_model: type[BaseModel], generated: type[BaseModel]) -> Drift:
    """The measured disagreement between two models, as a `Drift` with no owner or reason."""
    app_fields, contract_fields = app_model.model_fields, _unwrap(generated).model_fields
    shared = set(app_fields) & set(contract_fields)
    return Drift(
        owner="",
        reason="",
        app_only_fields=frozenset(set(app_fields) - set(contract_fields)),
        contract_only_fields=frozenset(set(contract_fields) - set(app_fields)),
        required_only_in_app=frozenset(
            name
            for name in shared
            if app_fields[name].is_required() and not contract_fields[name].is_required()
        ),
        required_only_in_contract=frozenset(
            name
            for name in shared
            if contract_fields[name].is_required() and not app_fields[name].is_required()
        ),
        value_set_differences=frozenset(
            name
            for name in shared
            if (left := _value_set(app_fields[name].annotation)) is not None
            and (right := _value_set(contract_fields[name].annotation)) is not None
            and left != right
        ),
    )


def _is_clean(drift: Drift) -> bool:
    return not (
        drift.app_only_fields
        or drift.contract_only_fields
        or drift.required_only_in_app
        or drift.required_only_in_contract
        or drift.value_set_differences
    )


HAND_WRITTEN = _hand_written()
GENERATED = _generated()
COMPARABLE = sorted(
    name
    for name in set(HAND_WRITTEN) & set(GENERATED)
    if name not in NAME_COLLISION and name not in API_ONLY
)


# --- the classification is total -------------------------------------------------------------------


def test_every_hand_written_model_is_classified() -> None:
    """A new hand-written model must be compared or explicitly excused. Never silently skipped.

    This is the assertion that makes the rest of the module trustworthy. The `JobRequest` defect
    survived because nothing enumerated these models at all; a check that passed over an
    unmatched model would reproduce that blind spot exactly.
    """
    unclassified = sorted(
        name
        for name in HAND_WRITTEN
        if name not in COMPARABLE and name not in API_ONLY and name not in NAME_COLLISION
    )

    assert not unclassified, (
        f"{len(unclassified)} hand-written model(s) are in no bucket: {unclassified}. "
        "Either a generated counterpart exists (add nothing - it is compared automatically), "
        "or add it to API_ONLY with the reason it has no schema, or to NAME_COLLISION."
    )


def test_the_allowlists_describe_models_that_exist() -> None:
    """An entry for a deleted model is a stale excuse that hides the next one."""
    assert not set(API_ONLY) - set(HAND_WRITTEN), sorted(set(API_ONLY) - set(HAND_WRITTEN))
    assert not set(NAME_COLLISION) - set(HAND_WRITTEN), sorted(
        set(NAME_COLLISION) - set(HAND_WRITTEN)
    )
    assert not set(KNOWN_DIFFERENCES) - set(COMPARABLE), sorted(
        set(KNOWN_DIFFERENCES) - set(COMPARABLE)
    )


def test_no_api_only_model_has_quietly_gained_a_counterpart() -> None:
    """If the contract grows a schema for one of these, it stops being API-only.

    The `/internal/v1` eight are the live case: they are excused because the lead decided not to
    publish them in `api-v1.yaml`. If `openapi/internal-v1.yaml` ever lands, this fails and they
    must move into the comparison rather than staying excused by an out-of-date reason.
    """
    acquired = sorted(set(API_ONLY) & set(GENERATED) - set(NAME_COLLISION))

    assert not acquired, (
        f"{acquired} now have a generated counterpart and must be compared, not excused"
    )


def test_every_unimportable_module_declares_no_model() -> None:
    """The import skip list must not hide a model. Each entry is checked, not trusted."""
    for name, reason in UNIMPORTABLE_MODULES.items():
        assert "declares no model" in reason, f"{name}: {reason}"
        with pytest.raises(Exception):  # noqa: B017 - that it does not import at all is the point
            importlib.import_module(name)


# --- the comparison --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", COMPARABLE)
def test_a_hand_written_model_matches_its_generated_counterpart(name: str) -> None:
    """Field names, required set and enum value sets must agree with the contract.

    A model with a recorded `Drift` is compared against that record for EQUALITY, so this fails
    both when a new disagreement appears and when a recorded one is fixed. A recorded difference
    is a visible debt with an owner, never a permanent exemption.
    """
    measured = _compare(HAND_WRITTEN[name], GENERATED[name])
    recorded = KNOWN_DIFFERENCES.get(name)

    if recorded is None:
        assert _is_clean(measured), (
            f"{name} drifted from the contract:\n"
            f"  app-only fields          : {sorted(measured.app_only_fields)}\n"
            f"  contract-only fields     : {sorted(measured.contract_only_fields)}\n"
            f"  required only in app     : {sorted(measured.required_only_in_app)}\n"
            f"  required only in contract: {sorted(measured.required_only_in_contract)}\n"
            f"  enum value sets differ   : {sorted(measured.value_set_differences)}\n"
            "Fix the model or the contract. If the difference is intended, add a Drift to "
            "KNOWN_DIFFERENCES with an owner and a reason."
        )
        return

    assert measured.app_only_fields == recorded.app_only_fields, name
    assert measured.contract_only_fields == recorded.contract_only_fields, name
    assert measured.required_only_in_app == recorded.required_only_in_app, name
    assert measured.required_only_in_contract == recorded.required_only_in_contract, name
    assert measured.value_set_differences == recorded.value_set_differences, name


def test_every_recorded_difference_names_an_owner_and_a_reason() -> None:
    """A recorded difference without an owner is an excuse; with one it is a work item."""
    for name, drift in KNOWN_DIFFERENCES.items():
        assert drift.owner, f"{name} records no owner"
        assert len(drift.reason) > 80, f"{name}'s reason is too short to act on"
        assert not _is_clean(drift), f"{name} records no actual difference; delete the entry"


def test_every_recorded_difference_is_still_real() -> None:
    """The ratchet. A fixed disagreement must be removed from the record, not left behind.

    Equality in the per-model test above already enforces this; this states the count so the
    direction is visible in one line: it may go down, never up, without a reviewed change.
    """
    still_drifting = [
        name
        for name in KNOWN_DIFFERENCES
        if not _is_clean(_compare(HAND_WRITTEN[name], GENERATED[name]))
    ]

    assert sorted(still_drifting) == sorted(KNOWN_DIFFERENCES)
    # The ledger, so the direction is auditable rather than asserted:
    #   9  initial measurement, 2026-12-03
    #  -3  Job (A added JobState.HELD), Activation and ModelEntry (the lead's contract fix added
    #      region, retention_days, external_sensitive_authorised and governance) — all FIXED,
    #      found by this module going red, which is the ratchet working
    #  +1  Governance — a NEW comparison, not new drift: the lead's fix gave it a schema, so it
    #      moved out of API_ONLY and brought its own `verification` divergence with it
    #   7  after the above
    #  -1  AguiEvent — APPLIED, 2026-12-03: `step` -> `step_id`, `emitted_at` required,
    #      `correlation_id` and `sequence` no longer optional, and the nine remaining contract
    #      fields adopted. Both mechanisms fired, which is the whole reason there are two: the
    #      equality check in this test went red because the entry no longer described a real
    #      difference, and the strict xfail below XPASSed because the target state had been
    #      reached. A PARTIAL application would have moved only the first. Entry, its comment
    #      block and the xfail marker were deleted in one pass.
    #  -1  Governance — FIXED: `ModelEntry.governance` no longer carries the undeclared nested
    #      `verification` object, so the recorded `app_only_fields={"verification"}` stopped
    #      being real. Found by this same equality check in the same pass as AguiEvent, and it is
    #      the case the equality comparison exists for: a subset check would have stayed green
    #      over a record that had become fiction. (`Verification` remains in `API_ONLY`.)
    #   5  current
    assert len(KNOWN_DIFFERENCES) == 5, (
        f"{len(KNOWN_DIFFERENCES)} recorded differences; the count changed. Down is good - "
        "delete the fixed entry and add a line to the ledger above. Up needs an owner and a "
        "reason in the Drift, a ledger line, and a note in handoff.md."
    )


# --- the axis that caught the defect this module exists for ------------------------------------------


def test_the_value_set_axis_is_what_catches_an_enum_narrowing() -> None:
    """The justification for comparing value sets rather than stopping at names and required-ness.

    `JobRequest.kind` had the same name and the same required-ness on both sides throughout the
    defect. Only the value set differed. This reconstructs the pre-fix annotation and asserts
    that the comparison used above distinguishes it - so the module cannot be simplified down to
    names-and-required without this failing.
    """
    from app.jobs.routing import JobKind

    contract_values = _value_set(GENERATED["JobRequest"].model_fields["kind"].annotation)
    before_the_fix = _value_set(JobKind)
    after_the_fix = _value_set(HAND_WRITTEN["JobRequest"].model_fields["kind"].annotation)

    assert contract_values == frozenset({"agent"})
    assert after_the_fix == contract_values, "the narrowing landed; this is the fixed state"
    assert before_the_fix == frozenset({"agent", "ocr", "export", "privacy"})
    assert before_the_fix != contract_values, "the axis must distinguish the defect"


def test_the_name_and_required_axes_would_not_have_caught_it() -> None:
    """Stated as a test because it is the reason this module is shaped the way it is."""
    app_kind = HAND_WRITTEN["JobRequest"].model_fields["kind"]
    contract_kind = GENERATED["JobRequest"].model_fields["kind"]

    # Same field name on both sides, and required on both sides - before and after the fix.
    assert "kind" in HAND_WRITTEN["JobRequest"].model_fields
    assert "kind" in GENERATED["JobRequest"].model_fields
    assert app_kind.is_required() and contract_kind.is_required()


def test_agui_event_matches_the_contract() -> None:
    """`AguiEvent` against `schemas/agui-event.json` — now a regression guard, not an obligation.

    HISTORY, kept because the mechanism is the point and not the outcome. This was a
    `strict=True` xfail asserting a TARGET state: the lead had decided the contract wins
    (`step` -> `step_id`, `emitted_at` required, `correlation_id` and `sequence` no longer
    optional, the nine remaining contract fields adopted) and the model had not moved yet. It
    was a strict xfail rather than a hard failure for a measured reason: `scripts/test-unit.sh`
    gates the coverage floor on this package, so a hard-red `services/api` suite would have taken
    the floor gate down with it **and** made any NEW drift invisible — a second failure in an
    already-red suite changes nothing on the console.

    APPLIED on 2026-12-03, and both mechanisms behaved exactly as designed: this xfail XPASSed
    (full application) while the equality check in
    `test_every_recorded_difference_is_still_real` went red (the recorded entry no longer
    described a real difference). A partial application would have moved only the second, which
    is why there were two. Marker and `KNOWN_DIFFERENCES` entry were deleted in one pass; the
    assertion stays, because the shape it pins is now the one the contract promises and a
    regression here is a real defect.

    `app/realtime/README.md` recorded this divergence in prose and no gate had ever measured it.
    That is the difference between a sentence somebody wrote once and a failure somebody has to
    answer.
    """
    measured = _compare(HAND_WRITTEN["AguiEvent"], GENERATED["AguiEvent"])

    assert _is_clean(measured), (
        "AguiEvent still diverges from schemas/agui-event.json:\n"
        f"  app-only                 : {sorted(measured.app_only_fields)}\n"
        f"  contract-only            : {sorted(measured.contract_only_fields)}\n"
        f"  required only in contract: {sorted(measured.required_only_in_contract)}"
    )


def test_the_comparison_covers_a_useful_share_of_the_models() -> None:
    """Guards against the parametrisation silently collapsing to nothing.

    `test_source_files_exist` in the harness suite exists for the same reason: a green check over
    an empty list is the most expensive kind of pass.
    """
    assert len(COMPARABLE) >= 24, len(COMPARABLE)
    assert len(HAND_WRITTEN) >= 38, len(HAND_WRITTEN)
    assert len(GENERATED) >= 100, len(GENERATED)
