"""The `privacy.erasure` consumer refuses anything that is not a reference, and never
acknowledges an unproven erasure as done.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from app.errors import ValidationFailed
from app.privacy.erasure import MAX_ATTEMPTS, StoreProof
from app.privacy.erasure_queue import (
    FORBIDDEN_MESSAGE_KEYS,
    QUEUE_STORE_ALIAS,
    Disposition,
    alias_covers_retention_table,
    handle_message,
    parse_message,
)
from app.privacy.retention import ALL_STORES, rule_for
from app.privacy.rights import open_request
from app.privacy.schemas import (
    RightsKind,
    RightsRequest,
    RightsRequestState,
    RightsScope,
    StoreAction,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "identity": {
            "tenant_id": "tenant-a",
            "service_id": "svc-privacy",
            "correlation_id": "cid-0123456789abcdef",
        },
        "request_id": "req-1",
        "scope": "document",
        "document_id": "doc-1",
        "attempt": 1,
    }
    payload.update(overrides)
    return payload


class OkEraser:
    async def erase(self, target):  # type: ignore[no-untyped-def]
        return StoreProof.proven(verified_at=NOW, residual_count=0)


class BrokenEraser:
    async def erase(self, target):  # type: ignore[no-untyped-def]
        raise RuntimeError("store down")


class FakeRegister:
    async def record(self, **kwargs):  # type: ignore[no-untyped-def]
        return True


def state_for(tenant_request: tuple[str, str]) -> RightsRequestState:
    return open_request(
        RightsRequest(kind=RightsKind.ERASURE, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id=tenant_request[1],
        now=NOW,
    )


def loader(known: dict[tuple[str, str], RightsRequestState]):  # type: ignore[no-untyped-def]
    async def load_state(*, tenant_id: str, request_id: str) -> RightsRequestState | None:
        return known.get((tenant_id, request_id))

    return load_state


def erasers(broken: str | None = None) -> dict[str, object]:
    out: dict[str, object] = {}
    for store in ALL_STORES:
        if rule_for(store).erasure_action is StoreAction.REPLAY_ON_RESTORE:
            continue
        out[store] = BrokenEraser() if store == broken else OkEraser()
    return out


def run(payload: dict[str, object], *, known=None, broken=None):  # type: ignore[no-untyped-def]
    known = {("tenant-a", "req-1"): state_for(("tenant-a", "req-1"))} if known is None else known
    return asyncio.run(
        handle_message(
            payload,
            load_state=loader(known),
            erasers=erasers(broken),
            register=FakeRegister(),
            repository=None,
            now=NOW,
        )
    )


def test_a_well_formed_message_parses_into_references_only() -> None:
    command = parse_message(message())
    assert command.tenant_id == "tenant-a"
    assert command.request_id == "req-1"
    assert command.scope is RightsScope.DOCUMENT


@pytest.mark.parametrize("field", sorted(FORBIDDEN_MESSAGE_KEYS))
def test_a_message_carrying_content_is_refused(field: str) -> None:
    """RabbitMQ carries references, never content: the message is refused, not stripped."""
    with pytest.raises(ValidationFailed):
        parse_message(message(**{field: "anything"}))


def test_a_message_with_no_identity_is_refused() -> None:
    payload = message()
    del payload["identity"]
    with pytest.raises(ValidationFailed):
        parse_message(payload)


def test_an_unknown_scope_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_message(message(scope="everything"))


def test_a_non_positive_attempt_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_message(message(attempt=0))


def test_a_message_still_carrying_the_old_stores_array_is_refused() -> None:
    """`stores` was removed from the contract. A stale producer is refused, not half-honoured.

    `additionalProperties: false` is enforced rather than ignored: silently dropping the array
    would be the one way a shortened checklist could get through unnoticed.
    """
    with pytest.raises(ValidationFailed) as excinfo:
        parse_message(message(stores=[{"store": "redis", "action": "delete", "state": "pending"}]))
    assert excinfo.value.details["reason_code"] == "unexpected_message_field"
    assert excinfo.value.details["field"] == "stores"


def test_any_undeclared_top_level_field_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        parse_message(message(priority="urgent"))


def test_a_missing_required_field_is_refused() -> None:
    """`attempt` is required by the contract, so it is not defaulted: a retry needs to know."""
    payload = message()
    del payload["attempt"]
    with pytest.raises(ValidationFailed) as excinfo:
        parse_message(payload)
    assert "attempt" in excinfo.value.details["field"]


def test_a_request_id_that_is_not_an_opaque_resource_id_is_refused() -> None:
    """ADR 0019: `^[A-Za-z0-9_-]+$`. A path separator or a dot is not an id."""
    for bad in ("req/../etc", "req 1", "req.1", "x" * 65, ""):
        with pytest.raises(ValidationFailed):
            parse_message(message(request_id=bad))


def test_a_valid_opaque_request_id_is_accepted() -> None:
    assert parse_message(message(request_id="req-" + "a" * 32)).request_id.startswith("req-")


def test_a_complete_sweep_acknowledges_the_message() -> None:
    result = run(message())
    assert result.disposition is Disposition.ACK
    assert result.outcome is not None and result.outcome.complete


def test_an_incomplete_sweep_is_retried_and_never_acknowledged() -> None:
    """Acking an unproven erasure would be reporting "erased" without proof."""
    result = run(message(), broken="redis.cache")
    assert result.disposition is Disposition.RETRY
    assert result.retry_after_seconds > 0
    assert result.outcome is not None and not result.outcome.complete
    assert result.outcome.state.access_blocked


def test_the_last_attempt_dead_letters_the_message_but_keeps_the_request_open() -> None:
    result = run(message(attempt=MAX_ATTEMPTS), broken="redis.cache")
    assert result.disposition is Disposition.DEAD_LETTER
    assert result.outcome is not None
    assert not result.outcome.complete
    # The request stays open and access stays blocked: the file is not closed by a dead letter.
    assert result.outcome.state.access_blocked


def test_a_request_from_another_tenant_is_not_found() -> None:
    """Cross-tenant: a request in another tenant does not exist on this consumer."""
    payload = message(
        identity={
            "tenant_id": "tenant-b",
            "service_id": "svc-privacy",
            "correlation_id": "cid-0123456789abcdef",
        }
    )
    result = run(payload)
    assert result.disposition is Disposition.REJECT
    assert result.reason_code == "request_not_found"


def test_a_malformed_message_is_rejected_not_retried() -> None:
    result = run({"request_id": "req-1"})
    assert result.disposition is Disposition.REJECT
    assert result.reason_code == "malformed_message"


def test_the_checklist_comes_from_the_repository_not_the_message() -> None:
    """The bus carries a reference; PostgreSQL is the source of truth (CLAUDE.md section 5).

    The message says nothing about stores at all now, and the request still owes every one of
    them - which is the property that made removing `stores` from the contract safe.
    """
    result = run(message(), broken="qdrant.chunks")
    assert result.disposition is Disposition.RETRY
    assert result.outcome is not None
    assert len(result.outcome.state.stores) == len(ALL_STORES)
    assert "qdrant.chunks" in result.outcome.unproven


def test_the_queue_store_alias_covers_every_retention_store() -> None:
    """A store added to the retention table must be reachable from the bus vocabulary."""
    assert alias_covers_retention_table()


def test_every_alias_target_is_a_real_retention_store() -> None:
    """And the mapping may not invent a store that has no retention rule."""
    for targets in QUEUE_STORE_ALIAS.values():
        for store in targets:
            assert rule_for(store).max_seconds > 0
