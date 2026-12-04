"""The Tool Broker: the single enforcement point for every tool an agent may call.

Five controls, all mandatory and all fail-closed: a server-side allowlist keyed by agent role,
strict JSON-Schema argument validation, a caller authorization re-check, a call budget, and a
timeout. Every attempt produces an audit record — refusals especially, because a refusal is the
evidence that the control worked.

A document can never reach this module as an instruction: `invoke` takes the tool name from the
calling code and the role from the running contract, never from a payload or a passage.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import AuthorizationError
from docagent_shared.ports import ClockPort, LoggerPort
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .contract import AgentContract, AgentRole
from .errors import (
    AgentContractError,
    ToolBudgetError,
    ToolDeniedError,
    ToolSchemaError,
    ToolTimeoutError,
)

# The JSON-Schema subset the validator understands. An argument schema using anything else is
# refused when the spec is built: a keyword we silently ignore is a validation hole.
SUPPORTED_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "const",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "items",
        "minItems",
        "maxItems",
        "description",
    }
)

SUPPORTED_TYPES: Final[frozenset[str]] = frozenset(
    {"object", "array", "string", "integer", "number", "boolean"}
)

_SAFE_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_]{1,64}$")
_TOOL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]+$")
_REDACTED_KEY: Final[str] = "<redacted_key>"


class ToolDecision(StrEnum):
    """What the broker did. Every value except INVOKED means nothing was executed."""

    INVOKED = "invoked"
    DENIED_UNKNOWN_TOOL = "denied_unknown_tool"
    DENIED_NOT_ALLOWLISTED = "denied_not_allowlisted"
    DENIED_ROLE = "denied_role"
    DENIED_AUTHORIZATION = "denied_authorization"
    DENIED_BUDGET = "denied_budget"
    REJECTED_ARGUMENTS = "rejected_arguments"
    TIMED_OUT = "timed_out"
    FAILED = "failed"


def audit_safe_keys(arguments: Mapping[str, object]) -> tuple[str, ...]:
    """Argument NAMES only, and only well-formed ones.

    Values never appear: an argument can hold a user question or a document excerpt. A key that
    is not a plain identifier is redacted too, because a caller could smuggle content into one.
    """
    keys: list[str] = []
    for key in arguments:
        name = key if isinstance(key, str) else ""
        keys.append(name if _SAFE_KEY_RE.match(name) else _REDACTED_KEY)
    return tuple(sorted(keys))


def _assert_schema_supported(schema: Mapping[str, Any], *, path: str = "$") -> None:
    """Refuse an argument schema the validator cannot fully enforce. Fail closed at build time."""
    unknown = sorted(set(schema) - SUPPORTED_KEYWORDS)
    if unknown:
        raise ToolSchemaError(
            "argument schema uses a keyword the broker cannot enforce",
            path=path,
            keywords=unknown,
        )
    declared = schema.get("type")
    if not isinstance(declared, str) or declared not in SUPPORTED_TYPES:
        raise ToolSchemaError("argument schema must declare a supported type", path=path)
    if declared == "object":
        # Without this, an unlisted property would pass unchecked straight to the tool.
        if schema.get("additionalProperties") is not False:
            raise ToolSchemaError(
                "an object schema must set additionalProperties to false", path=path
            )
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            raise ToolSchemaError("properties must be an object", path=path)
        for name, sub in properties.items():
            if not isinstance(sub, Mapping):
                raise ToolSchemaError("property schema must be an object", path=f"{path}.{name}")
            _assert_schema_supported(sub, path=f"{path}.{name}")
        required = schema.get("required", [])
        if not isinstance(required, Sequence) or isinstance(required, str):
            raise ToolSchemaError("required must be an array of property names", path=path)
        unknown_required = [name for name in required if name not in properties]
        if unknown_required:
            raise ToolSchemaError(
                "required names a property the schema does not define",
                path=path,
                count=len(unknown_required),
            )
    if declared == "array":
        items = schema.get("items")
        if not isinstance(items, Mapping):
            raise ToolSchemaError("an array schema must declare items", path=path)
        _assert_schema_supported(items, path=f"{path}[]")


def _type_matches(declared: str, value: object) -> bool:
    if declared == "boolean":
        return isinstance(value, bool)
    if declared == "integer":
        # bool is an int in Python; a flag passed where a count belongs is a bug, not a cast.
        return isinstance(value, int) and not isinstance(value, bool)
    if declared == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if declared == "string":
        return isinstance(value, str)
    if declared == "object":
        return isinstance(value, Mapping)
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def validate_arguments(schema: Mapping[str, Any], value: object, *, path: str = "$") -> None:
    """Strict validation over the supported subset. Raises ToolSchemaError, never a ValueError.

    Messages carry the property PATH and never the rejected value: an argument can be a user
    question, and a validation message reaches the logs.
    """
    declared = str(schema["type"])
    if not _type_matches(declared, value):
        raise ToolSchemaError("argument has the wrong type", path=path, expected=declared)

    if "const" in schema and value != schema["const"]:
        raise ToolSchemaError("argument does not equal the required constant", path=path)
    if "enum" in schema and value not in schema["enum"]:
        raise ToolSchemaError("argument is outside the allowed enumeration", path=path)

    if declared == "string":
        text = value if isinstance(value, str) else ""
        if "minLength" in schema and len(text) < int(schema["minLength"]):
            raise ToolSchemaError("argument is shorter than the minimum", path=path)
        if "maxLength" in schema and len(text) > int(schema["maxLength"]):
            raise ToolSchemaError("argument is longer than the maximum", path=path)
        pattern = schema.get("pattern")
        if pattern is not None and not re.search(str(pattern), text):
            raise ToolSchemaError("argument does not match the required pattern", path=path)
    elif declared in ("integer", "number"):
        number = value if isinstance(value, int | float) else 0
        if "minimum" in schema and number < schema["minimum"]:
            raise ToolSchemaError("argument is below the minimum", path=path)
        if "maximum" in schema and number > schema["maximum"]:
            raise ToolSchemaError("argument is above the maximum", path=path)
    elif declared == "object":
        mapping: Mapping[str, Any] = value if isinstance(value, Mapping) else {}
        properties: Mapping[str, Any] = schema.get("properties", {})
        if sorted(set(mapping) - set(properties)):
            # additionalProperties is false for every object schema the broker accepts.
            raise ToolSchemaError("argument carries undeclared properties", path=path)
        for name in schema.get("required", []):
            if name not in mapping:
                raise ToolSchemaError("a required argument is absent", path=f"{path}.{name}")
        for name, sub in properties.items():
            if name in mapping:
                validate_arguments(sub, mapping[name], path=f"{path}.{name}")
    else:
        items_value: Sequence[Any] = value if isinstance(value, Sequence) else ()
        if "minItems" in schema and len(items_value) < int(schema["minItems"]):
            raise ToolSchemaError("array is shorter than minItems", path=path)
        if "maxItems" in schema and len(items_value) > int(schema["maxItems"]):
            raise ToolSchemaError("array is longer than maxItems", path=path)
        items: Mapping[str, Any] = schema["items"]
        for index, item in enumerate(items_value):
            validate_arguments(items, item, path=f"{path}[{index}]")


class ToolCall(BaseModel):
    """What a handler receives: validated arguments, the caller's context, and its deadline."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    tool: str
    arguments: Mapping[str, Any]
    ctx: RequestContext
    timeout_seconds: int = Field(ge=1)
    deadline: float  # monotonic instant the handler must not run past


ToolHandler = Callable[[ToolCall], object]


class ToolSpec(BaseModel):
    """A tool as the server declares it. Nothing about a tool comes from a payload."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    name: str
    roles: frozenset[AgentRole]  # which agent roles may call it, server-side
    arg_schema: Mapping[str, Any]
    handler: ToolHandler
    timeout_seconds: int = Field(ge=1, le=120)
    required_roles: frozenset[Role] = frozenset()  # caller authorization, re-checked per call
    mutates: bool = False  # a mutating tool is never reachable from an agent in this unit

    @field_validator("name")
    @classmethod
    def _name_shape(cls, value: str) -> str:
        if not _TOOL_NAME_RE.match(value):
            raise ToolSchemaError("tool names must match ^[a-z0-9_.]+$")
        return value

    @field_validator("roles")
    @classmethod
    def _roles_present(cls, value: frozenset[AgentRole]) -> frozenset[AgentRole]:
        if not value:
            raise ToolSchemaError("a tool with no permitted role is unreachable; declare one")
        return value

    @field_validator("arg_schema")
    @classmethod
    def _schema_enforceable(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        _assert_schema_supported(value)
        return value

    @field_validator("mutates")
    @classmethod
    def _no_mutating_tools(cls, value: bool) -> bool:
        if value:
            # Only the Privacy Service mutates an original. An agent tool never does.
            raise ToolSchemaError("an agent tool may not mutate a document or a store")
        return value

    def log_fields(self) -> dict[str, object]:
        return {
            "tool": self.name,
            "roles": sorted(role.value for role in self.roles),
            "timeout_seconds": self.timeout_seconds,
        }


class ToolAuditRecord(BaseModel):
    """One attempt, successful or refused. Identifiers, counts and keys — never a value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str
    agent_role: str
    decision: ToolDecision
    reason_key: str
    argument_keys: tuple[str, ...]
    duration_ms: int = Field(ge=0)
    tenant_id: str
    run_id: str
    correlation_id: str
    step_id: str
    at: datetime

    @property
    def refused(self) -> bool:
        return self.decision is not ToolDecision.INVOKED

    def log_fields(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "agent": self.agent_role,
            "decision": self.decision.value,
            "reason_key": self.reason_key,
            "argument_keys": list(self.argument_keys),
            "duration_ms": self.duration_ms,
            "tenant_id": self.tenant_id,
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            "step_id": self.step_id,
        }


class ToolBudget:
    """Remaining tool calls for one run. Bounded, and never raised by anything downstream."""

    __slots__ = ("_used", "max_calls")

    def __init__(self, max_calls: int) -> None:
        if max_calls < 0:
            raise ToolBudgetError("tool budget cannot be negative")
        self.max_calls = max_calls
        self._used = 0

    @property
    def used(self) -> int:
        return self._used

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self._used)

    def charge(self, count: int = 1) -> None:
        if self._used + count > self.max_calls:
            raise ToolBudgetError(
                "tool call budget exhausted", used=self._used, max_calls=self.max_calls
            )
        self._used += count

    def log_fields(self) -> dict[str, object]:
        return {"tool_calls_used": self._used, "max_tool_calls": self.max_calls}


class ToolBroker:
    """Holds the server-side allowlist and is the only way an agent reaches a tool."""

    def __init__(
        self,
        specs: Sequence[ToolSpec],
        *,
        logger: LoggerPort,
        clock: ClockPort,
        monotonic: Callable[[], float],
    ) -> None:
        registry: dict[str, ToolSpec] = {}
        for spec in specs:
            if spec.name in registry:
                raise ToolSchemaError("duplicate tool name in the allowlist", tool=spec.name)
            registry[spec.name] = spec
        self._specs = registry
        self._logger = logger
        self._clock = clock
        self._monotonic = monotonic
        self._audit: list[ToolAuditRecord] = []

    @property
    def audit_trail(self) -> tuple[ToolAuditRecord, ...]:
        return tuple(self._audit)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    def for_contract(self, contract: AgentContract) -> BoundToolBroker:
        """Bind the broker to one contract. The agent cannot widen the set it gets back."""
        unknown = sorted(name for name in contract.tools if name not in self._specs)
        if unknown:
            # A contract naming a tool the broker does not serve would silently never work.
            raise AgentContractError(
                "contract allowlists a tool the broker does not serve",
                role=contract.role.value,
                tools=unknown,
            )
        for name in sorted(contract.tools):
            if contract.role not in self._specs[name].roles:
                raise AgentContractError(
                    "contract allowlists a tool its role may not call",
                    role=contract.role.value,
                    tool=name,
                )
        return BoundToolBroker(self, contract)

    def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        role: AgentRole,
        allowed: frozenset[str],
        ctx: RequestContext,
        step_id: str,
        budget: ToolBudget,
    ) -> object:
        """Validate, authorize, charge, run, audit. Any failure audits and raises; none runs."""
        keys = audit_safe_keys(arguments)
        started = self._monotonic()

        spec = self._specs.get(name)
        if spec is None:
            self._refuse(
                name, role, ToolDecision.DENIED_UNKNOWN_TOOL, "tool.unknown", keys, ctx, step_id
            )
            raise AssertionError("unreachable: _refuse always raises")
        # Two independent gates: the contract's allowlist and the server-side role set. Both must
        # agree, so neither a stale contract nor a stale spec alone can open a tool.
        if name not in allowed:
            self._refuse(
                name,
                role,
                ToolDecision.DENIED_NOT_ALLOWLISTED,
                "tool.not_in_contract_allowlist",
                keys,
                ctx,
                step_id,
            )
        if role not in spec.roles:
            self._refuse(
                name, role, ToolDecision.DENIED_ROLE, "tool.role_not_permitted", keys, ctx, step_id
            )

        try:
            if spec.required_roles:
                ctx.requires(*sorted(spec.required_roles))
        except AuthorizationError:
            self._refuse(
                name,
                role,
                ToolDecision.DENIED_AUTHORIZATION,
                "tool.authorization_denied",
                keys,
                ctx,
                step_id,
            )

        try:
            budget.charge()
        except ToolBudgetError:
            self._refuse(
                name, role, ToolDecision.DENIED_BUDGET, "tool.budget_exhausted", keys, ctx, step_id
            )

        try:
            validate_arguments(spec.arg_schema, dict(arguments))
        except ToolSchemaError as error:
            self._record(
                name,
                role,
                ToolDecision.REJECTED_ARGUMENTS,
                "tool.arguments_invalid",
                keys,
                ctx,
                step_id,
                self._elapsed_ms(started),
            )
            raise ToolSchemaError("tool arguments rejected", tool=name, **error.details) from None

        call = ToolCall(
            tool=name,
            arguments=dict(arguments),
            ctx=ctx,
            timeout_seconds=spec.timeout_seconds,
            deadline=started + float(spec.timeout_seconds),
        )
        try:
            result = spec.handler(call)
        except Exception as error:  # noqa: BLE001 - any handler failure is denied and audited, never leaked
            # The exception text is not audited: a handler may embed content in its message.
            self._record(
                name,
                role,
                ToolDecision.FAILED,
                "tool.handler_failed",
                keys,
                ctx,
                step_id,
                self._elapsed_ms(started),
            )
            raise ToolDeniedError(
                "tool handler failed", tool=name, error_type=type(error).__name__
            ) from None

        elapsed = self._elapsed_ms(started)
        if elapsed > spec.timeout_seconds * 1000:
            # Post-check, so a handler that ignores its deadline still cannot return a result.
            self._record(
                name, role, ToolDecision.TIMED_OUT, "tool.timeout", keys, ctx, step_id, elapsed
            )
            raise ToolTimeoutError(
                "tool exceeded its timeout",
                tool=name,
                timeout_seconds=spec.timeout_seconds,
                duration_ms=elapsed,
            )

        self._record(name, role, ToolDecision.INVOKED, "tool.ok", keys, ctx, step_id, elapsed)
        return result

    def _elapsed_ms(self, started: float) -> int:
        return max(0, int((self._monotonic() - started) * 1000))

    def _refuse(
        self,
        name: str,
        role: AgentRole,
        decision: ToolDecision,
        reason_key: str,
        keys: tuple[str, ...],
        ctx: RequestContext,
        step_id: str,
    ) -> None:
        """Audit the refusal, then raise. Nothing is executed on this path."""
        self._record(name, role, decision, reason_key, keys, ctx, step_id, 0)
        raise ToolDeniedError(
            "tool call refused", tool=name, agent=role.value, reason_key=reason_key
        )

    def _record(
        self,
        name: str,
        role: AgentRole,
        decision: ToolDecision,
        reason_key: str,
        keys: tuple[str, ...],
        ctx: RequestContext,
        step_id: str,
        duration_ms: int,
    ) -> ToolAuditRecord:
        record = ToolAuditRecord(
            tool=name,
            agent_role=role.value,
            decision=decision,
            reason_key=reason_key,
            argument_keys=keys,
            duration_ms=duration_ms,
            tenant_id=ctx.tenant_id,
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id=step_id,
            at=self._clock.now(),
        )
        self._audit.append(record)
        emit = self._logger.info if decision is ToolDecision.INVOKED else self._logger.warn
        emit("agent.tool_call", **record.log_fields())
        return record


class BoundToolBroker:
    """A broker pinned to one contract: the role and the allowlist are no longer arguments."""

    __slots__ = ("_broker", "_contract")

    def __init__(self, broker: ToolBroker, contract: AgentContract) -> None:
        self._broker = broker
        self._contract = contract

    @property
    def tools(self) -> frozenset[str]:
        return self._contract.tools

    def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        ctx: RequestContext,
        step_id: str,
        budget: ToolBudget,
    ) -> object:
        return self._broker.invoke(
            name,
            arguments,
            role=self._contract.role,
            allowed=self._contract.tools,
            ctx=ctx,
            step_id=step_id,
            budget=budget,
        )

    def audit_trail(self) -> tuple[ToolAuditRecord, ...]:
        return self._broker.audit_trail


__all__ = [
    "SUPPORTED_KEYWORDS",
    "SUPPORTED_TYPES",
    "BoundToolBroker",
    "ToolAuditRecord",
    "ToolBroker",
    "ToolBudget",
    "ToolCall",
    "ToolDecision",
    "ToolHandler",
    "ToolSpec",
    "audit_safe_keys",
    "validate_arguments",
]
