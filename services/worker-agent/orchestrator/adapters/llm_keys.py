"""Which secret name an LLM target may make this worker read. One name, and only when enabled.

The API sends `LlmTarget.key_ref_name`, a NAME. Reading an arbitrary environment variable named
by another process would let a tampered command make this worker read `RABBITMQ_URL` and send it
to a provider as an API key. So the name is checked against the single platform-key reference the
operator configured, and only while the platform key is enabled on this worker too. Anything
else, or an empty value, is refused; there is no fallback name and no default key.

Mode B (a tenant's own key, `DOCAGENT_PROVIDER_KEY__<TENANT>__<PROVIDER>`) is not implemented in
this unit; `LlmTarget.mode` refuses it at validation, so no such name can arrive here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ..errors import LlmProviderRefused

ENV_PLATFORM_KEY_ENABLED: Final = "LLM_PLATFORM_KEY_ENABLED"
ENV_PLATFORM_KEY_REF: Final = "LLM_PLATFORM_KEY_REF"

_TRUE: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})


def platform_key_enabled(env: Mapping[str, str]) -> bool:
    return (env.get(ENV_PLATFORM_KEY_ENABLED) or "").strip().lower() in _TRUE


def resolve_key(name: str, env: Mapping[str, str]) -> str:
    """The key value for `name`, or `LlmProviderRefused`. Never logs or echoes either."""
    configured = (env.get(ENV_PLATFORM_KEY_REF) or "").strip()
    if not platform_key_enabled(env) or not configured or name != configured:
        raise LlmProviderRefused("provider_key_unavailable", reason="key_ref_not_allowed")
    value = (env.get(configured) or "").strip()
    if not value:
        raise LlmProviderRefused("provider_key_unavailable", reason="key_value_empty")
    return value


__all__ = [
    "ENV_PLATFORM_KEY_ENABLED",
    "ENV_PLATFORM_KEY_REF",
    "platform_key_enabled",
    "resolve_key",
]
