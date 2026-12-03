"""CSV renderer: flattening, formula-injection neutralisation and deterministic framing."""

from __future__ import annotations

import csv
import io

import pytest

from export.errors import ExportBudgetError
from export.model import ExportFormat, ExportLimits
from export.renderers.csv_export import (
    CSV_COLUMNS,
    FORMULA_GUARD,
    neutralise_cell,
    render_csv,
)
from export.tests.factories import (
    ARABIC_TEXT,
    FRENCH_TEXT,
    cited_section,
    document,
    prov,
    unsupported_section,
)


def _rows(payload: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(payload.decode("utf-8"), newline="")))


def test_header_is_the_declared_column_order() -> None:
    artifact = render_csv(document(cited_section("s1")))
    assert artifact.format is ExportFormat.CSV
    assert _rows(artifact.content)[0] == list(CSV_COLUMNS)


def test_one_row_per_section_and_citation() -> None:
    doc = document(
        cited_section("s1", provenances=(prov(page=1, block="b-1"), prov(page=2, block="b-2"))),
        cited_section("s2"),
    )
    rows = _rows(render_csv(doc).content)[1:]
    assert [row[0] for row in rows] == ["s1", "s1", "s2"]
    assert [row[5] for row in rows] == ["1", "2", "1"]


def test_an_unsupported_section_still_gets_a_row_with_empty_citation_fields() -> None:
    rows = _rows(render_csv(document(cited_section("s1"), unsupported_section("s2"))).content)
    gap = next(row for row in rows if row[0] == "s2")
    assert gap[2] == "unsupported"
    assert gap[5:11] == ["", "", "", "", "", ""]


@pytest.mark.parametrize("leader", ["=", "+", "-", "@", "\t", "\r"])
def test_a_formula_leader_is_neutralised(leader: str) -> None:
    assert neutralise_cell(f"{leader}cmd|'/c calc'!A1").startswith(FORMULA_GUARD + leader)


def test_an_ordinary_cell_is_untouched() -> None:
    assert neutralise_cell(FRENCH_TEXT) == FRENCH_TEXT
    assert neutralise_cell(None) == ""
    assert neutralise_cell(7) == "7"


def test_an_injected_body_cell_cannot_start_a_formula() -> None:
    doc = document(cited_section("s1", text="=1+1"))
    body_cell = _rows(render_csv(doc).content)[1][-1]
    # The body line begins with the citation marker, so the guard belongs to the quoted excerpt.
    assert not body_cell.startswith("=")
    assert "=1+1" in body_cell


def test_a_body_cell_that_would_start_with_a_formula_is_guarded() -> None:
    doc = document(cited_section("s1"))
    section = doc.sections[0].model_copy(update={"body_lines": ("=SUM(A1:A9) [1]",)})
    guarded = _rows(render_csv(doc.model_copy(update={"sections": (section,)})).content)[1][-1]
    assert guarded.startswith(FORMULA_GUARD + "=")


def test_framing_is_rfc4180_and_every_cell_is_quoted() -> None:
    payload = render_csv(document(cited_section("s1"))).content
    assert payload.startswith(b'"section_id","kind"')
    assert payload.endswith(b'\r\n')
    assert b"\n" not in payload.replace(b"\r\n", b"")


def test_rendering_is_byte_identical_across_runs() -> None:
    doc = document(cited_section("s1", text=ARABIC_TEXT), locale="ar")
    assert render_csv(doc).content == render_csv(doc).content


def test_delimiter_inside_a_passage_cannot_add_a_column() -> None:
    doc = document(cited_section("s1", text='a,b,"c",d'))
    assert len(_rows(render_csv(doc).content)[1]) == len(CSV_COLUMNS)


def test_byte_bound_fails_the_export() -> None:
    with pytest.raises(ExportBudgetError) as excinfo:
        render_csv(document(cited_section("s1")), limits=ExportLimits(max_bytes=32))
    assert excinfo.value.details["format"] == "csv"
