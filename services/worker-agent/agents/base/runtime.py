"""Bounded execution of one agent step: clamp, attempt, validate, report.

The runtime is where the limits become real. It clamps the requested limits down to the
contract's ceiling, enforces a wall-clock deadline and a bounded retry count, validates the
output against the contract's model, re-checks provenance, and applies the review floor so no
agent output can drop a review that policy imposes.

Determinism matters more than wall time here: there is no sleep, and the clock is injected, so a
deadline test needs no real delay.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any, Final, TypeVar

from docagent_shared.errors import DocAgentError
from docagent_shared.ports import LoggerPort
from pydantic import BaseModel

from .context import BoundedContext, ContextBudget
from .contract import (
    AgentContract,
    AgentInvocation,
    AgentLimits,
    AgentOutcome,
    AgentUsage,
    Claim,
    OutcomeStatus,
    contract_log_fields,
    require_cited_claims,
    resolve_review,
)
from .errors import (
    AgentContractError,
    AgentDeadlineError,
    AgentOutputError,
    ProvenanceError,
    ToolBudgetError,
    ToolDeniedError,
    ToolSchemaError,
    ToolTimeoutError,
)
from .tools import BoundToolBroker, ToolBroker, ToolBudget

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)

# Never retried: each means the output must not ship, and a second attempt would produce the
# same refusal. Retrying a denied tool call would also multiply the audit noise for no gain.
NON_RETRYABLE: Final[tuple[type[Exception], ...]] = (
    AgentContractError,
    AgentOutputError,
    ProvenanceError,
    ToolDeniedError,
    ToolSchemaError,
    ToolBudgetError,
)


class AgentRunContext[InputT: BaseModel]:
    """What a step function is given. Everything bounded is already bounded here."""

    __slots__ = (
        "attempt",
        "budget",
        "context_budget",
        "contract",
        "invocation",
        "limits",
        "logger",
        "payload",
        "tools",
    )

    def __init__(
        self,
        *,
        contract: AgentContract,
        invocation: AgentInvocation,
        payload: InputT,
        limits: AgentLimits,
        context_budget: ContextBudget,
        budget: ToolBudget,
        tools: BoundToolBroker | None,
        logger: LoggerPort,
        attempt: int,
    ) -> None:
        self.contract = contract
        self.invocation = invocation
        self.payload = payload
        self.limits = limits
        self.context_budget = context_budget
        self.budget = budget
        self.tools = tools
        self.logger = logger
        self.attempt = attempt

    def require_tools(self) -> BoundToolBroker:
        """A step that needs a tool must have been given a broker. Fail closed if not."""
        if self.tools is None:
            raise AgentContractError(
                "step requires a tool but no broker was bound", role=self.contract.role.value
            )
        return self.tools

    def log_fields(self) -> dict[str, object]:
        return contract_log_fields(self.contract, self.invocation) | {
            "attempt": self.attempt,
            **self.budget.log_fields(),
        }


StepFn = Callable[[AgentRunContext[InputT]], OutputT]


class AgentRun[OutputT: BaseModel]:
    """The result of a bounded invocation: an output when there is one, and always an outcome."""

    __slots__ = ("outcome", "output")

    def __init__(self, *, output: OutputT | None, outcome: AgentOutcome) -> None:
        self.output = output
        self.outcome = outcome

    @property
    def succeeded(self) -> bool:
        return self.output is not None and self.outcome.status in (
            OutcomeStatus.OK,
            OutcomeStatus.PARTIAL,
        )

    def require_output(self) -> OutputT:
        if self.output is None:
            raise AgentOutputError(
                "no output produced", reason_key=self.outcome.reason_key or "agent.no_output"
            )
        return self.output

    def __repr__(self) -> str:
        return (
            f"AgentRun(status={self.outcome.status.value!r}, "
            f"has_output={self.output is not None}, needs_review={self.outcome.needs_review})"
        )


def _outcome_of(output: BaseModel) -> AgentOutcome:
    outcome = getattr(output, "outcome", None)
    if not isinstance(outcome, AgentOutcome):
        # Every agent output ends with an outcome; without one nothing downstream can tell a
        # refusal from a success.
        raise AgentOutputError("agent output must carry an AgentOutcome")
    return outcome


def _claims_of(output: BaseModel) -> Sequence[Claim]:
    claims = getattr(output, "claims", ())
    if not isinstance(claims, Sequence):
        return ()
    return [claim for claim in claims if isinstance(claim, Claim)]


def run_agent[InputT: BaseModel, OutputT: BaseModel](
    contract: AgentContract,
    step: StepFn[InputT, OutputT],
    payload: InputT,
    *,
    invocation: AgentInvocation,
    logger: LoggerPort,
    monotonic: Callable[[], float] = time.monotonic,
    broker: ToolBroker | None = None,
    context_budget: ContextBudget | None = None,
    policy_requires_review: bool = False,
    retry_on: tuple[type[Exception], ...] = (),
) -> AgentRun[OutputT]:
    """Run one agent step under its contract. Never raises for a refusal; always reports one."""
    if not isinstance(payload, contract.input_model):
        raise AgentContractError(
            "payload does not match the contract input model",
            role=contract.role.value,
            expected=contract.input_model.__name__,
        )

    limits = contract.clamp(invocation.limits)
    budget = ToolBudget(limits.max_tool_calls or 0)
    bound = broker.for_contract(contract) if broker is not None else None
    budget_in = (context_budget or ContextBudget()).narrowed_to(
        max_input_tokens=limits.max_input_tokens
    )

    preamble = contract_log_fields(contract, invocation)
    started = monotonic()
    deadline = started + float(limits.timeout_seconds)
    logger.info("agent.started", **preamble, **limits.log_fields())

    retries = 0
    last_error: Exception | None = None
    for attempt in range(1, contract.limits.max_attempts + 1):
        if monotonic() >= deadline:
            return _failed(
                preamble,
                logger,
                reason_key="agent.deadline_exceeded",
                error=AgentDeadlineError(
                    "agent exceeded its wall-clock budget",
                    timeout_seconds=limits.timeout_seconds,
                ),
                duration_ms=_elapsed_ms(monotonic, started),
                retries=retries,
                budget=budget,
                policy_requires_review=policy_requires_review,
            )

        run_ctx: AgentRunContext[InputT] = AgentRunContext(
            contract=contract,
            invocation=invocation,
            payload=payload,
            limits=limits,
            context_budget=budget_in,
            budget=budget,
            tools=bound,
            logger=logger,
            attempt=attempt,
        )
        try:
            output = step(run_ctx)
        except NON_RETRYABLE as error:
            # Deterministic refusal or invariant breach: surface it, do not retry it.
            # The loop's attempt OVERRIDES the preamble's rather than being passed beside it:
            # the preamble already carries the invocation's plan-level attempt, so a second
            # keyword would be a duplicate argument and lose the refusal to a TypeError.
            logger.error(
                "agent.refused",
                **(preamble | {"attempt": attempt}),
                error_code=getattr(error, "code", "agent_error"),
            )
            raise
        except ToolTimeoutError as error:
            last_error = error
            retries += 1
            logger.warn(
                "agent.retry",
                **(preamble | {"attempt": attempt}),
                error_code=error.code,
            )
            continue
        except retry_on as error:
            last_error = error
            retries += 1
            logger.warn(
                "agent.retry",
                **(preamble | {"attempt": attempt}),
                retries=retries,
                error_code=getattr(error, "code", type(error).__name__),
            )
            continue

        return _validated(
            contract,
            output,
            preamble=preamble,
            logger=logger,
            duration_ms=_elapsed_ms(monotonic, started),
            retries=retries,
            budget=budget,
            policy_requires_review=policy_requires_review,
        )

    return _failed(
        preamble,
        logger,
        reason_key="agent.attempts_exhausted",
        error=last_error,
        duration_ms=_elapsed_ms(monotonic, started),
        retries=retries,
        budget=budget,
        policy_requires_review=policy_requires_review,
    )


def _elapsed_ms(monotonic: Callable[[], float], started: float) -> int:
    return max(0, int((monotonic() - started) * 1000))


def _usage(*, duration_ms: int, retries: int, budget: ToolBudget) -> AgentUsage:
    return AgentUsage(duration_ms=duration_ms, retries=retries, tool_calls=budget.used)


def _validated[OutputT: BaseModel](
    contract: AgentContract,
    output: OutputT,
    *,
    preamble: dict[str, object],
    logger: LoggerPort,
    duration_ms: int,
    retries: int,
    budget: ToolBudget,
    policy_requires_review: bool,
) -> AgentRun[OutputT]:
    """Check the output against its own contract, then stamp usage and the review floor."""
    if not isinstance(output, contract.output_model):
        raise AgentOutputError(
            "step returned a type its contract does not declare",
            role=contract.role.value,
            expected=contract.output_model.__name__,
        )

    # Re-check provenance on whatever claims came back: a claim that cannot resolve to
    # (version, hash, page, block) is a hard error, not a low-confidence result.
    require_cited_claims(_claims_of(output))

    outcome = _outcome_of(output)
    needs_review = resolve_review(
        policy_requires=policy_requires_review, agent_raised=outcome.needs_review
    )
    stamped = outcome.model_copy(
        update={
            "usage": _usage(duration_ms=duration_ms, retries=retries, budget=budget),
            "needs_review": needs_review,
        }
    )
    final: OutputT = output.model_copy(update={"outcome": stamped})
    logger.info("agent.finished", **preamble, **stamped.log_fields())
    return AgentRun(output=final, outcome=stamped)


def _failed(
    preamble: dict[str, object],
    logger: LoggerPort,
    *,
    reason_key: str,
    error: Exception | None,
    duration_ms: int,
    retries: int,
    budget: ToolBudget,
    policy_requires_review: bool,
) -> AgentRun[Any]:
    """A bounded failure is still a reported outcome; the review floor still applies."""
    code = error.code if isinstance(error, DocAgentError) else None
    outcome = AgentOutcome(
        status=OutcomeStatus.FAILED,
        reason_key=reason_key,
        error_code=code,
        usage=_usage(duration_ms=duration_ms, retries=retries, budget=budget),
        # A failed step cannot clear a review policy imposes; it can only leave it standing.
        needs_review=resolve_review(policy_requires=policy_requires_review, agent_raised=False),
    )
    logger.error("agent.failed", **preamble, **outcome.log_fields())
    return AgentRun(output=None, outcome=outcome)


def refusal(
    *,
    reason_key: str,
    duration_ms: int = 0,
    needs_review: bool = False,
) -> AgentOutcome:
    """The outcome an agent returns when it cannot proceed safely. A result, not an exception."""
    return AgentOutcome(
        status=OutcomeStatus.REFUSED,
        reason_key=reason_key,
        usage=AgentUsage(duration_ms=duration_ms),
        needs_review=needs_review,
    )


def partial(
    *,
    reason_key: str,
    duration_ms: int = 0,
    needs_review: bool = False,
) -> AgentOutcome:
    """Truncated or incomplete, and saying so. Never dressed up as `ok`."""
    return AgentOutcome(
        status=OutcomeStatus.PARTIAL,
        reason_key=reason_key,
        usage=AgentUsage(duration_ms=duration_ms),
        needs_review=needs_review,
    )


def success(*, duration_ms: int = 0, needs_review: bool = False) -> AgentOutcome:
    return AgentOutcome(
        status=OutcomeStatus.OK,
        usage=AgentUsage(duration_ms=duration_ms),
        needs_review=needs_review,
    )


def outcome_for_context(context: BoundedContext, *, truncation_reason_key: str) -> AgentOutcome:
    """`ok` only when nothing was cut; a truncated context yields a `partial` outcome."""
    if context.truncation.truncated:
        return partial(reason_key=truncation_reason_key)
    return success()


__all__ = [
    "NON_RETRYABLE",
    "AgentRun",
    "AgentRunContext",
    "StepFn",
    "outcome_for_context",
    "partial",
    "refusal",
    "run_agent",
    "success",
]
