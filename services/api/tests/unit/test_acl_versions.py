"""The ACL version registry: monotonic bumps, cache invalidation, and fail-closed reads.

The store is a fake. There is no DB driver in the API plane's domain layer, which is what makes
these rules checkable here rather than only in an integration environment. `asyncio.run` is the
house pattern for the async surface; pytest-asyncio is deliberately not a dependency.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from docagent_shared import AuthorizationError, RequestContext, Role
from factories import TENANT_A, TENANT_B, make_context, make_record

from app.policy import Action
from app.policy.acl import evaluate
from app.policy.acl_versions import (
    ACL_DEPENDENT_NAMESPACES,
    INITIAL_VERSION,
    AclCacheNotInvalidated,
    AclVersionNotMonotonic,
    AclVersionRegistry,
    AclVersionUnavailable,
)
from app.policy.decisions import Reason


class FakeAclVersionStore:
    """Stands in for `acl_versions`. `bump_if_newer` is the conditional UPDATE, in memory."""

    def __init__(self, versions: dict[str, str] | None = None) -> None:
        self.versions: dict[str, str] = dict(versions or {})
        self.bumps = 0

    async def current(self, tenant_id: str) -> str | None:
        return self.versions.get(tenant_id)

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        self.bumps += 1
        held = int(self.versions.get(tenant_id, INITIAL_VERSION))
        if int(candidate) > held:
            self.versions[tenant_id] = candidate
        return self.versions.get(tenant_id, INITIAL_VERSION)


class BrokenStore:
    async def current(self, tenant_id: str) -> str | None:
        raise TimeoutError("acl_versions unreachable")

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        raise TimeoutError("acl_versions unreachable")


class StuckStore(FakeAclVersionStore):
    """Accepts the write and keeps the old value: the silent no-op this guards against."""

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        self.bumps += 1
        return self.versions.get(tenant_id, INITIAL_VERSION)


class RewindingStore(FakeAclVersionStore):
    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        self.bumps += 1
        self.versions[tenant_id] = str(int(candidate) - 2)
        return self.versions[tenant_id]


class FakeCache:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def invalidate_tenant(self, context: RequestContext, namespace: str) -> int:
        self.calls.append((str(context.tenant_id), namespace))
        return 1


class BrokenCache:
    async def invalidate_tenant(self, context: RequestContext, namespace: str) -> int:
        raise ConnectionError("redis unreachable")


def admin(**kwargs: Any) -> RequestContext:
    return make_context(roles={Role.TENANT_ADMIN}, **kwargs)


def test_an_unknown_tenant_starts_at_the_initial_version() -> None:
    registry = AclVersionRegistry(FakeAclVersionStore())
    assert asyncio.run(registry.current(TENANT_A)) == INITIAL_VERSION


def test_bump_advances_by_one_and_returns_the_new_version() -> None:
    store = FakeAclVersionStore({TENANT_A: "7"})
    registry = AclVersionRegistry(store)
    assert asyncio.run(registry.bump(admin(), reason_code="acl_changed")) == "8"
    assert store.versions[TENANT_A] == "8"


def test_repeated_bumps_are_strictly_increasing() -> None:
    registry = AclVersionRegistry(FakeAclVersionStore())

    async def four() -> list[str]:
        return [await registry.bump(admin(), reason_code="acl_changed") for _ in range(4)]

    seen = asyncio.run(four())
    assert seen == ["1", "2", "3", "4"]
    assert [int(v) for v in seen] == sorted(int(v) for v in seen)


def test_a_store_that_does_not_advance_raises_instead_of_reporting_success() -> None:
    registry = AclVersionRegistry(StuckStore({TENANT_A: "7"}))
    with pytest.raises(AclVersionNotMonotonic):
        asyncio.run(registry.bump(admin(), reason_code="acl_changed"))


def test_a_store_that_moves_backwards_raises() -> None:
    registry = AclVersionRegistry(RewindingStore({TENANT_A: "7"}))
    with pytest.raises(AclVersionNotMonotonic):
        asyncio.run(registry.bump(admin(), reason_code="acl_changed"))


def test_bump_invalidates_every_acl_dependent_namespace_for_that_tenant_only() -> None:
    cache = FakeCache()
    registry = AclVersionRegistry(FakeAclVersionStore({TENANT_A: "7"}), cache)
    assert asyncio.run(registry.bump(admin(), reason_code="acl_changed")) == "8"
    assert [namespace for _, namespace in cache.calls] == list(ACL_DEPENDENT_NAMESPACES)
    assert {tenant for tenant, _ in cache.calls} == {TENANT_A}


def test_a_cache_that_cannot_be_invalidated_is_not_reported_as_done() -> None:
    store = FakeAclVersionStore({TENANT_A: "7"})
    registry = AclVersionRegistry(store, BrokenCache())
    with pytest.raises(AclCacheNotInvalidated):
        asyncio.run(registry.bump(admin(), reason_code="acl_changed"))
    # The version advances first on purpose: every later request carries the new one and misses
    # the old keys. The failure is still raised, because nobody proved the old entries gone.
    assert store.versions[TENANT_A] == "8"


def test_an_unreadable_store_denies_rather_than_defaulting_to_zero() -> None:
    registry = AclVersionRegistry(BrokenStore())
    with pytest.raises(AclVersionUnavailable):
        asyncio.run(registry.current(TENANT_A))


def test_an_unreadable_store_makes_the_freshness_check_fail_closed() -> None:
    registry = AclVersionRegistry(BrokenStore())
    with pytest.raises(AclVersionUnavailable):
        asyncio.run(registry.assert_fresh(make_context(), Action.DOCUMENT_READ))


def test_a_non_numeric_stored_version_is_an_integrity_failure() -> None:
    registry = AclVersionRegistry(FakeAclVersionStore({TENANT_A: "latest"}))
    with pytest.raises(AclVersionUnavailable):
        asyncio.run(registry.current(TENANT_A))


def test_a_matching_snapshot_passes_the_freshness_check() -> None:
    registry = AclVersionRegistry(FakeAclVersionStore({TENANT_A: "7"}))
    decision = asyncio.run(registry.check(make_context(acl_version="7"), Action.DOCUMENT_READ))
    assert decision.allow and decision.reason is Reason.ALLOWED
    asyncio.run(registry.assert_fresh(make_context(acl_version="7"), Action.DOCUMENT_READ))


def test_stamp_puts_the_server_version_on_the_record() -> None:
    registry = AclVersionRegistry(FakeAclVersionStore({TENANT_A: "9"}))
    stamped = asyncio.run(
        registry.stamp(make_context(acl_version="7"), make_record(acl_version="7"))
    )
    assert stamped.acl_version == "9"
    # A stamped record compares the caller's claim against the registry instead of against
    # another copy of that claim, so a claim of "7" now denies.
    assert not evaluate(make_context(acl_version="7"), stamped, Action.DOCUMENT_READ).allow


def test_a_reader_cannot_bump_the_acl_version() -> None:
    store = FakeAclVersionStore({TENANT_A: "7"})
    registry = AclVersionRegistry(store)
    with pytest.raises(AuthorizationError):
        asyncio.run(registry.bump(make_context(roles={Role.READER}), reason_code="acl_changed"))
    assert store.bumps == 0


def test_a_platform_admin_cannot_bump_a_tenants_acl_version() -> None:
    store = FakeAclVersionStore({TENANT_A: "7"})
    registry = AclVersionRegistry(store)
    with pytest.raises(AuthorizationError):
        asyncio.run(
            registry.bump(make_context(roles={Role.PLATFORM_ADMIN}), reason_code="acl_changed")
        )
    assert store.bumps == 0


def test_a_bump_in_one_tenant_leaves_another_tenants_version_alone() -> None:
    store = FakeAclVersionStore({TENANT_A: "7", TENANT_B: "3"})
    cache = FakeCache()
    registry = AclVersionRegistry(store, cache)
    asyncio.run(registry.bump(admin(), reason_code="acl_changed"))
    assert store.versions[TENANT_B] == "3"
    assert TENANT_B not in {tenant for tenant, _ in cache.calls}
