"""A claim, a finding, a chunk or an export without provenance must be invalid by schema."""

from __future__ import annotations

import pytest
from conftest import SCHEMAS_DIR, load

PROVENANCE_FIELDS = {"document_id", "version_id", "source_hash", "page_number", "block_id"}

# (file, property holding the citations, minimum entries)
CITED = [
    ("claim.json", "citations", 1),
    ("finding.json", "evidence", 1),
    ("export-manifest.json", "sources", 1),
]


def test_provenance_requires_all_five_coordinates() -> None:
    document = load(SCHEMAS_DIR / "common" / "provenance.json")
    assert set(document["required"]) == PROVENANCE_FIELDS
    assert document["additionalProperties"] is False


@pytest.mark.parametrize("name,field,minimum", CITED, ids=[c[0] for c in CITED])
def test_citations_are_required_and_non_empty(name: str, field: str, minimum: int) -> None:
    document = load(SCHEMAS_DIR / name)
    assert field in document["required"], f"{name}: {field} must be required"
    array = document["properties"][field]
    assert array["minItems"] >= minimum, f"{name}: {field} may not be empty"
    assert array["items"]["$ref"].endswith("provenance.json"), (
        f"{name}: {field} must cite provenance.json, not a local shape"
    )


def test_every_chunk_carries_provenance() -> None:
    chunk = load(SCHEMAS_DIR / "evidence-pack.json")["$defs"]["chunk"]
    assert "provenance" in chunk["required"]
    assert chunk["properties"]["provenance"]["$ref"].endswith("provenance.json")


def test_document_ir_blocks_are_citable() -> None:
    # The root holds document_id/version_id/source_hash once; the block supplies the rest, so
    # a citation is composable and two blocks cannot disagree about which version they are in.
    ir = load(SCHEMAS_DIR / "document-ir.json")
    assert {"document_id", "version_id", "source_hash"} <= set(ir["required"])
    block = ir["$defs"]["block"]
    assert {"block_id", "page_number", "bbox", "confidence"} <= set(block["required"])


def test_editor_cannot_ship_prose_without_a_citation() -> None:
    rules = load(SCHEMAS_DIR / "agents" / "editor.out.json")["allOf"]
    supported = next(
        rule
        for rule in rules
        if rule["if"]["properties"]["status"].get("enum") == ["supported", "partial"]
    )
    assert supported["then"]["properties"]["citations"]["minItems"] == 1
    assert "body" in supported["then"]["required"]
