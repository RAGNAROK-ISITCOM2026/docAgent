"""`create_app()`: middleware order, exception handlers, router mount.

Middleware order, outermost first:
  1. `RequestContextMiddleware` — correlation id, identity trust, context binding, request log.
Everything else is a dependency rather than a middleware, so the order that matters is the one
above: no handler can run before identity has been established or refused.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from docagent_shared import DocAgentError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import API_PREFIX
from .api_v1 import router as api_v1_router
from .assistant.internal import router as internal_assistant_router
from .composition import dispose, wire
from .core.health import liveness, readiness
from .core.logging import StructuredLogger, configure_logging
from .core.middleware import RequestContextMiddleware
from .core.settings import Settings, load_settings
from .errors import ValidationFailed, error_envelope, http_status_for
from .internal_export_source import router as internal_export_source_router
from .internal_exports import router as internal_exports_router
from .internal_runs import router as internal_runs_router
from .internal_v1 import router as internal_v1_router


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or load_settings()
    configure_logging(resolved.log_level)
    log = StructuredLogger(sampling_rate=resolved.log_sampling_rate)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The composition root runs here rather than in `create_app()` because it opens a
        # connection pool: building the app object must stay synchronous and side-effect free so
        # the OpenAPI document can be generated without a database.
        await wire(app, resolved)
        subscriber = getattr(app.state, "realtime_subscriber", None)
        if subscriber is not None:
            # The hub already delivers this process's emits directly; the subscriber adds the
            # frames published by another replica. It is deliberately best effort.
            await subscriber.start()
        log.info("api.started", kind=resolved.env)
        try:
            yield
        finally:
            await dispose(app)
            log.info("api.stopped", kind=resolved.env)

    app = FastAPI(
        title="DocAgent API",
        version="1.0.0",
        # The contract in packages/contracts is the source of truth; this document is generated
        # from the code and diffed against it in CI.
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved

    @app.exception_handler(DocAgentError)
    async def _domain_error(request: Request, exc: DocAgentError) -> JSONResponse:
        correlation_id = request.scope.get("correlation_id", "unbound")
        retry_after = exc.details.get("retry_after_seconds")
        envelope = error_envelope(
            exc,
            correlation_id=correlation_id,
            retry_after_seconds=int(retry_after) if isinstance(retry_after, int) else None,
        )
        headers = {"X-Correlation-Id": correlation_id}
        if envelope.get("retry_after_seconds") is not None:
            headers["Retry-After"] = str(envelope["retry_after_seconds"])
        return JSONResponse(envelope, status_code=http_status_for(exc), headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field NAMES only: pydantic's own message echoes the rejected input, which may be content.
        fields = ",".join(str(error.get("loc", ("body",))[-1]) for error in exc.errors())[:128]
        error = ValidationFailed("request failed validation", field=fields)
        return JSONResponse(
            error_envelope(error, correlation_id=request.scope.get("correlation_id", "unbound")),
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        correlation_id = request.scope.get("correlation_id", "unbound")
        log.error("request.unhandled", route=request.url.path, code="internal_error")
        return JSONResponse(error_envelope(exc, correlation_id=correlation_id), status_code=500)

    @app.get("/healthz", tags=["health"], summary="Liveness; touches no dependency")
    async def healthz() -> dict[str, str]:
        return liveness()

    @app.get("/readyz", tags=["health"], summary="Readiness; DB, cache and broker")
    async def readyz() -> JSONResponse:
        probes = getattr(app.state, "readiness_probes", {})
        result = await readiness(probes, timeout_ms=resolved.readiness_timeout_ms)
        body = {
            "ready": result.ready,
            "probes": [
                {
                    "name": probe.name,
                    "ok": probe.ok,
                    "duration_ms": probe.duration_ms,
                    "error_code": probe.error_code,
                }
                for probe in result.probes
            ],
        }
        return JSONResponse(body, status_code=200 if result.ready else 503)

    app.include_router(api_v1_router)
    # The worker surface is mounted beside the public one, not inside it: it is a different trust
    # domain with a different identity rule, and its routes are `include_in_schema=False` so the
    # browser-facing OpenAPI document does not describe them. `core.middleware` gates every path
    # under its prefix through `identity.internal_principal`.
    app.include_router(internal_v1_router)
    app.include_router(internal_runs_router)
    app.include_router(internal_exports_router)
    app.include_router(internal_export_source_router)
    app.include_router(internal_assistant_router)
    # The tenant is resolved from the authenticated principal, never from a forwarded header, so
    # the middleware needs the account source. Both adapters are read off `app.state` like every
    # other one (see `core.deps.get_adapter`); when they are absent the middleware refuses every
    # authenticated request rather than guessing a tenant or an ACL version.
    app.add_middleware(
        RequestContextMiddleware,
        trusted_proxy_cidrs=resolved.trusted_proxy_cidrs,
        memberships=getattr(app.state, "tenant_memberships", None),
        acl_versions=getattr(app.state, "acl_version_registry", None),
        logger=log,
        internal_peer_cidrs=resolved.internal_peer_cidrs,
        # The union of both surfaces' allowlists: the middleware proves the caller is *a* worker,
        # and each route then proves it is the worker allowed on *that* surface. Empty by default,
        # which refuses the whole internal surface.
        internal_service_ids=(
            resolved.internal_ocr_service_ids
            + resolved.internal_agent_service_ids
            + resolved.internal_export_service_ids
        ),
    )
    return app


__all__ = ["create_app"]
