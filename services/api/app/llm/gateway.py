"""The provider gateway port and the resolution rules around it.

Two properties this module guarantees:

* **No silent fallback.** A provider that is not activated, a capability that is missing, a model
  that is unavailable and a budget that is exhausted are all errors returned to the caller. The
  gateway never tries a second provider, a second region or a second retention policy to make a
  call succeed. `resolve_target` returns exactly one target or raises.
* **Sensitive stays local.** Sensitive content reaches a non-local provider only when `privacy`
  reports an explicit, logged `tenant_admin` decision.

The transport itself is a port: the API plane holds no HTTP client, so nothing here can quietly
widen the egress policy.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from docagent_shared import RequestContext, Sensitivity

from ..core.logging import StructuredLogger
from ..core.secrets import SecretRef
from ..errors import ProviderBudgetExceeded, ProviderNotActivated, ProviderUnavailable
from .endpoints import Resolver, ValidatedEndpoint, validate_endpoint
from .modes import Activation, ProviderMode, require_active
from .registry import Capability, ModelEntry, ModelRegistry, TaskClass

_log = StructuredLogger()


@dataclass(frozen=True, slots=True)
class CallBudget:
    max_output_tokens: int
    timeout_seconds: int
    max_retries: int
    remaining_tokens: int
    remaining_cost_micros: int


@dataclass(frozen=True, slots=True)
class Target:
    """Exactly one destination for one call: provider, model, endpoint, key reference."""

    provider_id: str
    model: ModelEntry
    mode: ProviderMode
    endpoint: ValidatedEndpoint | None
    key_ref: SecretRef | None
    budget: CallBudget


@dataclass(frozen=True, slots=True)
class CallResult:
    """What a call reports back. Tokens, duration, cost and a code — never the completion text."""

    provider_id: str
    model_id: str
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    cost_micros: int
    error_code: str | None = None


class ProviderGatewayPort(Protocol):
    """Implemented outside the API plane (adapters live behind this port, in the worker image)."""

    async def complete(
        self,
        target: Target,
        messages: Sequence[dict[str, str]],
        *,
        schema: dict[str, object] | None,
    ) -> tuple[dict[str, object], CallResult]: ...

    async def embed(
        self, target: Target, texts: Sequence[str]
    ) -> tuple[Sequence[Sequence[float]], CallResult]: ...


def resolve_target(
    context: RequestContext,
    *,
    task_class: TaskClass,
    registry: ModelRegistry,
    activation: Activation | None,
    sensitivity: object,
    external_sensitive_authorised: bool,
    required_capabilities: frozenset[Capability] = frozenset(),
    budget: CallBudget,
    resolver: Resolver,
    key_ref: SecretRef | None = None,
    allow_private_endpoints: bool = False,
    platform_admin_approved: bool = False,
) -> Target:
    """One activated provider, one model, or an error. Never a substitute."""
    active = require_active(
        activation,
        provider_id=activation.provider_id if activation else "unknown",
        tenant_id=str(context.tenant_id),
    )

    resolved_sensitivity = Sensitivity.resolve(sensitivity)
    if (
        resolved_sensitivity is Sensitivity.SENSITIVE
        and active.mode is not ProviderMode.LOCAL
        and not (external_sensitive_authorised and active.external_sensitive_authorised)
    ):
        # Refuse rather than quietly route Sensitive content somewhere cheaper.
        raise ProviderNotActivated(
            "sensitive content may not reach this provider",
            provider=active.provider_id,
            sensitivity=resolved_sensitivity.value,
            reason_code="sensitive_requires_local",
        )

    model = registry.find(
        provider_id=active.provider_id, task_class=task_class, required=required_capabilities
    )
    if model is None:
        # A missing capability is an explicit failure, not a reason to pick another provider.
        raise ProviderUnavailable(
            "no model of this task class with the required capabilities",
            provider=active.provider_id,
            task_class=task_class.value,
            reason_code="capability_missing",
        )

    if budget.remaining_tokens <= 0 or budget.remaining_cost_micros <= 0:
        raise ProviderBudgetExceeded(
            "tenant LLM budget exhausted", provider=active.provider_id, limit=0
        )

    endpoint: ValidatedEndpoint | None = None
    if active.endpoint_url:
        endpoint = validate_endpoint(
            active.endpoint_url,
            resolver=resolver,
            allow_private=allow_private_endpoints,
            platform_admin_approved=platform_admin_approved,
        )

    capped = CallBudget(
        max_output_tokens=min(budget.max_output_tokens, model.max_output_tokens),
        timeout_seconds=budget.timeout_seconds,
        max_retries=budget.max_retries,
        remaining_tokens=budget.remaining_tokens,
        remaining_cost_micros=budget.remaining_cost_micros,
    )

    _log.info(
        "llm.target.resolved",
        provider=active.provider_id,
        model=model.model_id,
        model_version=model.version,
        task_class=task_class.value,
        region=active.region,
        endpoint_host=endpoint.host if endpoint else None,
        sensitivity=resolved_sensitivity.value,
    )
    return Target(
        provider_id=active.provider_id,
        model=model,
        mode=active.mode,
        endpoint=endpoint,
        key_ref=key_ref,
        budget=capped,
    )


def record_call(result: CallResult, *, run_id: str) -> None:
    """The only LLM observability: identifiers, model, tokens, duration, cost, error code."""
    _log.info(
        "llm.call.finished",
        run_id=run_id,
        provider=result.provider_id,
        model=result.model_id,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        total_tokens=result.prompt_tokens + result.completion_tokens,
        duration_ms=result.duration_ms,
        cost_micros=result.cost_micros,
        error_code=result.error_code,
    )


def filter_tool_calls(
    requested: Sequence[str], *, allowlist: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Server-side allowlist. A document cannot authorise a tool, so anything off-list is dropped."""
    kept = tuple(name for name in requested if name in allowlist)
    dropped = tuple(name for name in requested if name not in allowlist)
    if dropped:
        _log.security("llm.tool_call.dropped", dropped_count=len(dropped))
    return kept, dropped


__all__ = [
    "CallBudget",
    "CallResult",
    "ProviderGatewayPort",
    "Target",
    "filter_tool_calls",
    "record_call",
    "resolve_target",
]
