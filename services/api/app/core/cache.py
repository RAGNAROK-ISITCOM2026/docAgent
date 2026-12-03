"""Redis is cache-only. The key shape and the TTL are enforced here, not left to callers.

Without `tenant_id + user_id + ACL version + corpus` in the key, there is no caching at all: a
stale ACL must miss the cache rather than serve a result the caller may no longer read.
"""

from __future__ import annotations

from typing import Final, Protocol

from docagent_shared import RequestContext

from ..errors import InternalError

MAX_TTL_SECONDS: Final[int] = 3600  # the retention table caps the cache at one hour


class CacheBackend(Protocol):
    async def get(self, key: str) -> bytes | None: ...

    async def setex(self, key: str, ttl_seconds: int, value: bytes) -> None: ...

    async def delete_prefix(self, prefix: str) -> int: ...


def scoped_key(context: RequestContext, namespace: str, suffix: str) -> str:
    if not namespace or not suffix:
        raise InternalError("cache key needs a namespace and a suffix", reason_code="bad_cache_key")
    return f"{namespace}:{context.cache_scope()}:{suffix}"


class ScopedCache:
    """Refuses any write without a tenant-scoped key or without a TTL inside the cap."""

    __slots__ = ("_backend", "_default_ttl")

    def __init__(self, backend: CacheBackend, *, default_ttl_seconds: int) -> None:
        self._backend = backend
        self._default_ttl = default_ttl_seconds

    async def get(self, context: RequestContext, namespace: str, suffix: str) -> bytes | None:
        return await self._backend.get(scoped_key(context, namespace, suffix))

    async def set(
        self,
        context: RequestContext,
        namespace: str,
        suffix: str,
        value: bytes,
        *,
        ttl_seconds: int | None = None,
    ) -> None:
        ttl = self._default_ttl if ttl_seconds is None else ttl_seconds
        if ttl < 1 or ttl > MAX_TTL_SECONDS:
            raise InternalError("cache TTL outside the allowed window", reason_code="bad_cache_ttl")
        await self._backend.setex(scoped_key(context, namespace, suffix), ttl, value)

    async def invalidate_tenant(self, context: RequestContext, namespace: str) -> int:
        """Called when the ACL version changes: keys carrying the old version must disappear."""
        return await self._backend.delete_prefix(f"{namespace}:{context.tenant_id}:")


__all__ = ["MAX_TTL_SECONDS", "CacheBackend", "ScopedCache", "scoped_key"]
