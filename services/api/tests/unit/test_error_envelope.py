"""The error envelope, and the proof that its codes are exactly the contract's.

`packages/contracts/schemas/common/error.json` is the source of truth: a code used in the code but
missing from the contract fails this test, which is the drift gate CI relies on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from docagent_shared import AuthorizationError, DocAgentError, TenantIsolationError

from app import errors

CONTRACT = Path(__file__).resolve().parents[4] / "packages/contracts/schemas/common/error.json"


def contract_codes() -> set[str]:
    schema = json.loads(CONTRACT.read_text())
    return set(schema["properties"]["code"]["enum"])


def api_error_codes() -> set[str]:
    # The abstract base is excluded: `docagent_error` is never returned to a client, every
    # concrete error overrides it, and the contract only enumerates the codes clients can see.
    return {
        value.code
        for value in vars(errors).values()
        if isinstance(value, type)
        and issubclass(value, DocAgentError)
        and value is not DocAgentError
    }


def test_every_code_used_by_the_api_exists_in_the_contract() -> None:
    assert api_error_codes() <= contract_codes()


def test_every_contract_code_has_an_http_mapping() -> None:
    for code in contract_codes():
        assert code in _all_mapped_codes(), code


def _all_mapped_codes() -> set[str]:
    mapped = set(errors._SHARED_STATUS)
    mapped |= api_error_codes()
    return mapped


def test_envelope_has_the_required_shape() -> None:
    envelope = errors.error_envelope(
        errors.NotFound("document not found"), correlation_id="cid-0123456789abcdef"
    )
    assert set(envelope) >= {"code", "message", "retryable", "correlation_id"}
    assert envelope["code"] == "not_found" and envelope["retryable"] is False


def test_policy_refusals_are_not_retryable() -> None:
    for error in (
        AuthorizationError("no"),
        TenantIsolationError("no"),
        errors.EndpointRefused("no"),
    ):
        assert errors.is_retryable(error) is False


def test_back_pressure_is_retryable_and_carries_retry_after() -> None:
    envelope = errors.error_envelope(
        errors.BackPressureActive("busy"),
        correlation_id="cid-0123456789abcdef",
        retry_after_seconds=30,
    )
    assert envelope["retryable"] is True and envelope["retry_after_seconds"] == 30


def test_an_unexpected_exception_becomes_internal_error_with_a_fixed_message() -> None:
    envelope = errors.error_envelope(
        RuntimeError("connection to postgres://user:pw@db failed"),
        correlation_id="cid-0123456789abcdef",
    )
    assert envelope == {
        "code": "internal_error",
        "message": "internal error",
        "retryable": False,
        "correlation_id": "cid-0123456789abcdef",
    }


def test_message_is_capped_at_the_contract_length() -> None:
    envelope = errors.error_envelope(
        errors.ValidationFailed("x" * 900), correlation_id="cid-0123456789abcdef"
    )
    assert len(envelope["message"]) == errors.MAX_MESSAGE_LENGTH


def test_details_hold_only_scalars() -> None:
    envelope = errors.error_envelope(
        errors.ValidationFailed("bad", field="corpus_id", nested={"a": 1}),
        correlation_id="cid-0123456789abcdef",
    )
    assert envelope["details"]["field"] == "corpus_id"
    assert envelope["details"]["nested"] == "dict"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (errors.NotFound("x"), 404),
        (errors.PayloadTooLarge("x"), 413),
        (errors.UnsupportedMediaType("x"), 415),
        (errors.QuotaExceeded("x"), 429),
        (errors.BackPressureActive("x"), 429),
        (errors.AntivirusUnavailable("x"), 503),
        (errors.ErasureIncomplete("x"), 409),
        (AuthorizationError("x"), 403),
        (TenantIsolationError("x"), 403),
        (RuntimeError("x"), 500),
    ],
)
def test_http_status_mapping(error: BaseException, status: int) -> None:
    assert errors.http_status_for(error) == status
