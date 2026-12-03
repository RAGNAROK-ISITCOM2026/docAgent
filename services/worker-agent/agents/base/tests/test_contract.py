"""The agent contract: five mandatory fields, a ceiling that only tightens, the honesty rules.

The load-bearing invariants here are the ones that cannot be re-litigated downstream: `clamp`
never raises a limit, `resolve_review` never lowers the review floor, a claim must declare which
of the three supports it has, and a finding asserting falsity may not rest on absence alone.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import pytest
from docagent_shared.errors import FieldInvariantError
from pydantic import BaseModel, ValidationError

from agents.base.contract import (
    ASSERTS_FALSEHOOD,
    CLOSED_FINDING_STATUSES,
    REGISTRY,
    AgentContract,
    AgentInvocation,
    AgentLimits,
    AgentOutcome,
    AgentRegistry,
    AgentRole,
    AgentUsage,
    Claim,
    ClaimSupport,
    DocumentRef,
    Finding,
    FindingStatus,
    FindingType,
    MissingReason,
    OutcomeStatus,
    Severity,
    Verification,
    assert_absence_is_not_falsehood,
    assert_citations_are_supplied,
    citation_key,
    contract_log_fields,
    coverage_is_complete,
    dedupe_citations,
    get_contract,
    register_agent,
    require_cited_claims,
    require_provenance,
    resolve_review,
)
from agents.base.errors import AgentContractError, AgentOutputError, ProvenanceError

from .conftest import (
    PERSONAL_DATA_SENTINELS,
    build_agent_provenance,
    build_claim,
    build_contract_limits,
    build_finding,
    build_invocation,
    build_limits,
)


class _In(BaseModel):
    pass


class _Out(BaseModel):
    pass


def build_contract(**overrides: Any) -> AgentContract:
    tools = overrides.pop("tools", frozenset())
    limits = overrides.pop("limits", None) or build_contract_limits(
        max_tool_calls=2 if tools else 0
    )
    defaults: dict[str, Any] = {
        "role": AgentRole.EVALUATOR,
        "mission_key": "agent.evaluator.mission",
        "input_model": _In,
        "output_model": _Out,
        "tools": tools,
        "limits": limits,
    }
    return AgentContract(**(defaults | overrides))


# --- the contracted actors ----------------------------------------------------------------------


def test_the_nine_contracted_roles_are_exactly_the_readme_actors() -> None:
    """A role is the unit of tool authorization, so the set is closed and reviewable."""
    assert [role.value for role in AgentRole] == [
        "ingestion_ocr",
        "analyzer",
        "retriever",
        "auditor",
        "editor",
        "verifier",
        "structurer_export",
        "evaluator",
        "human_reviewer",
    ]
    assert len(AgentRole) == 9


def test_a_role_outside_the_enumeration_cannot_be_named() -> None:
    """There is no way to invent a tenth actor at the call site."""
    with pytest.raises(ValueError):
        AgentRole("shell_runner")


# --- the five mandatory fields ------------------------------------------------------------------


@pytest.mark.parametrize(
    "field", ["role", "mission_key", "input_model", "output_model", "tools", "limits"]
)
def test_a_contract_missing_a_mandatory_field_cannot_be_built(field: str) -> None:
    """All five are declared required, so an incomplete contract never reaches a registry."""
    kwargs: dict[str, Any] = {
        "role": AgentRole.EVALUATOR,
        "mission_key": "agent.evaluator.mission",
        "input_model": _In,
        "output_model": _Out,
        "tools": frozenset(),
        "limits": build_contract_limits(max_tool_calls=0),
    }
    del kwargs[field]
    with pytest.raises(ValidationError):
        AgentContract(**kwargs)


def test_a_contract_is_frozen_and_forbids_extra_fields() -> None:
    """A contract an agent could edit at runtime is not a contract."""
    contract = build_contract()

    with pytest.raises(ValidationError):
        contract.limits = build_contract_limits()  # type: ignore[misc]
    with pytest.raises(ValidationError):
        build_contract(bypass_review=True)


def test_a_contract_declares_a_stop_condition() -> None:
    """Every agent has a stop condition; it is part of the limits, not a convention."""
    assert build_contract().limits.stop_condition_key == "agent.test.stop.done"


# --- validator: _mission_shape ------------------------------------------------------------------


@pytest.mark.parametrize(
    "mission_key",
    ["Agent.Mission", "agent mission", "agent-mission", "agent.mission!", "", "agent/mission"],
)
def test_a_mission_key_outside_the_catalogue_shape_is_refused(mission_key: str) -> None:
    """A mission is a catalogue key, never prose that could carry content."""
    with pytest.raises(AgentContractError):
        build_contract(mission_key=mission_key)


def test_a_lowercase_dotted_mission_key_is_accepted() -> None:
    """The accepted shape, so the rejections above are about the shape and nothing else."""
    assert build_contract(mission_key="agent.evaluator.mission_v2").mission_key


# --- validator: _tool_names ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool", ["Rules.Lookup", "rules lookup", "../shell", "rules:lookup", "shell exec"]
)
def test_a_tool_name_outside_the_safe_shape_is_refused(tool: str) -> None:
    """Tool names are identifiers; a path or a space is how an allowlist gets bypassed."""
    with pytest.raises(AgentContractError):
        build_contract(tools=frozenset({tool}))


def test_a_well_shaped_tool_name_is_accepted() -> None:
    """The dotted identifier shape the broker also enforces."""
    assert build_contract(tools=frozenset({"rules.lookup"})).allows("rules.lookup")


def test_allows_is_exactly_membership_of_the_declared_set() -> None:
    """No prefix matching, no wildcards: an allowlist is a set."""
    contract = build_contract(tools=frozenset({"rules.lookup"}))

    assert contract.allows("rules.lookup")
    assert not contract.allows("rules.lookup.extra")
    assert not contract.allows("rules")


# --- validator: _tool_budget_matches_allowlist --------------------------------------------------


def test_an_allowlist_with_a_zero_call_budget_is_refused() -> None:
    """A tool the agent can never call is a declaration mistake, not a safe default."""
    with pytest.raises(AgentContractError):
        build_contract(
            tools=frozenset({"rules.lookup"}), limits=build_contract_limits(max_tool_calls=0)
        )


def test_a_call_budget_with_no_allowlist_is_refused() -> None:
    """A budget for nothing hides which way the declaration was meant to go."""
    with pytest.raises(AgentContractError):
        build_contract(tools=frozenset(), limits=build_contract_limits(max_tool_calls=3))


def test_tools_are_non_empty_exactly_when_the_call_budget_is_positive() -> None:
    """The biconditional, stated directly: both consistent pairings build, neither mixed one."""
    assert build_contract(tools=frozenset(), limits=build_contract_limits(max_tool_calls=0))
    assert build_contract(
        tools=frozenset({"rules.lookup"}), limits=build_contract_limits(max_tool_calls=1)
    )


def test_a_negative_call_budget_cannot_be_declared() -> None:
    """A negative ceiling would make the broker's remaining-call arithmetic meaningless."""
    with pytest.raises(ValidationError):
        build_contract_limits(max_tool_calls=-1)


def test_the_attempt_ceiling_is_bounded_on_both_sides() -> None:
    """Retries are bounded by the contract: at least one attempt, never more than five."""
    with pytest.raises(ValidationError):
        build_contract_limits(max_attempts=0)
    with pytest.raises(ValidationError):
        build_contract_limits(max_attempts=6)


# --- clamp: elementwise min, and it can never raise a limit -------------------------------------


def test_clamp_lowers_every_requested_limit_above_the_ceiling() -> None:
    """A requested limit above the contract's ceiling comes back as the ceiling."""
    contract = build_contract(
        limits=build_contract_limits(
            max_output_tokens=100,
            timeout_seconds=10,
            max_input_tokens=200,
            max_tool_calls=0,
            max_cost_micros=50,
        )
    )

    clamped = contract.clamp(
        build_limits(
            max_output_tokens=10_000,
            timeout_seconds=600,
            max_input_tokens=99_999,
            max_tool_calls=99,
            max_cost_micros=1_000_000,
        )
    )

    assert clamped.max_output_tokens == 100
    assert clamped.timeout_seconds == 10
    assert clamped.max_input_tokens == 200
    assert clamped.max_tool_calls == 0
    assert clamped.max_cost_micros == 50


def test_clamp_leaves_a_request_below_the_ceiling_alone() -> None:
    """Clamping tightens; it never widens a caller's own, stricter request."""
    contract = build_contract(
        limits=build_contract_limits(max_output_tokens=4096, timeout_seconds=90)
    )

    clamped = contract.clamp(build_limits(max_output_tokens=16, timeout_seconds=1))

    assert clamped.max_output_tokens == 16
    assert clamped.timeout_seconds == 1


def test_clamp_can_never_raise_a_limit_for_any_combination() -> None:
    """The invariant: no output field exceeds the request, nor the ceiling when it is set."""
    ceilings = [10, 1000]
    requests = [1, 10, 100, 10_000]
    optional = [None, 5, 5000]

    for ceil_out, req_out, ceil_in, req_in, ceil_cost, req_cost in itertools.product(
        ceilings, requests, optional, optional, optional, optional
    ):
        contract = build_contract(
            limits=build_contract_limits(
                max_output_tokens=ceil_out,
                timeout_seconds=ceil_out,
                max_input_tokens=ceil_in,
                max_tool_calls=0,
                max_cost_micros=ceil_cost,
            )
        )
        clamped = contract.clamp(
            build_limits(
                max_output_tokens=req_out,
                timeout_seconds=req_out,
                max_input_tokens=req_in,
                max_tool_calls=None,
                max_cost_micros=req_cost,
            )
        )

        assert clamped.max_output_tokens <= req_out
        assert clamped.max_output_tokens <= ceil_out
        assert clamped.timeout_seconds <= req_out
        assert clamped.timeout_seconds <= ceil_out
        for value, req, ceiling in (
            (clamped.max_input_tokens, req_in, ceil_in),
            (clamped.max_cost_micros, req_cost, ceil_cost),
        ):
            if req is not None:
                assert value is not None and value <= req
            if ceiling is not None:
                assert value is not None and value <= ceiling
        # A budget the caller did not state resolves to the ceiling, never above it.
        assert clamped.max_tool_calls == 0


def test_clamp_is_idempotent() -> None:
    """Clamping an already-clamped limit set changes nothing: there is no ratchet upwards."""
    contract = build_contract()
    once = contract.clamp(build_limits())

    assert contract.clamp(once) == once


def test_an_unset_ceiling_leaves_the_request_alone_and_still_does_not_raise_it() -> None:
    """None means unset, not unlimited-on-the-agent's-behalf: the request is the bound."""
    contract = build_contract(
        limits=build_contract_limits(max_input_tokens=None, max_cost_micros=None)
    )

    clamped = contract.clamp(build_limits(max_input_tokens=777, max_cost_micros=9))

    assert clamped.max_input_tokens == 777
    assert clamped.max_cost_micros == 9


def test_an_unset_request_resolves_to_the_ceiling() -> None:
    """An unspecified limit is bounded by the contract, never left open."""
    contract = build_contract(
        limits=build_contract_limits(max_input_tokens=2048, max_cost_micros=500)
    )

    clamped = contract.clamp(build_limits(max_input_tokens=None, max_cost_micros=None))

    assert clamped.max_input_tokens == 2048
    assert clamped.max_cost_micros == 500


def test_limits_carry_no_field_an_agent_could_use_to_widen_itself() -> None:
    """Structural: the imposed limits are a closed, frozen set of ceilings."""
    assert set(AgentLimits.model_fields) == {
        "max_output_tokens",
        "timeout_seconds",
        "max_input_tokens",
        "max_tool_calls",
        "max_cost_micros",
    }
    assert AgentLimits.model_config["frozen"] is True


# --- the registry -------------------------------------------------------------------------------


def test_registering_two_contracts_for_one_role_is_refused() -> None:
    """Two contracts for one role would make the allowlist and the budget ambiguous."""
    registry = AgentRegistry()
    registry.register(build_contract())

    with pytest.raises(AgentContractError):
        registry.register(build_contract(mission_key="agent.evaluator.other"))


def test_looking_up_an_unregistered_role_is_refused_not_improvised() -> None:
    """Fail closed: an unregistered role has no mission, no allowlist and no budget."""
    registry = AgentRegistry()

    with pytest.raises(AgentContractError):
        registry.get(AgentRole.HUMAN_REVIEWER)


def test_the_registry_reports_what_it_holds() -> None:
    """Membership and listing are how a caller checks before asking."""
    registry = AgentRegistry()
    contract = registry.register(build_contract())

    assert registry.get(AgentRole.EVALUATOR) is contract
    assert AgentRole.EVALUATOR in registry
    assert registry.roles() == (AgentRole.EVALUATOR,)
    assert AgentRole.ANALYZER not in registry


def test_register_returns_the_contract_so_a_module_can_bind_it_at_import() -> None:
    """`register_agent` is used as an expression at module scope; it must return the contract."""
    registry = AgentRegistry()
    contract = build_contract()

    assert registry.register(contract) is contract


def test_get_contract_resolves_the_five_shipped_agents_from_the_process_registry() -> None:
    """`get_contract` is the registry's public read path; every shipped agent is reachable."""
    # Imported for the side effect: each module calls `register_agent` at import time.
    import agents.analyzer
    import agents.auditor
    import agents.editor
    import agents.retriever
    import agents.verifier  # noqa: F401

    for role in (
        AgentRole.ANALYZER,
        AgentRole.AUDITOR,
        AgentRole.EDITOR,
        AgentRole.RETRIEVER,
        AgentRole.VERIFIER,
    ):
        contract = get_contract(role)
        assert contract.role is role
        assert contract is REGISTRY.get(role)


def test_get_contract_refuses_a_role_no_module_has_registered() -> None:
    """The four unbuilt agents are absent, and absence is reported, not faked."""
    with pytest.raises(AgentContractError):
        get_contract(AgentRole.HUMAN_REVIEWER)


def test_registering_a_shipped_role_twice_is_refused_on_the_process_registry() -> None:
    """Import-time registration is once per role; a second one must not silently replace it."""
    import agents.analyzer  # noqa: F401  # imported for its import-time registration

    with pytest.raises(AgentContractError):
        register_agent(build_contract(role=AgentRole.ANALYZER))


# --- resolve_review: a floor, never a ceiling ---------------------------------------------------


@pytest.mark.parametrize(
    ("policy_requires", "agent_raised", "expected"),
    [(False, False, False), (False, True, True), (True, False, True), (True, True, True)],
)
def test_the_review_floor_is_the_disjunction_of_policy_and_agent(
    policy_requires: bool, agent_raised: bool, expected: bool
) -> None:
    """An agent may raise review; nothing it returns can lower what policy imposes."""
    assert resolve_review(policy_requires=policy_requires, agent_raised=agent_raised) is expected


def test_an_agent_cannot_clear_a_review_policy_imposes() -> None:
    """The case that matters: the agent says no, policy says yes, review stands."""
    assert resolve_review(policy_requires=True, agent_raised=False) is True


def test_an_outcome_can_raise_review_and_has_no_method_that_lowers_it() -> None:
    """Structural: `raising_review` exists and nothing symmetrical to it does."""
    outcome = AgentOutcome(status=OutcomeStatus.OK, usage=AgentUsage(duration_ms=1))

    assert outcome.needs_review is False
    assert outcome.raising_review().needs_review is True
    assert outcome.raising_review().raising_review().needs_review is True
    assert not [name for name in dir(outcome) if "clear" in name or "lower" in name]


def test_a_non_ok_outcome_must_explain_itself() -> None:
    """A partial, refused or failed step with no reason key is unreviewable."""
    for status in (OutcomeStatus.PARTIAL, OutcomeStatus.REFUSED, OutcomeStatus.FAILED):
        with pytest.raises(FieldInvariantError):
            AgentOutcome(status=status, usage=AgentUsage(duration_ms=0))
    assert AgentOutcome(
        status=OutcomeStatus.REFUSED, reason_key="agent.no_source", usage=AgentUsage(duration_ms=0)
    ).reason_key


def test_an_outcome_reason_key_must_be_a_catalogue_key() -> None:
    """Reason keys reach the API envelope and the logs; prose there would leak content."""
    with pytest.raises(ValidationError):
        AgentOutcome(
            status=OutcomeStatus.REFUSED,
            reason_key="The contract of Alice ends 2026-12-31",
            usage=AgentUsage(duration_ms=0),
        )


# --- provenance ---------------------------------------------------------------------------------


def test_an_uncited_claim_set_is_a_hard_error() -> None:
    """Unverifiable output must not reach a reviewer, so this is an error, not a warning."""
    with pytest.raises(ProvenanceError):
        require_provenance((), what="claim", identifier="claim-1")


class BlankLocation:
    """A citation-shaped object with a blank field, which `Provenance` itself would refuse.

    `require_provenance` reads its fields with `getattr(..., "")` precisely because it is the
    last gate before a reviewer and must not assume a well-formed model got that far.
    """

    def __init__(self, **blanks: object) -> None:
        self.document_id = "doc-1"
        self.version_id = "ver-1"
        self.content_hash = "sha256:" + "0" * 64
        self.page = 1
        self.block_id = "b-1"
        for name, value in blanks.items():
            setattr(self, name, value)


@pytest.mark.parametrize(
    "blanks",
    [
        {"document_id": " "},
        {"version_id": ""},
        {"content_hash": "  "},
        {"block_id": ""},
        {"page": 0},
        {"page": "4"},
    ],
)
def test_a_citation_that_cannot_resolve_to_a_location_is_refused(
    blanks: dict[str, object],
) -> None:
    """A citation needs document, version, hash, page and block to be checkable."""
    with pytest.raises(ProvenanceError):
        require_provenance((BlankLocation(**blanks),), what="claim", identifier="claim-1")  # type: ignore[arg-type]


def test_a_complete_location_passes_the_same_gate() -> None:
    """The accepted shape, so the rejections above are about the blank field alone."""
    complete = BlankLocation()

    assert require_provenance((complete,), what="claim") == (complete,)  # type: ignore[arg-type]


def test_a_well_formed_provenance_cannot_hold_a_blank_identifier() -> None:
    """The model refuses it too, so the gate above is a second line and not the only one."""
    for overrides in ({"document_id": " "}, {"version_id": ""}, {"block_id": ""}):
        with pytest.raises(ValidationError):
            build_agent_provenance(**overrides)


def test_a_page_below_one_is_not_a_location() -> None:
    """Page numbers are one-based; a zero page points nowhere a reviewer can open."""
    with pytest.raises(ValidationError):
        build_agent_provenance(page=0)


def test_require_cited_claims_rechecks_every_claim_not_just_the_first(
    make_claim: Callable[..., Claim],
) -> None:
    """A dynamically built claim set is re-checked whole before it leaves the agent."""
    claims = [make_claim(claim_id="claim-1"), make_claim(claim_id="claim-2")]

    assert require_cited_claims(claims) == tuple(claims)


def test_a_claim_cannot_be_constructed_without_a_citation() -> None:
    """Provenance is mandatory in every case, including a `missing` claim."""
    with pytest.raises(ProvenanceError):
        build_claim(citations=())


def test_a_citation_key_orders_a_location_totally() -> None:
    """Two runs must cite identically, so the key covers every field of a location."""
    provenance = build_agent_provenance()

    assert citation_key(provenance) == ("doc-1", "ver-1", 1, "b-1", provenance.content_hash)


def test_citations_are_deduplicated_and_deterministically_ordered() -> None:
    """The same location cited twice is one citation, and the order never varies."""
    first = build_agent_provenance(page=2, block_id="b-2")
    second = build_agent_provenance(page=1, block_id="b-1")

    assert dedupe_citations([first, second, first]) == (second, first)
    assert dedupe_citations([second, first]) == dedupe_citations([first, second])


def test_a_citation_naming_a_location_never_supplied_fails_the_output_closed() -> None:
    """A fabricated citation taints the whole output; dropping it would hide the fabrication."""
    supplied = (build_agent_provenance(),)
    fabricated = build_agent_provenance(page=99, block_id="b-99")

    assert_citations_are_supplied(supplied, supplied)
    with pytest.raises(AgentOutputError):
        assert_citations_are_supplied((fabricated,), supplied, identifier="contract.end_date")


def test_a_citation_check_message_carries_no_document_content() -> None:
    """The identifier is a field key; nothing about the passage reaches the error."""
    with pytest.raises(AgentOutputError) as raised:
        assert_citations_are_supplied(
            (build_agent_provenance(page=4),), (build_agent_provenance(),)
        )

    rendered = f"{raised.value} {raised.value.details}"
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered


# --- the three-way split: extracted / inferred / missing ----------------------------------------


def test_the_support_enumeration_is_exactly_the_three_way_split() -> None:
    """Fact, inference and absence are distinct in the type, not by convention."""
    assert [support.value for support in ClaimSupport] == ["extracted", "inferred", "missing"]


def test_an_extracted_claim_must_carry_its_statement() -> None:
    """An extraction with nothing extracted is not a fact."""
    with pytest.raises(FieldInvariantError):
        build_claim(support=ClaimSupport.EXTRACTED, statement="   ")


@pytest.mark.parametrize(
    "overrides",
    [
        {"inference_basis": "rule.x"},
        {"premise_claim_ids": ("claim-9",)},
        {"missing_reason": MissingReason.NOT_PRESENT},
    ],
)
def test_an_extracted_claim_cannot_borrow_the_fields_of_another_support(
    overrides: dict[str, Any],
) -> None:
    """An extraction dressed with inference metadata blurs the split the schema promises."""
    with pytest.raises(FieldInvariantError):
        build_claim(support=ClaimSupport.EXTRACTED, **overrides)


def test_an_inferred_claim_must_name_the_rule_it_rests_on() -> None:
    """An inference whose basis is unnamed cannot be contested."""
    with pytest.raises(FieldInvariantError):
        build_claim(support=ClaimSupport.INFERRED, inference_basis=None)


def test_a_missing_claim_must_say_why_it_is_missing() -> None:
    """Not-found needs a reason, or it is indistinguishable from never-looked."""
    with pytest.raises(FieldInvariantError):
        build_claim(support=ClaimSupport.MISSING, missing_reason=None)


@pytest.mark.parametrize(
    "overrides",
    [{"statement": "It ends in 2026."}, {"value": 500.0}, {"inference_basis": "rule.x"}],
)
def test_a_missing_claim_carries_no_statement_no_value_and_no_basis(
    overrides: dict[str, Any],
) -> None:
    """An absence that also asserts a value is two claims pretending to be one."""
    with pytest.raises(FieldInvariantError):
        build_claim(support=ClaimSupport.MISSING, **overrides)


def test_only_an_undemoted_extraction_may_be_presented_as_certain() -> None:
    """`is_certain` is the UI's licence to show a fact without a caveat."""
    assert build_claim(support=ClaimSupport.EXTRACTED).is_certain
    assert not build_claim(support=ClaimSupport.INFERRED).is_certain
    assert not build_claim(support=ClaimSupport.MISSING).is_certain
    assert not build_claim(
        support=ClaimSupport.EXTRACTED, verification=Verification.UNSUPPORTED
    ).is_certain


def test_a_claims_log_fields_carry_no_statement_no_value_and_no_unit() -> None:
    """All three can hold document content; none of them is loggable."""
    claim = build_claim(statement="Alice Dupont earns 42000 EUR.", value="42000", unit="EUR")

    fields = claim.log_fields()

    assert "statement" not in fields
    assert "value" not in fields
    assert "unit" not in fields
    assert "Alice Dupont" not in str(fields)
    assert fields["support"] == "extracted"
    assert fields["citation_count"] == 1


def test_a_claims_repr_hides_its_statement_and_value() -> None:
    """A claim reaching a traceback or a debug line must not carry the prose."""
    claim = build_claim(statement="Alice Dupont earns 42000 EUR.", value="42000")

    assert "Alice Dupont" not in repr(claim)
    assert "42000" not in repr(claim)


def test_premise_claim_ids_must_be_unique() -> None:
    """A duplicated premise would double-count the same support for an inference."""
    with pytest.raises(ValidationError):
        build_claim(support=ClaimSupport.INFERRED, premise_claim_ids=("claim-9", "claim-9"))


# --- the verification ladder: demotion only -----------------------------------------------------


def test_the_verification_ladder_puts_unverified_above_every_judged_state() -> None:
    """So taking the weaker of (prior, new) can never promote an already-demoted claim."""
    assert Verification.UNVERIFIED.rank > Verification.SUPPORTED.rank
    assert Verification.SUPPORTED.rank > Verification.PARTIAL.rank
    assert Verification.PARTIAL.rank > Verification.UNSUPPORTED.rank
    assert Verification.UNSUPPORTED.rank > Verification.CONTRADICTED.rank


def test_applying_a_verdict_can_only_move_a_claim_down_the_ladder() -> None:
    """Demotion only: the stronger of the two is never chosen."""
    claim = build_claim(verification=Verification.PARTIAL)

    assert claim.demoted_to(Verification.UNSUPPORTED).verification is Verification.UNSUPPORTED
    assert claim.demoted_to(Verification.SUPPORTED).verification is Verification.PARTIAL
    assert claim.demoted_to(Verification.UNVERIFIED).verification is Verification.PARTIAL


def test_a_claim_already_contradicted_cannot_be_rehabilitated() -> None:
    """The bottom of the ladder is absorbing, for every possible verdict."""
    claim = build_claim(verification=Verification.CONTRADICTED)

    for verdict in Verification:
        assert claim.demoted_to(verdict).verification is Verification.CONTRADICTED


def test_demotion_returns_a_new_claim_and_mutates_nothing() -> None:
    """Claims are frozen; a verdict produces a new object the caller must adopt."""
    claim = build_claim(verification=Verification.SUPPORTED)

    demoted = claim.demoted_to(Verification.UNSUPPORTED)

    assert claim.verification is Verification.SUPPORTED
    assert demoted is not claim


def test_a_no_op_demotion_returns_the_same_object() -> None:
    """Identity-stable, so a pipeline can tell whether a verdict changed anything."""
    claim = build_claim(verification=Verification.UNSUPPORTED)

    assert claim.demoted_to(Verification.SUPPORTED) is claim


# --- absence of evidence is not proof of falsehood -----------------------------------------------


def test_the_falsehood_asserting_finding_types_are_enumerated() -> None:
    """The rule is only checkable because the set that asserts falsity is explicit."""
    assert FindingType.MISSING_MANDATORY_FIELD not in ASSERTS_FALSEHOOD
    assert FindingType.CONTRADICTION in ASSERTS_FALSEHOOD
    assert FindingType.OTHER not in ASSERTS_FALSEHOOD
    assert ASSERTS_FALSEHOOD <= set(FindingType)


@pytest.mark.parametrize("finding_type", sorted(ASSERTS_FALSEHOOD, key=lambda t: t.value))
def test_no_falsehood_asserting_finding_may_rest_only_on_missing_claims(
    finding_type: FindingType,
) -> None:
    """Looked-and-found-nothing is never evidence that the opposite is true."""
    absent = build_claim(claim_id="claim-1", support=ClaimSupport.MISSING)
    finding = build_finding(type=finding_type, claim_ids=("claim-1",))

    with pytest.raises(AgentOutputError):
        assert_absence_is_not_falsehood([finding], [absent])


def test_one_present_claim_is_enough_to_ground_a_falsehood_finding() -> None:
    """The rule bans absence-only grounding, not a mixed basis."""
    finding = build_finding(type=FindingType.CONTRADICTION, claim_ids=("claim-1", "claim-2"))
    claims = [
        build_claim(claim_id="claim-1", support=ClaimSupport.MISSING),
        build_claim(claim_id="claim-2", support=ClaimSupport.EXTRACTED),
    ]

    assert_absence_is_not_falsehood([finding], claims)


def test_a_missing_mandatory_field_finding_may_rest_on_absence_alone() -> None:
    """That finding says exactly looked-for-and-not-found, which is what absence supports."""
    absent = build_claim(claim_id="claim-1", support=ClaimSupport.MISSING)
    finding = build_finding(type=FindingType.MISSING_MANDATORY_FIELD, claim_ids=("claim-1",))

    assert_absence_is_not_falsehood([finding], [absent])


def test_a_falsehood_finding_citing_no_claim_at_all_is_not_caught_by_this_rule() -> None:
    """The rule is about the basis; a finding with no claim basis is a different concern."""
    assert_absence_is_not_falsehood(
        [build_finding(type=FindingType.CONTRADICTION, claim_ids=())], []
    )


def test_the_absence_error_carries_identifiers_and_counts_only() -> None:
    """The refusal reaches a log; it must name the finding, never quote the claim."""
    absent = build_claim(claim_id="claim-1", support=ClaimSupport.MISSING)
    finding = build_finding(type=FindingType.CONTRADICTION, claim_ids=("claim-1",))

    with pytest.raises(AgentOutputError) as raised:
        assert_absence_is_not_falsehood([finding], [absent])

    assert raised.value.details["finding_id"] == "finding-1"
    assert raised.value.details["claim_count"] == 1
    assert "statement" not in str(raised.value.details)


# --- findings -----------------------------------------------------------------------------------


def test_a_finding_must_point_at_a_page_and_a_block_to_be_contestable() -> None:
    """A finding nobody can open is a finding nobody can contest."""
    # Built directly: the conftest helper substitutes a default for an empty evidence tuple.
    fields = build_finding().model_dump() | {"evidence": ()}

    with pytest.raises(ProvenanceError):
        Finding(**fields)


@pytest.mark.parametrize("status", sorted(CLOSED_FINDING_STATUSES, key=lambda s: s.value))
def test_a_finding_can_only_be_closed_with_a_human_review_record(status: FindingStatus) -> None:
    """Resolved, dismissed and false-positive are human decisions, so they need the proof."""
    with pytest.raises(FieldInvariantError):
        build_finding(status=status, review_record_id=None)

    assert build_finding(status=status, review_record_id="review-1").review_record_id


def test_an_open_finding_needs_no_review_record() -> None:
    """Raising a finding is the agent's job; closing it is not."""
    assert build_finding(status=FindingStatus.OPEN).review_record_id is None


def test_the_severity_ladder_is_ordered() -> None:
    """Escalation compares ranks, so the order has to be defined, not alphabetical."""
    ranks = [severity.rank for severity in Severity]
    assert ranks == sorted(ranks)
    assert Severity.CRITICAL.rank > Severity.HIGH.rank > Severity.INFO.rank


def test_a_findings_log_fields_carry_no_summary_and_no_resolution_note() -> None:
    """Both are document-derived or reviewer-written: personal data either way."""
    finding = build_finding(
        summary="Alice Dupont's contract contradicts page 4.",
        resolution_note="Spoke to alice@example.com.",
    )

    fields = finding.log_fields()

    assert "summary" not in fields
    assert "resolution_note" not in fields
    assert "Alice Dupont" not in str(fields)
    assert "alice@example.com" not in str(fields)


# --- coverage -----------------------------------------------------------------------------------


def test_coverage_must_account_for_every_requested_field_key() -> None:
    """A silent omission reads as nothing-to-report, which is a different claim."""
    coverage_is_complete(requested=3, extracted=1, inferred=1, missing=1)

    with pytest.raises(AgentOutputError):
        coverage_is_complete(requested=3, extracted=1, inferred=1, missing=0)
    with pytest.raises(AgentOutputError):
        coverage_is_complete(requested=3, extracted=2, inferred=1, missing=1)


def test_the_coverage_error_reports_both_numbers() -> None:
    """An operator needs to see the size of the hole, not just that there is one."""
    with pytest.raises(AgentOutputError) as raised:
        coverage_is_complete(requested=5, extracted=1, inferred=0, missing=1)

    assert raised.value.details == {"requested": 5, "accounted": 2}


# --- the invocation envelope --------------------------------------------------------------------


def test_an_invocation_carries_no_field_for_content() -> None:
    """Identity, plan position, attempt and limits; nothing a document could travel in."""
    assert set(AgentInvocation.model_fields) == {
        "identity",
        "plan_id",
        "step_id",
        "attempt",
        "limits",
        "workflow_id",
        "workflow_version",
        "locale",
    }


def test_a_step_id_outside_the_identifier_shape_is_refused() -> None:
    """Step ids reach every log line; prose there would leak content."""
    with pytest.raises(ValidationError):
        build_invocation(step_id="step one/../etc")


def test_a_workflow_version_must_be_semver() -> None:
    """Prompt and schema versions roll back by version; the shape has to be parseable."""
    with pytest.raises(ValidationError):
        build_invocation(workflow_version="v1")
    assert build_invocation(workflow_version="1.2.3").workflow_version == "1.2.3"


def test_the_invocation_log_preamble_omits_the_user_id() -> None:
    """In some deployments user_id is an email, which must never be logged."""
    identity = build_invocation().identity.model_copy(update={"user_id": "alice@example.com"})
    invocation = build_invocation(identity=identity)

    fields = invocation.log_fields()

    assert "user_id" not in fields
    assert "alice@example.com" not in str(fields)
    assert fields["run_id"] == "run-1"
    assert fields["correlation_id"] == "corr-1"


def test_the_contract_log_preamble_names_the_agent_and_carries_no_content() -> None:
    """Every agent event starts from the same identifier-only preamble."""
    fields = contract_log_fields(build_contract(), build_invocation())

    assert fields["agent"] == "evaluator"
    assert fields["mission_key"] == "agent.evaluator.mission"
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in str(fields)


def test_a_document_reference_carries_no_filename() -> None:
    """The submitted name is personal data, so the reference is ids plus a hash."""
    assert set(DocumentRef.model_fields) == {"document_id", "version_id", "source_hash"}


def test_a_document_reference_requires_a_sha256_source_hash() -> None:
    """The hash is what pins a version; an arbitrary string would not."""
    with pytest.raises(ValidationError):
        DocumentRef(document_id="doc-1", version_id="ver-1", source_hash="deadbeef")


def test_agent_usage_has_no_field_for_content() -> None:
    """An LLM trace carries ids, counts, duration, cost and an error code. Nothing else."""
    assert set(AgentUsage.model_fields) == {
        "duration_ms",
        "model_id",
        "provider",
        "tokens_in",
        "tokens_out",
        "tool_calls",
        "cost_micros",
        "retries",
    }
