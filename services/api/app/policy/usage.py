"""The quota usage counter.

`quotas.check_quota` is a correct predicate with a tested fail-closed default, and every call site
passed `used=0` because no counter existed - so no quota could ever trip, whatever the policy said.
This module is the missing half: it counts, it fixes the window, and it refuses rather than guess.

Three decisions worth stating, because each one could have gone the other way:

* **Fail closed on an unavailable counter.** A counter that silently stops counting is not a
  quota, it is an unlimited plan. `consume` turns a counter failure into `quota_exceeded` with
  `reason_code=usage_counter_unavailable` and a `Retry-After`, exactly as if the quota were
  exhausted. The alternative - letting the request through - makes an outage into free capacity.
* **Increment first, roll back on refusal.** Checking and then incrementing is a race that lets
  two concurrent requests both pass the last unit of a quota. The counter increments, compares,
  and releases the reservation when the verdict is a refusal.
* **Tenant-scoped key, window in the key.** The window start is part of the key, so expiry is a
  property of the key rather than a job that has to run. The key carries no `user_id` and no
  corpus: this is a *tenant* quota, and mixing a user into the key would hand every user their
  own allowance. It therefore holds a tenant id and a count - no personal data - which is why it
  is a Redis counter and not a table (see `../../../../db/schema/retention.md`, Redis row).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Protocol

from docagent_shared import RequestContext

from ..core.logging import StructuredLogger
from ..errors import QuotaExceeded
from .quotas import PER_USER_KINDS, QuotaKind, QuotaPolicy, QuotaVerdict, check_quota

_log = StructuredLogger()

# A single request may never reserve more than this, whatever it asks for: a caller that asks for
# a million pages is a bug or an attack, and it must not be able to exhaust a tenant's day.
MAX_RESERVATION: int = 10_000


class UsageUnavailable(Exception):
    """Raised by an adapter that cannot answer. Never carries a DSN, a key or a host."""

    __slots__ = ("reason_code",)

    def __init__(self, reason_code: str = "usage_counter_unavailable") -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


class UsageCounterPort(Protocol):
    """The counter as a port; the Redis adapter is wired in the composition root.

    `increment` returns the counter's value **after** adding `amount`, which is what makes the
    check atomic. `window_seconds` is the TTL and is mandatory: Redis is cache-only and no entry
    exists without one (CLAUDE.md section 5).
    """

    async def increment(self, *, key: str, amount: int, window_seconds: int) -> int: ...

    async def release(self, *, key: str, amount: int) -> None: ...

    async def current(self, *, key: str) -> int: ...


def usage_key(context: RequestContext, kind: QuotaKind, *, window_start: int) -> str:
    """`quota:<kind>:<tenant>[:<user-hash>]:<window-start>`. The window start makes expiry
    structural. A per-user kind adds a hash of the user id, never the id itself: in some
    deployments it is an email, and a Redis key is not a place for one."""
    if kind in PER_USER_KINDS:
        user = hashlib.sha256(context.user_id.encode("utf-8")).hexdigest()[:16]
        return f"quota:{kind.value}:{context.tenant_id}:{user}:{window_start}"
    return f"quota:{kind.value}:{context.tenant_id}:{window_start}"


def window_start_for(*, now_epoch_seconds: int, window_seconds: int) -> int:
    """Fixed windows, not sliding: cheap, predictable, and `Retry-After` is exact."""
    if window_seconds <= 0:
        raise UsageUnavailable("quota_window_invalid")
    return now_epoch_seconds - (now_epoch_seconds % window_seconds)


async def read_usage(
    context: RequestContext,
    kind: QuotaKind,
    *,
    policy: QuotaPolicy,
    counter: UsageCounterPort,
    now_epoch_seconds: int,
) -> int:
    """How much of this quota the tenant has used in the current window.

    This is the value the existing `used=` parameter of `jobs.service.create_job` wants. Prefer
    `consume` where the call creates work: `read_usage` is a read and therefore racy by nature.
    """
    window = policy.window_for(kind)
    key = usage_key(
        context,
        kind,
        window_start=window_start_for(now_epoch_seconds=now_epoch_seconds, window_seconds=window),
    )
    return await counter.current(key=key)


async def consume_usage_quota(
    context: RequestContext,
    kind: QuotaKind,
    *,
    policy: QuotaPolicy,
    counter: UsageCounterPort,
    now_epoch_seconds: int,
    requested: int = 1,
) -> QuotaVerdict:
    """Reserve `requested` units or raise `quota_exceeded`. The atomic call sites should use this.

    On refusal the reservation is released, so a rejected request does not consume the allowance
    it was refused. A release failure is logged and tolerated: the window expiry is the backstop,
    and over-counting a tenant is the safe direction.
    """
    limit = policy.limit_for(kind)
    window = policy.window_for(kind)

    if requested <= 0 or requested > MAX_RESERVATION:
        raise QuotaExceeded(
            "quota reservation is outside the permitted range",
            quota=kind.value,
            limit=min(limit, MAX_RESERVATION),
            observed=requested,
            retry_after_seconds=window,
        )

    try:
        window_start = window_start_for(now_epoch_seconds=now_epoch_seconds, window_seconds=window)
        key = usage_key(context, kind, window_start=window_start)
        after = await counter.increment(key=key, amount=requested, window_seconds=window)
    except UsageUnavailable as exc:
        # Fail closed. An uncounted quota is an unlimited quota.
        _log.security(
            "policy.quota.counter_unavailable",
            reason_code=exc.reason_code,
            quota=kind.value,
            tenant_id=str(context.tenant_id),
            correlation_id=str(context.correlation_id),
        )
        raise QuotaExceeded(
            "quota usage cannot be verified",
            quota=kind.value,
            limit=limit,
            reason_code=exc.reason_code,
            retry_after_seconds=window,
        ) from exc
    except Exception as exc:
        _log.security(
            "policy.quota.counter_unavailable",
            reason_code="usage_counter_error",
            quota=kind.value,
            tenant_id=str(context.tenant_id),
            error_code=type(exc).__name__[:64].lower(),
        )
        raise QuotaExceeded(
            "quota usage cannot be verified",
            quota=kind.value,
            limit=limit,
            reason_code="usage_counter_error",
            retry_after_seconds=window,
        ) from exc

    # `after` already includes this request, so the predicate is asked about the state before it.
    verdict = check_quota(policy, kind, used=max(0, after - requested), requested=requested)
    if not verdict.allowed:
        await _release_quietly(counter, key=key, amount=requested)
        _log.info(
            "policy.quota.refused",
            quota=kind.value,
            tenant_id=str(context.tenant_id),
            correlation_id=str(context.correlation_id),
            limit=verdict.limit,
            observed=verdict.used + verdict.requested,
            retry_after_seconds=verdict.retry_after_seconds,
            decision="deny",
        )
        verdict.raise_if_denied()
    return verdict


async def _release_quietly(counter: UsageCounterPort, *, key: str, amount: int) -> None:
    try:
        await counter.release(key=key, amount=amount)
    except Exception:  # noqa: BLE001 - the window expiry is the backstop
        _log.warn("policy.quota.release_failed", reason_code="usage_release_failed")


@dataclass(slots=True)
class InMemoryUsageCounter:
    """`UsageCounterPort`. Provisional, and single-process only - the real one is Redis.

    Holds `{key: count}` where the key is a quota kind, a tenant id and a window start. No
    personal data, so it needs no erasure row of its own beyond the Redis row already registered.
    """

    counts: dict[str, int] = field(default_factory=dict)
    available: bool = True

    async def increment(self, *, key: str, amount: int, window_seconds: int) -> int:
        if not self.available:
            raise UsageUnavailable()
        if window_seconds <= 0:
            # TTL is mandatory. A counter without one would become a permanent store.
            raise UsageUnavailable("quota_window_invalid")
        self.counts[key] = self.counts.get(key, 0) + amount
        return self.counts[key]

    async def release(self, *, key: str, amount: int) -> None:
        if not self.available:
            raise UsageUnavailable()
        self.counts[key] = max(0, self.counts.get(key, 0) - amount)

    async def current(self, *, key: str) -> int:
        if not self.available:
            raise UsageUnavailable()
        return self.counts.get(key, 0)


__all__ = [
    "MAX_RESERVATION",
    "InMemoryUsageCounter",
    "UsageCounterPort",
    "UsageUnavailable",
    "consume_usage_quota",
    "read_usage",
    "usage_key",
    "window_start_for",
]
