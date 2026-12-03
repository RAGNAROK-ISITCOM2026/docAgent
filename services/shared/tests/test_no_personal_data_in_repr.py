"""A stray repr of a domain object must never put personal data in a log line."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import (
    SECRET_BODY,
    SECRET_QUESTION,
    make_pack,
    make_provenance,
    make_spec,
    make_subject,
)

from docagent_shared import (
    RenderedSection,
    Report,
    ReportStructure,
    RunId,
    ScoredChunk,
    SectionStatus,
    SubjectDomain,
    SubjectIntent,
    compute_structure_id,
)

SECRETS = ("Benali", SECRET_QUESTION, SECRET_BODY, "responsabilite personnelle")


def _report() -> Report:
    spec = make_spec(evidence_query=SECRET_QUESTION)
    structure = ReportStructure(
        structure_id=compute_structure_id("tpl", [spec.section_id], []),
        template_id="tpl",
        sections=(spec,),
        intent=SubjectIntent.AUDIT,
        domain=SubjectDomain.LEGAL,
        rationale_key="report.rationale.audit_legal",
    )
    section = RenderedSection(
        spec=spec, body=SECRET_BODY, citations=(make_provenance(),), status=SectionStatus.SUPPORTED
    )
    return Report(
        structure=structure,
        sections=(section,),
        generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        run_id=RunId("run-1"),
    )


def _objects() -> list[object]:
    pack = make_pack()
    return [
        make_subject(),
        pack.chunks[0].chunk,
        pack.chunks[0],
        pack,
        make_spec(evidence_query=SECRET_QUESTION),
        _report(),
        _report().sections[0],
        _report().structure,
        [pack],
        {"pack": pack},
        (make_subject(),),
    ]


@pytest.mark.parametrize("obj", _objects())
@pytest.mark.parametrize("render", [repr, str, "{}".format, "{!r}".format, "%s".__mod__])
def test_no_secret_survives_any_rendering(obj: object, render: object) -> None:
    rendered = render(obj)  # type: ignore[operator]
    for secret in SECRETS:
        assert secret not in rendered


@pytest.mark.parametrize("obj", _objects())
def test_no_secret_in_an_f_string(obj: object) -> None:
    rendered = f"event=x payload={obj} payload_repr={obj!r}"
    for secret in SECRETS:
        assert secret not in rendered


def test_log_fields_of_every_model_are_secret_free() -> None:
    pack = make_pack()
    report = _report()
    for fields in (
        make_subject().log_fields(),
        pack.chunks[0].chunk.log_fields(),
        pack.log_fields(),
        report.log_fields(),
        report.sections[0].log_fields(),
        report.structure.log_fields(),
    ):
        rendered = repr(fields)
        for secret in SECRETS:
            assert secret not in rendered


def test_serialisation_still_carries_the_text_for_the_pipeline() -> None:
    # Deliberate: the renderer needs the text. Only *rendering for humans* is redacted.
    assert SECRET_QUESTION in make_subject().model_dump_json()


def test_a_naive_scored_chunk_repr_is_safe() -> None:
    scored = ScoredChunk(chunk=make_pack().chunks[0].chunk, score=0.4, rerank_score=0.9)
    assert SECRET_BODY not in repr(scored)
