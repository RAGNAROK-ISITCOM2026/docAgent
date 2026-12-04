"""Bounded execution: the limits become real here, and a refusal is reported rather than raised.

The two controls worth breaking a build over: the NON_RETRYABLE tuple (retrying a denied tool
call or an invariant breach would multiply audit noise and could ship bad output on a later
attempt), and the review floor, which is re-applied on the success path AND the failure path.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from docagent_shared.errors import DocAgentError
from docagent_shared.evidence import Sensitivity
from pydantic import BaseModel, ConfigDict

from agents.base.context import BoundedContext, ContextBudget, TruncationReport
from agents.base.contract import (
    AgentContract,
    AgentOutcome,
    AgentRole,
    Claim,
    OutcomeStatus,
)
from agents.base.errors import (
    AgentContractError,
    AgentDeadlineError,
    AgentOutputError,
    ProvenanceError,
    ToolBudgetError,
    ToolDeniedError,
    ToolSchemaError,
    ToolTimeoutError,
)
from agents.base.runtime import (
    NON_RETRYABLE,
    AgentRun,
    AgentRunContext,
    outcome_for_context,
    partial,
    refusal,
    run_agent,
    success,
)
from agents.base.tools import ToolBroker, ToolBudget, ToolSpec

from .conftest import (
    PERSONAL_DATA_SENTINELS,
    StepMonotonic,
    StubClock,
    build_claim,
    build_contract_limits,
    build_invocation,
    build_limits,
)


class StepInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    marker: str = "input"


class OtherInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class StepOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: AgentOutcome
    claims: tuple[Claim, ...] = ()


class OtherOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: AgentOutcome


class NoOutcomeOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str = "no outcome here"


class Transient(DocAgentError):
    code = "transient_test_error"


def build_contract(**overrides: Any) -> AgentContract:
    tools = overrides.pop("tools", frozenset())
    limits = overrides.pop("limits", None) or build_contract_limits(
        max_tool_calls=2 if tools else 0
    )
    defaults: dict[str, Any] = {
        "role": AgentRole.EVALUATOR,
        "mission_key": "agent.evaluator.mission",
        "input_model": StepInput,
        "output_model": StepOutput,
        "tools": tools,
        "limits": limits,
    }
    return AgentContract(**(defaults | overrides))


def ok_step(run: AgentRunContext[StepInput]) -> StepOutput:
    return StepOutput(outcome=success())


def run(
    step: Callable[[AgentRunContext[Any]], Any],
    *,
    logger: Any,
    contract: AgentContract | None = None,
    payload: BaseModel | None = None,
    **kwargs: Any,
) -> AgentRun[Any]:
    return run_agent(
        contract or build_contract(),
        step,
        payload if payload is not None else StepInput(),
        invocation=kwargs.pop("invocation", None) or build_invocation(),
        logger=logger,
        **kwargs,
    )


def empty_context(truncation: TruncationReport) -> BoundedContext:
    return BoundedContext(
        passages=(), citations=(), truncation=truncation, sensitivity=Sensitivity.INTERNAL
    )


# --- the input type-check -----------------------------------------------------------------------


def test_a_payload_of_the_wrong_type_is_refused_before_the_step_runs(fake_logger: Any) -> None:
    """A step must never see a payload its contract does not declare."""
    calls: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        calls.append(1)
        return StepOutput(outcome=success())

    with pytest.raises(AgentContractError):
        run(step, logger=fake_logger, payload=OtherInput())

    assert not calls


def test_the_type_check_error_names_the_expected_model_and_no_content(fake_logger: Any) -> None:
    """An operator needs to know which contract was violated, not what was in the payload."""
    with pytest.raises(AgentContractError) as raised:
        run(ok_step, logger=fake_logger, payload=OtherInput())

    assert raised.value.details["expected"] == "StepInput"
    assert raised.value.details["role"] == "evaluator"


# --- clamping and the tool budget ---------------------------------------------------------------


def test_the_step_sees_limits_clamped_to_the_contract_ceiling(fake_logger: Any) -> None:
    """The requested limits never reach a step unclamped."""
    seen: list[AgentRunContext[StepInput]] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx)
        return StepOutput(outcome=success())

    contract = build_contract(
        limits=build_contract_limits(max_output_tokens=100, timeout_seconds=10)
    )
    run(
        step,
        logger=fake_logger,
        contract=contract,
        invocation=build_invocation(
            limits=build_limits(max_output_tokens=99_999, timeout_seconds=600)
        ),
    )

    assert seen[0].limits.max_output_tokens == 100
    assert seen[0].limits.timeout_seconds == 10


def test_the_tool_budget_is_sized_from_the_clamped_limit(fake_logger: Any) -> None:
    """An agent with no allowlist gets a zero budget, whatever the plan requested."""
    seen: list[ToolBudget] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx.budget)
        return StepOutput(outcome=success())

    run(
        step,
        logger=fake_logger,
        invocation=build_invocation(limits=build_limits(max_tool_calls=99)),
    )

    assert seen[0].max_calls == 0
    with pytest.raises(ToolBudgetError):
        seen[0].charge()


def test_the_context_budget_is_narrowed_to_the_clamped_token_ceiling(fake_logger: Any) -> None:
    """The input cap follows the clamped limit, so a wide ContextBudget cannot widen it."""
    seen: list[ContextBudget] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx.context_budget)
        return StepOutput(outcome=success())

    run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_input_tokens=256)),
        context_budget=ContextBudget(max_input_tokens=100_000),
    )

    assert seen[0].max_input_tokens == 256


def test_a_step_that_needs_a_tool_without_a_broker_fails_closed(fake_logger: Any) -> None:
    """No broker bound means no tool, not an unbrokered call."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        ctx.require_tools()
        return StepOutput(outcome=success())

    with pytest.raises(AgentContractError):
        run(step, logger=fake_logger)


def test_a_bound_broker_is_handed_to_the_step_when_one_is_supplied(fake_logger: Any) -> None:
    """The broker reaches the step already pinned to the contract's role and allowlist."""
    spec = ToolSpec(
        name="rules.lookup",
        roles=frozenset({AgentRole.EVALUATOR}),
        arg_schema={"type": "object", "additionalProperties": False, "properties": {}},
        handler=lambda call: None,
        timeout_seconds=5,
    )
    broker = ToolBroker([spec], logger=fake_logger, clock=StubClock(), monotonic=StepMonotonic())
    seen: list[frozenset[str]] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx.require_tools().tools)
        return StepOutput(outcome=success())

    run(
        step,
        logger=fake_logger,
        contract=build_contract(tools=frozenset({"rules.lookup"})),
        broker=broker,
    )

    assert seen == [frozenset({"rules.lookup"})]


# --- the monotonic wall-clock deadline ----------------------------------------------------------


def test_a_run_past_its_deadline_fails_without_running_the_step(fake_logger: Any) -> None:
    """The deadline is checked before each attempt, so an overrun never starts another one."""
    calls: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        calls.append(1)
        return StepOutput(outcome=success())

    # Each monotonic reading jumps 100s; the contract's timeout ceiling is 20s.
    result = run(step, logger=fake_logger, monotonic=StepMonotonic(step=100.0))

    assert not calls
    assert result.output is None
    assert result.outcome.status is OutcomeStatus.FAILED
    assert result.outcome.reason_key == "agent.deadline_exceeded"
    assert result.outcome.error_code == AgentDeadlineError.code


def test_a_run_inside_its_deadline_is_unaffected(fake_logger: Any) -> None:
    """The deadline is a ceiling, not a penalty on a fast step."""
    result = run(ok_step, logger=fake_logger, monotonic=StepMonotonic(step=0.001))

    assert result.succeeded
    assert result.outcome.status is OutcomeStatus.OK


def test_a_failed_run_still_reports_a_duration_and_the_tool_calls_used(fake_logger: Any) -> None:
    """Usage is reported on every path; a failure with no metrics is unmeasurable."""
    result = run(ok_step, logger=fake_logger, monotonic=StepMonotonic(step=100.0))

    assert result.outcome.usage.duration_ms > 0
    assert result.outcome.usage.tool_calls == 0
    assert result.outcome.usage.retries == 0


# --- bounded retry and the hard NON_RETRYABLE tuple ---------------------------------------------


def test_the_non_retryable_tuple_is_exactly_the_six_declared_errors() -> None:
    """Each means the output must not ship; a second attempt would produce the same refusal."""
    assert NON_RETRYABLE == (
        AgentContractError,
        AgentOutputError,
        ProvenanceError,
        ToolDeniedError,
        ToolSchemaError,
        ToolBudgetError,
    )


@pytest.mark.parametrize("error_type", NON_RETRYABLE)
def test_a_non_retryable_error_is_raised_on_the_first_attempt_and_never_retried(
    fake_logger: Any, error_type: type[DocAgentError]
) -> None:
    """One attempt, then surfaced: retrying a denied call multiplies audit noise for no gain."""
    attempts: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        attempts.append(ctx.attempt)
        raise error_type("refused")

    with pytest.raises(error_type):
        run(
            step,
            logger=fake_logger,
            contract=build_contract(limits=build_contract_limits(max_attempts=5)),
        )

    assert attempts == [1]


@pytest.mark.parametrize("error_type", NON_RETRYABLE)
def test_retry_on_cannot_re_enable_a_non_retryable_error(
    fake_logger: Any, error_type: type[DocAgentError]
) -> None:
    """A caller passing the error in `retry_on` must not be able to buy itself a second go."""
    attempts: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        attempts.append(ctx.attempt)
        raise error_type("refused")

    with pytest.raises(error_type):
        run(
            step,
            logger=fake_logger,
            contract=build_contract(limits=build_contract_limits(max_attempts=5)),
            retry_on=NON_RETRYABLE,
        )

    assert attempts == [1]


def test_a_non_retryable_refusal_is_logged_with_its_error_code_and_no_content(
    fake_logger: Any,
) -> None:
    """The refusal reaches a log line as a code, never as a message with a passage in it."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        raise AgentOutputError("coverage hole", statement="Alice Dupont earns 42000 EUR.")

    with pytest.raises(AgentOutputError):
        run(step, logger=fake_logger)

    refused = [record for record in fake_logger.records if record.event == "agent.refused"]
    assert refused and refused[0].fields["error_code"] == "agent_output_invalid"
    assert not fake_logger.leaks("Alice Dupont")


def test_a_tool_timeout_is_always_retried_up_to_the_contract_ceiling(fake_logger: Any) -> None:
    """A timeout is transient, so it is the one tool error the runtime retries by default."""
    attempts: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        attempts.append(ctx.attempt)
        raise ToolTimeoutError("slow tool")

    result = run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_attempts=3)),
    )

    assert attempts == [1, 2, 3]
    assert result.output is None
    assert result.outcome.reason_key == "agent.attempts_exhausted"
    assert result.outcome.error_code == ToolTimeoutError.code
    assert result.outcome.usage.retries == 3


def test_retries_are_bounded_by_the_contract_not_by_the_caller(fake_logger: Any) -> None:
    """`max_attempts` lives in the contract; no argument to `run_agent` can raise it."""
    attempts: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        attempts.append(ctx.attempt)
        raise ToolTimeoutError("slow tool")

    run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_attempts=1)),
    )

    assert attempts == [1]


def test_a_retryable_error_that_clears_returns_the_later_attempts_output(
    fake_logger: Any,
) -> None:
    """A transient failure is retried, and the run reports how many retries it took."""
    attempts: list[int] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        attempts.append(ctx.attempt)
        if ctx.attempt == 1:
            raise Transient("try again")
        return StepOutput(outcome=success())

    result = run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_attempts=3)),
        retry_on=(Transient,),
    )

    assert attempts == [1, 2]
    assert result.succeeded
    assert result.outcome.usage.retries == 1


def test_an_unlisted_exception_is_not_swallowed(fake_logger: Any) -> None:
    """Only declared retryables are retried; anything else propagates to the supervisor."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        raise ZeroDivisionError("bug")

    with pytest.raises(ZeroDivisionError):
        run(step, logger=fake_logger)


def test_the_tool_budget_is_shared_across_attempts(fake_logger: Any) -> None:
    """A retry must not reset the budget, or a retried step could call a tool twice over."""
    seen: list[ToolBudget] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx.budget)
        if ctx.attempt == 1:
            raise ToolTimeoutError("slow tool")
        return StepOutput(outcome=success())

    run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_attempts=2)),
    )

    assert seen[0] is seen[1]


# --- output re-validation -----------------------------------------------------------------------


def test_a_step_returning_a_type_its_contract_does_not_declare_is_refused(
    fake_logger: Any,
) -> None:
    """The output model is re-checked after the step, not only trusted from the annotation."""

    def step(ctx: AgentRunContext[StepInput]) -> Any:
        return OtherOutput(outcome=success())

    with pytest.raises(AgentOutputError):
        run(step, logger=fake_logger)


def test_an_output_without_an_outcome_is_refused(fake_logger: Any) -> None:
    """Without an outcome nothing downstream can tell a refusal from a success."""

    def step(ctx: AgentRunContext[StepInput]) -> Any:
        return NoOutcomeOutput()

    with pytest.raises(AgentOutputError):
        run(step, logger=fake_logger, contract=build_contract(output_model=NoOutcomeOutput))


def test_the_provenance_of_every_returned_claim_is_rechecked_on_success(
    fake_logger: Any,
) -> None:
    """A claim that cannot resolve to a location is a hard error, not a low-confidence result."""
    # model_construct skips the field validators, which is exactly the path this re-check exists
    # to catch: a claim that reached the output without going through Claim's own validation.
    uncited = Claim.model_construct(**(build_claim().model_dump() | {"citations": ()}))

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput.model_construct(outcome=success(), claims=(uncited,))

    with pytest.raises(ProvenanceError):
        run(step, logger=fake_logger)


def test_a_well_cited_claim_passes_the_recheck(fake_logger: Any) -> None:
    """The accepted case, so the refusal above is about the missing citation alone."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(outcome=success(), claims=(build_claim(),))

    assert run(step, logger=fake_logger).succeeded


def test_usage_is_stamped_onto_the_returned_outcome(fake_logger: Any) -> None:
    """A step cannot report its own duration or tool count; the runtime measures both."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(outcome=success(duration_ms=999_999))

    result = run(step, logger=fake_logger, monotonic=StepMonotonic(step=0.5))

    assert result.outcome.usage.duration_ms != 999_999
    assert result.outcome.usage.tool_calls == 0
    assert result.outcome.usage.retries == 0


def test_the_returned_output_carries_the_stamped_outcome(fake_logger: Any) -> None:
    """The stamped outcome is on the output too, so a consumer reads one consistent object."""
    result = run(ok_step, logger=fake_logger)

    assert result.require_output().outcome == result.outcome


# --- the review floor, on both paths ------------------------------------------------------------


def test_a_policy_imposed_review_survives_an_agent_that_did_not_raise_it(
    fake_logger: Any,
) -> None:
    """An agent output can add review and can never take away what policy imposes."""
    result = run(ok_step, logger=fake_logger, policy_requires_review=True)

    assert result.outcome.needs_review is True
    assert result.require_output().outcome.needs_review is True


def test_an_agent_raised_review_survives_a_policy_that_does_not_require_one(
    fake_logger: Any,
) -> None:
    """The floor is a disjunction, so either side alone is enough."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(outcome=success(needs_review=True))

    result = run(step, logger=fake_logger, policy_requires_review=False)

    assert result.outcome.needs_review is True


def test_a_failed_run_cannot_clear_a_review_policy_imposes(fake_logger: Any) -> None:
    """The failure path applies the same floor: failing is not a way to drop a review."""
    result = run(
        ok_step,
        logger=fake_logger,
        monotonic=StepMonotonic(step=100.0),
        policy_requires_review=True,
    )

    assert result.outcome.status is OutcomeStatus.FAILED
    assert result.outcome.needs_review is True


def test_an_exhausted_run_cannot_clear_a_review_policy_imposes(fake_logger: Any) -> None:
    """Same floor after the retries run out, which is the other way a run ends with no output."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        raise ToolTimeoutError("slow tool")

    result = run(
        step,
        logger=fake_logger,
        contract=build_contract(limits=build_contract_limits(max_attempts=2)),
        policy_requires_review=True,
    )

    assert result.outcome.reason_key == "agent.attempts_exhausted"
    assert result.outcome.needs_review is True


# --- AgentRun -----------------------------------------------------------------------------------


def test_a_run_with_no_output_is_not_a_success(fake_logger: Any) -> None:
    """`succeeded` requires an output; a reported failure must never read as a success."""
    result = run(ok_step, logger=fake_logger, monotonic=StepMonotonic(step=100.0))

    assert not result.succeeded
    with pytest.raises(AgentOutputError):
        result.require_output()


def test_a_partial_run_still_counts_as_succeeded_with_output(fake_logger: Any) -> None:
    """Partial is an honest result with usable output, not a failure."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(outcome=partial(reason_key="agent.truncated"))

    result = run(step, logger=fake_logger)

    assert result.succeeded
    assert result.outcome.status is OutcomeStatus.PARTIAL


def test_a_refusal_is_reported_and_never_raised(fake_logger: Any) -> None:
    """A refusal is a first-class result: `run_agent` returns it instead of throwing."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(outcome=refusal(reason_key="agent.no_source"))

    result = run(step, logger=fake_logger)

    assert result.outcome.status is OutcomeStatus.REFUSED
    assert not result.succeeded
    assert result.output is not None  # refused, with its reason, not discarded


def test_a_runs_repr_carries_no_output_content() -> None:
    """A run reaching a debug line must not print the document-derived output."""
    result: AgentRun[Any] = AgentRun(output=StepOutput(outcome=success()), outcome=success())

    rendered = repr(result)
    assert "has_output=True" in rendered
    assert "needs_review=False" in rendered
    assert "claims" not in rendered


# --- the outcome constructors -------------------------------------------------------------------


def test_the_outcome_constructors_set_their_own_status() -> None:
    """Three named shapes, so no caller has to assemble a status by hand."""
    assert refusal(reason_key="a.b").status is OutcomeStatus.REFUSED
    assert partial(reason_key="a.b").status is OutcomeStatus.PARTIAL
    assert success().status is OutcomeStatus.OK


def test_a_truncated_context_never_yields_an_ok_outcome() -> None:
    """Truncation is reported in the outcome, not hidden behind a success."""
    truncated = empty_context(
        TruncationReport(blocks_dropped=1, reason_keys=("context.dropped_block_cap",))
    )

    outcome = outcome_for_context(truncated, truncation_reason_key="agent.truncated")

    assert outcome.status is OutcomeStatus.PARTIAL
    assert outcome.reason_key == "agent.truncated"


def test_an_untruncated_context_yields_ok() -> None:
    """The accepted case, so the partial above is about the truncation alone."""
    outcome = outcome_for_context(
        empty_context(TruncationReport()), truncation_reason_key="agent.truncated"
    )

    assert outcome.status is OutcomeStatus.OK


# --- logging ------------------------------------------------------------------------------------


def test_every_run_logs_a_start_and_a_finish_with_identifiers_only(fake_logger: Any) -> None:
    """Ids, agent, limits and counts. Never a prompt, a response or a claim statement."""

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        return StepOutput(
            outcome=success(),
            claims=(build_claim(statement="Alice Dupont earns 42000 EUR."),),
        )

    run(step, logger=fake_logger)

    assert fake_logger.events() == ["agent.started", "agent.finished"]
    assert not fake_logger.leaks("Alice Dupont")
    assert not fake_logger.leaks("42000")
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert not fake_logger.leaks(sentinel)


def test_a_failed_run_logs_at_error_level(fake_logger: Any) -> None:
    """A failure must be visible to an operator without reading the happy-path stream."""
    run(ok_step, logger=fake_logger, monotonic=StepMonotonic(step=100.0))

    assert [record.level for record in fake_logger.records] == ["info", "error"]
    assert fake_logger.records[-1].event == "agent.failed"


def test_the_run_context_log_fields_carry_the_attempt_and_the_budget(fake_logger: Any) -> None:
    """A step's own log lines inherit the attempt number and the tool-call counters."""
    seen: list[dict[str, object]] = []

    def step(ctx: AgentRunContext[StepInput]) -> StepOutput:
        seen.append(ctx.log_fields())
        return StepOutput(outcome=success())

    run(step, logger=fake_logger)

    assert seen[0]["attempt"] == 1
    assert seen[0]["tool_calls_used"] == 0
    assert seen[0]["max_tool_calls"] == 0
    assert seen[0]["agent"] == "evaluator"
    assert "user_id" not in seen[0]
