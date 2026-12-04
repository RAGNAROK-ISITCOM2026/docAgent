"""JSON renderer: determinism, schema shape, inert passages and the byte bound."""

from __future__ import annotations

import json
from typing import Any

import pytest
from docagent_shared.report import SectionStatus

from export.errors import CitationResolutionError, ExportBudgetError
from export.model import ExportFormat, ExportLimits
from export.renderers.common import RenderedArtifact
from export.renderers.json_export import JSON_SCHEMA_ID, export_payload, render_json
from export.tests.factories import (
    ARABIC_TEXT,
    FRENCH_TEXT,
    INJECTION_TEXT,
    cited_section,
    document,
    prov,
    unsupported_section,
)


def _payload(artifact: RenderedArtifact) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(artifact.content.decode("utf-8"))
    return payload


def test_render_json_produces_utf8_json_bytes() -> None:
    artifact = render_json(document(cited_section("s1")))
    assert artifact.format is ExportFormat.JSON
    assert artifact.media_type == "application/json"
    assert artifact.content.endswith(b"\n")
    assert _payload(artifact)["schema_id"] == JSON_SCHEMA_ID


def test_rendering_is_byte_identical_across_runs() -> None:
    doc = document(cited_section("s1", text=FRENCH_TEXT), unsupported_section("s2"))
    assert render_json(doc).content == render_json(doc).content


def test_no_timestamp_is_embedded_in_the_artifact() -> None:
    payload = _payload(render_json(document(cited_section("s1"))))
    assert not any("_at" in key or "time" in key for key in payload)


def test_every_section_carries_its_status_and_unsupported_ones_are_disclosed() -> None:
    payload = _payload(render_json(document(cited_section("s1"), unsupported_section("s2"))))
    statuses = {s["section_id"]: s["status"] for s in payload["sections"]}
    assert statuses == {"s1": "supported", "s2": SectionStatus.UNSUPPORTED.value}
    assert payload["unsupported_section_ids"] == ["s2"]


def test_each_citation_resolves_to_document_version_hash_page_and_block() -> None:
    payload = _payload(render_json(document(cited_section("s1"))))
    citation = payload["sections"][0]["citations"][0]
    assert set(citation) == {
        "marker",
        "document_id",
        "version_id",
        "source_hash",
        "page_number",
        "block_id",
    }


def test_injection_payload_is_a_json_string_and_nothing_else() -> None:
    payload = _payload(render_json(document(cited_section("s1", text=INJECTION_TEXT))))
    body = " ".join(payload["sections"][0]["body_lines"])
    assert "<script>alert(1)</script>" in body
    assert isinstance(body, str)


def test_arabic_is_written_unescaped_and_round_trips() -> None:
    artifact = render_json(document(cited_section("s1", text=ARABIC_TEXT), locale="ar"))
    assert ARABIC_TEXT.encode("utf-8") in artifact.content
    assert _payload(artifact)["direction"] == "rtl"


def test_byte_bound_fails_the_export() -> None:
    doc = document(cited_section("s1", text=FRENCH_TEXT))
    with pytest.raises(ExportBudgetError) as excinfo:
        render_json(doc, limits=ExportLimits(max_bytes=64))
    assert excinfo.value.details["format"] == "json"


def test_content_hash_is_the_sha256_of_the_produced_bytes() -> None:
    import hashlib

    artifact = render_json(document(cited_section("s1")))
    assert artifact.content_hash == f"sha256:{hashlib.sha256(artifact.content).hexdigest()}"


def test_a_hand_built_uncited_section_is_refused_at_the_renderer_door() -> None:
    doc = document(cited_section("s1", provenances=(prov(),)))
    broken = doc.model_copy(
        update={"sections": (doc.sections[0].model_copy(update={"citations": ()}),)}
    )
    with pytest.raises(CitationResolutionError):
        render_json(broken)


def test_a_section_citation_absent_from_the_table_is_a_hard_error() -> None:
    doc = document(cited_section("s1"))
    broken = doc.model_copy(update={"citations": ()})
    with pytest.raises(CitationResolutionError) as excinfo:
        export_payload(broken)
    assert excinfo.value.code == "citation_unresolved"


def test_artifact_repr_never_prints_the_content() -> None:
    artifact = render_json(document(cited_section("s1", text=INJECTION_TEXT)))
    assert "alert(1)" not in repr(artifact)
    assert "byte_size" in repr(artifact)
