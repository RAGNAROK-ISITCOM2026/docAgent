"""No queue message and no AG-UI event may carry document content or personal data.

This is the leak test for the two channels that fan out widest: RabbitMQ, whose messages sit
in a broker and in dead-letter queues, and the event stream, whose transcript a browser keeps.
A field named `text` on either one is a GDPR incident, not a style problem, so the check is
structural and recursive rather than a review habit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import (
    CONTENT_FREE_FILES,
    FORBIDDEN_CONTENT_FIELDS,
    QUEUES_DIR,
    SCHEMAS_DIR,
    load,
    property_names,
    walk,
)

ENVELOPE = QUEUES_DIR / "_queue-envelope.json"
AGUI = SCHEMAS_DIR / "agui-event.json"


@pytest.mark.parametrize("path", CONTENT_FREE_FILES, ids=lambda p: p.name)
def test_no_content_field_is_declared(path: Path) -> None:
    offenders = sorted(
        {name for _pointer, name in property_names(load(path))} & FORBIDDEN_CONTENT_FIELDS
    )
    assert not offenders, f"{path.name} declares content field(s): {offenders}"


@pytest.mark.parametrize("path", CONTENT_FREE_FILES, ids=lambda p: p.name)
def test_no_open_object_could_smuggle_one(path: Path) -> None:
    # additionalProperties absent or true is how an undeclared `text` gets through anyway.
    for pointer, node in walk(load(path)):
        if not isinstance(node, dict) or "properties" not in node:
            continue
        if any(part in pointer.split("/") for part in ("if", "then", "else", "not")):
            continue
        assert node.get("additionalProperties") is False, (
            f"{path.name}{pointer} is not closed; an injected field would be accepted"
        )


def test_envelope_guard_covers_every_forbidden_name() -> None:
    guard = load(ENVELOPE)["$defs"]["noContentFields"]["not"]["anyOf"]
    guarded = {entry["required"][0] for entry in guard}
    missing = sorted(FORBIDDEN_CONTENT_FIELDS - guarded)
    assert not missing, f"the shared guard does not forbid: {missing}"


@pytest.mark.parametrize(
    "path",
    [p for p in CONTENT_FREE_FILES if p != ENVELOPE],
    ids=lambda p: p.name,
)
def test_each_channel_references_the_shared_guard(path: Path) -> None:
    # One definition for both channels: a name added to the queue guard must protect the
    # event stream too, which only holds if both actually reference it.
    refs = [
        node["$ref"]
        for _pointer, node in walk(load(path))
        if isinstance(node, dict) and isinstance(node.get("$ref"), str)
    ]
    assert any(ref.endswith("_queue-envelope.json#/$defs/noContentFields") for ref in refs), (
        f"{path.name} does not apply noContentFields"
    )


def test_agui_event_has_no_free_text_field() -> None:
    # Identifiers and progress only: nothing on the stream is wide enough to hold a sentence.
    for pointer, node in walk(load(AGUI)):
        if not (pointer.endswith("/properties") and isinstance(node, dict)):
            continue
        for name, schema in node.items():
            if not isinstance(schema, dict) or schema.get("type") != "string":
                continue
            bounded = (
                "enum" in schema
                or "format" in schema
                or "pattern" in schema
                or schema.get("maxLength", 10**9) <= 128
            )
            assert bounded, f"agui-event {name} is an unbounded string"


def test_structurer_input_cannot_see_passages() -> None:
    # Retrieved content is untrusted data; a passage reaching outline selection could steer
    # the whole report, so the Structurer gets statistics and never the pack.
    document = load(SCHEMAS_DIR / "agents" / "structurer.in.json")
    names = {name for _pointer, name in property_names(document)}
    assert not (names & FORBIDDEN_CONTENT_FIELDS)
    assert "evidence_pack" not in names and "chunks" not in names
