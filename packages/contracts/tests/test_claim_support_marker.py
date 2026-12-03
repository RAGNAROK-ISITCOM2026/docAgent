"""An inferred claim is never presented as an extracted one."""

from __future__ import annotations

from typing import Any

from conftest import SCHEMAS_DIR, load

CLAIM = load(SCHEMAS_DIR / "claim.json")


def _rule(value: str) -> dict[str, Any]:
    for rule in CLAIM["allOf"]:
        condition = rule["if"]["properties"]["support"]
        if condition.get("const") == value:
            then = rule["then"]
            assert isinstance(then, dict), f"support={value}: `then` must be an object"
            return then
    raise AssertionError(f"no rule for support={value}")


def test_support_is_a_required_three_way_marker() -> None:
    assert CLAIM["properties"]["support"]["enum"] == ["extracted", "inferred", "missing"]
    assert "support" in CLAIM["required"]


def test_extracted_cannot_carry_an_inference() -> None:
    forbidden = {entry["required"][0] for entry in _rule("extracted")["not"]["anyOf"]}
    assert {"inference_basis", "premise_claim_ids"} <= forbidden


def test_inferred_must_name_its_basis() -> None:
    assert "inference_basis" in _rule("inferred")["required"]


def test_missing_asserts_nothing() -> None:
    then = _rule("missing")
    assert "missing_reason" in then["required"]
    forbidden = {entry["required"][0] for entry in then["not"]["anyOf"]}
    assert {"value", "statement"} <= forbidden


def test_verification_cannot_rewrite_support() -> None:
    # The Verifier may demote a claim; promoting an inference to an extraction is not
    # expressible, because its output has no `support` field at all.
    verdict = load(SCHEMAS_DIR / "agents" / "verifier.out.json")["$defs"]["claimVerdict"]
    assert "support" not in verdict["properties"]
    forbidden = {
        entry["required"][0] for rule in verdict["allOf"] for entry in rule["not"]["anyOf"]
    }
    assert "support" in forbidden


def test_every_claim_needs_identity_of_origin() -> None:
    assert {"claim_id", "field_key", "citations", "confidence", "produced_by"} <= set(
        CLAIM["required"]
    )
