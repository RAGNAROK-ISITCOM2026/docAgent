"""ExportDocument -> one self-contained HTML string for WeasyPrint. Every value is escaped here.

Document text is untrusted data. It reaches this module already passed through
`citations.escape_passage` (no bidi overrides, no control characters), and is HTML-escaped again
here because a format must neutralise its own markup: a body line `<img src=http://x>` becomes
the literal text, never an element. The template itself references no URL at all — no image, no
stylesheet link, no font file — so the refusing URL fetcher in `pdf.py` has nothing legitimate to
refuse, and anything it is ever asked for is an injection that escaped this module.
"""

from __future__ import annotations

import html
from collections.abc import Iterable
from datetime import datetime

from docagent_shared.report import SectionStatus
from pydantic import BaseModel, ConfigDict

from ..model import ExportCitation, ExportDocument, ExportSection, ExportTheme
from .pdf_css import stylesheet
from .pdf_labels import body_note, humanise, label, language_of, section_title


class ExportProof(BaseModel):
    """What the PDF prints as proof that validation and human review happened.

    Identifiers, a decision and two timestamps. The reviewer's id is deliberately absent: in some
    deployments a user id is an email, and the manifest — not the artifact — is the audit record
    that carries it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_record_id: str
    decision: str
    decided_at: datetime
    validation_schema_id: str
    validation_valid: bool
    validated_at: datetime


def text(value: str) -> str:
    """Escape for an HTML text node or attribute, and drop what HTML cannot carry."""
    kept = "".join(
        char
        for char in value
        if char in ("\t", "\n") or (0x20 <= ord(char) and not 0x7F <= ord(char) <= 0x9F)
    )
    return html.escape(kept, quote=True)


def _citation_line(citation: ExportCitation) -> str:
    return text(
        f"{citation.label} {citation.document_id} @ {citation.version_id} "
        f"· p.{citation.page} · #{citation.block_id}"
    )


def _citations(section: ExportSection) -> str:
    if section.status is SectionStatus.UNSUPPORTED or not section.citations:
        return ""
    items = "".join(
        f'<li><span class="chip ref">{_citation_line(c)}</span></li>' for c in section.citations
    )
    return f'<ul class="citations">{items}</ul>'


def _body(section: ExportSection, locale: str) -> str:
    out: list[str] = []
    for line in section.body_lines:
        note = body_note(line, locale)
        if note is not None:
            out.append(f'<p class="note">{text(note)}</p>')
        else:
            out.append(f'<p dir="auto">{text(line)}</p>')
    return "".join(out)


def _section(index: int, section: ExportSection, locale: str) -> str:
    title = section_title(section.title_key, section.section_id, locale)
    status = section.status.value
    unsupported = (
        f'<p class="unsupported-note">{text(label("unsupported_note", locale))}</p>'
        if section.status is SectionStatus.UNSUPPORTED
        else ""
    )
    return (
        f'<section class="section status-{status}" id="sec-{index}">'
        f"<h2>{text(title)}</h2>"
        f'<span class="badge">{text(label(status, locale))}</span>'
        f'{unsupported}<div class="body">{_body(section, locale)}</div>'
        f"{_citations(section)}</section>"
    )


def _row(name: str, value: str, *, mono: bool = False) -> str:
    css = ' class="meta-value"' if mono else ""
    return f"<tr><td>{text(name)}</td><td{css}>{text(value)}</td></tr>"


def _proof(proof: ExportProof | None, locale: str) -> str:
    if proof is None:
        return ""
    validity = label("valid" if proof.validation_valid else "invalid", locale)
    decision = label(proof.decision, locale) if proof.decision in _DECISIONS else proof.decision
    rows = "".join(
        (
            _row(label("review", locale), proof.review_record_id, mono=True),
            _row(label("decision", locale), decision),
            _row(label("decided_at", locale), proof.decided_at.isoformat(), mono=True),
            _row(label("validation", locale), validity),
            _row(label("schema", locale), proof.validation_schema_id, mono=True),
        )
    )
    return (
        f'<section class="proof"><h2>{text(label("proof", locale))}</h2>'
        f"<table>{rows}</table></section>"
    )


_DECISIONS = frozenset({"approve", "reject", "request_changes"})


def _sources(document: ExportDocument, locale: str) -> str:
    head = "".join(
        f"<th>{text(label(key, locale))}</th>" for key in ("document", "version", "page", "block")
    )
    rows = "".join(
        f'<tr><td class="ref">{text(c.label)} {text(str(c.document_id))}</td>'
        f'<td class="ref">{text(str(c.version_id))}</td><td class="ref">{c.page}</td>'
        f'<td class="ref">{text(c.block_id)}</td></tr>'
        for c in document.citations
    )
    return (
        f'<section class="sources"><h2>{text(label("sources", locale))}</h2>'
        f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></section>"
    )


def document_title(document: ExportDocument, locale: str) -> str:
    """Report + humanised template id: identifiers only, never document text."""
    return f"{label('report', locale)} — {humanise(document.template_id)}"


def _header(document: ExportDocument, locale: str) -> str:
    meta = (
        f'{text(label("run", locale))} <span class="meta-value">{text(document.run_id)}</span> · '
        f'{text(label("template", locale))} <span class="meta-value">'
        f"{text(document.template_id)}</span> · "
        f'{text(label("structure", locale))} <span class="meta-value">'
        f"{text(document.structure_id)}</span>"
    )
    return (
        f'<header class="doc-header"><h1>{text(document_title(document, locale))}</h1>'
        f'<div class="meta">{meta}</div></header>'
    )


def _cover(document: ExportDocument, proof: ExportProof | None, locale: str) -> str:
    rows = [
        _row(label("run", locale), document.run_id, mono=True),
        _row(label("locale", locale), document.locale, mono=True),
        _row(label("template", locale), document.template_id, mono=True),
    ]
    if proof is not None:
        rows.insert(1, _row(label("date", locale), proof.decided_at.date().isoformat(), mono=True))
        decision = label(proof.decision, locale) if proof.decision in _DECISIONS else ""
        rows.append(_row(label("review", locale), f"{decision} · {proof.review_record_id}"))
    return (
        f'<section class="cover"><h1>{text(document_title(document, locale))}</h1>'
        f'<div class="subtitle">DocAgent</div>'
        f'<div class="run-ref">{text(document.run_id)}</div>'
        f"<table>{''.join(rows)}</table></section>"
    )


def _toc(document: ExportDocument, locale: str) -> str:
    items = "".join(
        f'<li><a href="#sec-{index}">'
        f"{text(section_title(s.title_key, s.section_id, locale))}</a></li>"
        for index, s in enumerate(document.sections, start=1)
    )
    return f'<nav class="toc"><h2>{text(label("contents", locale))}</h2><ol>{items}</ol></nav>'


def _front_matter(document: ExportDocument, proof: ExportProof | None, theme: ExportTheme) -> str:
    locale = document.locale
    if theme is ExportTheme.RAPPORT:
        return _cover(document, proof, locale) + _toc(document, locale)
    return _header(document, locale)


def _sections(document: ExportDocument) -> Iterable[str]:
    for index, section in enumerate(document.sections, start=1):
        yield _section(index, section, document.locale)


def build_html(
    document: ExportDocument, *, theme: ExportTheme, proof: ExportProof | None = None
) -> str:
    """The whole report as one HTML document for a designed theme. Deterministic for its input."""
    direction = "rtl" if document.rtl else "ltr"
    language = text(document.locale.strip().lower().split("-")[0] or language_of("en"))
    return (
        f'<!DOCTYPE html><html lang="{language}" dir="{direction}"><head><meta charset="utf-8">'
        f"<title>{text(document_title(document, document.locale))}</title>"
        f"<style>{stylesheet(theme)}</style></head>"
        f'<body class="theme-{theme.value}">{_front_matter(document, proof, theme)}'
        f"{''.join(_sections(document))}{_proof(proof, document.locale)}"
        f"{_sources(document, document.locale)}</body></html>"
    )


__all__ = ["ExportProof", "build_html", "document_title", "text"]
