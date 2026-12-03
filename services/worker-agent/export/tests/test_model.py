"""The intermediate export model: the ACL gate, the citation invariant and every bound."""

from __future__ import annotations

import pytest
from docagent_shared.context import Role
from docagent_shared.errors import AuthorizationError
from docagent_shared.report import SectionStatus

from export.errors import (
    CitationResolutionError,
    ExportBudgetError,
    ExportForbiddenError,
)
from export.model import (
    ExportLimits,
    assert_export_allowed,
    build_export_document,
    is_rtl,
)
from export.tests.factories import (
    ARABIC_TEXT,
    INJECTION_TEXT,
    AllowAllAcl,
    FakeLogger,
    FrozenDocumentAcl,
    SilentAcl,
    cited_section,
    ctx,
    document,
    prov,
    report,
    unsupported_section,
)


def test_acl_is_checked_before_and_after_assembly() -> None:
    acl = AllowAllAcl()
    document(cited_section("s1"), acl=acl)
    # Two calls: the pre-check authorises, the post-check proves what was assembled is still ours.
    assert len(acl.calls) == 2


def test_a_frozen_document_refuses_export_entirely() -> None:
    sections = (
        cited_section("s1", provenances=(prov(doc="doc-1"),)),
        cited_section("s2", provenances=(prov(doc="doc-frozen"),)),
    )
    with pytest.raises(ExportForbiddenError) as excinfo:
        document(*sections, acl=FrozenDocumentAcl("doc-frozen"))
    assert excinfo.value.code == "export_forbidden"
    assert excinfo.value.details["frozen_count"] == 1


def test_an_unanswered_acl_question_is_a_refusal_not_an_allowance() -> None:
    with pytest.raises(ExportForbiddenError) as excinfo:
        document(cited_section("s1"), acl=SilentAcl())
    assert excinfo.value.details["unanswered_count"] == 1
    assert excinfo.value.details["denied_count"] == 0


def test_platform_admin_alone_cannot_export_tenant_content() -> None:
    with pytest.raises(AuthorizationError):
        build_export_document(
            report(cited_section("s1")),
            ctx=ctx(roles=frozenset({Role.PLATFORM_ADMIN})),
            acl=AllowAllAcl(),
            logger=FakeLogger(),
        )


def test_export_without_any_source_is_refused() -> None:
    with pytest.raises(ExportForbiddenError):
        document(unsupported_section("s1"))


def test_include_citations_false_is_refused_rather_than_honoured() -> None:
    with pytest.raises(CitationResolutionError):
        document(cited_section("s1"), include_citations=False)


def test_every_section_survives_and_keeps_its_status() -> None:
    doc = document(cited_section("s1"), unsupported_section("s2"))
    assert [s.section_id for s in doc.sections] == ["s1", "s2"]
    assert doc.sections[1].status is SectionStatus.UNSUPPORTED
    assert doc.unsupported_section_ids == ("s2",)


def test_global_citation_table_is_deduplicated_and_ordered() -> None:
    shared = prov(doc="doc-1", page=2, block="b-2")
    doc = document(
        cited_section("s1", provenances=(shared, prov(doc="doc-1", page=1, block="b-1"))),
        cited_section("s2", provenances=(shared,)),
    )
    assert [(c.marker, c.page, c.block_id) for c in doc.citations] == [(1, 1, "b-1"), (2, 2, "b-2")]


def test_section_markers_are_local_and_one_based() -> None:
    doc = document(
        cited_section("s1", provenances=(prov(page=3, block="b-3"), prov(page=9, block="b-9")))
    )
    assert [c.marker for c in doc.sections[0].citations] == [1, 2]
    assert "[1]" in doc.sections[0].body
    assert "[2]" in doc.sections[0].body


def test_citation_exposes_all_five_resolvable_fields() -> None:
    citation = document(cited_section("s1")).citations[0]
    assert citation.as_source() == {
        "document_id": "doc-1",
        "version_id": "ver-1",
        "source_hash": "hash-doc-1-ver-1-1-b-1",
        "page_number": 1,
        "block_id": "b-1",
    }


def test_an_injected_passage_stays_literal_in_the_model() -> None:
    doc = document(cited_section("s1", text=INJECTION_TEXT))
    body = doc.sections[0].body
    assert "<script>alert(1)</script>" in body
    assert "{{jinja}}" in body


def test_arabic_text_is_preserved_unchanged() -> None:
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="ar")
    assert ARABIC_TEXT in doc.sections[0].body
    assert doc.rtl is True


def test_locale_direction_detection() -> None:
    assert is_rtl("ar") and is_rtl("ar-TN") and is_rtl("AR")
    assert not is_rtl("fr") and not is_rtl("en-GB") and not is_rtl("")


def test_section_bound_fails_the_export_rather_than_dropping_a_section() -> None:
    sections = tuple(cited_section(f"s{index}") for index in range(4))
    with pytest.raises(ExportBudgetError) as excinfo:
        document(*sections, limits=ExportLimits(max_sections=3))
    assert excinfo.value.details["max_sections"] == 3
    assert excinfo.value.code == "export_budget_exceeded"


def test_body_char_bound_fails_explicitly() -> None:
    with pytest.raises(ExportBudgetError) as excinfo:
        document(cited_section("s1", text="x" * 500), limits=ExportLimits(max_body_chars=50))
    assert excinfo.value.details["max_body_chars"] == 50


def test_citation_bound_fails_explicitly() -> None:
    many = tuple(prov(page=index, block=f"b-{index}") for index in range(1, 6))
    with pytest.raises(ExportBudgetError) as excinfo:
        document(cited_section("s1", provenances=many), limits=ExportLimits(max_citations=2))
    assert excinfo.value.details["max_citations"] == 2


def test_build_logs_identifiers_and_counts_only() -> None:
    logger = FakeLogger()
    build_export_document(
        report(cited_section("s1", text=INJECTION_TEXT)),
        ctx=ctx(),
        acl=AllowAllAcl(),
        logger=logger,
    )
    assert "export.document.built" in logger.events()
    blob = " ".join(logger.strings())
    for secret in ("alert(1)", "jinja", "user-1", "«"):
        assert secret not in blob


def test_assert_export_allowed_refuses_an_empty_source_list() -> None:
    with pytest.raises(ExportForbiddenError):
        assert_export_allowed((), ctx=ctx(), acl=AllowAllAcl(), stage="pre")
