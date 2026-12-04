"""Auditor: the ruleset is named not supplied, and absence never becomes proof of falsehood.

Accepting inline rules would let whoever controls the payload decide what counts as compliant,
so an unknown id or a version mismatch is a refusal rather than a best effort. And a `missing`
claim can produce exactly one kind of finding -- looked-for-and-not-found -- which is re-checked
on the way out rather than trusted to the rules that built it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest
from docagent_shared.context import Role
from pydantic import ValidationError

from agents.auditor import (
    AUDITOR_CONTRACT,
    BASELINE_RULESET,
    REASON_UNKNOWN_RULESET,
    REASON_VERSION_MISMATCH,
    REVIEW_SEVERITY_FLOOR,
    RULES,
    RULES_LOOKUP,
    RULES_LOOKUP_SCHEMA,
    RULESETS,
    AuditorInput,
    AuditorOutput,
    AuditSummary,
    RulesetDefinition,
    RulesetRef,
    audit,
    rules_lookup_spec,
)
from agents.base.contract import (
    ASSERTS_FALSEHOOD,
    AgentRole,
    Claim,
    ClaimSupport,
    FindingStatus,
    FindingType,
    OutcomeStatus,
    Severity,
    Verification,
    assert_absence_is_not_falsehood,
)
from agents.base.errors import (
    AgentContractError,
    AgentOutputError,
    ToolDeniedError,
    ToolSchemaError,
)
from agents.base.runtime import AgentRunContext, success
from agents.base.tests.conftest import (
    PERSONAL_DATA_SENTINELS,
    StepMonotonic,
    StubClock,
    build_agent_context,
    build_claim,
    build_invocation,
    build_run,
)
from agents.base.tools import ToolBroker, ToolDecision, ToolSpec, validate_arguments

MANDATORY = "contract.end_date"


def ruleset_ref(**overrides: Any) -> RulesetRef:
    defaults: dict[str, Any] = {"ruleset_id": "baseline", "version": "1.0.0"}
    return RulesetRef(**(defaults | overrides))


def auditor_run(
    *,
    logger: Any,
    claims: tuple[Claim, ...] | None = None,
    ruleset: RulesetRef | None = None,
    mandatory_field_keys: tuple[str, ...] = (),
    severity_floor: Severity = Severity.INFO,
    tools: Any = None,
    identity: Any = None,
) -> AgentRunContext[AuditorInput]:
    invocation = build_invocation(identity=identity or build_agent_context())
    payload = AuditorInput(
        invocation=invocation,
        claims=claims if claims is not None else (build_claim(),),
        ruleset=ruleset or ruleset_ref(),
        mandatory_field_keys=mandatory_field_keys,
        severity_floor=severity_floor,
    )
    return build_run(
        contract=AUDITOR_CONTRACT,
        payload=payload,
        logger=logger,
        invocation=invocation,
        tools=tools,
    )


def bound_broker(logger: Any) -> tuple[ToolBroker, Any]:
    broker = ToolBroker(
        [rules_lookup_spec()], logger=logger, clock=StubClock(), monotonic=StepMonotonic()
    )
    return broker, broker.for_contract(AUDITOR_CONTRACT)


# --- the contract ------------------------------------------------------------------------------------


def test_the_auditor_declares_exactly_one_read_only_tool() -> None:
    """Everything else it needs is already in its input."""
    assert AUDITOR_CONTRACT.role is AgentRole.AUDITOR
    assert AUDITOR_CONTRACT.tools == frozenset({RULES_LOOKUP})
    assert AUDITOR_CONTRACT.limits.max_tool_calls == 2


def test_the_auditor_stop_condition_covers_skipped_rules_too() -> None:
    """Every selected rule is run OR disclosed; silence is not an option."""
    assert (
        AUDITOR_CONTRACT.limits.stop_condition_key
        == "agent.auditor.stop.every_selected_rule_run_or_disclosed"
    )


def test_the_rules_lookup_tool_is_reachable_only_by_the_auditor_role() -> None:
    """A role is the unit of tool authorization, so the spec names exactly one."""
    spec = rules_lookup_spec()

    assert spec.roles == frozenset({AgentRole.AUDITOR})
    assert spec.mutates is False
    assert spec.timeout_seconds == 5


# --- the ruleset is identified, never inlined --------------------------------------------------------


def test_a_ruleset_reference_carries_no_rule_bodies() -> None:
    """Whoever controls the payload must not be able to define what counts as compliant."""
    assert set(RulesetRef.model_fields) == {"ruleset_id", "version", "rule_keys"}
    assert RulesetRef.model_config["extra"] == "forbid"


@pytest.mark.parametrize("field", ["rules", "rule_bodies", "definition", "predicate", "expression"])
def test_a_payload_cannot_attach_a_rule_definition(field: str) -> None:
    """There is no field to write a rule into, so an inline rule cannot be submitted."""
    with pytest.raises(ValidationError):
        RulesetRef(ruleset_id="baseline", version="1.0.0", **{field: "anything"})  # type: ignore[arg-type]


def test_an_unknown_ruleset_is_a_refusal_not_a_best_effort(fake_logger: Any) -> None:
    """Fail closed: no ruleset, no corpus of rules to be compliant with."""
    run = auditor_run(logger=fake_logger, ruleset=ruleset_ref(ruleset_id="made-up"))

    output = audit(run, clock=StubClock())

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_UNKNOWN_RULESET
    assert output.findings == ()
    assert output.summary.checks_run == 0


def test_a_ruleset_version_mismatch_is_a_refusal(fake_logger: Any) -> None:
    """Running v1 rules against a v2 request would report compliance with the wrong thing."""
    run = auditor_run(logger=fake_logger, ruleset=ruleset_ref(version="9.9.9"))

    output = audit(run, clock=StubClock())

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_VERSION_MISMATCH
    assert output.summary.checks_run == 0


def test_a_refusal_still_reports_both_counters(fake_logger: Any) -> None:
    """No findings with no checks is an audit that did not happen; both numbers are stated."""
    run = auditor_run(logger=fake_logger, ruleset=ruleset_ref(ruleset_id="made-up"))

    summary = audit(run, clock=StubClock()).summary

    assert summary.checks_run == 0
    assert summary.checks_skipped == 0


def test_both_summary_counters_are_mandatory() -> None:
    """A summary that omits them cannot distinguish a clean audit from an absent one."""
    with pytest.raises(ValidationError):
        AuditSummary(checks_run=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        AuditSummary(checks_skipped=1)  # type: ignore[call-arg]


@pytest.mark.parametrize("ruleset_id", ["Baseline", "base line", "../etc/passwd", "base:line"])
def test_a_ruleset_id_outside_the_identifier_shape_is_refused(ruleset_id: str) -> None:
    """The id is looked up server-side, so it must not be able to carry a path."""
    with pytest.raises(ValidationError):
        RulesetRef(ruleset_id=ruleset_id, version="1.0.0")


@pytest.mark.parametrize("version", ["v1", "1.0", "1", "latest"])
def test_a_ruleset_version_must_be_semver(version: str) -> None:
    """Versions are compared exactly, so the shape has to be parseable."""
    with pytest.raises(ValidationError):
        RulesetRef(ruleset_id="baseline", version=version)


def test_a_payload_can_only_name_rule_keys_the_server_already_has(fake_logger: Any) -> None:
    """A selected key the catalogue does not hold is skipped and disclosed, never improvised."""
    run = auditor_run(
        logger=fake_logger,
        ruleset=ruleset_ref(rule_keys=("mandatory_fields", "invented_rule")),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock())

    assert output.summary.checks_run == 1
    assert output.summary.checks_skipped == 1
    assert output.summary.skipped_rule_keys == ("invented_rule",)


def test_a_skipped_check_is_never_counted_as_passed(fake_logger: Any) -> None:
    """Disclosure is the whole point: a skipped check must be visible in the summary."""
    run = auditor_run(logger=fake_logger, ruleset=ruleset_ref(rule_keys=("not_a_rule",)))

    output = audit(run, clock=StubClock())

    assert output.summary.checks_run == 0
    assert output.summary.checks_skipped == 1
    assert "not_a_rule" in output.summary.skipped_rule_keys


def test_the_server_rule_catalogue_is_the_baseline_ruleset() -> None:
    """A payload names keys from here; it can never add one."""
    assert BASELINE_RULESET.rule_keys == frozenset(RULES)
    assert RULESETS == {"baseline": BASELINE_RULESET}
    assert set(RULES) == {
        "mandatory_fields",
        "unsupported_statements",
        "numeric_consistency",
        "date_consistency",
        "inference_disclosure",
    }


def test_rule_keys_must_be_unique() -> None:
    """A duplicated key would run the same check twice and double-count its findings."""
    with pytest.raises(ValidationError):
        RulesetRef(
            ruleset_id="baseline",
            version="1.0.0",
            rule_keys=("mandatory_fields", "mandatory_fields"),
        )


# --- the rules.lookup tool goes through the broker ----------------------------------------------------


def test_the_ruleset_is_resolved_through_the_broker_when_one_is_bound(fake_logger: Any) -> None:
    """So the allowlist check and the audit record are real, not notional."""
    broker, bound = bound_broker(fake_logger)
    run = auditor_run(logger=fake_logger, tools=bound, mandatory_field_keys=(MANDATORY,))

    output = audit(run, clock=StubClock())

    assert output.outcome.status is OutcomeStatus.OK
    assert [record.decision for record in broker.audit_trail] == [ToolDecision.INVOKED]
    assert broker.audit_trail[0].tool == RULES_LOOKUP
    assert run.budget.used == 1


def test_the_broker_call_audits_argument_names_and_never_the_ruleset_value(
    fake_logger: Any,
) -> None:
    """The audit record carries keys only, as it does for every other tool."""
    broker, bound = bound_broker(fake_logger)
    run = auditor_run(logger=fake_logger, tools=bound)

    audit(run, clock=StubClock())

    assert broker.audit_trail[0].argument_keys == ("ruleset_id", "version")


def test_the_lookup_argument_schema_forbids_additional_properties() -> None:
    """Two identifier-shaped strings and nothing else is the whole surface."""
    assert RULES_LOOKUP_SCHEMA["additionalProperties"] is False
    assert set(cast("dict[str, object]", RULES_LOOKUP_SCHEMA["properties"])) == {
        "ruleset_id",
        "version",
    }
    validate_arguments(RULES_LOOKUP_SCHEMA, {"ruleset_id": "baseline", "version": "1.0.0"})


def test_the_lookup_schema_refuses_an_undeclared_argument() -> None:
    """An unlisted property would reach the handler unchecked."""
    with pytest.raises(ToolSchemaError):
        validate_arguments(
            RULES_LOOKUP_SCHEMA,
            {"ruleset_id": "baseline", "version": "1.0.0", "rules": ["anything"]},
        )


def test_an_unknown_ruleset_resolved_through_the_broker_is_still_a_refusal(
    fake_logger: Any,
) -> None:
    """The broker is a gate, not a source of permissiveness."""
    _, bound = bound_broker(fake_logger)
    run = auditor_run(logger=fake_logger, tools=bound, ruleset=ruleset_ref(ruleset_id="made-up"))

    output = audit(run, clock=StubClock())

    assert output.outcome.reason_key == REASON_UNKNOWN_RULESET


def test_a_role_that_may_not_call_the_lookup_tool_cannot_bind_it(fake_logger: Any) -> None:
    """The bind-time check: a contract whose role the spec forbids is refused."""
    from agents.editor import EDITOR_CONTRACT

    broker, _ = bound_broker(fake_logger)
    borrowed = EDITOR_CONTRACT.model_copy(
        update={
            "tools": frozenset({RULES_LOOKUP}),
            "limits": EDITOR_CONTRACT.limits.model_copy(update={"max_tool_calls": 1}),
        }
    )

    with pytest.raises(AgentContractError):
        broker.for_contract(borrowed)


def test_the_tool_budget_bounds_the_lookup(fake_logger: Any) -> None:
    """Two calls is the declared ceiling; a third is denied by the broker."""
    _, bound = bound_broker(fake_logger)
    run = auditor_run(logger=fake_logger, tools=bound)
    run.budget.charge(2)

    with pytest.raises(ToolDeniedError):
        audit(run, clock=StubClock())


# --- absence of evidence is not proof of falsehood -----------------------------------------------------


def test_a_mandatory_key_that_came_back_missing_is_reported_as_absent_not_contradicted(
    fake_logger: Any,
) -> None:
    """Deliberately not a contradiction: the field was looked for and not found."""
    absent = build_claim(claim_id="claim-1", field_key=MANDATORY, support=ClaimSupport.MISSING)
    run = auditor_run(logger=fake_logger, claims=(absent,), mandatory_field_keys=(MANDATORY,))

    output = audit(run, clock=StubClock())

    types = {finding.type for finding in output.findings}
    assert FindingType.MISSING_MANDATORY_FIELD in types
    assert not types & ASSERTS_FALSEHOOD


def test_no_finding_asserting_falsity_ever_rests_only_on_missing_claims(
    fake_logger: Any,
) -> None:
    """The invariant this agent exists to protect, checked on its real output."""
    claims = (
        build_claim(claim_id="claim-1", field_key=MANDATORY, support=ClaimSupport.MISSING),
        build_claim(claim_id="claim-2", field_key="contract.amount", support=ClaimSupport.MISSING),
    )
    run = auditor_run(
        logger=fake_logger, claims=claims, mandatory_field_keys=(MANDATORY, "contract.amount")
    )

    output = audit(run, clock=StubClock())

    # The mechanical re-check the agent runs before returning, re-run here on its output.
    assert_absence_is_not_falsehood(output.findings, claims)
    for finding in output.findings:
        if finding.type in ASSERTS_FALSEHOOD:
            supports = {claim.support for claim in claims if claim.claim_id in finding.claim_ids}
            assert supports != {ClaimSupport.MISSING}


def test_a_missing_claim_already_demoted_does_not_become_an_unsupported_statement(
    fake_logger: Any,
) -> None:
    """The rule excludes absent claims explicitly: a demoted absence is still an absence."""
    absent = build_claim(
        claim_id="claim-1",
        field_key=MANDATORY,
        support=ClaimSupport.MISSING,
        verification=Verification.UNSUPPORTED,
    )
    run = auditor_run(logger=fake_logger, claims=(absent,))

    output = audit(run, clock=StubClock())

    assert all(finding.type is not FindingType.UNSUPPORTED_STATEMENT for finding in output.findings)


def test_a_present_claim_a_verifier_demoted_does_become_an_unsupported_statement(
    fake_logger: Any,
) -> None:
    """The accepted case: it rests on a judged claim, not on an absent one."""
    demoted = build_claim(claim_id="claim-1", verification=Verification.UNSUPPORTED)
    run = auditor_run(logger=fake_logger, claims=(demoted,))

    output = audit(run, clock=StubClock())

    unsupported = [f for f in output.findings if f.type is FindingType.UNSUPPORTED_STATEMENT]
    assert unsupported
    assert unsupported[0].claim_ids == ("claim-1",)


def test_a_contradicted_claim_is_reported_at_a_higher_severity(fake_logger: Any) -> None:
    """A contradiction is a stronger statement than a mere lack of support."""
    run = auditor_run(
        logger=fake_logger,
        claims=(build_claim(claim_id="claim-1", verification=Verification.CONTRADICTED),),
    )

    output = audit(run, clock=StubClock())

    unsupported = [f for f in output.findings if f.type is FindingType.UNSUPPORTED_STATEMENT]
    assert unsupported[0].severity is Severity.HIGH


# --- present-evidence contradictions ------------------------------------------------------------------


def test_two_different_amounts_for_one_key_is_an_inconsistency(fake_logger: Any) -> None:
    """Both numbers are present evidence, so asserting a conflict is legitimate."""
    claims = (
        build_claim(
            claim_id="claim-1", field_key="contract.amount", value=500.0, page=1, block_id="b-1"
        ),
        build_claim(
            claim_id="claim-2", field_key="contract.amount", value=900.0, page=2, block_id="b-2"
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    output = audit(run, clock=StubClock())

    amounts = [f for f in output.findings if f.type is FindingType.INCONSISTENT_AMOUNT]
    assert amounts
    assert set(amounts[0].claim_ids) == {"claim-1", "claim-2"}


def test_one_amount_for_one_key_is_not_an_inconsistency(fake_logger: Any) -> None:
    """Agreement must not be reported as a conflict."""
    claims = (
        build_claim(
            claim_id="claim-1", field_key="contract.amount", value=500.0, page=1, block_id="b-1"
        ),
        build_claim(
            claim_id="claim-2", field_key="contract.amount", value=500.0, page=2, block_id="b-2"
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    output = audit(run, clock=StubClock())

    assert not [f for f in output.findings if f.type is FindingType.INCONSISTENT_AMOUNT]


def test_two_different_dates_for_one_key_is_an_inconsistency(fake_logger: Any) -> None:
    """Same key, two dates, both extracted: a present-evidence contradiction."""
    claims = (
        build_claim(
            claim_id="claim-1", field_key=MANDATORY, value="2026-12-31", page=1, block_id="b-1"
        ),
        build_claim(
            claim_id="claim-2", field_key=MANDATORY, value="2027-01-31", page=2, block_id="b-2"
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    output = audit(run, clock=StubClock())

    assert [f for f in output.findings if f.type is FindingType.INCONSISTENT_DATE]


def test_a_missing_claim_is_never_compared_for_consistency(fake_logger: Any) -> None:
    """An absence has no value to disagree with."""
    claims = (
        build_claim(
            claim_id="claim-1", field_key="contract.amount", value=500.0, page=1, block_id="b-1"
        ),
        build_claim(claim_id="claim-2", field_key="contract.amount", support=ClaimSupport.MISSING),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    output = audit(run, clock=StubClock())

    assert not [f for f in output.findings if f.type is FindingType.INCONSISTENT_AMOUNT]


def test_a_boolean_is_not_treated_as_a_number(fake_logger: Any) -> None:
    """bool is an int in Python; a flag compared as an amount would be a false positive."""
    claims = (
        build_claim(
            claim_id="claim-1", field_key="contract.signed", value=True, page=1, block_id="b-1"
        ),
        build_claim(
            claim_id="claim-2", field_key="contract.signed", value=False, page=2, block_id="b-2"
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    output = audit(run, clock=StubClock())

    assert not [f for f in output.findings if f.type is FindingType.INCONSISTENT_AMOUNT]


def test_an_inference_is_disclosed_as_an_informational_finding(fake_logger: Any) -> None:
    """So the UI can mark it: an inference is never presented as an extraction."""
    inferred = build_claim(
        claim_id="claim-1", support=ClaimSupport.INFERRED, inference_basis="rule.date_from_duration"
    )
    run = auditor_run(logger=fake_logger, claims=(inferred,))

    output = audit(run, clock=StubClock())

    disclosures = [f for f in output.findings if f.summary_key == "finding.inference_used"]
    assert disclosures
    assert disclosures[0].severity is Severity.INFO


# --- an agent never closes its own finding --------------------------------------------------------------


def test_every_finding_the_auditor_raises_is_open(fake_logger: Any) -> None:
    """An agent raises a finding and never closes one."""
    run = auditor_run(
        logger=fake_logger,
        claims=(
            build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        ),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock())

    assert output.findings
    assert all(finding.status is FindingStatus.OPEN for finding in output.findings)
    assert all(finding.review_record_id is None for finding in output.findings)


def test_every_finding_points_at_a_page_and_a_block(fake_logger: Any) -> None:
    """A finding nobody can open is a finding nobody can contest."""
    run = auditor_run(
        logger=fake_logger,
        claims=(
            build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        ),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock())

    assert all(finding.evidence for finding in output.findings)
    assert all(finding.evidence[0].page >= 1 for finding in output.findings)


def test_the_detection_timestamp_comes_from_the_injected_clock(
    fake_logger: Any, fixed_clock: Any
) -> None:
    """No agent reads the wall clock directly, so a run is reproducible."""
    run = auditor_run(
        logger=fake_logger,
        claims=(
            build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        ),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=fixed_clock)

    assert all(finding.detected_at == fixed_clock.now() for finding in output.findings)


# --- the review flag is a floor ---------------------------------------------------------------------------


def test_a_high_severity_finding_raises_the_review_flag(fake_logger: Any) -> None:
    """Severity at or above the floor escalates; the flag can only be raised."""
    run = auditor_run(
        logger=fake_logger,
        claims=(
            build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        ),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock())

    assert REVIEW_SEVERITY_FLOOR is Severity.HIGH
    assert output.requires_human_review is True
    assert output.outcome.needs_review is True


def test_an_informational_finding_alone_does_not_force_review(fake_logger: Any) -> None:
    """The floor means something: not every finding is an escalation."""
    inferred = build_claim(
        claim_id="claim-1", support=ClaimSupport.INFERRED, inference_basis="rule.date_from_duration"
    )
    run = auditor_run(logger=fake_logger, claims=(inferred,))

    output = audit(run, clock=StubClock())

    assert output.findings
    assert output.requires_human_review is False


def test_a_finding_demanding_review_cannot_leave_the_flag_down(
    make_finding: Callable[..., Any],
) -> None:
    """The output refuses to exist with the flag down."""
    with pytest.raises(ValidationError):
        AuditorOutput(
            findings=(make_finding(requires_human_review=True),),
            summary=AuditSummary(checks_run=1, checks_skipped=0),
            requires_human_review=False,
            outcome=success(),
        )


def test_the_review_flag_must_be_reflected_in_the_outcome(
    make_finding: Callable[..., Any],
) -> None:
    """The orchestrator reads the outcome; the two must not disagree."""
    with pytest.raises(ValidationError):
        AuditorOutput(
            findings=(make_finding(requires_human_review=True),),
            summary=AuditSummary(checks_run=1, checks_skipped=0),
            requires_human_review=True,
            outcome=success(needs_review=False),
        )


# --- the severity floor escalates, it never hides ----------------------------------------------------------


def test_a_low_severity_finding_below_the_floor_is_still_reported(fake_logger: Any) -> None:
    """Suppressing it would make the audit look cleaner than it is."""
    inferred = build_claim(
        claim_id="claim-1", support=ClaimSupport.INFERRED, inference_basis="rule.date_from_duration"
    )
    run = auditor_run(logger=fake_logger, claims=(inferred,), severity_floor=Severity.CRITICAL)

    output = audit(run, clock=StubClock())

    assert output.findings
    assert output.summary.info == 1


def test_findings_are_ordered_most_severe_first(fake_logger: Any) -> None:
    """Deterministic order, worst first, so two runs present identically."""
    claims = (
        build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        build_claim(
            claim_id="claim-2",
            support=ClaimSupport.INFERRED,
            inference_basis="rule.x",
            page=2,
            block_id="b-2",
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims, mandatory_field_keys=(MANDATORY,))

    output = audit(run, clock=StubClock())

    ranks = [finding.severity.rank for finding in output.findings]
    assert ranks == sorted(ranks, reverse=True)


def test_the_summary_tallies_every_severity(fake_logger: Any) -> None:
    """The counters are the findings tallied, not an independent estimate."""
    run = auditor_run(
        logger=fake_logger,
        claims=(
            build_claim(claim_id="claim-1", support=ClaimSupport.MISSING, field_key=MANDATORY),
        ),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock())
    summary = output.summary

    total = summary.critical + summary.high + summary.medium + summary.low + summary.info
    assert total == len(output.findings)
    assert summary.claims_without_support == 1


# --- input bounds -----------------------------------------------------------------------------------------


def test_an_audit_needs_at_least_one_claim() -> None:
    """An audit with nothing to check would report a clean result for no reason."""
    with pytest.raises(ValidationError):
        AuditorInput(invocation=build_invocation(), claims=(), ruleset=ruleset_ref())


def test_an_audit_is_capped_at_five_hundred_claims() -> None:
    """A declared bound rather than one discovered under load."""
    with pytest.raises(ValidationError):
        AuditorInput(
            invocation=build_invocation(),
            claims=tuple(build_claim(claim_id=f"c-{i}") for i in range(501)),
            ruleset=ruleset_ref(),
        )


def test_mandatory_field_keys_must_be_unique_and_well_shaped() -> None:
    """A duplicated key would raise the same finding twice."""
    with pytest.raises(ValidationError):
        AuditorInput(
            invocation=build_invocation(),
            claims=(build_claim(),),
            ruleset=ruleset_ref(),
            mandatory_field_keys=(MANDATORY, MANDATORY),
        )
    with pytest.raises(ValidationError):
        AuditorInput(
            invocation=build_invocation(),
            claims=(build_claim(),),
            ruleset=ruleset_ref(),
            mandatory_field_keys=("Contract.End Date",),
        )


def test_a_rules_lookup_result_of_the_wrong_shape_is_refused(fake_logger: Any) -> None:
    """A tool result is data; one of the wrong shape is refused, not coerced."""

    def bad_handler(call: Any) -> object:
        return "not a mapping"

    spec = ToolSpec(
        name=RULES_LOOKUP,
        roles=frozenset({AgentRole.AUDITOR}),
        arg_schema=RULES_LOOKUP_SCHEMA,
        handler=bad_handler,
        timeout_seconds=5,
    )
    broker = ToolBroker([spec], logger=fake_logger, clock=StubClock(), monotonic=StepMonotonic())
    run = auditor_run(logger=fake_logger, tools=broker.for_contract(AUDITOR_CONTRACT))

    with pytest.raises(AgentOutputError):
        audit(run, clock=StubClock())


def test_an_alternative_ruleset_registry_can_be_injected(fake_logger: Any) -> None:
    """The catalogue is a parameter, so a tenant ruleset is still server-side."""
    other = RulesetDefinition(
        ruleset_id="tenant-a", version="2.0.0", rule_keys=frozenset({"mandatory_fields"})
    )
    run = auditor_run(
        logger=fake_logger,
        ruleset=ruleset_ref(ruleset_id="tenant-a", version="2.0.0"),
        mandatory_field_keys=(MANDATORY,),
    )

    output = audit(run, clock=StubClock(), rulesets={"tenant-a": other})

    assert output.outcome.status is OutcomeStatus.OK
    assert output.summary.checks_run == 1


# --- logging ----------------------------------------------------------------------------------------------


def test_the_auditor_logs_counts_and_never_a_claim_statement(fake_logger: Any) -> None:
    """No summary, no statement: both can carry document content."""
    claims = (
        build_claim(
            claim_id="claim-1",
            field_key=MANDATORY,
            statement="Alice Dupont earns 42000 EUR, alice@example.com.",
        ),
    )
    run = auditor_run(logger=fake_logger, claims=claims)

    audit(run, clock=StubClock())

    assert not fake_logger.leaks("Alice Dupont")
    assert not fake_logger.leaks("alice@example.com")
    assert not fake_logger.leaks("42000")
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert not fake_logger.leaks(sentinel)


def test_an_unknown_ruleset_logs_its_id_and_nothing_else(fake_logger: Any) -> None:
    """The id is a server-side identifier, so it is safe and useful to log."""
    run = auditor_run(logger=fake_logger, ruleset=ruleset_ref(ruleset_id="made-up"))

    audit(run, clock=StubClock())

    warned = [r for r in fake_logger.records if r.event == "agent.auditor_unknown_ruleset"]
    assert warned and warned[0].fields["ruleset_id"] == "made-up"


def test_the_output_log_projection_carries_counts_only(make_finding: Callable[..., Any]) -> None:
    """`log_fields` is the only projection that reaches a log line."""
    output = AuditorOutput(
        findings=(make_finding(summary="Alice Dupont's contract contradicts page 4."),),
        summary=AuditSummary(checks_run=1, checks_skipped=0, high=1),
        requires_human_review=True,
        outcome=success(needs_review=True),
    )

    fields = output.log_fields()

    assert fields["finding_count"] == 1
    assert "findings" not in fields
    assert "Alice Dupont" not in str(fields)


def test_a_caller_identity_is_carried_but_never_logged_as_a_user_id(fake_logger: Any) -> None:
    """user_id may be an email; the preamble omits it."""
    run = auditor_run(
        logger=fake_logger,
        identity=build_agent_context(roles=frozenset({Role.AUDITOR}), user_id="alice@example.com"),
    )

    audit(run, clock=StubClock())

    assert not fake_logger.leaks("alice@example.com")
