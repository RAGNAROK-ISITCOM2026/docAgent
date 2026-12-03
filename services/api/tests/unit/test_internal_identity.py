"""`/internal/v1` identity and payload shapes, below the transport.

Named for what it covers rather than for the surface: the trust rule (`internal_principal`), the
startup guard that keeps the worker network disjoint from the proxy network, and the worker
payload models. The routes themselves are exercised over HTTP in
`tests/transport/test_internal_surface.py` — the two files are deliberately different layers,
and they no longer share a module basename.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.identity import IdentityNotTrusted, TrustedProxies, internal_principal
from app.core.settings import load_settings
from app.documents.schemas import DocumentState
from app.errors import NotFound, ValidationFailed
from app.internal_v1 import (
    OcrCallback,
    OcrResult,
    RunCallback,
    _document_state,
    _reachable,
    _run_event,
    _run_state,
    _scoped,
)
from app.jobs.schemas import RunState
from app.realtime.events import EventType

WORKERS = ("10.2.0.0/16",)
BASE_ENV = {
    "API_ENV": "dev",
    "API_TRUSTED_PROXY_CIDRS": "10.1.0.0/16",
    "API_DB_DSN_REF": "T_DSN",
    "API_REDIS_URL_REF": "T_REDIS",
    "API_RABBITMQ_URL_REF": "T_AMQP",
}


def _net() -> TrustedProxies:
    return TrustedProxies(WORKERS)


def test_a_configured_worker_on_the_worker_network_is_accepted() -> None:
    """The one success path: the right network and an allowlisted service id."""
    principal = internal_principal(
        {"remote-service": "worker-ocr"},
        peer="10.2.0.5",
        internal=_net(),
        allowed_service_ids=["worker-ocr"],
    )
    assert principal.service_id == "worker-ocr"


def test_an_unconfigured_internal_surface_refuses_everything() -> None:
    """No `API_INTERNAL_PEER_CIDRS` means the surface is off, not open."""
    with pytest.raises(IdentityNotTrusted) as caught:
        internal_principal(
            {"remote-service": "worker-ocr"},
            peer="10.2.0.5",
            internal=None,
            allowed_service_ids=["worker-ocr"],
        )
    assert caught.value.details["reason_code"] == "internal_disabled"


def test_a_peer_outside_the_worker_network_is_refused() -> None:
    """A request arriving through the edge is not on the worker network, so it cannot pass."""
    with pytest.raises(IdentityNotTrusted) as caught:
        internal_principal(
            {"remote-service": "worker-ocr"},
            peer="10.1.0.9",
            internal=_net(),
            allowed_service_ids=["worker-ocr"],
        )
    assert caught.value.details["reason_code"] == "untrusted_peer"


def test_a_user_principal_may_never_call_the_internal_surface() -> None:
    """A human identity here is refused, not downgraded: a user must not write callbacks."""
    with pytest.raises(IdentityNotTrusted) as caught:
        internal_principal(
            {"remote-user": "user-1", "remote-service": "worker-ocr"},
            peer="10.2.0.5",
            internal=_net(),
            allowed_service_ids=["worker-ocr"],
        )
    assert caught.value.details["reason_code"] == "bad_principal"


def test_each_surface_has_its_own_service_allowlist() -> None:
    """The OCR worker cannot post agent outcomes even though it is a trusted service."""
    with pytest.raises(IdentityNotTrusted) as caught:
        internal_principal(
            {"remote-service": "worker-ocr"},
            peer="10.2.0.5",
            internal=_net(),
            allowed_service_ids=["worker-agent"],
        )
    assert caught.value.details["reason_code"] == "service_not_allowed"


@pytest.mark.parametrize("service_id", ["", "   ", "worker ocr", "a" * 65, "worker/ocr"])
def test_a_malformed_service_id_is_refused(service_id: str) -> None:
    """The principal charset is bounded, because it reaches log lines and metric labels."""
    with pytest.raises(IdentityNotTrusted):
        internal_principal(
            {"remote-service": service_id},
            peer="10.2.0.5",
            internal=_net(),
            allowed_service_ids=[service_id, "worker-ocr"],
        )


def test_startup_refuses_a_worker_network_that_overlaps_the_proxy_network() -> None:
    """If the two overlapped, a browser request could satisfy the internal peer check."""
    with pytest.raises(ValidationFailed) as caught:
        load_settings({**BASE_ENV, "API_INTERNAL_PEER_CIDRS": "10.1.0.0/24"})
    assert caught.value.details["setting"] == "API_INTERNAL_PEER_CIDRS"


def test_startup_accepts_a_separate_worker_network() -> None:
    """Disjoint networks are the supported configuration."""
    settings = load_settings({**BASE_ENV, "API_INTERNAL_PEER_CIDRS": "10.2.0.0/16"})
    assert settings.internal_peer_cidrs == ("10.2.0.0/16",)


def test_the_internal_surface_is_off_by_default() -> None:
    """Both allowlists and the peer set are empty unless an operator sets them."""
    settings = load_settings(BASE_ENV)
    assert settings.internal_peer_cidrs == ()
    assert settings.internal_ocr_service_ids == ()
    assert settings.internal_agent_service_ids == ()


def test_a_callback_with_no_tenant_is_not_found_never_unscoped() -> None:
    """A query with no tenant must not run at all."""
    with pytest.raises(NotFound):
        _scoped(None, run_id="run-1")


def test_a_scoped_callback_puts_the_tenant_in_the_filter() -> None:
    """The tenant is a WHERE clause key, not a post-hoc filter."""
    assert _scoped("tenant-a", run_id="run-1") == {"tenant_id": "tenant-a", "run_id": "run-1"}


def test_the_run_callback_mirrors_the_worker_payload() -> None:
    """`orchestrator.consumer._report`'s payload validates field for field."""
    body = RunCallback.model_validate(
        {
            "tenant_id": "tenant-a",
            "correlation_id": "cid-0123456789abcdef",
            "run_id": "run-1",
            "job_id": "job-1",
            "caller_kind": "service",
            "status": "succeeded",
            "error_code": None,
            "review_reason_key": "review.ok",
            "steps_used": 3,
            "tool_calls_used": 1,
            "section_count": 4,
        }
    )
    assert body.status == "succeeded"


def test_a_worker_payload_that_grew_a_text_field_is_refused() -> None:
    """`extra="forbid"` is what stops a callback quietly carrying document content."""
    with pytest.raises(ValidationError):
        RunCallback.model_validate(
            {
                "tenant_id": "tenant-a",
                "correlation_id": "cid-0123456789abcdef",
                "run_id": "run-1",
                "job_id": "job-1",
                "caller_kind": "service",
                "status": "succeeded",
                "answer": "the contract says the invoice total is ...",
            }
        )


def test_the_ocr_callback_mirrors_the_pipeline_payload() -> None:
    """`PipelineResult.callback_payload()` plus `job.log_fields()`, as `worker.py` sends it."""
    body = OcrCallback.model_validate(
        {
            "tenant_id": "tenant-a",
            "correlation_id": "cid-0123456789abcdef",
            "run_id": "run-1",
            "job_id": "job-1",
            "caller_kind": "service",
            "payload": {
                "status": "succeeded",
                "error_code": None,
                "ir_object_ref": "ir/doc-1/v-1.json",
                "page_count": 3,
                "pages_native": 3,
                "pages_ocr": 0,
                "pages_failed": 0,
                "pages_needing_review": 0,
                "size_bytes": 1024,
                "duration_ms": 120,
                "stage_durations": {"load": 10, "layout": 40},
                "ir_version": "1",
                "source_hash": "sha256:" + "a" * 64,
                "pages_needing_review_list": [],
            },
        }
    )
    assert body.payload.ir_object_ref == "ir/doc-1/v-1.json"


def test_the_ocr_payload_refuses_a_malformed_source_hash() -> None:
    """A provenance hash that cannot identify bytes is a hard error, not a stored value."""
    with pytest.raises(ValidationError):
        OcrResult.model_validate({"status": "succeeded", "page_count": 1, "source_hash": "abc"})


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("succeeded", RunState.COMPLETED),
        ("failed", RunState.FAILED),
        ("cancelled", RunState.CANCELLED),
        ("awaiting_review", RunState.AWAITING_REVIEW),
        ("timed_out", RunState.FAILED),
        ("something-new", RunState.FAILED),
    ],
)
def test_an_unmapped_run_status_fails_closed(status: str, state: RunState) -> None:
    """A status nobody classified is a failure, never a success."""
    assert _run_state(status) is state


def test_an_unmapped_run_status_reports_a_failed_step() -> None:
    """The stream must not narrate an unknown outcome as a completion."""
    assert _run_event("something-new") is EventType.STEP_FAILED


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"status": "succeeded", "page_count": 2}, DocumentState.READY),
        (
            {"status": "succeeded", "page_count": 2, "pages_needing_review": 1},
            DocumentState.NEEDS_REVIEW,
        ),
        ({"status": "needs_review", "page_count": 2}, DocumentState.NEEDS_REVIEW),
        ({"status": "failed", "page_count": 0}, DocumentState.NEEDS_REVIEW),
        ({"status": "rejected", "page_count": 0}, DocumentState.REJECTED),
    ],
)
def test_only_a_clean_result_reaches_ready(
    payload: dict[str, object], expected: DocumentState
) -> None:
    """A flagged page keeps the document in front of a human."""
    assert _document_state(OcrResult.model_validate(payload)) is expected


def test_the_accepted_to_ready_chain_is_reachable_through_extracting() -> None:
    """The worker performs the `extracting` hop but only reports the end of it."""
    assert _reachable(DocumentState.ACCEPTED, DocumentState.READY)
    assert _reachable(DocumentState.ACCEPTED, DocumentState.NEEDS_REVIEW)


@pytest.mark.parametrize(
    "current", [DocumentState.QUARANTINED, DocumentState.ERASED, DocumentState.REJECTED]
)
def test_an_ocr_result_cannot_resurrect_a_closed_document(current: DocumentState) -> None:
    """A result that does not apply to the document's state is a conflict, not an overwrite."""
    assert not _reachable(current, DocumentState.READY)
