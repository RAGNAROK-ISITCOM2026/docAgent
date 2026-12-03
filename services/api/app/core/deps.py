"""FastAPI dependency providers.

This is the only file in `core` that imports a web framework. Everything a rule depends on lives
in the plain-Python modules next to it; this file just hands those rules the request's context and
the adapters wired at startup.

Adapters (repositories, publisher, cache, scanner) are owned by other units and attached to
`app.state` by the composition root. An unwired adapter raises `internal_error` instead of
silently doing nothing.
"""

from __future__ import annotations

from typing import Annotated, Any, TypeVar

from docagent_shared import RequestContext
from fastapi import Depends, Header, Request

from ..errors import InternalError, ValidationFailed
from ..policy import QuotaPolicy
from ..policy.quotas import DEFAULT_POLICY
from .settings import Settings

T = TypeVar("T")


def get_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        raise InternalError("settings are not wired", reason_code="missing_settings")
    return settings


def get_context(request: Request) -> RequestContext:
    """The middleware built it from trusted headers; a route never re-derives identity itself."""
    context = request.scope.get("request_context")
    if not isinstance(context, RequestContext):
        raise InternalError("no request context on this route", reason_code="missing_context")
    return context


def get_quota_policy(request: Request) -> QuotaPolicy:
    return getattr(request.app.state, "quota_policy", DEFAULT_POLICY)


def get_adapter(request: Request, name: str) -> Any:
    adapter = getattr(request.app.state, name, None)
    if adapter is None:
        raise InternalError("adapter is not wired", reason_code="missing_adapter", field=name)
    return adapter


def get_document_repository(request: Request) -> Any:
    return get_adapter(request, "document_repository")


def get_job_repository(request: Request) -> Any:
    return get_adapter(request, "job_repository")


def get_rights_repository(request: Request) -> Any:
    return get_adapter(request, "rights_repository")


def get_event_journal(request: Request) -> Any:
    return get_adapter(request, "event_journal")


def get_publisher(request: Request) -> Any:
    return get_adapter(request, "publisher")


def get_idempotency_store(request: Request) -> Any:
    return get_adapter(request, "idempotency_store")


def get_queue_depth(request: Request) -> int:
    """Measured by the broker probe; an unknown depth is treated as over the threshold."""
    depth = getattr(request.app.state, "queue_depth", None)
    return int(depth) if isinstance(depth, int) else 10**9


def require_idempotency_key(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str:
    """Mandatory on every POST that creates a job, run, export or privacy request."""
    if not idempotency_key or len(idempotency_key) > 128:
        raise ValidationFailed("Idempotency-Key header is required", field="Idempotency-Key")
    return idempotency_key


ContextDep = Annotated[RequestContext, Depends(get_context)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
QuotaDep = Annotated[QuotaPolicy, Depends(get_quota_policy)]
IdempotencyKeyDep = Annotated[str, Depends(require_idempotency_key)]

__all__ = [
    "ContextDep",
    "IdempotencyKeyDep",
    "QuotaDep",
    "SettingsDep",
    "get_adapter",
    "get_context",
    "get_document_repository",
    "get_event_journal",
    "get_idempotency_store",
    "get_job_repository",
    "get_publisher",
    "get_queue_depth",
    "get_quota_policy",
    "get_rights_repository",
    "get_settings",
    "require_idempotency_key",
]
