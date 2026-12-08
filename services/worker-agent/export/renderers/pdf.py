"""Designed PDF export: HTML + CSS laid out by WeasyPrint, in one of three themes (ADR 0022).

The previous engine wrote PDF 1.4 by hand with base-14 Helvetica. It was deterministic and had no
dependency, and it could not print Arabic at all, nor any character outside cp1252: both were
explicit refusals. WeasyPrint lays text out with Pango and HarfBuzz (shaping, bidi) and embeds the
font subsets it used, which is what Arabic needs.

Three rules hold for every render here:

* **Document text is data.** `pdf_html` escapes every value; the template references no URL; and
  the URL fetcher handed to WeasyPrint refuses every request, so even an injection that escaped
  the HTML layer cannot make this worker fetch anything — it has no egress either.
* **Fail closed.** WeasyPrint missing, or its native libraries missing, is
  `RendererUnavailableError` with a stable `engine_unavailable` reason. Nothing falls back to
  another look or another engine: a different-looking PDF is not the PDF that was asked for.
* **Bounded.** Pages are counted after layout and before serialisation; bytes after. A breach
  fails the export whole, as every renderer does.

Determinism: WeasyPrint writes no `/CreationDate`, no `/ModDate` and no `/ID` unless asked, and
the template carries no clock. Two renders of the same document carry the same pages and text
(tested); they are not guaranteed byte-identical: on the CI runner WeasyPrint emitted the same
objects in a different order on two renders.
"""

from __future__ import annotations

import logging
from typing import Any

from ..errors import ExportBudgetError, RendererUnavailableError
from ..model import DEFAULT_THEME, ExportDocument, ExportFormat, ExportLimits, ExportTheme
from .common import RenderedArtifact, assert_document_cited, assert_within_bytes
from .pdf_css import DESIGNED_THEMES
from .pdf_html import ExportProof, build_html

PDF_MEDIA_TYPE = "application/pdf"
ENGINE_CAPABILITY = "weasyprint_pdf_engine"

# WeasyPrint, fontTools and pypdf log through stdlib logging, and a warning there can quote a URL,
# a CSS value or a value lifted from a hostile uploaded PDF (pypdf's "%(annotations)s"-style
# warnings interpolate the parsed object). None of it belongs in this worker's stderr, which
# carries identifiers only. Discarded, not filtered: there is no safe subset to keep.
_ENGINE_LOGGERS = ("weasyprint", "fontTools", "pypdf")


def quiet_engine_logs() -> None:
    for name in _ENGINE_LOGGERS:
        engine_logger = logging.getLogger(name)
        engine_logger.handlers = [logging.NullHandler()]
        engine_logger.propagate = False
        engine_logger.setLevel(logging.CRITICAL + 1)


def load_weasyprint() -> Any:
    """Import WeasyPrint or refuse. Fails CLOSED: no engine, no PDF, never another look.

    `OSError` is caught alongside `ImportError` because WeasyPrint dlopens Pango at import time:
    a wheel installed on a host without the native libraries raises there, not on render.
    """
    try:
        import weasyprint  # type: ignore[import-untyped]  # ships no stubs, no py.typed
    except (ImportError, OSError) as exc:
        raise RendererUnavailableError(
            "the PDF engine is not installed in this deployment",
            engine="weasyprint",
            reason="engine_unavailable",
            error_class=type(exc).__name__,
            required_capability=ENGINE_CAPABILITY,
        ) from None
    quiet_engine_logs()
    return weasyprint


def refusing_url_fetcher(weasyprint: Any) -> Any:
    """A WeasyPrint URL fetcher that refuses every URL and counts the attempts.

    The count is kept so tests can prove an injected `<img src=...>` produced no fetch; the URL
    itself is not kept, because it is document text.
    """

    class RefusingUrlFetcher(weasyprint.urls.URLFetcher):  # type: ignore[misc]
        refused_count = 0

        def fetch(self, url: str, headers: Any = None) -> Any:
            del url, headers
            type(self).refused_count += 1
            raise PermissionError("remote and local resources are refused for exports")

    # A fatal error rather than a skipped image: a render that wanted a resource is a render this
    # worker did not design, so it must not complete quietly without it.
    return RefusingUrlFetcher(fail_on_errors=True)


def coerce_theme(theme: ExportTheme | str) -> ExportTheme:
    try:
        return ExportTheme(theme)
    except ValueError:
        raise RendererUnavailableError(
            "unknown export theme", available_alternative=DEFAULT_THEME.value
        ) from None


def _assert_pages(page_count: int, limits: ExportLimits) -> None:
    if page_count > limits.max_pages:
        raise ExportBudgetError(
            "page count exceeds the export bound",
            format=ExportFormat.PDF.value,
            page_count=page_count,
            max_pages=limits.max_pages,
        )


def render_pdf(
    document: ExportDocument,
    *,
    theme: ExportTheme | str = DEFAULT_THEME,
    proof: ExportProof | None = None,
    limits: ExportLimits | None = None,
) -> RenderedArtifact:
    """One designed theme -> PDF bytes. `original` is `pdf_original.render_original_pdf`."""
    bounds = limits or ExportLimits()
    assert_document_cited(document)
    chosen = coerce_theme(theme)
    if chosen not in DESIGNED_THEMES:
        raise RendererUnavailableError(
            "the original theme needs the source document",
            theme=chosen.value,
            required_capability="source_document",
            available_alternative=DEFAULT_THEME.value,
        )
    weasyprint = load_weasyprint()
    markup = build_html(document, theme=chosen, proof=proof)
    laid_out = weasyprint.HTML(
        string=markup, base_url=None, url_fetcher=refusing_url_fetcher(weasyprint)
    ).render()
    page_count = len(laid_out.pages)
    _assert_pages(page_count, bounds)
    payload = assert_within_bytes(laid_out.write_pdf(), limits=bounds, fmt=ExportFormat.PDF)
    return RenderedArtifact(
        format=ExportFormat.PDF,
        media_type=PDF_MEDIA_TYPE,
        content=payload,
        page_count=page_count,
    )


__all__ = [
    "ENGINE_CAPABILITY",
    "PDF_MEDIA_TYPE",
    "ExportProof",
    "coerce_theme",
    "load_weasyprint",
    "quiet_engine_logs",
    "refusing_url_fetcher",
    "render_pdf",
]
