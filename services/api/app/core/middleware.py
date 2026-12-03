"""Pure-ASGI middleware. No web framework is imported here on purpose: the identity trust rule and
the context binding are the two things that must hold for *every* request, including the ones a
router never sees, so they live below the framework and are testable without one.

Order, outermost first: correlation id -> identity trust -> context binding -> timing/logging.
The error envelope is the outermost writer, so nothing can escape as a traceback.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, Final

from docagent_shared import DocAgentError

from ..errors import error_envelope, http_status_for
from .context import bind_context, build_context, new_correlation_id, reset_context
from .identity import (
    HEADER_CORRELATION,
    IdentityNotTrusted,
    TrustedProxies,
    forwarded_identity,
    normalise_correlation_id,
)
from .logging import StructuredLogger

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Reachable before any identity exists. Everything else requires a trusted forwarded identity.
PUBLIC_PATHS: Final[frozenset[str]] = frozenset(
    {"/healthz", "/readyz", "/api/v1/healthz", "/api/v1/readyz", "/api/v1/privacy/notice"}
)


class RequestContextMiddleware:
    """Builds the request context, or refuses the request. There is no third outcome."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trusted_proxy_cidrs: tuple[str, ...],
        logger: StructuredLogger | None = None,
    ) -> None:
        self._app = app
        self._trusted = TrustedProxies(trusted_proxy_cidrs)
        self._log = logger or StructuredLogger()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        correlation_id = normalise_correlation_id(
            headers.get(HEADER_CORRELATION), fallback=new_correlation_id()
        )
        scope["correlation_id"] = correlation_id
        path = scope.get("path", "")
        peer = (scope.get("client") or (None, None))[0]

        if path in PUBLIC_PATHS:
            # No identity is derived, and none is believed: these handlers read no tenant data.
            await self._app(scope, receive, send)
            return

        try:
            identity = forwarded_identity(headers, peer=peer, trusted=self._trusted)
        except IdentityNotTrusted as error:
            self._log.security(
                "identity.untrusted_peer",
                route=path,
                method=scope.get("method", "WS"),
                correlation_id=correlation_id,
                **error.details,
            )
            await self._refuse(scope, send, error, correlation_id)
            return

        context = build_context(identity, correlation_id=correlation_id)
        scope["request_context"] = context
        token = bind_context(context)
        started = time.perf_counter()
        status_holder: dict[str, int] = {}

        async def capture(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(message["status"])
            await send(message)

        try:
            await self._app(scope, receive, capture)
        except DocAgentError as error:
            status_holder["status"] = http_status_for(error)
            self._log.error(
                "request.failed",
                route=path,
                method=scope.get("method", "WS"),
                code=error.code,
                status_code=status_holder["status"],
            )
            await self._refuse(scope, send, error, correlation_id)
        finally:
            self._log.info(
                "request.completed",
                route=path,
                method=scope.get("method", "WS"),
                status_code=status_holder.get("status", 0),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            reset_context(token)

    async def _refuse(
        self, scope: Scope, send: Send, error: Exception, correlation_id: str
    ) -> None:
        if scope["type"] == "websocket":
            # 1008 (policy violation) is distinguishable from a network failure by the client.
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps(error_envelope(error, correlation_id=correlation_id)).encode()
        await send(
            {
                "type": "http.response.start",
                "status": http_status_for(error),
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"x-correlation-id", correlation_id.encode("latin-1")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


__all__ = ["PUBLIC_PATHS", "RequestContextMiddleware"]
