"""The composition root: the production guard, the catalogue, the resolver, the OCR write-back."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docagent_shared import Sensitivity
from factories import make_context

from app.composition import (
    AmqpPublisher,
    InMemoryDocumentRepository,
    RedisUsageCounter,
    _Wiring,
    load_model_registry,
    system_resolver,
)
from app.core.settings import load_settings
from app.documents.schemas import Document, DocumentState
from app.documents.service import DocumentRow, NewDocument
from app.documents.versions import VersionRecord
from app.errors import EndpointRefused, InternalError
from app.jobs.routing import declared_routes
from app.llm.endpoints import validate_endpoint
from app.policy.acl import AclRecord, ResourceState
from app.policy.usage import UsageUnavailable

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
BASE_ENV = {
    "API_ENV": "dev",
    "API_TRUSTED_PROXY_CIDRS": "10.1.0.0/16",
    "API_DB_DSN_REF": "T_DSN",
    "API_REDIS_URL_REF": "T_REDIS",
    "API_RABBITMQ_URL_REF": "T_AMQP",
}
HASH = "sha256:" + "a" * 64


def _app() -> Any:
    return SimpleNamespace(state=SimpleNamespace())


def test_production_refuses_while_any_adapter_is_provisional() -> None:
    """An API whose documents live in a dict would lose a tenant's data and report success."""
    wiring = _Wiring(_app())
    wiring.register("publisher", object())
    wiring.register("document_repository", object(), provisional=True)
    with pytest.raises(InternalError) as caught:
        wiring.refuse_if_provisional(load_settings({**BASE_ENV, "API_ENV": "production"}))
    assert caught.value.details["reason_code"] == "provisional_adapters_in_production"
    assert "document_repository" in caught.value.details["missing"]


def test_the_refusal_names_only_the_adapters_that_are_still_provisional() -> None:
    """The guard shrinks as adapters become real, instead of being all-or-nothing."""
    wiring = _Wiring(_app())
    wiring.register("publisher", object())
    wiring.register("usage_counter", object())
    wiring.register("job_repository", object(), provisional=True)
    with pytest.raises(InternalError) as caught:
        wiring.refuse_if_provisional(load_settings({**BASE_ENV, "API_ENV": "production"}))
    assert caught.value.details["missing"] == ["job_repository"]


def test_production_is_allowed_once_nothing_is_provisional() -> None:
    """The guard is a gate, not a permanent block: all-real passes."""
    wiring = _Wiring(_app())
    wiring.register("publisher", object())
    wiring.refuse_if_provisional(load_settings({**BASE_ENV, "API_ENV": "production"}))


def test_a_development_environment_may_run_the_provisional_adapters() -> None:
    """That is what they exist for: exercising the transport seam before the tables land."""
    wiring = _Wiring(_app())
    wiring.register("document_repository", object(), provisional=True)
    wiring.refuse_if_provisional(load_settings(BASE_ENV))


def test_amqp_publisher_declares_every_durable_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first readiness probe must not depend on a worker having created its queue.

    The queue arguments are part of the assertion, not incidental: a work queue declared without
    `x-dead-letter-exchange` turns a worker's `nack(requeue=False)` into a discard, which is the
    failure the dead-letter path exists to prevent.
    """
    topic = object()
    monkeypatch.setitem(
        sys.modules,
        "aio_pika",
        SimpleNamespace(ExchangeType=SimpleNamespace(TOPIC=topic)),
    )
    exchanges: list[tuple[str, object, bool]] = []
    queues: list[tuple[str, bool, dict[str, object]]] = []
    bindings: list[tuple[str, str, str]] = []

    class FakeExchange:
        def __init__(self, name: str) -> None:
            self.name = name

    class FakeQueue:
        def __init__(self, name: str) -> None:
            self.name = name

        async def bind(self, exchange: FakeExchange, *, routing_key: str) -> None:
            bindings.append((self.name, exchange.name, routing_key))

    class FakeChannel:
        closed = False

        async def declare_exchange(
            self, name: str, exchange_type: object, *, durable: bool
        ) -> FakeExchange:
            exchanges.append((name, exchange_type, durable))
            return FakeExchange(name)

        async def declare_queue(
            self, name: str, *, durable: bool, arguments: dict[str, object] | None = None
        ) -> FakeQueue:
            queues.append((name, durable, arguments or {}))
            return FakeQueue(name)

        async def close(self) -> None:
            self.closed = True

    channel = FakeChannel()

    async def fake_channel(_publisher: AmqpPublisher) -> FakeChannel:
        return channel

    monkeypatch.setattr(AmqpPublisher, "_channel", fake_channel)
    publisher = AmqpPublisher("amqp://unused", message_ttl_ms=1000, dlq_ttl_ms=9999)
    asyncio.run(publisher.ensure_topology())

    # Every declared route: the job routes plus `assistant.reply` (ADR 0023).
    routes = declared_routes()
    # The DLX is declared once, before any work exchange.
    assert exchanges[0] == (AmqpPublisher.DLX_EXCHANGE, topic, True)
    assert exchanges[1:] == [(route.exchange, topic, True) for route in routes]

    work = {name: arguments for name, _, arguments in queues if not name.endswith(".dlq")}
    for route in routes:
        arguments = work[route.routing_key]
        assert arguments["x-max-length"] == 1000
        assert arguments["x-message-ttl"] == 1000
        assert arguments["x-dead-letter-exchange"] == AmqpPublisher.DLX_EXCHANGE
        assert arguments["x-dead-letter-routing-key"] == f"{route.routing_key}.dlq"
        # Only the chat queue refuses a publish when full (the turn then settles publish_failed);
        # the job queues keep RabbitMQ's default overflow behaviour.
        expected = "reject-publish" if route.routing_key == "assistant.reply" else None
        assert arguments.get("x-overflow") == expected

    dlqs = {name: arguments for name, _, arguments in queues if name.endswith(".dlq")}
    assert set(dlqs) == {f"{route.routing_key}.dlq" for route in routes}
    assert all(arguments["x-message-ttl"] == 9999 for arguments in dlqs.values())
    dlq_bindings = [binding for binding in bindings if binding[1] == AmqpPublisher.DLX_EXCHANGE]
    assert dlq_bindings == [
        (f"{route.routing_key}.dlq", AmqpPublisher.DLX_EXCHANGE, f"{route.routing_key}.dlq")
        for route in routes
    ]
    assert channel.closed


def test_a_queue_that_predates_the_dead_letter_arguments_is_adopted_not_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The outage this pins: every unit healthy except the api, and the cause was a queue.

    RabbitMQ answers a re-declaration carrying different `x-*` arguments with
    `PRECONDITION_FAILED - inequivalent arg` and closes the channel. Every broker that served a
    deployment made before the dead-letter arguments existed holds such a queue, so this raised
    inside `wire()`, `/readyz` never answered, and the deploy aborted with `container api-1 is
    unhealthy`. Verified against a real broker before this test was written.

    The API must start, keep the queue it finds, and report the degradation.
    """
    topic = object()

    class ChannelPreconditionFailed(Exception):
        pass

    monkeypatch.setitem(
        sys.modules,
        "aio_pika",
        SimpleNamespace(ExchangeType=SimpleNamespace(TOPIC=topic)),
    )
    monkeypatch.setitem(
        sys.modules,
        "aio_pika.exceptions",
        SimpleNamespace(ChannelPreconditionFailed=ChannelPreconditionFailed),
    )

    declared: list[tuple[str, bool, dict[str, object]]] = []
    bound: list[tuple[str, str]] = []

    class FakeExchange:
        def __init__(self, name: str) -> None:
            self.name = name

    class FakeQueue:
        def __init__(self, name: str) -> None:
            self.name = name

        async def bind(self, exchange: FakeExchange, *, routing_key: str) -> None:
            bound.append((self.name, routing_key))

    class FakeChannel:
        def __init__(self) -> None:
            self.closed = False

        async def declare_exchange(
            self, name: str, exchange_type: object, *, durable: bool
        ) -> FakeExchange:
            return FakeExchange(name)

        async def declare_queue(
            self,
            name: str,
            *,
            durable: bool,
            arguments: dict[str, object] | None = None,
            passive: bool = False,
        ) -> FakeQueue:
            # Exactly the broker's rule: the arguments of an existing queue cannot be changed,
            # and only a passive declaration is accepted for it.
            if arguments and not passive:
                raise ChannelPreconditionFailed("inequivalent arg 'x-message-ttl'")
            declared.append((name, passive, arguments or {}))
            return FakeQueue(name)

        async def close(self) -> None:
            self.closed = True

    channels: list[FakeChannel] = []

    async def fake_channel(_publisher: AmqpPublisher) -> FakeChannel:
        channels.append(FakeChannel())
        return channels[-1]

    monkeypatch.setattr(AmqpPublisher, "_channel", fake_channel)
    publisher = AmqpPublisher("amqp://unused", message_ttl_ms=1000, dlq_ttl_ms=9999)

    # The assertion that matters: this returns instead of raising, so the app finishes starting.
    asyncio.run(publisher.ensure_topology())

    adopted = {name for name, passive, _ in declared if passive}
    assert adopted == {route.routing_key for route in declared_routes()}
    # Every adopted queue is still bound to its work exchange, so publishes keep landing.
    for route in declared_routes():
        assert (route.routing_key, route.routing_key) in bound
    # No DLQ was invented for a queue that cannot dead-letter: that would be a lie on the broker.
    assert not [name for name, _, _ in declared if name.endswith(".dlq")]


def test_no_catalogue_means_no_model_is_offered() -> None:
    """An entry without its governance facts would make the activation screen overstate them."""
    assert load_model_registry(None).entries == ()


def test_a_malformed_catalogue_is_a_startup_failure_not_an_empty_registry(tmp_path: Path) -> None:
    """A typo must not quietly remove every model from the activation screen."""
    bad = tmp_path / "models.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(InternalError) as caught:
        load_model_registry(str(bad))
    assert caught.value.details["reason_code"] == "bad_model_catalogue"


def test_a_catalogue_entry_missing_its_governance_facts_is_refused(tmp_path: Path) -> None:
    """`ModelEntry` is the gate: an unverified field is reported, never defaulted."""
    bad = tmp_path / "models.json"
    bad.write_text(json.dumps([{"provider_id": "p", "model_id": "m"}]), encoding="utf-8")
    with pytest.raises(InternalError):
        load_model_registry(str(bad))


def test_a_valid_catalogue_loads(tmp_path: Path) -> None:
    """The happy path: a complete entry is available for activation."""
    good = tmp_path / "models.json"
    good.write_text(
        json.dumps(
            [
                {
                    "provider_id": "local",
                    "model_id": "qwen2.5",
                    "version": "7b",
                    "task_classes": ["economy"],
                    "capabilities": ["chat"],
                    "context_length": 8192,
                    "max_output_tokens": 2048,
                    "is_local": True,
                }
            ]
        ),
        encoding="utf-8",
    )
    assert [entry.model_id for entry in load_model_registry(str(good)).entries] == ["qwen2.5"]


def test_the_resolver_returns_every_answer_so_one_bad_record_refuses_the_name() -> None:
    """`validate_endpoint` refuses a whole name if any answer is non-public."""
    assert "127.0.0.1" in system_resolver("localhost")


def test_a_loopback_name_is_refused_by_the_ssrf_gate_through_this_resolver() -> None:
    """The resolver and the gate together: in doubt, refuse."""
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://localhost/v1", resolver=system_resolver)


def test_an_unresolvable_name_yields_nothing_and_is_refused() -> None:
    """A DNS failure is `dns_no_answer`, never a bypass."""
    assert system_resolver("no-such-host.invalid") == ()
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://no-such-host.invalid/v1", resolver=system_resolver)


def test_a_usage_counter_without_a_window_is_unavailable() -> None:
    """Redis is cache-only: a counter with no TTL would become a permanent store."""
    counter = RedisUsageCounter("redis://127.0.0.1:1/0")
    with pytest.raises(UsageUnavailable):
        asyncio.run(counter.increment(key="quota:x:t:0", amount=1, window_seconds=0))


def test_an_unreachable_usage_counter_raises_rather_than_reporting_zero() -> None:
    """`policy.usage` turns this into `quota_exceeded`: an outage is not free capacity."""
    counter = RedisUsageCounter("redis://127.0.0.1:1/0")
    with pytest.raises(UsageUnavailable):
        asyncio.run(counter.current(key="quota:x:t:0"))


def _row(state: DocumentState) -> DocumentRow:
    context = make_context()
    return DocumentRow(
        acl=AclRecord(
            resource_id="doc-1",
            tenant_id=str(context.tenant_id),
            corpus_id=context.corpus_id,
            acl_version=context.acl_version,
            state=ResourceState(state.value),
            sensitivity=Sensitivity.INTERNAL,
            principals=frozenset({context.user_id}),
        ),
        metadata=Document(
            document_id="doc-1",
            corpus_id=context.corpus_id,
            state=state,
            sensitivity=Sensitivity.INTERNAL,
            content_hash=HASH,
            created_at=NOW,
        ),
    )


def _seeded() -> tuple[Any, InMemoryDocumentRepository]:
    context = make_context()
    repository = InMemoryDocumentRepository()
    asyncio.run(
        repository.insert(
            NewDocument(
                tenant_id=str(context.tenant_id),
                corpus_id=context.corpus_id,
                owner_principal=context.user_id,
                object_key=f"{context.tenant_id}/doc-1/v-1",
                row=_row(DocumentState.ACCEPTED),
                version=VersionRecord(
                    document_id="doc-1", version_id="v-1", content_hash=HASH, created_at=NOW
                ),
            )
        )
    )
    return context, repository


def test_the_ocr_write_back_moves_the_acl_state_with_the_document() -> None:
    """Leaving the ACL behind would keep a ready document permanently unreadable."""
    context, repository = _seeded()
    asyncio.run(
        repository.record_ocr(
            filters={
                "tenant_id": str(context.tenant_id),
                "document_id": "doc-1",
                "version_id": "v-1",
            },
            state=DocumentState.READY,
            page_count=3,
            ir_object_ref="ir/doc-1/v-1.json",
            error_code=None,
        )
    )
    stored = asyncio.run(
        repository.get(filters={"tenant_id": str(context.tenant_id), "document_id": "doc-1"})
    )
    assert stored is not None
    assert stored.metadata.state is DocumentState.READY
    assert stored.metadata.page_count == 3
    assert stored.acl.state is ResourceState.READY


def test_the_ocr_write_back_is_tenant_scoped() -> None:
    """Another tenant's callback must not be able to move this document."""
    context, repository = _seeded()
    asyncio.run(
        repository.record_ocr(
            filters={"tenant_id": "tenant-b", "document_id": "doc-1", "version_id": "v-1"},
            state=DocumentState.READY,
            page_count=99,
            ir_object_ref=None,
            error_code=None,
        )
    )
    stored = asyncio.run(
        repository.get(filters={"tenant_id": str(context.tenant_id), "document_id": "doc-1"})
    )
    assert stored is not None
    assert stored.metadata.state is DocumentState.ACCEPTED
