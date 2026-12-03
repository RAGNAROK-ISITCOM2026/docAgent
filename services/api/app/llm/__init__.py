"""llm — provider gateway port, model registry, SSRF defence. No silent fallback, ever."""

from .endpoints import (
    METADATA_ADDRESSES,
    ValidatedEndpoint,
    reresolve_pinned,
    validate_endpoint,
    validate_redirect,
)
from .gateway import (
    CallBudget,
    CallResult,
    ProviderGatewayPort,
    Target,
    filter_tool_calls,
    record_call,
    resolve_target,
)
from .modes import Activation, ProviderMode, confirm_activation, deactivate, require_active
from .registry import Capability, Governance, ModelEntry, ModelRegistry, TaskClass

__all__ = [
    "METADATA_ADDRESSES",
    "Activation",
    "CallBudget",
    "CallResult",
    "Capability",
    "Governance",
    "ModelEntry",
    "ModelRegistry",
    "ProviderGatewayPort",
    "ProviderMode",
    "Target",
    "TaskClass",
    "ValidatedEndpoint",
    "confirm_activation",
    "deactivate",
    "filter_tool_calls",
    "record_call",
    "require_active",
    "reresolve_pinned",
    "resolve_target",
    "validate_endpoint",
    "validate_redirect",
]
