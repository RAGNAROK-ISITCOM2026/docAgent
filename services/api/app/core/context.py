"""Request-scoped context: built once per request, carried everywhere, logged everywhere.

The context type itself lives in `docagent_shared` so the API plane, the workers and the shared
repositories all agree on its shape. This module only builds it from a trusted identity and keeps
it in a contextvar that background tasks and queue publishes copy.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token

from docagent_shared import CorrelationId, RequestContext, RunId, TenantId

from ..errors import InternalError
from .identity import ForwardedIdentity

_CURRENT: ContextVar[RequestContext | None] = ContextVar("docagent_request_context", default=None)

DEFAULT_CORPUS: str = "default"


def new_correlation_id() -> str:
    return f"cid-{uuid.uuid4().hex}"


def build_context(
    identity: ForwardedIdentity,
    *,
    correlation_id: str,
    run_id: str | None = None,
    corpus_id: str | None = None,
) -> RequestContext:
    """`run_id` is required by the shared contract; a non-job request uses its own request id so
    audit lines from the request and from the job it creates still join on one column."""
    return RequestContext(
        tenant_id=TenantId(identity.tenant_id),
        user_id=identity.principal,
        roles=identity.roles,
        acl_version=identity.acl_version,
        corpus_id=corpus_id or DEFAULT_CORPUS,
        run_id=RunId(run_id or f"req-{correlation_id}"),
        correlation_id=CorrelationId(correlation_id),
    )


def bind_context(context: RequestContext) -> Token[RequestContext | None]:
    return _CURRENT.set(context)


def reset_context(token: Token[RequestContext | None]) -> None:
    _CURRENT.reset(token)


def current_context() -> RequestContext:
    context = _CURRENT.get()
    if context is None:
        # Nothing reaches a repository without a context; a missing one is a wiring bug, not a
        # reason to run unscoped.
        raise InternalError("no request context bound", reason_code="missing_context")
    return context


def optional_context() -> RequestContext | None:
    return _CURRENT.get()


def with_run(context: RequestContext, run_id: str) -> RequestContext:
    return context.model_copy(update={"run_id": RunId(run_id)})


def with_corpus(context: RequestContext, corpus_id: str) -> RequestContext:
    return context.model_copy(update={"corpus_id": corpus_id})


__all__ = [
    "DEFAULT_CORPUS",
    "bind_context",
    "build_context",
    "current_context",
    "new_correlation_id",
    "optional_context",
    "reset_context",
    "with_corpus",
    "with_run",
]
