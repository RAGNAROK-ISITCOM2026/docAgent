"""FastAPI dependency providers.

This is the only file in `core` that imports a web framework. Everything a rule depends on lives
in the plain-Python modules next to it; this file just hands those rules the request's context and
the adapters wired at startup.

Adapters (repositories, publisher, cache, scanner) are owned by other units and attached to
`app.state` by the composition root. An unwired adapter raises `internal_error` instead of
silently doing nothing.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, TypeVar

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


def get_scanner(request: Request) -> Any:
    """The antivirus client, or `None`.

    Deliberately **not** `get_adapter`: an absent scanner is not a wiring bug to 500 on, it is a
    verdict. `documents.antivirus.scan_upload(None, ...)` returns `UNAVAILABLE`, the gate
    quarantines the document and the operator is alerted. Raising here would reject an upload the
    user has already sent instead of accepting it into quarantine.
    """
    return getattr(request.app.state, "scanner", None)


def get_quarantine_writer(request: Request) -> Any:
    """The object-store writer for the deposit, or `None`.

    Also deliberately not `get_adapter`, but for the opposite reason to `get_scanner`: an absent
    writer is not a verdict, it is a refusal. `documents.objectstore`'s
    `store_original_or_refuse(None, ...)` raises `storage_unavailable`, so the upload is refused
    and nothing is recorded. Returning `None` here rather than raising keeps that decision in the
    one module that knows a document without its bytes must not exist.
    """
    return getattr(request.app.state, "quarantine_writer", None)


def get_usage_counter(request: Request) -> Any:
    """The quota usage counter (`policy.usage.UsageCounterPort`).

    `get_adapter`, not a tolerant `getattr`: an uncounted quota is an unlimited quota, so an
    unwired counter must stop the request rather than let it through. `policy.usage` fails closed
    the same way on a counter that answers but errors.
    """
    return get_adapter(request, "usage_counter")


def get_fanout(request: Request) -> Any:
    """Best-effort transport only. The event journal is the contract, so an absent fan-out is a
    degraded stream, never a failed write — see `realtime.service.emit`."""
    return getattr(request.app.state, "fanout", None)


def get_run_repository(request: Request) -> Any:
    return get_adapter(request, "run_repository")


def get_legal_basis_registry(request: Request) -> Any:
    """The art. 6 register. `get_adapter`, so an unwired register stops the upload path.

    Deliberately not tolerant: with no register there is no legal basis for anything, and
    `privacy.service.legal_basis_present` would answer `False` for every document — which is the
    correct answer but an invisible one. Failing loudly on the wiring is better than quarantining
    every upload in a deployment that merely forgot an adapter.
    """
    return get_adapter(request, "legal_basis_registry")


def get_corpus_document_types(request: Request) -> Any:
    """Resolves a corpus to the document type whose legal basis governs it.

    Server-side on purpose: the document type selects which basis gates an upload, and a GDPR
    control must not take its input from the party it constrains. An unmapped corpus blocks.
    """
    return get_adapter(request, "corpus_document_types")


# Larger than any threshold `admit()` will be configured with: unknown depth = over the limit.
_DEPTH_UNKNOWN: Final[int] = 10**9


async def get_queue_depth(request: Request) -> int:
    """Measured by the broker probe; an unknown depth is treated as over the threshold.

    The probe is awaited per request, because a depth read once at startup is not back-pressure.
    A probe that fails returns the sentinel, so an unreachable queue refuses new work rather than
    flooding a broker nobody can observe.
    """
    probe = getattr(request.app.state, "queue_depth_probe", None)
    if probe is not None:
        try:
            return int(await probe())
        except Exception:  # noqa: BLE001
            return _DEPTH_UNKNOWN
    depth = getattr(request.app.state, "queue_depth", None)
    return int(depth) if isinstance(depth, int) else _DEPTH_UNKNOWN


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
    "get_corpus_document_types",
    "get_document_repository",
    "get_event_journal",
    "get_fanout",
    "get_idempotency_store",
    "get_job_repository",
    "get_legal_basis_registry",
    "get_publisher",
    "get_queue_depth",
    "get_quarantine_writer",
    "get_quota_policy",
    "get_rights_repository",
    "get_run_repository",
    "get_scanner",
    "get_settings",
    "get_usage_counter",
    "require_idempotency_key",
]
