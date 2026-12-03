"""`/api/v1/admin/providers` and the registry read routes. `tenant_admin` only.

Activating a provider is the tenant's documented instruction: the confirmation records who, when,
and a hash of the exact text they were shown. A tenant endpoint is validated through the SSRF gate
before it is ever stored, so an endpoint that could not be called is never accepted.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from ..core.deps import ContextDep, get_adapter, get_settings
from ..core.settings import Settings
from ..policy import Action, Role, require_permission, require_roles
from .endpoints import validate_endpoint
from .modes import Activation, confirm_activation, deactivate
from .registry import ModelEntry

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/models", response_model=list[ModelEntry], summary="The model registry")
async def list_models(
    context: ContextDep,
    registry: Annotated[object, Depends(lambda request: get_adapter(request, "model_registry"))],
) -> list[ModelEntry]:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    return list(registry.entries)  # type: ignore[attr-defined]


@router.put("/providers/{provider_id}", response_model=Activation, summary="Activate a provider")
async def activate_provider(
    context: ContextDep,
    provider_id: str,
    body: Activation,
    settings: Annotated[Settings, Depends(get_settings)],
    repository: Annotated[
        object, Depends(lambda request: get_adapter(request, "provider_repository"))
    ],
    resolver: Annotated[object, Depends(lambda request: get_adapter(request, "dns_resolver"))],
) -> Activation:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)

    if body.endpoint_url:
        validate_endpoint(
            body.endpoint_url,
            resolver=resolver,  # type: ignore[arg-type]
            allow_private=settings.llm_allow_private_endpoints,
            platform_admin_approved=False,
        )
    confirmed = confirm_activation(
        body.model_copy(update={"provider_id": provider_id, "tenant_id": str(context.tenant_id)}),
        confirmed_by=context.user_id,
        confirmed_at=datetime.now(UTC),
        displayed_text_hash=hashlib.sha256(
            f"{provider_id}|{body.region}|{body.retention_days}".encode()
        ).hexdigest(),
        platform_key_enabled=settings.llm_platform_key_enabled,
    )
    await repository.save(confirmed)  # type: ignore[attr-defined]
    return confirmed


@router.delete(
    "/providers/{provider_id}", response_model=Activation, summary="Deactivate a provider"
)
async def deactivate_provider(
    context: ContextDep,
    provider_id: str,
    repository: Annotated[
        object, Depends(lambda request: get_adapter(request, "provider_repository"))
    ],
) -> Activation:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    current = await repository.get(  # type: ignore[attr-defined]
        tenant_id=str(context.tenant_id), provider_id=provider_id
    )
    stopped = deactivate(current)
    await repository.save(stopped)  # type: ignore[attr-defined]
    return stopped
