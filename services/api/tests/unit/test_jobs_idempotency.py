"""Idempotency, the queue payload guard, and the order of checks in job creation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import Role
from factories import make_context

from app.core.broker import ALLOWED_PAYLOAD_KEYS, guard_payload, message_headers
from app.errors import BackPressureActive, Conflict, InternalError, QuotaExceeded, ValidationFailed
from app.jobs.idempotency import (
    IdempotencyRecord,
    derive_key,
    remember,
    replay_or_reserve,
    request_hash,
)
from app.jobs.routing import JobKind, JobState, may_transition, route_for
from app.jobs.service import JobRecord, create_job
from app.policy.quotas import DEFAULT_POLICY, QuotaKind, QuotaPolicy

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class MemoryStore:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], IdempotencyRecord] = {}

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        return self.records.get((tenant_id, key))

    async def put(self, record: IdempotencyRecord) -> None:
        self.records[(record.tenant_id, record.key)] = record


class MemoryJobs:
    def __init__(self) -> None:
        self.inserted: list[JobRecord] = []
        self.failed: list[str] = []

    async def insert(self, record: JobRecord) -> None:
        self.inserted.append(record)

    async def mark_publish_failed(self, *, tenant_id: str, job_id: str) -> None:
        self.failed.append(job_id)


class MemoryPublisher:
    def __init__(self, *, fail: bool = False) -> None:
        self.published: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
        self.fail = fail

    async def publish(
        self,
        exchange: str,
        routing_key: str,
        payload: dict[str, Any],
        headers: dict[str, Any],
    ) -> None:
        if self.fail:
            raise ConnectionError("broker down")
        self.published.append((exchange, routing_key, payload, headers))


def test_key_depends_on_tenant_route_and_client_key() -> None:
    a = derive_key(make_context(), route="POST /jobs", client_key="k1")
    b = derive_key(make_context(tenant_id="tenant-b"), route="POST /jobs", client_key="k1")
    c = derive_key(make_context(), route="POST /exports", client_key="k1")
    assert len({a, b, c}) == 3


def test_a_missing_client_key_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        derive_key(make_context(), route="POST /jobs", client_key="")


def test_replay_returns_the_stored_response() -> None:
    store = MemoryStore()
    context = make_context()
    payload = {"kind": "ocr", "document_id": "doc-1"}
    asyncio.run(
        remember(
            context,
            route="POST /jobs",
            client_key="k1",
            payload=payload,
            response_json='{"job_id":"job-1"}',
            status_code=202,
            now=NOW,
            store=store,
        )
    )
    replay = asyncio.run(
        replay_or_reserve(
            context, route="POST /jobs", client_key="k1", payload=payload, store=store
        )
    )
    assert replay is not None and replay.response_json == '{"job_id":"job-1"}'


def test_the_same_key_with_a_different_body_is_a_conflict() -> None:
    store = MemoryStore()
    context = make_context()
    asyncio.run(
        remember(
            context,
            route="POST /jobs",
            client_key="k1",
            payload={"kind": "ocr"},
            response_json="{}",
            status_code=202,
            now=NOW,
            store=store,
        )
    )
    with pytest.raises(Conflict):
        asyncio.run(
            replay_or_reserve(
                context, route="POST /jobs", client_key="k1", payload={"kind": "agent"}, store=store
            )
        )


def test_the_stored_record_holds_a_hash_not_the_body() -> None:
    payload = {"subject": "what is the salary of Mr Martin?"}
    digest = request_hash(payload)
    assert "salary" not in digest and len(digest) == 64


def test_payload_guard_accepts_references() -> None:
    payload = guard_payload({"tenant_id": "tenant-a", "document_id": "doc-1", "attempt": 1})
    assert set(payload) <= ALLOWED_PAYLOAD_KEYS


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "the document text"},
        {"document_id": "x" * 500},
        {"tenant_id": "tenant-a", "pages": [{"text": "hello"}]},
    ],
)
def test_payload_guard_refuses_anything_that_is_not_a_reference(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(InternalError):
        guard_payload(payload)


def test_message_headers_carry_the_audit_identifiers() -> None:
    headers = message_headers(make_context())
    assert set(headers) == {"tenant_id", "run_id", "correlation_id", "acl_version"}


def test_ocr_concurrency_starts_at_one() -> None:
    assert route_for(JobKind.OCR).max_concurrency == 1


def test_terminal_job_state_cannot_transition() -> None:
    assert not may_transition(JobState.SUCCEEDED, JobState.RUNNING)


def test_job_creation_records_then_publishes() -> None:
    repository, publisher = MemoryJobs(), MemoryPublisher()
    record = asyncio.run(
        create_job(
            make_context(roles={Role.EDITOR}),
            kind=JobKind.OCR,
            job_id="job-1",
            run_id=None,
            references={
                "document_id": "doc-1",
                "version_id": "v-1",
                "object_ref": "tenant-a/doc-1/v-1",
            },
            policy=DEFAULT_POLICY,
            used=0,
            queue_depth=1,
            backpressure_threshold=100,
            repository=repository,
            publisher=publisher,
            now=NOW,
        )
    )
    assert record.state is JobState.QUEUED
    assert repository.inserted and publisher.published
    assert "document_id" in publisher.published[0][2]


def test_a_publish_failure_leaves_a_visible_job() -> None:
    repository, publisher = MemoryJobs(), MemoryPublisher(fail=True)
    with pytest.raises(ConnectionError):
        asyncio.run(
            create_job(
                make_context(roles={Role.EDITOR}),
                kind=JobKind.OCR,
                job_id="job-1",
                run_id=None,
                references={
                    "document_id": "doc-1",
                    "version_id": "v-1",
                    "object_ref": "tenant-a/doc-1/v-1",
                },
                policy=DEFAULT_POLICY,
                used=0,
                queue_depth=1,
                backpressure_threshold=100,
                repository=repository,
                publisher=publisher,
                now=NOW,
            )
        )
    assert repository.failed == ["job-1"]


def test_back_pressure_is_checked_before_the_row_is_written() -> None:
    repository, publisher = MemoryJobs(), MemoryPublisher()
    with pytest.raises(BackPressureActive):
        asyncio.run(
            create_job(
                make_context(roles={Role.EDITOR}),
                kind=JobKind.OCR,
                job_id="job-1",
                run_id=None,
                references={},
                policy=DEFAULT_POLICY,
                used=0,
                queue_depth=1000,
                backpressure_threshold=100,
                repository=repository,
                publisher=publisher,
                now=NOW,
            )
        )
    assert repository.inserted == [] and publisher.published == []


def test_quota_is_checked_before_back_pressure() -> None:
    exhausted = QuotaPolicy(
        limits={QuotaKind.DOCUMENTS_PER_DAY: 0},
        windows={},
        max_file_bytes=1024,
        max_pages=5,
        max_run_duration_seconds=60,
    )
    with pytest.raises(QuotaExceeded):
        asyncio.run(
            create_job(
                make_context(roles={Role.EDITOR}),
                kind=JobKind.OCR,
                job_id="job-1",
                run_id=None,
                references={},
                policy=exhausted,
                used=0,
                queue_depth=10_000,
                backpressure_threshold=100,
                repository=MemoryJobs(),
                publisher=MemoryPublisher(),
                now=NOW,
            )
        )
