"""The ocr.jobs contract: references only, and errors that never echo a value."""

from __future__ import annotations

import json

import pytest

from conftest import CANARY, build_identity, build_job
from worker_ocr.errors import JobContractError
from worker_ocr.jobs import FORBIDDEN_FIELDS, OcrJob, OcrProfile


def payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "identity": build_identity(),
        "document_id": "doc-1",
        "version_id": "ver-1",
        "object_ref": "quarantine/tenant-a/doc-1/ver-1",
        "ocr_profile": "native-first",
        "attempt": 1,
    }
    return base | overrides


def test_a_reference_only_message_parses() -> None:
    job = OcrJob.from_payload(payload(languages=["fr", "ar"], max_pages=50))
    assert job.ocr_profile is OcrProfile.NATIVE_FIRST
    assert job.languages == ("fr", "ar")
    assert job.max_pages == 50


def test_round_trip_from_bytes() -> None:
    job = OcrJob.from_bytes(json.dumps(payload()).encode("utf-8"))
    assert job.document_id == "doc-1"


@pytest.mark.parametrize("field", sorted(FORBIDDEN_FIELDS))
def test_every_forbidden_content_field_is_refused(field: str) -> None:
    with pytest.raises(JobContractError) as caught:
        OcrJob.from_payload(payload(**{field: CANARY}))
    assert caught.value.details["forbidden_fields"] == [field]


def test_a_content_field_value_never_reaches_the_error() -> None:
    with pytest.raises(JobContractError) as caught:
        OcrJob.from_payload(payload(ocr_text=CANARY))
    rendered = str(caught.value) + json.dumps(caught.value.details)
    assert CANARY not in rendered


def test_a_content_field_inside_identity_is_refused() -> None:
    with pytest.raises(JobContractError) as caught:
        OcrJob.from_payload(payload(identity=build_identity(email=CANARY)))
    assert caught.value.details["location"] == "identity"


def test_an_unknown_field_is_refused_without_echoing_its_value() -> None:
    with pytest.raises(JobContractError) as caught:
        OcrJob.from_payload(payload(surprise=CANARY))
    assert CANARY not in json.dumps(caught.value.details)
    assert any("surprise" in entry for entry in caught.value.details["invalid_fields"])


def test_a_presigned_url_on_the_bus_is_refused() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(object_ref="https://storage.example/doc?sig=abc"))


def test_malformed_json_is_a_contract_error_not_a_crash() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_bytes(b"{not json")
    with pytest.raises(JobContractError):
        OcrJob.from_bytes(b"[1, 2, 3]")


def test_an_email_as_user_id_is_refused() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(identity=build_identity(user_id="a@b.test")))


def test_exactly_one_caller_identity_is_required() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(
            payload(identity=build_identity(service_id="svc-1"))
        )  # both user_id and service_id
    identity = build_identity()
    identity.pop("user_id")
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(identity=identity))


def test_a_short_correlation_id_is_refused() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(identity=build_identity(correlation_id="short")))


@pytest.mark.parametrize("languages", [["fra"], ["FR"], ["fr", "ar", "en", "de", "es"]])
def test_language_hints_follow_the_contract(languages: list[str]) -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(languages=languages))


@pytest.mark.parametrize("attempt", [0, -1])
def test_attempt_starts_at_one(attempt: int) -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(attempt=attempt))


def test_unknown_profile_is_refused() -> None:
    with pytest.raises(JobContractError):
        OcrJob.from_payload(payload(ocr_profile="whatever-is-fastest"))


def test_job_log_fields_are_identifiers_only() -> None:
    fields = build_job().log_fields()
    assert fields["caller_kind"] == "user"
    assert "user_id" not in fields
    assert "object_ref" not in fields
