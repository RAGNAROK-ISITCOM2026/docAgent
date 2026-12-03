"""Pure-ASGI middleware. No web framework is imported here on purpose: the identity trust rule and
the context binding are the two things that must hold for *every* request, including the ones a
router never sees, so they live below the framework and are testable without one.

Order, outermost first: correlation id -> header trust -> tenant resolution -> context binding ->
timing/logging. The error envelope is the outermost writer, so nothing can escape as a traceback.

Tenant resolution is a separate step from header trust on purpose: the proxy authenticates a
principal, the platform decides which tenant that principal belongs to. See `identity.py` for the
per-header trust statement.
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
    AclVersionSource,
    IdentityNotTrusted,
    TenantMembershipPort,
    TrustedProxies,
    forwarded_principal,
    internal_principal,
    resolve_identity,
    trusted_correlation_id,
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

# The service-to-service surface. Identity resolves differently here, and the difference is the
# point: a worker has no tenant membership and no role, so `resolve_identity` would refuse it.
# See `identity.internal_principal` for the two gates and `internal_v1.py` for what the routes
# then do with the tenant the worker names.
INTERNAL_PREFIX: Final[str] = "/internal/v1"


class RequestContextMiddleware:
    """Builds the request context, or refuses the request. There is no third outcome."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trusted_proxy_cidrs: tuple[str, ...],
        memberships: TenantMembershipPort | None = None,
        acl_versions: AclVersionSource | None = None,
        logger: StructuredLogger | None = None,
        internal_peer_cidrs: tuple[str, ...] = (),
        internal_service_ids: tuple[str, ...] = (),
    ) -> None:
        self._app = app
        self._trusted = TrustedProxies(trusted_proxy_cidrs)
        # Optional in the constructor, mandatory at request time: an unwired membership source
        # refuses every authenticated request rather than guessing a tenant. Keeping it optional
        # here is what lets `create_app()` build before the adapters are attached to app.state.
        self._memberships = memberships
        self._acl_versions = acl_versions
        self._log = logger or StructuredLogger()
        # `TrustedProxies` refuses an empty set, so "no internal network configured" is modelled
        # as None — and None makes `internal_principal` refuse every internal request.
        self._internal = TrustedProxies(internal_peer_cidrs) if internal_peer_cidrs else None
        self._internal_service_ids = tuple(internal_service_ids)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        path = scope.get("path", "")
        peer = (scope.get("client") or (None, None))[0]
        # The peer has to be known before the correlation id, because the id is only honoured from
        # the proxy network. Reading it first would let any client set the audit key.
        correlation_id = trusted_correlation_id(
            headers, peer=peer, trusted=self._trusted, fallback=new_correlation_id()
        )
        scope["correlation_id"] = correlation_id

        if path in PUBLIC_PATHS:
            # No identity is derived, and none is believed: these handlers read no tenant data.
            await self._app(scope, receive, send)
            return

        if path.startswith(INTERNAL_PREFIX):
            await self._internal_call(scope, receive, send, headers, peer, path, correlation_id)
            return

        try:
            principal = forwarded_principal(headers, peer=peer, trusted=self._trusted)
            memberships = self._memberships or _from_app_state(scope, "tenant_memberships")
            if memberships is None:
                # Fail closed: without an account source the platform cannot say which tenant this
                # principal belongs to, and there is no default tenant to serve instead.
                raise IdentityNotTrusted(
                    "no tenant membership source is wired",
                    reason_code="no_membership_source",
                )
            acl_versions = self._acl_versions or _from_app_state(scope, "acl_version_registry")
            identity = await resolve_identity(
                principal, memberships=memberships, acl_versions=acl_versions
            )
        except IdentityNotTrusted as error:
            # A spoofing attempt and an unresolvable tenancy are both security events, but they
            # are different incidents: one is an attack, the other is usually a wiring fault.
            reason = str(error.details.get("reason_code", ""))
            self._log.security(
                "identity.untrusted_peer" if reason == "untrusted_peer" else "identity.refused",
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

    async def _internal_call(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        headers: dict[str, str],
        peer: str | None,
        path: str,
        correlation_id: str,
    ) -> None:
        """Gate the worker surface, then hand over without building a tenant context.

        No `RequestContext` is bound here on purpose. The tenant is not a property of the caller
        on this surface — it is a property of the job the caller names — so the route re-reads it
        from PostgreSQL under a tenant-scoped query and builds the context from that. Binding a
        tenant from a header would be exactly the trust the rest of this module exists to refuse.
        """
        try:
            principal = internal_principal(
                headers,
                peer=peer,
                internal=self._internal,
                allowed_service_ids=self._internal_service_ids,
            )
        except IdentityNotTrusted as error:
            reason = str(error.details.get("reason_code", ""))
            self._log.security(
                "identity.untrusted_peer" if reason == "untrusted_peer" else "identity.refused",
                route=path,
                method=scope.get("method", "WS"),
                correlation_id=correlation_id,
                **error.details,
            )
            await self._refuse(scope, send, error, correlation_id)
            return

        scope["internal_principal"] = principal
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
            await self._refuse(scope, send, error, correlation_id)
        finally:
            self._log.info(
                "internal.completed",
                route=path,
                method=scope.get("method", "WS"),
                service_id=principal.service_id,
                status_code=status_holder.get("status", 0),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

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


def _from_app_state(scope: Scope, name: str) -> Any:
    """Read an adapter off `app.state` at request time.

    Middleware is constructed while `create_app()` runs, but the composition root attaches its
    adapters in the lifespan, which starts afterwards. Reading the value in `__init__` therefore
    captured `None` forever and refused every authenticated request. An explicit constructor
    argument still wins — this is only the fallback for the `None` the factory passes.
    """
    app = scope.get("app")
    state = getattr(app, "state", None)
    return getattr(state, name, None) if state is not None else None


__all__ = ["INTERNAL_PREFIX", "PUBLIC_PATHS", "RequestContextMiddleware"]
