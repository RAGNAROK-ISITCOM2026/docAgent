from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import make_provenance, make_spec
from pydantic import ValidationError

from docagent_shared import (
    FieldInvariantError,
    RenderedSection,
    Report,
    ReportStructure,
    RunId,
    SectionKind,
    SectionSpec,
    SectionStatus,
    SubjectDomain,
    SubjectIntent,
    compute_structure_id,
)


def _structure(*specs: SectionSpec, adapted: tuple[str, ...] = ()) -> ReportStructure:
    sections = specs or (make_spec(),)
    return ReportStructure(
        structure_id=compute_structure_id(
            "tpl-audit-legal", [spec.section_id for spec in sections], adapted
        ),
        template_id="tpl-audit-legal",
        sections=sections,
        intent=SubjectIntent.AUDIT,
        domain=SubjectDomain.LEGAL,
        rationale_key="report.rationale.audit_legal",
        adapted=adapted,
    )


def _rendered(
    spec: SectionSpec, status: SectionStatus = SectionStatus.SUPPORTED
) -> RenderedSection:
    citations = () if status is SectionStatus.UNSUPPORTED else (make_provenance(),)
    body = "" if status is SectionStatus.UNSUPPORTED else "Clause 4 engage Madame Benali."
    return RenderedSection(spec=spec, body=body, citations=citations, status=status)


# --- SectionKind / SectionStatus ---------------------------------------------


def test_enum_values_match_the_contract() -> None:
    assert {member.value for member in SectionKind} == {
        "executive_summary",
        "context",
        "findings",
        "comparison",
        "timeline",
        "risks",
        "obligations",
        "figures",
        "procedure",
        "recommendations",
        "open_questions",
        "sources",
        "appendix",
    }
    assert {member.value for member in SectionStatus} == {"supported", "partial", "unsupported"}


# --- SectionSpec --------------------------------------------------------------


@pytest.mark.parametrize("field", ["section_id", "title_key"])
def test_spec_identifiers_must_not_be_blank(field: str) -> None:
    with pytest.raises(ValidationError):
        make_spec(**{field: "  "})


def test_spec_min_evidence_cannot_be_negative() -> None:
    with pytest.raises(ValidationError):
        make_spec(min_evidence=-1)


@pytest.mark.parametrize("max_tokens", [0, -1])
def test_spec_max_tokens_must_be_positive(max_tokens: int) -> None:
    with pytest.raises(ValidationError):
        make_spec(max_tokens=max_tokens)


def test_spec_evidence_query_optional_but_not_blank() -> None:
    assert make_spec(evidence_query=None).evidence_query is None
    with pytest.raises(FieldInvariantError):
        make_spec(evidence_query="   ")


def test_spec_repr_hides_the_evidence_query() -> None:
    spec = make_spec(evidence_query="responsabilite de Madame Benali")
    assert "Benali" not in repr(spec)
    assert "Benali" not in str(spec)


def test_spec_frozen() -> None:
    spec = make_spec()
    with pytest.raises(ValidationError):
        spec.required = False


# --- compute_structure_id -----------------------------------------------------


def test_structure_id_is_stable_across_calls() -> None:
    assert compute_structure_id("tpl", ["a", "b"], ["x"]) == compute_structure_id(
        "tpl", ["a", "b"], ["x"]
    )


def test_structure_id_changes_with_every_input() -> None:
    base = compute_structure_id("tpl", ["a", "b"], ["x"])
    assert base != compute_structure_id("tpl2", ["a", "b"], ["x"])
    assert base != compute_structure_id("tpl", ["a", "c"], ["x"])
    assert base != compute_structure_id("tpl", ["b", "a"], ["x"])
    assert base != compute_structure_id("tpl", ["a", "b"], [])


def test_structure_id_cannot_be_confused_by_shifting_fields() -> None:
    # Separator-based hashing: section ids must not be readable as adaptations.
    assert compute_structure_id("tpl", ["a"], ["b"]) != compute_structure_id("tpl", ["a", "b"], [])


# --- ReportStructure ----------------------------------------------------------


def test_structure_happy_path() -> None:
    structure = _structure(make_spec("sec-1"), make_spec("sec-2"))
    assert structure.section_ids == ("sec-1", "sec-2")
    assert structure.section("sec-2") is not None
    assert structure.section("nope") is None


def test_structure_needs_at_least_one_section() -> None:
    with pytest.raises(ValidationError):
        ReportStructure(
            structure_id="s",
            template_id="t",
            sections=(),
            intent=SubjectIntent.AUDIT,
            domain=SubjectDomain.LEGAL,
            rationale_key="r",
        )


def test_duplicate_section_ids_rejected() -> None:
    with pytest.raises(ValidationError):
        _structure(make_spec("sec-1"), make_spec("sec-1"))


@pytest.mark.parametrize("field", ["structure_id", "template_id", "rationale_key"])
def test_structure_identifiers_must_not_be_blank(field: str) -> None:
    fields: dict[str, object] = {
        "structure_id": "s",
        "template_id": "t",
        "sections": (make_spec(),),
        "intent": SubjectIntent.AUDIT,
        "domain": SubjectDomain.LEGAL,
        "rationale_key": "r",
    }
    fields[field] = " "
    with pytest.raises(ValidationError):
        ReportStructure(**fields)  # type: ignore[arg-type]


def test_adapted_ids_must_be_unique_and_non_blank() -> None:
    with pytest.raises(ValidationError):
        _structure(adapted=("low_confidence_baseline", "low_confidence_baseline"))
    with pytest.raises(ValidationError):
        _structure(adapted=("",))


def test_structure_log_fields_are_keys_and_counts() -> None:
    fields = _structure(adapted=("drop_figures",)).log_fields()
    assert fields["section_count"] == 1
    assert fields["adapted"] == ["drop_figures"]


def test_structure_order_is_preserved() -> None:
    structure = _structure(make_spec("c"), make_spec("a"), make_spec("b"))
    assert structure.section_ids == ("c", "a", "b")


# --- RenderedSection ----------------------------------------------------------


def test_supported_section_needs_a_citation() -> None:
    with pytest.raises(FieldInvariantError):
        RenderedSection(spec=make_spec(), body="text", citations=(), status=SectionStatus.SUPPORTED)


def test_partial_section_needs_a_citation() -> None:
    with pytest.raises(FieldInvariantError):
        RenderedSection(spec=make_spec(), body="text", citations=(), status=SectionStatus.PARTIAL)


def test_supported_section_needs_a_body() -> None:
    with pytest.raises(FieldInvariantError):
        RenderedSection(
            spec=make_spec(),
            body="   ",
            citations=(make_provenance(),),
            status=SectionStatus.SUPPORTED,
        )


def test_unsupported_section_may_be_empty() -> None:
    section = _rendered(make_spec(), SectionStatus.UNSUPPORTED)
    assert section.citations == ()
    assert section.status is SectionStatus.UNSUPPORTED


def test_rendered_section_repr_hides_the_body() -> None:
    section = _rendered(make_spec())
    for rendered in (repr(section), str(section), f"{section}"):
        assert "Benali" not in rendered
    assert "body_chars=" in repr(section)


def test_rendered_section_log_fields_hold_no_body() -> None:
    fields = _rendered(make_spec()).log_fields()
    assert "body" not in fields
    assert fields["citation_count"] == 1


# --- Report -------------------------------------------------------------------


def test_report_happy_path() -> None:
    spec_a, spec_b = make_spec("sec-1"), make_spec("sec-2")
    structure = _structure(spec_a, spec_b)
    report = Report(
        structure=structure,
        sections=(_rendered(spec_a), _rendered(spec_b, SectionStatus.UNSUPPORTED)),
        generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        run_id=RunId("run-1"),
    )
    assert report.unsupported_section_ids == ("sec-2",)
    assert report.log_fields()["citation_count"] == 1


def test_report_rejects_a_section_outside_the_structure() -> None:
    structure = _structure(make_spec("sec-1"))
    with pytest.raises(FieldInvariantError):
        Report(
            structure=structure,
            sections=(_rendered(make_spec("ghost")),),
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
            run_id=RunId("run-1"),
        )


def test_report_rejects_a_duplicate_section() -> None:
    spec = make_spec("sec-1")
    with pytest.raises(FieldInvariantError):
        Report(
            structure=_structure(spec),
            sections=(_rendered(spec), _rendered(spec)),
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
            run_id=RunId("run-1"),
        )


def test_report_rejects_reordered_sections() -> None:
    spec_a, spec_b = make_spec("sec-1"), make_spec("sec-2")
    with pytest.raises(FieldInvariantError):
        Report(
            structure=_structure(spec_a, spec_b),
            sections=(_rendered(spec_b), _rendered(spec_a)),
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
            run_id=RunId("run-1"),
        )


def test_report_accepts_a_subset_in_order() -> None:
    spec_a, spec_b, spec_c = make_spec("sec-1"), make_spec("sec-2"), make_spec("sec-3")
    report = Report(
        structure=_structure(spec_a, spec_b, spec_c),
        sections=(_rendered(spec_a), _rendered(spec_c)),
        generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        run_id=RunId("run-1"),
    )
    assert len(report.sections) == 2


def test_report_run_id_must_not_be_blank() -> None:
    spec = make_spec()
    with pytest.raises(ValidationError):
        Report(
            structure=_structure(spec),
            sections=(_rendered(spec),),
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
            run_id=RunId("  "),
        )


def test_report_repr_hides_every_body() -> None:
    spec = make_spec()
    report = Report(
        structure=_structure(spec),
        sections=(_rendered(spec),),
        generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        run_id=RunId("run-1"),
    )
    assert "Benali" not in repr(report)
