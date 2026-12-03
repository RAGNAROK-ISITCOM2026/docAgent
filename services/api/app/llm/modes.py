"""Provider modes and activation.

A: a local endpoint on a machine the tenant controls. B: the tenant's own provider and key.
C: the platform key — **off by default**, and refused unless the operator enabled it and the
tenant authorized it with a DPA on file.

No provider is active by default, and an activation records the exact text the `tenant_admin` was
shown: that record is the tenant's documented instruction.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ..errors import ProviderNotActivated, ValidationFailed


class ProviderMode(StrEnum):
    LOCAL = "A_local"
    TENANT_PROVIDER = "B_tenant_provider"
    PLATFORM_KEY = "C_platform_key"


class Activation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_id: str
    tenant_id: str
    mode: ProviderMode
    endpoint_url: str | None = None
    active: bool = False
    # The audit trail of the instruction: who confirmed, when, and what they were shown.
    confirmed_by: str | None = None
    confirmed_at: datetime | None = None
    displayed_text_hash: str | None = None
    dpa_on_file: bool = False
    external_sensitive_authorised: bool = False
    region: str | None = None
    retention_days: int | None = Field(default=None, ge=0)


def confirm_activation(
    activation: Activation,
    *,
    confirmed_by: str,
    confirmed_at: datetime,
    displayed_text_hash: str,
    platform_key_enabled: bool,
) -> Activation:
    if activation.mode is ProviderMode.PLATFORM_KEY:
        if not platform_key_enabled:
            raise ValidationFailed(
                "the platform key is disabled on this deployment",
                setting="LLM_PLATFORM_KEY_ENABLED",
            )
        if not activation.dpa_on_file:
            raise ValidationFailed("platform-key mode requires a DPA on file", field="dpa_on_file")
    if activation.mode is not ProviderMode.LOCAL and not activation.endpoint_url:
        raise ValidationFailed(
            "an endpoint is required for a remote provider", field="endpoint_url"
        )
    if not displayed_text_hash:
        # Without the hash of what was shown there is no documented instruction.
        raise ValidationFailed(
            "the displayed activation text must be recorded", field="displayed_text_hash"
        )
    return activation.model_copy(
        update={
            "active": True,
            "confirmed_by": confirmed_by,
            "confirmed_at": confirmed_at,
            "displayed_text_hash": displayed_text_hash,
        }
    )


def deactivate(activation: Activation) -> Activation:
    """Deactivation stops every new send immediately; in-flight calls are never re-routed."""
    return activation.model_copy(update={"active": False})


def require_active(
    activation: Activation | None, *, provider_id: str, tenant_id: str
) -> Activation:
    if activation is None or not activation.active:
        raise ProviderNotActivated(
            "provider is not activated for this tenant", provider=provider_id, tenant_id=tenant_id
        )
    return activation


__all__ = [
    "Activation",
    "ProviderMode",
    "confirm_activation",
    "deactivate",
    "require_active",
]
