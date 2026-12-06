"""The server-side ACL version registry: the half of the staleness check that nobody owned.

`acl.evaluate` denies when the caller's ACL snapshot is not the current one, and
`core.cache.invalidate_tenant` can purge keys carrying an old version. Both were consuming a value
that only ever came from the `Remote-Acl-Version` header — a client claim, not a fact. This module
stores the version per tenant, bumps it monotonically on every ACL change, invalidates the cached
entries keyed on the old value, and compares the forwarded claim against the stored value so a
spoofed or stale header can only ever deny.

No DB driver and no network live here: PostgreSQL is reached through `AclVersionStore` and Redis
through `AclCacheInvalidator`, exactly as `core.cache` reaches Redis through `CacheBackend`. The
rules stay exercisable with a fake, which is what `tests/unit/test_acl_versions.py` does.
"""

from __future__ import annotations

from typing import Final, Protocol

from docagent_shared import RequestContext

from ..core.logging import StructuredLogger
from ..errors import InternalError
from . import audit
from .acl import AclRecord
from .decisions import Decision, Reason, allow, deny
from .permissions import Action, actions_for

_log = StructuredLogger()

INITIAL_VERSION: Final[str] = "0"

# Cache namespaces whose entries embed the ACL version and therefore stop being readable the moment
# it changes. A namespace missing from this tuple would keep serving a result the caller may no
# longer read, so a new ACL-dependent cache is added here in the same change.
ACL_DEPENDENT_NAMESPACES: Final[tuple[str, ...]] = (
    "acl",
    "document",
    "version",
    "retrieval",
    "evidence",
)


class AclVersionStore(Protocol):
    """Port over `acl_versions(tenant_id PRIMARY KEY, version BIGINT, changed_at)`.

    The row is tenant-level bookkeeping: an organisation identifier and a counter, no personal
    data, which is why it carries no retention clock of its own and disappears with its tenant.
    """

    async def current(self, tenant_id: str) -> str | None: ...

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        """Persist `candidate` only if it is strictly greater than the stored value, and return the
        version now held. One conditional UPDATE, so two concurrent bumps cannot lose one another
        and the counter can never move backwards."""
        ...


class AclCacheInvalidator(Protocol):
    """Satisfied structurally by `core.cache.ScopedCache`; a fake satisfies it in tests."""

    async def invalidate_tenant(self, context: RequestContext, namespace: str) -> int: ...


class AclChangeNotifier(Protocol):
    """Told after a version bump. `realtime.RealtimeHub` is the implementation that matters.

    Best effort by design: the bump is already durable and the cache already invalidated, so a
    notifier that cannot answer must not turn a successful ACL change into a failed request. The
    connection it failed to revoke still denies on its next authorization check, because every
    subscribe re-runs `authorize_subscribe` against the server-side version.
    """

    async def acl_changed(self, tenant_id: str, version: str) -> None: ...


class AclVersionUnavailable(InternalError):
    """The registry could not be read. Fail closed: no version means no authorized read."""


class AclVersionNotMonotonic(InternalError):
    """The store did not advance. Treated as an integrity failure, never retried into a widen."""


class AclCacheNotInvalidated(InternalError):
    """The bump landed but the old-version entries could not be proven gone."""


def _as_counter(version: str, *, reason_code: str) -> int:
    """Only the server-side value is ever parsed as a number; a client claim is compared as text."""
    try:
        value = int(version)
    except (TypeError, ValueError) as exc:
        raise AclVersionUnavailable(
            "stored ACL version is not a counter", reason_code=reason_code
        ) from exc
    if value < 0:
        raise AclVersionUnavailable("stored ACL version is negative", reason_code=reason_code)
    return value


class AclVersionRegistry:
    """Owns the current ACL version of each tenant and the invalidation that follows a change."""

    __slots__ = ("_cache", "_namespaces", "_notifier", "_store")

    def __init__(
        self,
        store: AclVersionStore,
        invalidator: AclCacheInvalidator | None = None,
        *,
        notifier: AclChangeNotifier | None = None,
        namespaces: tuple[str, ...] = ACL_DEPENDENT_NAMESPACES,
    ) -> None:
        self._store = store
        self._cache = invalidator
        self._notifier = notifier
        self._namespaces = namespaces

    async def current(self, tenant_id: str) -> str:
        """The authoritative version. A store that cannot answer raises rather than defaulting."""
        try:
            stored = await self._store.current(tenant_id)
        except AclVersionUnavailable:
            raise
        except Exception as exc:
            # A tenant whose version cannot be read is a tenant whose ACL state is unknown, and
            # unknown state denies. Returning INITIAL_VERSION here would make every stale snapshot
            # look fresh, which is the exact failure this registry exists to prevent.
            raise AclVersionUnavailable(
                "ACL version store did not answer", reason_code="acl_version_unavailable"
            ) from exc
        if stored is None:
            return INITIAL_VERSION
        _as_counter(stored, reason_code="bad_stored_acl_version")
        return str(stored)

    async def check(self, context: RequestContext, action: Action) -> Decision:
        """Compare the forwarded claim with the stored value. Any difference denies.

        Both directions deny on purpose: an older claim might precede a widening, and assuming it
        did would be a silent widen; a newer claim is a spoofed header. Neither is a permission.
        """
        server_version = await self.current(str(context.tenant_id))
        if context.acl_version != server_version:
            return deny(context, action, Reason.ACL_VERSION_STALE)
        return allow(context, action)

    async def assert_fresh(self, context: RequestContext, action: Action) -> None:
        """The raising form, audited. Call it before the ACL evaluation, not after."""
        decision = await self.check(context, action)
        audit.record(decision, context)
        decision.raise_if_denied()

    async def stamp(self, context: RequestContext, record: AclRecord) -> AclRecord:
        """Put the server-side version on a record so `acl.evaluate` compares the caller's claim
        against the registry instead of against another copy of the same claim."""
        return record.model_copy(update={"acl_version": await self.current(str(context.tenant_id))})

    async def bump(self, context: RequestContext, *, reason_code: str) -> str:
        """Called by every ACL change. Returns the new version; raises rather than half-applying."""
        self._require_acl_admin(context)
        tenant_id = str(context.tenant_id)
        before = _as_counter(await self.current(tenant_id), reason_code="bad_stored_acl_version")
        candidate = str(before + 1)

        try:
            held = await self._store.bump_if_newer(tenant_id, candidate)
        except InternalError:
            raise
        except Exception as exc:
            raise AclVersionUnavailable(
                "ACL version store refused the bump", reason_code="acl_version_unavailable"
            ) from exc

        held_counter = _as_counter(held, reason_code="acl_version_not_monotonic")
        if held_counter < before + 1:
            # The store went backwards or silently dropped the write. Callers would keep serving
            # entries keyed on a version that is no longer current, so this is a failure.
            raise AclVersionNotMonotonic(
                "ACL version did not advance", reason_code="acl_version_not_monotonic"
            )

        # Store first, invalidate second. The other order lets a read land between the two steps
        # and repopulate the cache under the old version; this order makes every request after the
        # write miss, because the key embeds the version it was evaluated against.
        invalidated = await self._invalidate(context)
        # Then tell the live connections. This is not part of the durability of the change: a
        # notifier failure is logged and tolerated because the version is already stored, the cache
        # is already purged, and every later subscribe re-checks the stored value.
        await self._notify(tenant_id, str(held))
        _log.security(
            "acl.changed",
            tenant_id=tenant_id,
            acl_version=str(held),
            reason_code=reason_code,
            dropped_count=invalidated,
            correlation_id=str(context.correlation_id),
        )
        return str(held)

    def _require_acl_admin(self, context: RequestContext) -> None:
        """A bump is an ACL change. It is gated like one, independently of the calling route."""
        if Action.ACL_ADMIN not in actions_for(context.roles):
            decision = deny(context, Action.ACL_ADMIN, Reason.ROLE_DENIED)
            audit.record(decision, context)
            decision.raise_if_denied()

    async def _notify(self, tenant_id: str, version: str) -> None:
        """Best effort. The version is already committed; a failed notification is a stale socket,
        not a failed ACL change, and the socket's next authorization check still denies."""
        if self._notifier is None:
            return
        try:
            await self._notifier.acl_changed(tenant_id, version)
        except Exception:  # noqa: BLE001
            _log.warn(
                "acl.notify.failed",
                reason_code="acl_notify_failed",
                tenant_id=tenant_id,
                acl_version=version,
            )

    async def _invalidate(self, context: RequestContext) -> int:
        if self._cache is None:
            # No cache wired: nothing can be stale, and the reported count is honestly zero.
            return 0
        total = 0
        for namespace in self._namespaces:
            try:
                total += await self._cache.invalidate_tenant(context, namespace)
            except Exception as exc:
                # The version already advanced, so the old entries are unreachable by key; they are
                # still personal data nobody proved gone, and an unproven erasure is never a pass.
                raise AclCacheNotInvalidated(
                    "ACL cache entries could not be proven invalidated",
                    reason_code="acl_cache_not_invalidated",
                ) from exc
        return total


__all__ = [
    "ACL_DEPENDENT_NAMESPACES",
    "INITIAL_VERSION",
    "AclCacheInvalidator",
    "AclCacheNotInvalidated",
    "AclChangeNotifier",
    "AclVersionNotMonotonic",
    "AclVersionRegistry",
    "AclVersionStore",
    "AclVersionUnavailable",
]
