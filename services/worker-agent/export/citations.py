"""Citations: deduplicated, deterministically ordered provenance, and the no-citation invariant."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from docagent_shared.errors import RenderError
from docagent_shared.evidence import Provenance, ScoredChunk
from docagent_shared.report import RenderedSection, SectionStatus

# Dropped from passage text: these characters can visually re-order the report around them.
# Written as escapes, never as literals, so the set stays reviewable in a diff.
_BIDI_CONTROLS = frozenset(
    (
        "\u200e",  # LEFT-TO-RIGHT MARK
        "\u200f",  # RIGHT-TO-LEFT MARK
        "\u202a",  # LEFT-TO-RIGHT EMBEDDING
        "\u202b",  # RIGHT-TO-LEFT EMBEDDING
        "\u202c",  # POP DIRECTIONAL FORMATTING
        "\u202d",  # LEFT-TO-RIGHT OVERRIDE
        "\u202e",  # RIGHT-TO-LEFT OVERRIDE
        "\u2066",  # LEFT-TO-RIGHT ISOLATE
        "\u2067",  # RIGHT-TO-LEFT ISOLATE
        "\u2068",  # FIRST STRONG ISOLATE
        "\u2069",  # POP DIRECTIONAL ISOLATE
    )
)

# U+0085, U+2028 and U+2029 break lines in some renderers: escaped for the same reason.
_WHITESPACE = frozenset(("\t", "\n", "\r", "\v", "\f", "\u0085", "\u2028", "\u2029"))

EXCERPT_OPEN = "«"  # guillemets: an excerpt is always visibly delimited as a quotation
EXCERPT_CLOSE = "»"
TRUNCATION_MARK = "…"


def citation_key(provenance: Provenance) -> tuple[str, str, int, str, str]:
    """Total order on a citation: document, version, page, block, then content hash."""
    return (
        str(provenance.document_id),
        str(provenance.version_id),
        int(provenance.page),
        str(provenance.block_id),
        str(provenance.content_hash),
    )


def has_provenance(provenance: object) -> bool:
    """Defensive: a claim is citable only with document, version, hash, block and a real page."""
    if provenance is None:
        return False
    try:
        complete = all(
            bool(str(getattr(provenance, field)).strip())
            for field in ("document_id", "version_id", "content_hash", "block_id")
        )
        # Dynamic read, not attribute access: the parameter is deliberately `object`, so a
        # malformed provenance is refused here instead of trusted.
        page_value = getattr(provenance, "page", None)
        if page_value is None:
            return False
        page = int(page_value)
    except (AttributeError, TypeError, ValueError):
        return False
    return complete and page >= 1


def collect_citations(section_chunks: Iterable[ScoredChunk]) -> tuple[Provenance, ...]:
    """Deduplicate a section's evidence into ordered citations; uncitable chunks are skipped."""
    unique: dict[tuple[str, str, int, str, str], Provenance] = {}
    for scored in section_chunks:
        provenance = scored.chunk.provenance
        if not has_provenance(provenance):
            continue
        unique.setdefault(citation_key(provenance), provenance)
    return tuple(unique[key] for key in sorted(unique))


def format_marker(index: int) -> str:
    """1-based citation marker as it appears in a rendered body."""
    if index < 1:
        raise RenderError("citation marker index must be 1-based", index=index)
    return f"[{index}]"


def marker_for(citations: Sequence[Provenance], provenance: Provenance) -> str:
    """Marker of `provenance` inside an already-ordered citation sequence."""
    key = citation_key(provenance)
    for index, candidate in enumerate(citations, start=1):
        if citation_key(candidate) == key:
            return format_marker(index)
    raise RenderError("cited passage is absent from the section citation list")


def escape_passage(text: str) -> str:
    """Neutralise passage text for embedding: it is data, never markup nor instruction."""
    # Characters are copied one at a time; no format(), no Template, no eval, no exec, ever.
    kept: list[str] = []
    for char in text:
        if char in _BIDI_CONTROLS:
            continue
        if char in _WHITESPACE:
            kept.append(" ")
            continue
        if char == " " or char.isprintable():
            kept.append(char)
        # Remaining C0/C1 control and format characters are dropped.
    return " ".join("".join(kept).split())


def quote_excerpt(text: str, *, max_chars: int | None = None) -> str:
    """A delimited, inert excerpt; truncation is deterministic and never mid-collapse."""
    clean = escape_passage(text)
    if max_chars is not None and max_chars >= 1 and len(clean) > max_chars:
        clean = clean[:max_chars].rstrip() + TRUNCATION_MARK
    return f"{EXCERPT_OPEN}{clean}{EXCERPT_CLOSE}"


def assert_citation_invariant(
    *,
    section_id: str,
    status: SectionStatus,
    body: str,
    citations: Sequence[Provenance],
) -> None:
    """A body without a citation is valid only when the section is UNSUPPORTED."""
    stripped = body.strip()
    if status is SectionStatus.UNSUPPORTED:
        if citations:
            raise RenderError(
                "unsupported section carries citations",
                section_id=section_id,
                citation_count=len(citations),
            )
        if not stripped:
            raise RenderError(
                "unsupported section must state the i18n no-evidence key", section_id=section_id
            )
        return
    if not citations:
        raise RenderError(
            "section without any citation must be unsupported",
            section_id=section_id,
            status=status.value,
        )
    if not stripped:
        raise RenderError(
            "cited section has an empty body", section_id=section_id, status=status.value
        )
    missing = sum(
        1 for index in range(1, len(citations) + 1) if format_marker(index) not in stripped
    )
    if missing:
        raise RenderError(
            "citation markers absent from the body",
            section_id=section_id,
            status=status.value,
            missing_markers=missing,
            citation_count=len(citations),
        )


def assert_section_invariant(section: RenderedSection) -> None:
    """Same invariant, re-checked on an already built section (callers validating a report)."""
    assert_citation_invariant(
        section_id=section.spec.section_id,
        status=section.status,
        body=section.body,
        citations=section.citations,
    )


__all__ = [
    "EXCERPT_CLOSE",
    "EXCERPT_OPEN",
    "TRUNCATION_MARK",
    "assert_citation_invariant",
    "assert_section_invariant",
    "citation_key",
    "collect_citations",
    "escape_passage",
    "format_marker",
    "has_provenance",
    "marker_for",
    "quote_excerpt",
]
