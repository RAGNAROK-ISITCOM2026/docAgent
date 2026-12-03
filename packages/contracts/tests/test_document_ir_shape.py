"""Document IR: pages to blocks, citable coordinates, and RTL text left exactly as extracted."""

from __future__ import annotations

from conftest import SCHEMAS_DIR, load

IR = load(SCHEMAS_DIR / "document-ir.json")
BLOCK = IR["$defs"]["block"]
PAGE = IR["$defs"]["page"]


def test_pages_hold_blocks() -> None:
    assert IR["properties"]["pages"]["items"]["$ref"] == "#/$defs/page"
    assert PAGE["properties"]["blocks"]["items"]["$ref"] == "#/$defs/block"


def test_block_carries_page_block_bbox_confidence_language() -> None:
    required = set(BLOCK["required"])
    assert {"page_number", "block_id", "bbox", "confidence", "language"} <= required


def test_bbox_is_normalised() -> None:
    bbox = IR["$defs"]["bbox"]
    assert set(bbox["required"]) == {"x0", "y0", "x1", "y1"}
    for axis in bbox["required"]:
        assert bbox["properties"][axis]["maximum"] == 1, "coordinates are page fractions"


def test_rtl_is_safe_by_construction() -> None:
    # Direction is declared and order is a separate integer, so nothing in the contract asks a
    # producer to reorder the characters of an Arabic or Hebrew block.
    assert BLOCK["properties"]["text_direction"]["enum"] == ["ltr", "rtl", "auto"]
    assert "text_direction" in BLOCK["required"]
    assert BLOCK["properties"]["reading_order"]["type"] == "integer"
    assert "reorder" in IR["description"] or "reordered" in IR["description"]


def test_language_may_be_undetermined_but_never_absent() -> None:
    # Fail closed on metadata too: "und" is an honest answer, a missing field is not.
    assert "und" in IR["$defs"]["languageTag"]["pattern"]


def test_doubtful_ocr_is_flagged_not_hidden() -> None:
    assert "needs_review" in PAGE["required"]
    assert "needs_review" in IR["required"]
    assert PAGE["properties"]["ocr_confidence"]["type"] == ["number", "null"]


def test_unknown_sensitivity_cannot_be_public_by_omission() -> None:
    assert "sensitivity" in IR["required"]
    assert IR["properties"]["sensitivity"]["enum"][-1] == "sensitive"
