"""The log allowlist is the mechanical guarantee behind "nothing personal reaches a log line".

These assertions are deliberately blunt: for every forbidden field name, and for a realistic set of
personal-data payloads, the emitted record must contain neither the field nor the value.
"""

from __future__ import annotations

import json

import pytest
from factories import make_context

from app.core.context import bind_context, reset_context
from app.core.logging import (
    FORBIDDEN_FIELD_NAMES,
    LOG_FIELD_ALLOWLIST,
    filter_fields,
    is_allowed,
    log_line,
    redact_text,
)

# Obvious synthetic markers; no real personal data in the fixtures.
PAYLOADS = {
    "content": "Patient Dupont was diagnosed on 3 March.",
    "excerpt": "...salaire brut annuel 48000 EUR...",
    "prompt": "You are an auditor. Document says: CONFIDENTIAL-MARKER",
    "completion": "The contract names Jane Doe as beneficiary.",
    "question": "What is Mr Martin's IBAN?",
    "filename": "contrat-dupont-2026.pdf",
    "email": "jane.doe@example.com",
    "cookie": "session=abc123; Path=/",
    "api_key": "sk-live-0123456789abcdefghij",
    "object_key": "tenant-a/quarantine/upload-1",
    "note": "reviewer said the salary looks wrong",
    "headers": "Authorization: Bearer eyJhbGciOi",
}


def test_allowlist_and_forbidden_names_do_not_overlap() -> None:
    # A careless addition to the allowlist fails the build here.
    assert not (LOG_FIELD_ALLOWLIST & FORBIDDEN_FIELD_NAMES)


@pytest.mark.parametrize("name", sorted(FORBIDDEN_FIELD_NAMES))
def test_no_forbidden_field_is_allowed(name: str) -> None:
    assert not is_allowed(name)


@pytest.mark.parametrize(("name", "value"), sorted(PAYLOADS.items()))
def test_no_content_field_can_be_emitted(name: str, value: str) -> None:
    record = log_line("test.event", "INFO", **{name: value})
    serialised = json.dumps(record)
    assert name not in record
    assert value not in serialised
    assert record["dropped_count"] == 1


def test_dropped_field_names_are_not_recorded_either() -> None:
    record = log_line("test.event", "INFO", filename="contrat-dupont-2026.pdf")
    assert "contrat" not in json.dumps(record)
    assert record["dropped_count"] == 1


def test_allowlisted_identifier_survives() -> None:
    record = log_line("test.event", "INFO", document_id="doc-1", page_count=3)
    assert record["document_id"] == "doc-1" and record["page_count"] == 3


def test_nested_structures_are_dropped_even_under_an_allowed_name() -> None:
    # A dict under an allowed name could nest anything, including an ORM row's repr.
    kept, dropped = filter_fields({"state": {"text": "secret"}})
    assert kept == {} and dropped == 1


def test_long_allowed_values_are_truncated() -> None:
    record = log_line("test.event", "INFO", reason_code="x" * 500)
    assert len(record["reason_code"]) == 128


def test_context_fields_are_attached_without_the_user_identifier() -> None:
    token = bind_context(make_context())
    try:
        record = log_line("test.event")
    finally:
        reset_context(token)
    assert record["tenant_id"] == "tenant-a"
    assert record["correlation_id"] == "cid-0123456789abcdef"
    assert "user_id" not in record  # `RequestContext.log_fields` reports a role count instead


def test_every_record_carries_a_correlation_id() -> None:
    assert log_line("test.event")["correlation_id"] == "unbound"


@pytest.mark.parametrize(
    "value",
    [
        "contact jane.doe@example.com now",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9",
        "api_key=sk-live-0123456789abcdef",
        "postgres://user:password@db:5432/docagent",
        "see contrat-dupont-2026.pdf",
        "ssn 123-45-6789",
    ],
)
def test_redaction_scrubs_personal_shapes_in_allowed_values(value: str) -> None:
    assert "[redacted]" in redact_text(value)


def test_redaction_runs_after_the_allowlist() -> None:
    record = log_line("test.event", "INFO", reason_code="denied for jane.doe@example.com")
    assert "jane.doe" not in json.dumps(record)
