"""Designed PDF themes (ADR 0022): real PDFs, Arabic rendered, document text inert, fail closed.

The engine is WeasyPrint, which needs Pango/HarfBuzz/fontconfig from the host. The rendering tests
skip — with the reason stated — only when those native libraries are absent; every test of a
refusal path runs regardless, because a refusal must not depend on the engine being installed.
"""

from __future__ import annotations

import builtins
import io
from datetime import UTC, datetime
from typing import Any

import pytest

from export.errors import ExportBudgetError, RendererUnavailableError
from export.model import ExportFormat, ExportLimits, ExportTheme
from export.renderers import pdf as pdf_module
from export.renderers.pdf import ExportProof, refusing_url_fetcher, render_pdf
from export.renderers.pdf_html import build_html, text
from export.renderers.pdf_labels import body_note, humanise, label, section_title
from export.tests.factories import (
    ARABIC_TEXT,
    FRENCH_TEXT,
    cited_section,
    document,
    prov,
    unsupported_section,
)


def _engine_problem() -> str | None:
    try:
        import weasyprint  # type: ignore[import-untyped]  # noqa: F401
    except (ImportError, OSError) as exc:
        return f"WeasyPrint or its native libraries are unavailable here ({type(exc).__name__})"
    return None


_SKIP_REASON = _engine_problem()
needs_engine = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")

DESIGNED = ("classique", "moderne", "rapport")
PROOF = ExportProof(
    review_record_id="review-run-0001",
    decision="approve",
    decided_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
    validation_schema_id="api-v1#Report",
    validation_valid=True,
    validated_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
)


def _pages_text(payload: bytes) -> tuple[int, str]:
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(payload))
    return len(reader.pages), "\n".join(page.extract_text() for page in reader.pages)


def _embedded_font_count(payload: bytes) -> int:
    """Fonts whose descriptor carries the font program itself (FontFile, FontFile2, FontFile3)."""
    import pypdf

    count = 0
    for page in pypdf.PdfReader(io.BytesIO(payload)).pages:
        resources: Any = page["/Resources"]
        for reference in resources["/Font"].values():
            font = reference.get_object()
            descendants = font.get("/DescendantFonts") or [font]
            for item in descendants:
                descriptor = item.get_object().get("/FontDescriptor")
                if descriptor is not None and any(
                    key in descriptor.get_object()
                    for key in ("/FontFile", "/FontFile2", "/FontFile3")
                ):
                    count += 1
    return count


def _french_document() -> Any:
    return document(
        cited_section("findings", text=FRENCH_TEXT),
        unsupported_section("open_questions"),
        locale="fr",
    )


# ------------------------------------------------------------------ every theme renders


@needs_engine
@pytest.mark.parametrize("theme", DESIGNED)
def test_each_theme_renders_a_readable_pdf_with_titles_citations_and_proof(theme: str) -> None:
    artifact = render_pdf(_french_document(), theme=theme, proof=PROOF)

    assert artifact.format is ExportFormat.PDF
    assert artifact.media_type == "application/pdf"
    assert artifact.content.startswith(b"%PDF-")
    page_count, extracted = _pages_text(artifact.content)
    assert page_count == artifact.page_count > 0
    assert "Constats" in extracted  # report.section.findings, translated
    assert "Questions ouvertes" in extracted
    assert "Non étayée" in extracted or "NON ÉTAYÉE" in extracted  # unsupported is marked
    assert "créances" in extracted  # non-ASCII French survives
    assert "doc-1" in extracted and "ver-1" in extracted and "b-1" in extracted  # the citation
    assert "review-run-0001" in extracted  # the review proof
    assert "report.section." not in extracted  # never a raw key


@needs_engine
def test_the_rapport_theme_has_a_cover_a_contents_page_and_running_page_numbers() -> None:
    artifact = render_pdf(_french_document(), theme=ExportTheme.RAPPORT, proof=PROOF)
    page_count, extracted = _pages_text(artifact.content)
    assert page_count >= 3  # cover, contents, body
    assert "Sommaire" in extracted
    assert "run-0001" in extracted and "2026-03-01" in extracted  # run id and review date
    assert f"/ {page_count}" in extracted  # running footer "n / N"


@needs_engine
def test_arabic_renders_right_to_left_with_its_glyphs_embedded() -> None:
    """The refusal this replaces ("no PDF engine supports right-to-left") is gone on purpose."""
    doc = document(cited_section("findings", text=ARABIC_TEXT), locale="ar")
    artifact = render_pdf(doc, theme=ExportTheme.CLASSIQUE, proof=PROOF)
    _, extracted = _pages_text(artifact.content)
    assert ARABIC_TEXT in extracted
    assert "النتائج" in extracted  # the translated section title
    assert _embedded_font_count(artifact.content) > 0  # not a reader-dependent base-14 font


@needs_engine
def test_arabic_inside_a_latin_locale_renders_instead_of_refusing() -> None:
    """The cp1252 "not representable" refusal is gone too: any script the fonts cover renders."""
    doc = document(cited_section("findings", text=ARABIC_TEXT), locale="fr")
    _, extracted = _pages_text(render_pdf(doc).content)
    assert ARABIC_TEXT in extracted


@needs_engine
def test_rendering_is_stable_and_carries_no_clock() -> None:
    # Same pages, same text, no clock. Not byte identity: on the CI runner WeasyPrint emitted the
    # same objects in a different order on two renders of one document (equal size, different
    # bytes), so byte identity is not a property this engine guarantees across environments.
    doc = _french_document()
    first = render_pdf(doc, theme="moderne", proof=PROOF).content
    second = render_pdf(doc, theme="moderne", proof=PROOF).content
    assert _per_page_text(first) == _per_page_text(second)
    for payload in (first, second):
        assert b"/CreationDate" not in payload and b"/ModDate" not in payload


def _per_page_text(payload: bytes) -> list[str]:
    import pypdf

    return [page.extract_text() for page in pypdf.PdfReader(io.BytesIO(payload)).pages]


# ------------------------------------------------------------------ document text is data


@needs_engine
def test_html_in_a_section_body_is_printed_as_text_and_fetches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetchers: list[Any] = []

    def recording(weasyprint: Any) -> Any:
        fetcher = refusing_url_fetcher(weasyprint)
        fetchers.append(fetcher)
        return fetcher

    monkeypatch.setattr(pdf_module, "refusing_url_fetcher", recording)
    payload = "see <img src=http://x/pixel.png> and <link rel=stylesheet href=http://x/a.css>"
    artifact = render_pdf(document(cited_section("findings", text=payload)))

    assert fetchers and type(fetchers[0]).refused_count == 0
    _, extracted = _pages_text(artifact.content)
    assert "<img src=http://x/pixel.png>" in extracted


def test_the_url_fetcher_refuses_every_url() -> None:
    weasyprint = pytest.importorskip("weasyprint", reason="WeasyPrint is not installed here")
    fetcher = refusing_url_fetcher(weasyprint)
    for url in ("http://x/a.png", "https://x/a.css", "file:///etc/passwd", "data:,x"):
        with pytest.raises(PermissionError):
            fetcher.fetch(url)
    assert type(fetcher).refused_count == 4


@needs_engine
def test_a_template_that_asks_for_a_resource_fails_the_render() -> None:
    """Fatal, not a skipped image: a render that wanted a URL is not one this worker designed."""
    import weasyprint

    html = '<html><body><img src="http://x/a.png"></body></html>'
    with pytest.raises(weasyprint.urls.FatalURLFetchingError):
        weasyprint.HTML(string=html, url_fetcher=refusing_url_fetcher(weasyprint)).write_pdf()


def test_the_html_escapes_markup_and_drops_control_characters() -> None:
    assert text('<b x="1">&\x07') == "&lt;b x=&quot;1&quot;&gt;&amp;"
    html = build_html(
        document(cited_section("findings", text="<script>alert(1)</script>")),
        theme=ExportTheme.MODERNE,
    )
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "url(" not in html and "@import" not in html and "src=" not in html


def test_the_html_carries_direction_and_language() -> None:
    html = build_html(document(cited_section("findings"), locale="ar"), theme=ExportTheme.RAPPORT)
    assert '<html lang="ar" dir="rtl">' in html


# ------------------------------------------------------------------ wording


def test_known_title_keys_are_translated_and_unknown_ones_humanised() -> None:
    assert section_title("report.section.executive_summary", "x", "fr") == "Synthèse"
    assert section_title("report.section.executive_summary", "x", "ar") == "الملخص التنفيذي"
    assert section_title("report.section.risks.title", "x", "en-GB") == "Risks"
    assert section_title("report.section.custom_block", "custom_block", "fr") == "Custom block"
    assert section_title("report.section.", "", "en") == ""
    assert humanise("") == ""
    assert label("report", "de") == "Report"  # no wording for German: English, not a key


def test_marker_lines_become_notes_and_never_print_the_key() -> None:
    assert body_note("report.section.evidence_truncated", "fr") is not None
    assert body_note("an ordinary line", "fr") is None
    doc = document(cited_section("findings"), unsupported_section("open_questions"), locale="en")
    html = build_html(doc, theme=ExportTheme.CLASSIQUE)
    assert "report.section." not in html.split("</style>", 1)[1]
    assert "No evidence was found for this section." in html


# ------------------------------------------------------------------ fail closed


def test_an_unknown_theme_is_refused_with_the_default_named() -> None:
    with pytest.raises(RendererUnavailableError) as caught:
        render_pdf(document(cited_section("findings")), theme="fancy")
    assert caught.value.details["available_alternative"] == "classique"


def test_the_original_theme_is_not_a_designed_theme() -> None:
    with pytest.raises(RendererUnavailableError) as caught:
        render_pdf(document(cited_section("findings")), theme=ExportTheme.ORIGINAL)
    assert caught.value.details["required_capability"] == "source_document"


def test_a_missing_engine_refuses_with_a_stable_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_weasyprint(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "weasyprint" or name.startswith("weasyprint."):
            raise OSError("cannot load library 'pango-1.0-0'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_weasyprint)
    with pytest.raises(RendererUnavailableError) as caught:
        render_pdf(document(cited_section("findings")))
    assert caught.value.code == "export_renderer_unavailable"
    assert caught.value.details["reason"] == "engine_unavailable"
    assert caught.value.details["error_class"] == "OSError"


@needs_engine
def test_the_page_bound_fails_the_export_rather_than_cutting_pages() -> None:
    doc = document(*(cited_section(f"s{i}", text="word " * 400) for i in range(6)))
    with pytest.raises(ExportBudgetError) as caught:
        render_pdf(doc, limits=ExportLimits(max_pages=1))
    assert caught.value.details["max_pages"] == 1


@needs_engine
def test_the_byte_bound_fails_the_export() -> None:
    with pytest.raises(ExportBudgetError) as caught:
        render_pdf(document(cited_section("s1")), limits=ExportLimits(max_bytes=64))
    assert caught.value.details["format"] == "pdf"


@needs_engine
def test_every_citation_reaches_the_pdf_as_a_resolvable_reference() -> None:
    doc = document(cited_section("s1", provenances=(prov(page=7, block="b-7"),)))
    _, extracted = _pages_text(render_pdf(doc).content)
    assert "p.7" in extracted and "#b-7" in extracted and "doc-1" in extracted
