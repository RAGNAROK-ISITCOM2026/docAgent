"""The HTTP review payload reuses a strict, versioned schema."""

from __future__ import annotations

from conftest import SCHEMAS_DIR, load


def test_review_decision_has_only_the_human_decision_fields() -> None:
    schema = load(SCHEMAS_DIR / "review-decision.json")

    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"decision", "reason_key", "note"}
    assert schema["required"] == ["decision", "reason_key"]
    assert schema["properties"]["decision"]["enum"] == [
        "approve",
        "reject",
        "request_changes",
    ]
    assert schema["properties"]["reason_key"]["pattern"] == "^[a-z0-9.]+$"
    assert schema["properties"]["note"]["maxLength"] == 1000
    assert schema["properties"]["note"]["type"] == ["string", "null"]


def test_review_decision_does_not_accept_a_client_supplied_actor() -> None:
    schema = load(SCHEMAS_DIR / "review-decision.json")

    assert "reviewer_id" not in schema["properties"]
    assert "user_id" not in schema["properties"]
