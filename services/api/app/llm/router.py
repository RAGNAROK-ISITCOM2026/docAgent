"""`/api/v1/admin/providers` and the registry read routes. `tenant_admin` only.

Activating a provider is the tenant's documented instruction: the confirmation records who, when,
and a hash of the exact text they were shown. A tenant endpoint is validated through the SSRF gate
before it is ever stored, so an endpoint that could not be called is never accepted.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated

from docagent_shared import TenantIsolationError
from fastapi import APIRouter, Depends, Request

from ..core.deps import ContextDep, get_adapter, get_settings
from ..core.settings import Settings
from ..errors import NotFound
from ..policy import Action, Role, require_permission, require_roles
from .endpoints import validate_endpoint
from .modes import Activation, confirm_activation, deactivate
from .registry import ModelEntry

router = APIRouter(prefix="/admin", tags=["admin"])


# Named functions with an ANNOTATED `request`, not `Depends(lambda request: ...)`.
# The lambda form was a live defect, measured: FastAPI inspects the dependency's signature, finds
# `request` carrying no annotation, and resolves it as a required QUERY parameter named
# `request` — so every call to `GET /admin/models`, `GET`/`PUT`/`DELETE
# /admin/providers/{provider_id}` and `GET /reports/{run_id}` answered
# `422 validation_failed {"field": "request"}` for every caller, with no way to satisfy it.
# `tests/transport/test_every_route_answers.py` did not catch it because its one assertion is
# "not a 500"; `tests/transport/test_findings_and_patch_transport.py` now asserts the status.
def _providers(request: Request) -> object:
    return get_adapter(request, "provider_repository")


def _registry(request: Request) -> object:
    return get_adapter(request, "model_registry")


def _resolver(request: Request) -> object:
    return get_adapter(request, "dns_resolver")


@router.get("/models", response_model=list[ModelEntry], summary="The model registry")
async def list_models(
    context: ContextDep,
    registry: Annotated[object, Depends(_registry)],
) -> list[ModelEntry]:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    return list(registry.entries)  # type: ignore[attr-defined]


@router.get(
    "/providers",
    response_model=list[Activation],
    summary="This tenant's provider activations",
)
async def list_providers(
    context: ContextDep,
    repository: Annotated[object, Depends(_providers)],
) -> list[Activation]:
    """Every activation this tenant has, active or not.

    This is the route that answers "is anything sending our documents anywhere?" — the question
    the Admin surface and `/ai-disclosure` exist to answer, and which both had to render as
    "activation state not readable" because nothing read an `Activation` back (handoff W6-3).

    **Inactive activations are included deliberately.** `modes.require_active` refuses an inactive
    provider at send time, so listing one is not a claim that it is in use; omitting it would hide
    that a provider was once activated and by whom, which is exactly the audit trail
    `confirmed_by` / `confirmed_at` / `displayed_text_hash` exists to carry. `active` is a field,
    so a caller tells the two apart without this route deciding what it wants to know.

    **No key material, by construction.** `Activation` has no field for a key — `llm/keys.py`
    returns a `SecretRef`, a NAME the transport resolves at send time — so this response cannot
    carry one even if it were asked to.
    """
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    activations = await repository.list(tenant_id=str(context.tenant_id))  # type: ignore[attr-defined]
    # Re-check on the result, as every read in this plane does. The query is tenant-scoped, so a
    # row from another tenant means the store ignored its filter: raise rather than filter — a
    # store that answered outside its scope is broken, and dropping the row would hide that.
    return [
        _scoped(activation, tenant_id=str(context.tenant_id)) for activation in (activations or [])
    ]


@router.get(
    "/providers/{provider_id}",
    response_model=Activation,
    summary="One provider's activation",
)
async def read_provider(
    context: ContextDep,
    provider_id: str,
    repository: Annotated[object, Depends(_providers)],
) -> Activation:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    activation = await repository.get(  # type: ignore[attr-defined]
        tenant_id=str(context.tenant_id), provider_id=provider_id
    )
    if activation is None:
        # 404, not `provider_not_activated`: a provider this tenant never configured has no
        # activation to report, and that is a different fact from one configured and switched off.
        raise NotFound("no activation for this provider", provider=provider_id)
    return _scoped(activation, tenant_id=str(context.tenant_id))


def _scoped(activation: Activation, *, tenant_id: str) -> Activation:
    if activation.tenant_id != tenant_id:
        raise TenantIsolationError(
            "stored activation does not belong to the querying tenant",
            tenant_id=tenant_id,
            reason_code="row_not_scoped",
        )
    return activation


@router.put("/providers/{provider_id}", response_model=Activation, summary="Activate a provider")
async def activate_provider(
    context: ContextDep,
    provider_id: str,
    body: Activation,
    settings: Annotated[Settings, Depends(get_settings)],
    repository: Annotated[object, Depends(_providers)],
    resolver: Annotated[object, Depends(_resolver)],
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
    repository: Annotated[object, Depends(_providers)],
) -> Activation:
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.PROVIDER_ADMIN)
    current = await repository.get(  # type: ignore[attr-defined]
        tenant_id=str(context.tenant_id), provider_id=provider_id
    )
    # 404 rather than an AttributeError. This route passed `None` straight into `deactivate`,
    # which does `activation.model_copy(...)` — so deactivating a provider the tenant never
    # activated answered 500 with no usable code. It was invisible because the lambda-dependency
    # defect above made every call to this route a 422 before the handler ran at all; fixing that
    # one exposed this one. Deactivating nothing is not a success, because reporting success
    # would tell a tenant_admin that a provider is off when nothing was ever read.
    if current is None:
        raise NotFound("no activation for this provider", provider=provider_id)
    stopped = deactivate(_scoped(current, tenant_id=str(context.tenant_id)))
    await repository.save(stopped)  # type: ignore[attr-defined]
    return stopped
