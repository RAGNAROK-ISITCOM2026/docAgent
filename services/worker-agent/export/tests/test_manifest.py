"""The export manifest: the audit record, its gates, its determinism and its log hygiene."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from docagent_shared.report import RenderedSection

from export.errors import CitationResolutionError, ExportError
from export.manifest import (
    MANIFEST_VERSION,
    ExportManifest,
    artifact_key,
    build_manifest,
    manifest_bytes,
)
from export.model import ExportFormat
from export.renderers.csv_export import render_csv
from export.renderers.json_export import render_json
from export.tests.factories import (
    INJECTION_TEXT,
    NOW,
    FakeLogger,
    FixedClock,
    cited_section,
    ctx,
    document,
    prov,
    review,
    unsupported_section,
    validation,
)

_MISSING = object()


def _build(*sections: RenderedSection, **overrides: Any) -> ExportManifest:
    doc = overrides.pop("doc", None) or document(*sections)
    # Sentinel, not `or`: an explicitly empty artifact list is the point of one test.
    artifacts = overrides.pop("artifacts", _MISSING)
    if artifacts is _MISSING:
        artifacts = [render_json(doc)]
    kwargs: dict[str, Any] = {
        "ctx": ctx(),
        "clock": FixedClock(),
        "logger": FakeLogger(),
        "export_id": "exp-0001",
        "contract_version": "1.4.0",
        "validation": validation(),
        "review": review(),
    }
    kwargs.update(overrides)
    return build_manifest(doc, artifacts, **kwargs)


def test_manifest_records_what_was_exported() -> None:
    manifest = _build(cited_section("s1"))
    assert manifest.manifest_version == MANIFEST_VERSION
    assert manifest.format is ExportFormat.JSON
    assert manifest.artifacts[0].media_type == "application/json"
    assert manifest.section_count == 1
    assert manifest.citation_count == 1


def test_manifest_records_the_source_versions_and_their_hashes() -> None:
    manifest = _build(
        cited_section("s1", provenances=(prov(doc="doc-1", ver="ver-1"),)),
        cited_section("s2", provenances=(prov(doc="doc-2", ver="ver-9", block="b-2"),)),
    )
    assert [s["document_id"] for s in manifest.sources] == ["doc-1", "doc-2"]
    assert all(s["source_hash"] for s in manifest.sources)


def test_manifest_records_every_citation_with_page_and_block() -> None:
    manifest = _build(cited_section("s1", provenances=(prov(page=5, block="b-5"),)))
    assert manifest.citations == (
        {
            "marker": 1,
            "document_id": "doc-1",
            "version_id": "ver-1",
            "source_hash": "hash-doc-1-ver-1-5-b-5",
            "page_number": 5,
            "block_id": "b-5",
        },
    )


def test_manifest_records_the_structure_and_template_ids() -> None:
    doc = document(cited_section("s1"))
    manifest = _build(doc=doc)
    assert manifest.structure_id == doc.structure_id
    assert manifest.template_id == "tpl-summarize-general"


def test_manifest_records_the_requesting_identity_and_its_roles() -> None:
    manifest = _build(cited_section("s1"))
    assert manifest.requested_by_id == "user-1"
    assert manifest.requested_by_roles == ("reader",)
    assert manifest.correlation_id == "corr-0001"


def test_manifest_records_the_export_timestamp_from_the_clock() -> None:
    assert _build(cited_section("s1")).exported_at == NOW


def test_artifact_hash_matches_the_produced_bytes() -> None:
    doc = document(cited_section("s1"))
    artifact = render_json(doc)
    manifest = _build(doc=doc, artifacts=[artifact])
    expected = hashlib.sha256(artifact.content).hexdigest()
    assert manifest.artifacts[0].content_hash == f"sha256:{expected}"
    assert manifest.artifacts[0].byte_size == len(artifact.content)


def test_several_artifacts_are_each_recorded_with_their_own_key() -> None:
    doc = document(cited_section("s1"))
    manifest = _build(doc=doc, artifacts=[render_json(doc), render_csv(doc)])
    paths = [a.path for a in manifest.artifacts]
    assert paths[0].endswith("/export.json") and paths[1].endswith("/export.csv")
    assert len(set(paths)) == 2


def test_object_keys_are_immutable_and_versioned() -> None:
    keys = {
        version: artifact_key(
            tenant_id="tenant-a",
            run_id="run-1",
            export_id="exp-1",
            export_version=version,
            name="export.json",
        )
        for version in (1, 2)
    }
    first, second = keys[1], keys[2]
    assert first == "exports/tenant-a/run-1/exp-1/v1/export.json"
    assert first != second


def test_a_zero_export_version_is_refused() -> None:
    with pytest.raises(ExportError):
        artifact_key(tenant_id="t", run_id="r", export_id="e", export_version=0, name="export.json")


def test_manifest_id_is_deterministic_for_the_same_bytes() -> None:
    doc = document(cited_section("s1"))
    assert _build(doc=doc).manifest_id == _build(doc=doc).manifest_id


def test_a_repeat_export_version_gets_its_own_manifest_id() -> None:
    doc = document(cited_section("s1"))
    assert _build(doc=doc).manifest_id != _build(doc=doc, export_version=2).manifest_id


def test_unsupported_sections_are_disclosed_in_the_manifest() -> None:
    manifest = _build(cited_section("s1"), unsupported_section("s2"))
    assert manifest.unsupported_section_ids == ("s2",)


def test_a_failed_validation_produces_no_manifest() -> None:
    with pytest.raises(ExportError) as excinfo:
        _build(cited_section("s1"), validation=validation(valid=False, error_count=3))
    assert excinfo.value.details["error_count"] == 3


def test_a_missing_approval_produces_no_manifest() -> None:
    with pytest.raises(ExportError) as excinfo:
        _build(cited_section("s1"), review=review(decision="request_changes"))
    assert excinfo.value.details["decision"] == "request_changes"


def test_a_manifest_without_an_artifact_is_refused() -> None:
    with pytest.raises(ExportError):
        _build(cited_section("s1"), artifacts=[])


def test_a_document_whose_citations_were_stripped_is_refused() -> None:
    doc = document(cited_section("s1"))
    with pytest.raises(CitationResolutionError):
        _build(doc=doc.model_copy(update={"citations": ()}))


def test_manifest_carries_no_url_and_no_token() -> None:
    manifest = _build(cited_section("s1"))
    blob = manifest_bytes(manifest).decode("utf-8")
    assert "http://" not in blob
    assert "https://docagent.local" in blob  # schema ids only
    for forbidden in ("token", "signature", "presigned", "Bearer"):
        assert forbidden not in blob


def test_manifest_bytes_are_canonical_and_deterministic() -> None:
    manifest = _build(cited_section("s1"))
    payload = manifest_bytes(manifest)
    assert payload == manifest_bytes(manifest)
    assert payload.endswith(b"\n")
    assert list(json.loads(payload)) == sorted(json.loads(payload))


def test_manifest_log_fields_carry_identifiers_and_counts_only() -> None:
    logger = FakeLogger()
    doc = document(cited_section("s1", text=INJECTION_TEXT))
    build_manifest(
        doc,
        [render_json(doc)],
        ctx=ctx(),
        clock=FixedClock(),
        logger=logger,
        export_id="exp-0001",
        contract_version="1.4.0",
        validation=validation(),
        review=review(),
    )
    assert "export.manifest.built" in logger.events()
    blob = " ".join(logger.strings())
    for secret in ("alert(1)", "jinja", "user-1", "reviewer-7", "«"):
        assert secret not in blob


def test_manifest_repr_never_prints_the_requesting_identity() -> None:
    assert "user-1" not in repr(_build(cited_section("s1")))
