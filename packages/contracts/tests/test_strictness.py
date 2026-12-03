"""Every object the server validates is closed, so an injected field cannot smuggle an
instruction, a tool request or a permission past the schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import CONTRACTS_DIR, json_files, load, walk

COMBINATOR_KEYWORDS = ("if", "then", "else", "not", "anyOf", "oneOf", "allOf")
ALL = json_files()


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_objects_with_properties_are_closed(path: Path) -> None:
    relative = path.relative_to(CONTRACTS_DIR).as_posix()
    for pointer, node in walk(load(path)):
        if not isinstance(node, dict) or "properties" not in node:
            continue
        parts = pointer.split("/")
        # A conditional subschema declares constraints, not a shape: closing it there would
        # reject every property the base schema legitimately declares.
        if any(keyword in parts for keyword in COMBINATOR_KEYWORDS):
            continue
        assert node.get("additionalProperties") is False, f"{relative}{pointer} is open"


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_no_wildcard_additional_properties_except_error_details(path: Path) -> None:
    # error.json#/properties/details is the one map: identifiers, counts and field NAMES.
    for pointer, node in walk(load(path)):
        if not isinstance(node, dict):
            continue
        extra = node.get("additionalProperties")
        if extra in (None, False):
            continue
        assert path.name == "error.json" and pointer.endswith("/details"), (
            f"{path.name}{pointer} accepts arbitrary properties"
        )


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_strings_are_bounded(path: Path) -> None:
    # An unbounded string is an unbounded request body on a 8 GB host.
    for pointer, node in walk(load(path)):
        if not isinstance(node, dict) or node.get("type") != "string":
            continue
        if "enum" in node or "const" in node or "format" in node:
            continue
        assert "maxLength" in node or "pattern" in node, f"{path.name}{pointer} is unbounded"


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_arrays_are_bounded(path: Path) -> None:
    for pointer, node in walk(load(path)):
        if not isinstance(node, dict) or node.get("type") != "array":
            continue
        assert "maxItems" in node, f"{path.name}{pointer} has no maxItems"
