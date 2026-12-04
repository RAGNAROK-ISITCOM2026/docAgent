"""The bus guard derives from the queue contracts, and still refuses content at any depth."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from docagent_shared import Role
from factories import make_context

from app.core.broker import (
    NO_CONTENT_FIELDS,
    allowed_payload_keys,
    guard_payload,
    identity_block,
    queue_models,
)
from app.errors import InternalError
from app.jobs.messages import build_message
from app.jobs.routing import ROUTES, JobKind, route_for
from app.policy.quotas import DEFAULT_POLICY


def _envelope_path() -> Path:
    """Locate `_queue-envelope.json` without counting `..` segments.

    Counting parents is wrong twice over: it silently resolved to
    `docAgent/services/packages/contracts/...` when it was off by one, and the image layout is
    not the repo layout, so a count that is right here is wrong there. Resolving through the
    installed `docagent_contracts` package ties the lookup to the thing that actually ships —
    the package body is `packages/contracts/generated/python`, so the schemas sit two levels up.

    This file is read by the TEST only. `broker.NO_CONTENT_FIELDS` is a constant, so nothing
    reads a schema at publish time and there is no file-not-found waiting in production; this
    assertion exists so the constant cannot drift from the schema it mirrors.
    """
    import docagent_contracts

    # An editable install resolves through the package. A regular one does not carry the JSON
    # schemas: CI installs services/api after packages/contracts, and api's `tool.uv.sources`
    # path dependency reinstalls contracts non-editable. So also search upward from this file
    # for the checkout's `packages/contracts`, by name rather than by a counted `..`.
    installed = Path(docagent_contracts.__file__).resolve().parents[2]
    candidates = [installed / "queues" / "_queue-envelope.json"] + [
        ancestor / "packages" / "contracts" / "queues" / "_queue-envelope.json"
        for ancestor in Path(__file__).resolve().parents
    ]
    for envelope in candidates:
        if envelope.is_file():
            return envelope
    # Loud and specific: the anti-drift assertion silently passing is the one outcome worse
    # than it failing.
    raise AssertionError(
        f"queue envelope schema not found at {candidates[0]} or in any parent checkout; "
        "NO_CONTENT_FIELDS cannot be checked against the contract"
    )


ENVELOPE = _envelope_path()

REFERENCES: dict[JobKind, dict[str, Any]] = {
    JobKind.OCR: {
        "document_id": "doc-1",
        "version_id": "v-1",
        "object_ref": "tenant-a/doc-1/v-1",
    },
    JobKind.AGENT: {"plan_ref": "plan:run-1", "corpus_id": "corpus-main"},
    JobKind.EXPORT: {"result_ref": "run:run-1", "format": "pdf", "locale": "en"},
    JobKind.PRIVACY: {"request_id": "req-1", "scope": "document", "document_id": "doc-1"},
}


def _context() -> Any:
    return make_context(roles={Role.EDITOR})


def _message(kind: JobKind) -> dict[str, Any]:
    return build_message(
        _context(),
        kind=kind,
        job_id="job-1",
        run_id="run-1",
        attempt=1,
        policy=DEFAULT_POLICY,
        references=REFERENCES[kind],
    )


def _assert_clean(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert key.lower() not in NO_CONTENT_FIELDS, key
            _assert_clean(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_clean(item)


def test_the_forbidden_field_list_is_the_one_the_contract_declares() -> None:
    """The anti-drift assertion: the schema is the source of truth, the constant mirrors it."""
    envelope = json.loads(ENVELOPE.read_text(encoding="utf-8"))
    declared = {
        clause["required"][0] for clause in envelope["$defs"]["noContentFields"]["not"]["anyOf"]
    }
    assert NO_CONTENT_FIELDS == declared


def test_every_routing_key_in_the_routing_table_has_a_queue_contract() -> None:
    """A route the broker cannot validate is a route that must not be publishable."""
    models = queue_models()
    for kind, route in ROUTES.items():
        assert route.routing_key in models, kind


def test_the_allowlist_is_derived_from_the_contracts_not_hand_written() -> None:
    """`identity` is a declared key, and so is every field of the identity object itself."""
    keys = allowed_payload_keys()
    assert "identity" in keys
    assert {"tenant_id", "correlation_id", "job_id", "run_id", "acl_version"} <= keys
    # A key the old hand-written list invented and no contract declares.
    assert "object_key_ref" not in keys
    # One it got right, on privacy.erasure.
    assert "subject_ref" in keys


@pytest.mark.parametrize("kind", list(JobKind))
def test_a_built_message_passes_its_own_queue_contract(kind: JobKind) -> None:
    """The regression this file exists for: every queue used to refuse every message."""
    payload = guard_payload(_message(kind), routing_key=route_for(kind).routing_key)
    assert payload["identity"]["tenant_id"] == str(_context().tenant_id)
    assert payload["attempt"] == 1


@pytest.mark.parametrize("kind", list(JobKind))
def test_a_built_message_carries_no_forbidden_field(kind: JobKind) -> None:
    """Checked on the real message, not on a hand-written sample."""
    _assert_clean(_message(kind))


def test_the_old_flat_shape_is_refused() -> None:
    """The shape `create_job` used to publish: identity inlined, no required references."""
    flat = {
        "tenant_id": "tenant-a",
        "job_id": "job-1",
        "run_id": "run-1",
        "correlation_id": "cid-0123456789abcdef",
        "kind": "ocr",
        "attempt": 1,
    }
    with pytest.raises(InternalError) as caught:
        guard_payload(flat, routing_key="ocr.extract")
    assert caught.value.details["reason_code"] == "payload_not_a_reference"


def test_an_unknown_routing_key_is_refused() -> None:
    """A queue with no contract is a queue nothing may be published on."""
    with pytest.raises(InternalError) as caught:
        guard_payload({"identity": {}}, routing_key="something.new")
    assert caught.value.details["reason_code"] == "unknown_routing_key"


def test_a_content_field_nested_inside_identity_is_refused() -> None:
    """`identity` is a nested object on every queue, so the check cannot be top-level only."""
    message = _message(JobKind.OCR)
    message["identity"]["email"] = "someone@example.test"
    with pytest.raises(InternalError) as caught:
        guard_payload(message, routing_key="ocr.extract")
    assert caught.value.details["field"] == "email"


@pytest.mark.parametrize(
    "field", ["text", "content", "excerpt", "prompt", "response", "ocr_text", "filename"]
)
def test_a_content_field_is_refused_whatever_the_queue(field: str) -> None:
    """The no-content guarantee is about what a payload contains, not about its shape."""
    message = _message(JobKind.AGENT)
    message[field] = "the document said..."
    with pytest.raises(InternalError):
        guard_payload(message, routing_key="agent.run")


def test_a_content_field_two_levels_down_is_refused() -> None:
    """A `$ref`'d sub-object is exactly where one would arrive unnoticed."""
    message = _message(JobKind.EXPORT)
    message["settings"]["body"] = "rendered report text"
    with pytest.raises(InternalError):
        guard_payload(message, routing_key="export.render")


def test_the_identity_block_never_carries_both_principals() -> None:
    """`oneOf` in common/identity.json: a human caller or a machine caller, never both."""
    block = identity_block(_context(), job_id="job-1", run_id="run-1")
    assert ("user_id" in block) != ("service_id" in block)


def test_the_identity_block_omits_an_absent_run() -> None:
    """An OCR job has no run; the field is absent rather than null or empty."""
    assert "run_id" not in identity_block(_context(), job_id="job-1", run_id=None)


def test_a_missing_required_reference_names_the_field() -> None:
    """The caller's bug is reported as the caller's bug, with the field NAME only."""
    with pytest.raises(InternalError) as caught:
        build_message(
            _context(),
            kind=JobKind.OCR,
            job_id="job-1",
            run_id=None,
            attempt=1,
            policy=DEFAULT_POLICY,
            references={"document_id": "doc-1"},
        )
    assert caught.value.details["reason_code"] == "missing_reference"
    assert caught.value.details["field"] == "version_id"


def test_the_agent_message_carries_a_plan_reference_and_never_the_plan() -> None:
    """The subject question lives behind `plan_ref`, read over /internal/v1 under ACL."""
    message = _message(JobKind.AGENT)
    assert message["plan_ref"] == "plan:run-1"
    assert "subject" not in message and "question" not in message


def test_the_ocr_message_is_bounded_by_the_tenant_page_cap() -> None:
    """A worker refuses an over-cap file up front instead of discovering it mid-page."""
    assert _message(JobKind.OCR)["max_pages"] == DEFAULT_POLICY.max_pages


def test_an_oversized_payload_is_refused() -> None:
    """The bus carries references; a large message means something was inlined."""
    message = _message(JobKind.AGENT)
    message["document_ids"] = [f"doc-{index}" * 8 for index in range(100)]
    with pytest.raises(InternalError) as caught:
        guard_payload(message, routing_key="agent.run")
    assert caught.value.details["reason_code"] in {"payload_too_large", "payload_not_a_reference"}
