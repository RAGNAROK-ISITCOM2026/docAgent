"""Typed agent-runtime errors. Codes are stable: they reach the API error envelope verbatim."""

from __future__ import annotations

from typing import ClassVar

from docagent_shared.errors import DocAgentError


class AgentContractError(DocAgentError):
    # Raised when a contract is missing one of its five mandatory fields, or when a registry
    # lookup finds no contract: an unregistered agent is refused, never improvised.
    code: ClassVar[str] = "agent_contract_invalid"


class ProvenanceError(DocAgentError):
    # A claim, finding or citation that cannot resolve to (version, hash, page, block) is
    # unverifiable. Hard error, never a warning: unverifiable output must not reach a reviewer.
    code: ClassVar[str] = "provenance_missing"


class ToolDeniedError(DocAgentError):
    # Off-allowlist tool, wrong role, or missing caller authorization. Always audited.
    code: ClassVar[str] = "tool_denied"


class ToolSchemaError(DocAgentError):
    code: ClassVar[str] = "tool_arguments_invalid"


class ToolTimeoutError(DocAgentError):
    code: ClassVar[str] = "tool_timeout"


class ToolBudgetError(DocAgentError):
    code: ClassVar[str] = "tool_budget_exceeded"


class ContextBudgetError(DocAgentError):
    code: ClassVar[str] = "context_budget_invalid"


class AgentDeadlineError(DocAgentError):
    code: ClassVar[str] = "agent_deadline_exceeded"


class AgentOutputError(DocAgentError):
    # The agent produced something its own contract forbids (coverage hole, promoted verdict,
    # fabricated citation). Distinct from a provider failure, because retrying will not help.
    code: ClassVar[str] = "agent_output_invalid"


__all__ = [
    "AgentContractError",
    "AgentDeadlineError",
    "AgentOutputError",
    "ContextBudgetError",
    "ProvenanceError",
    "ToolBudgetError",
    "ToolDeniedError",
    "ToolSchemaError",
    "ToolTimeoutError",
]
