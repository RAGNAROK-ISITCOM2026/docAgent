"""`Remote-Acl-Version` is a claim. The registry is the fact.

`core.identity` reads the ACL version off a forwarded header and defaults it to "0". These tests
assert the consequences are closed in both directions: an older claim must not be read as "the
change was probably a widening", and a newer claim must not be read as a permission. They also
assert the bump's audit line carries identifiers only.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from docagent_shared import AuthorizationError, Role
from factories import TENANT_A, make_context, make_record

from app.core.identity import (
    HEADER_ACL_VERSION,
    HEADER_TENANT,
    INITIAL_ACL_VERSION,
    TrustedProxies,
    forwarded_principal,
    resolve_identity,
)
from app.policy import Action
from app.policy.acl import evaluate
from app.policy.acl_versions import AclVersionRegistry
from app.policy.decisions import Reason

TRUSTED = TrustedProxies(["10.0.0.0/8"])


class _Memberships:
    """The account store — the only authority on which tenants a principal belongs to."""

    async def tenants_for(self, principal: str) -> tuple[str, ...]:
        return (TENANT_A,)


def _identity(headers: dict[str, str], *, acl_versions: object | None = None):
    """The real two-step boundary: the proxy asserts a principal, the server resolves the rest."""
    principal = forwarded_principal(headers, peer="10.1.2.3", trusted=TRUSTED)
    return asyncio.run(
        resolve_identity(principal, memberships=_Memberships(), acl_versions=acl_versions)
    )


class _Store:
    """The same conditional-UPDATE fake as the unit suite, kept local so the two files stay
    independent: a security test that imports a unit test's helper breaks when either moves."""

    def __init__(self, version: str) -> None:
        self.versions = {TENANT_A: version}

    async def current(self, tenant_id: str) -> str | None:
        return self.versions.get(tenant_id)

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        if int(candidate) > int(self.versions.get(tenant_id, "0")):
            self.versions[tenant_id] = candidate
        return self.versions.get(tenant_id, "0")


def _registry(version: str) -> tuple[AclVersionRegistry, _Store]:
    store = _Store(version)
    return AclVersionRegistry(store), store


def test_a_snapshot_older_than_the_registry_denies_and_never_assumes_a_widen() -> None:
    registry, _ = _registry("7")
    admin = make_context(roles={Role.TENANT_ADMIN})

    # A widening ACL change: the grant now covers a second principal, and the version moves to 8.
    assert asyncio.run(registry.bump(admin, reason_code="acl_widened")) == "8"
    widened = make_record(acl_version="8", principals={"user-1", "user-2"})

    stale = make_context(acl_version="7")
    decision = asyncio.run(registry.check(stale, Action.DOCUMENT_READ))
    assert not decision.allow
    assert decision.reason is Reason.ACL_VERSION_STALE
    # Even though the change only ADDED a principal, the predicate still refuses the stale
    # snapshot. A widen is never assumed; the caller must come back with the current version.
    assert not evaluate(stale, widened, Action.DOCUMENT_READ).allow
    with pytest.raises(AuthorizationError):
        asyncio.run(registry.assert_fresh(stale, Action.DOCUMENT_READ))


def test_a_claim_newer_than_the_registry_is_refused_not_believed() -> None:
    registry, _ = _registry("3")
    decision = asyncio.run(registry.check(make_context(acl_version="99"), Action.DOCUMENT_READ))
    assert not decision.allow
    assert decision.reason is Reason.ACL_VERSION_STALE


def test_the_server_default_does_not_pass_as_a_current_version() -> None:
    # With no registry wired the server itself sits at the initial version. The registry here is
    # at 7, so the resulting context is stale and denied rather than silently accepted. The value
    # is a server default on both sides of the comparison, never a client's.
    identity = _identity({"remote-user": "user-1", "remote-groups": "reader"})
    assert identity.acl_version == INITIAL_ACL_VERSION
    registry, _ = _registry("7")
    decision = asyncio.run(
        registry.check(make_context(acl_version=identity.acl_version), Action.DOCUMENT_READ)
    )
    assert not decision.allow and decision.reason is Reason.ACL_VERSION_STALE


def test_a_forwarded_header_cannot_raise_the_version_the_registry_holds() -> None:
    # The header is dropped at the boundary, so a claim cannot even reach the comparison: the
    # resolved version is the registry's 7, not the claimed 4242.
    registry, store = _registry("7")
    identity = _identity(
        {
            HEADER_TENANT: TENANT_A,
            "remote-user": "user-1",
            "remote-groups": "tenant_admin",
            HEADER_ACL_VERSION: "4242",
        },
        acl_versions=registry,
    )
    assert identity.acl_version == "7"
    claimed = make_context(roles={Role.TENANT_ADMIN}, acl_version=identity.acl_version)
    # The next version is computed from the stored value, never from the claim: 8, not 4243.
    assert asyncio.run(registry.bump(claimed, reason_code="acl_changed")) == "8"
    assert store.versions[TENANT_A] == "8"


def test_the_bump_audit_line_carries_identifiers_only(caplog: pytest.LogCaptureFixture) -> None:
    registry, _ = _registry("7")
    with caplog.at_level(logging.INFO):
        asyncio.run(
            registry.bump(make_context(roles={Role.TENANT_ADMIN}), reason_code="acl_changed")
        )
    emitted = " ".join(record.getMessage() for record in caplog.records)
    assert "acl.changed" in emitted
    # The principal id, an email shape and any content word must not reach the line.
    for forbidden in ("user-1", "@", "principals"):
        assert forbidden not in emitted
