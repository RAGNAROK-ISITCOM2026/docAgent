"""Builders and fakes for the agent suites. Pure Python: no network, no DB, no sleep.

The worker-root `conftest.py` already supplies the port fakes and the evidence builders; this
file adds only what the agent contract needs on top. `PERSONAL_DATA_SENTINELS` is imported from
`orchestrator/tests/conftest.py` rather than redefined, so there is one list of strings that
must never reach a log field.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.evidence import Provenance
from docagent_shared.ids import CorrelationId, RunId, TenantId
from docagent_shared.ports import LoggerPort

from agents.base.context import ContextBudget
from agents.base.contract import (
    AgentInvocation,
    AgentLimits,
    Claim,
    ClaimSupport,
    ContractLimits,
    DetectedBy,
    DocumentRef,
    Finding,
    FindingStatus,
    FindingType,
    IRBlock,
    MissingReason,
    ProducedBy,
    Severity,
)
from agents.base.runtime import AgentRunContext
from agents.base.tools import ToolBudget

# Reused, not redefined: one list of strings that must never reach a logged field.
from orchestrator.tests.conftest import PERSONAL_DATA_SENTINELS

AGENT_FIXED_NOW = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
ZERO_HASH = "sha256:" + "0" * 64
ONE_HASH = "sha256:" + "1" * 64


class StepMonotonic:
    """Controllable monotonic source, so a deadline test needs no real delay."""

    def __init__(self, start: float = 0.0, step: float = 0.0) -> None:
        self.value = start
        self.step = step
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        current = self.value
        self.value += self.step
        return current

    def tick(self, seconds: float) -> None:
        self.value += seconds


class StubClock:
    """ClockPort returning a constant instant."""

    def __init__(self, moment: datetime = AGENT_FIXED_NOW) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


def build_agent_context(**overrides: Any) -> RequestContext:
    defaults: dict[str, Any] = {
        "tenant_id": TenantId("tenant-a"),
        "user_id": "user-1",
        "roles": frozenset({Role.EDITOR}),
        "acl_version": "acl-7",
        "corpus_id": "corpus-main",
        "run_id": RunId("run-1"),
        "correlation_id": CorrelationId("corr-1"),
    }
    return RequestContext(**(defaults | overrides))


def build_limits(**overrides: Any) -> AgentLimits:
    defaults: dict[str, Any] = {
        "max_output_tokens": 2048,
        "timeout_seconds": 30,
        "max_input_tokens": 4096,
        "max_tool_calls": 4,
        "max_cost_micros": 10_000,
    }
    return AgentLimits(**(defaults | overrides))


def build_contract_limits(**overrides: Any) -> ContractLimits:
    defaults: dict[str, Any] = {
        "max_output_tokens": 1024,
        "timeout_seconds": 20,
        "max_attempts": 2,
        "stop_condition_key": "agent.test.stop.done",
        "max_input_tokens": 2048,
        "max_tool_calls": 0,
        "max_cost_micros": 5_000,
    }
    return ContractLimits(**(defaults | overrides))


def build_invocation(**overrides: Any) -> AgentInvocation:
    identity = overrides.pop("identity", None) or build_agent_context()
    limits = overrides.pop("limits", None) or build_limits()
    defaults: dict[str, Any] = {
        "identity": identity,
        "plan_id": "plan-1",
        "step_id": "step-1",
        "attempt": 1,
        "limits": limits,
    }
    return AgentInvocation(**(defaults | overrides))


def build_document_ref(**overrides: Any) -> DocumentRef:
    defaults: dict[str, Any] = {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "source_hash": ZERO_HASH,
    }
    return DocumentRef(**(defaults | overrides))


def build_agent_provenance(**overrides: Any) -> Provenance:
    defaults: dict[str, Any] = {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "content_hash": ZERO_HASH,
        "page": 1,
        "block_id": "b-1",
    }
    return Provenance(**(defaults | overrides))


def build_claim(**overrides: Any) -> Claim:
    """Defaults to an extracted claim; pass support=... for the other two shapes."""
    prov_keys = {"document_id", "version_id", "content_hash", "page", "block_id"}
    prov_overrides = {key: overrides.pop(key) for key in list(overrides) if key in prov_keys}
    citations = overrides.pop("citations", None)
    if citations is None:
        citations = (build_agent_provenance(**prov_overrides),)
    support = overrides.pop("support", ClaimSupport.EXTRACTED)
    defaults: dict[str, Any] = {
        "claim_id": "claim-1",
        "field_key": "contract.end_date",
        "support": support,
        "citations": tuple(citations),
        "confidence": 0.9,
        "produced_by": ProducedBy.ANALYZER,
    }
    if support is ClaimSupport.EXTRACTED:
        defaults["statement"] = "The contract ends on 2026-12-31."
    elif support is ClaimSupport.INFERRED:
        defaults["statement"] = "The contract appears to end in December 2026."
        defaults["inference_basis"] = "rule.date_from_duration"
    else:
        defaults["missing_reason"] = MissingReason.NOT_PRESENT
        defaults["confidence"] = 0.0
    return Claim(**(defaults | overrides))


def build_ir_block(**overrides: Any) -> IRBlock:
    prov_keys = {"document_id", "version_id", "content_hash", "page", "block_id"}
    prov_overrides = {key: overrides.pop(key) for key in list(overrides) if key in prov_keys}
    provenance = overrides.pop("provenance", None) or build_agent_provenance(**prov_overrides)
    text = overrides.pop("text", "The contract ends on 2026-12-31.")
    defaults: dict[str, Any] = {
        "provenance": provenance,
        "text": text,
        "token_count": max(1, len(text.split())),
    }
    return IRBlock(**(defaults | overrides))


def build_finding(**overrides: Any) -> Finding:
    evidence = overrides.pop("evidence", None) or (build_agent_provenance(),)
    defaults: dict[str, Any] = {
        "finding_id": "finding-1",
        "type": FindingType.MISSING_MANDATORY_FIELD,
        "severity": Severity.HIGH,
        "status": FindingStatus.OPEN,
        "summary_key": "finding.mandatory_field_absent",
        "evidence": tuple(evidence),
        "confidence": 1.0,
        "detected_by": DetectedBy.AUDITOR,
        "detected_at": AGENT_FIXED_NOW,
    }
    return Finding(**(defaults | overrides))


def build_run(
    *,
    contract: Any,
    payload: Any,
    logger: LoggerPort,
    invocation: AgentInvocation | None = None,
    context_budget: ContextBudget | None = None,
    tools: Any = None,
    attempt: int = 1,
) -> AgentRunContext[Any]:
    """An AgentRunContext built directly, so a step function can be unit-tested on its own."""
    resolved = invocation or build_invocation()
    limits = contract.clamp(resolved.limits)
    return AgentRunContext(
        contract=contract,
        invocation=resolved,
        payload=payload,
        limits=limits,
        context_budget=(context_budget or ContextBudget()).narrowed_to(
            max_input_tokens=limits.max_input_tokens
        ),
        budget=ToolBudget(limits.max_tool_calls or 0),
        tools=tools,
        logger=logger,
        attempt=attempt,
    )


@pytest.fixture
def agent_ctx() -> RequestContext:
    return build_agent_context()


@pytest.fixture
def make_agent_context() -> Callable[..., RequestContext]:
    return build_agent_context


@pytest.fixture
def invocation() -> AgentInvocation:
    return build_invocation()


@pytest.fixture
def make_invocation() -> Callable[..., AgentInvocation]:
    return build_invocation


@pytest.fixture
def make_claim() -> Callable[..., Claim]:
    return build_claim


@pytest.fixture
def make_ir_block() -> Callable[..., IRBlock]:
    return build_ir_block


@pytest.fixture
def make_finding() -> Callable[..., Finding]:
    return build_finding


@pytest.fixture
def make_agent_provenance() -> Callable[..., Provenance]:
    return build_agent_provenance


@pytest.fixture
def make_document_ref() -> Callable[..., DocumentRef]:
    return build_document_ref


@pytest.fixture
def make_agent_limits() -> Callable[..., AgentLimits]:
    return build_limits


@pytest.fixture
def make_contract_limits() -> Callable[..., ContractLimits]:
    return build_contract_limits


@pytest.fixture
def monotonic() -> StepMonotonic:
    return StepMonotonic()


@pytest.fixture
def stub_clock() -> StubClock:
    return StubClock()


@pytest.fixture
def make_run() -> Callable[..., AgentRunContext[Any]]:
    return build_run


__all__ = [
    "AGENT_FIXED_NOW",
    "ONE_HASH",
    "PERSONAL_DATA_SENTINELS",
    "ZERO_HASH",
    "StepMonotonic",
    "StubClock",
    "agent_ctx",
    "build_agent_context",
    "build_agent_provenance",
    "build_claim",
    "build_contract_limits",
    "build_document_ref",
    "build_finding",
    "build_invocation",
    "build_ir_block",
    "build_limits",
    "build_run",
    "invocation",
    "make_agent_context",
    "make_agent_limits",
    "make_agent_provenance",
    "make_claim",
    "make_contract_limits",
    "make_document_ref",
    "make_finding",
    "make_invocation",
    "make_ir_block",
    "make_run",
    "monotonic",
    "stub_clock",
]
