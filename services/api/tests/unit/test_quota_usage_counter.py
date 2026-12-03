"""The quota predicate now has a counter behind it, so a quota can actually trip.

Every call site used to pass `used=0`, which made `DEFAULT_POLICY` decorative. These tests pin the
counter's three decisions: it counts, it fails closed when it cannot count, and it does not charge
a request it refused.
"""

from __future__ import annotations

import asyncio

import pytest
from docagent_shared import Role
from factories import make_context

from app.errors import QuotaExceeded
from app.policy.quotas import DEFAULT_POLICY, QuotaKind, QuotaPolicy
from app.policy.usage import (
    MAX_RESERVATION,
    InMemoryUsageCounter,
    UsageUnavailable,
    consume_usage_quota,
    read_usage,
    usage_key,
    window_start_for,
)

NOW = 1_767_225_600  # a fixed epoch second; the window maths must not depend on wall clock
CONTEXT = make_context(roles={Role.EDITOR})

TINY_POLICY = QuotaPolicy(
    limits={QuotaKind.DOCUMENTS_PER_DAY: 2},
    windows={QuotaKind.DOCUMENTS_PER_DAY: 86_400},
    max_file_bytes=1024,
    max_pages=10,
    max_run_duration_seconds=60,
)


def consume(
    counter: InMemoryUsageCounter,
    *,
    requested: int = 1,
    policy: QuotaPolicy = TINY_POLICY,
    now: int = NOW,
):  # type: ignore[no-untyped-def]
    return asyncio.run(
        consume_usage_quota(
            CONTEXT,
            QuotaKind.DOCUMENTS_PER_DAY,
            policy=policy,
            counter=counter,
            now_epoch_seconds=now,
            requested=requested,
        )
    )


def test_usage_accumulates_and_the_quota_trips() -> None:
    """The whole point: the third upload against a limit of two is refused."""
    counter = InMemoryUsageCounter()
    assert consume(counter).allowed
    assert consume(counter).allowed
    with pytest.raises(QuotaExceeded) as excinfo:
        consume(counter)
    assert excinfo.value.details["quota"] == QuotaKind.DOCUMENTS_PER_DAY.value
    assert excinfo.value.details["retry_after_seconds"] == 86_400


def test_a_refused_request_is_not_charged_to_the_tenant() -> None:
    """Increment-then-roll-back: a refusal must not consume the allowance it was denied."""
    counter = InMemoryUsageCounter()
    consume(counter)
    consume(counter)
    with pytest.raises(QuotaExceeded):
        consume(counter)
    used = asyncio.run(
        read_usage(
            CONTEXT,
            QuotaKind.DOCUMENTS_PER_DAY,
            policy=TINY_POLICY,
            counter=counter,
            now_epoch_seconds=NOW,
        )
    )
    assert used == 2


def test_an_unavailable_counter_fails_closed() -> None:
    """An uncounted quota is an unlimited quota, so a counter outage refuses the request."""
    counter = InMemoryUsageCounter(available=False)
    with pytest.raises(QuotaExceeded) as excinfo:
        consume(counter)
    assert excinfo.value.details["reason_code"] == "usage_counter_unavailable"


def test_the_counter_error_never_carries_a_connection_string() -> None:
    class LeakyCounter(InMemoryUsageCounter):
        async def increment(self, *, key: str, amount: int, window_seconds: int) -> int:
            raise RuntimeError("redis://user:hunter2@cache:6379/0 refused")

    with pytest.raises(QuotaExceeded) as excinfo:
        consume(LeakyCounter())
    rendered = str(excinfo.value) + str(excinfo.value.details)
    assert "hunter2" not in rendered and "redis://" not in rendered


def test_usage_is_scoped_to_the_tenant() -> None:
    """Inter-tenant: one tenant's uploads may not spend another tenant's allowance."""
    other = make_context(tenant_id="tenant-b", roles={Role.EDITOR})
    counter = InMemoryUsageCounter()
    consume(counter)
    consume(counter)
    verdict = asyncio.run(
        consume_usage_quota(
            other,
            QuotaKind.DOCUMENTS_PER_DAY,
            policy=TINY_POLICY,
            counter=counter,
            now_epoch_seconds=NOW,
        )
    )
    assert verdict.allowed


def test_a_new_window_resets_the_allowance() -> None:
    counter = InMemoryUsageCounter()
    consume(counter)
    consume(counter)
    with pytest.raises(QuotaExceeded):
        consume(counter)
    assert consume(counter, now=NOW + 86_400).allowed


def test_the_window_start_is_a_fixed_bucket() -> None:
    assert window_start_for(now_epoch_seconds=NOW + 5, window_seconds=86_400) == window_start_for(
        now_epoch_seconds=NOW, window_seconds=86_400
    )
    with pytest.raises(UsageUnavailable):
        window_start_for(now_epoch_seconds=NOW, window_seconds=0)


def test_the_key_carries_the_tenant_the_kind_and_the_window() -> None:
    key = usage_key(CONTEXT, QuotaKind.PAGES_PER_DAY, window_start=NOW)
    assert str(CONTEXT.tenant_id) in key
    assert QuotaKind.PAGES_PER_DAY.value in key
    assert str(NOW) in key


def test_the_key_carries_no_personal_data() -> None:
    """A quota counter is a tenant counter: no user id, no corpus, nothing about a person."""
    key = usage_key(CONTEXT, QuotaKind.PAGES_PER_DAY, window_start=NOW)
    assert CONTEXT.user_id not in key


def test_an_absurd_reservation_is_refused_outright() -> None:
    """A caller asking for a million units must not be able to exhaust a tenant's day."""
    counter = InMemoryUsageCounter()
    with pytest.raises(QuotaExceeded):
        consume(counter, requested=MAX_RESERVATION + 1)
    with pytest.raises(QuotaExceeded):
        consume(counter, requested=0)


def test_a_counter_without_a_ttl_is_refused() -> None:
    """Redis is cache-only and TTL is mandatory: a counter with no window is not storable."""
    policy = QuotaPolicy(
        limits={QuotaKind.DOCUMENTS_PER_DAY: 5},
        windows={QuotaKind.DOCUMENTS_PER_DAY: 0},
        max_file_bytes=1024,
        max_pages=10,
        max_run_duration_seconds=60,
    )
    with pytest.raises(QuotaExceeded):
        consume(InMemoryUsageCounter(), policy=policy)


def test_the_default_policy_is_enforceable_for_every_kind() -> None:
    """Every quota kind must have a finite limit and a finite window, or it cannot be enforced."""
    for kind in QuotaKind:
        assert DEFAULT_POLICY.limit_for(kind) > 0
        assert DEFAULT_POLICY.window_for(kind) > 0
