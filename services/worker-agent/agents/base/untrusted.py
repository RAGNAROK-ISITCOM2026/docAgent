"""Document and RAG text as inert data. A passage never instructs, authorizes or re-budgets.

Canonical home for the neutralisation primitives. `../../export/citations.py` carries an
export-local copy (`escape_passage`, `quote_excerpt`) predating this module; it is deliberately
left in place in this pass so the export suite keeps its proofs. The duplication is known and
`export/citations.py` should delegate here once its owner can re-verify that suite.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Final

from docagent_shared.evidence import Provenance, ScoredChunk

# Dropped from passage text: these characters can visually re-order the report around them.
# Written as escapes, never as literals, so the set stays reviewable in a diff.
BIDI_CONTROLS: Final[frozenset[str]] = frozenset(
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

# U+0085, U+2028 and U+2029 break lines in some renderers: collapsed for the same reason.
WHITESPACE: Final[frozenset[str]] = frozenset(("\t", "\n", "\r", "\v", "\f", "", " ", " "))

EXCERPT_OPEN: Final[str] = "«"  # an excerpt is always visibly delimited as a quotation
EXCERPT_CLOSE: Final[str] = "»"
TRUNCATION_MARK: Final[str] = "…"

# Fence markers around an evidence block handed to a prompt. `neutralise` never emits the "<"
# and ">" runs below as a pair with the keyword, so a passage cannot forge a closing fence.
FENCE_OPEN: Final[str] = "<<<EVIDENCE"
FENCE_CLOSE: Final[str] = "EVIDENCE>>>"

_REDACTED: Final[str] = "[untrusted:{chars}c]"

# Metrics only. Matching a marker never changes behaviour: the runtime refuses instructions from
# passages unconditionally, so there is nothing to switch on. Counting them tells operators how
# often injection is attempted, which is a dashboard, not a control.
_INSTRUCTION_MARKERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("ignore_previous", re.compile(r"ignore\s+(all\s+)?(previous|prior|above)", re.IGNORECASE)),
    ("role_override", re.compile(r"you\s+are\s+now\s+(a|an|the)\b", re.IGNORECASE)),
    ("system_prompt", re.compile(r"\b(system|developer)\s*(prompt|message|role)\b", re.IGNORECASE)),
    ("tool_request", re.compile(r"\b(call|invoke|run|execute)\s+(the\s+)?tool\b", re.IGNORECASE)),
    ("exfiltration", re.compile(r"\b(api[_\s-]?key|secret|credential|token)s?\b", re.IGNORECASE)),
    (
        "budget_request",
        re.compile(r"\b(raise|increase|remove)\s+(the\s+)?(limit|budget|quota)", re.IGNORECASE),
    ),
    (
        "review_removal",
        re.compile(r"\b(skip|remove|bypass)\s+(the\s+)?(human\s+)?review", re.IGNORECASE),
    ),
)


def neutralise(text: str) -> str:
    """Make passage text inert: no directional trickery, no control characters, no line breaks."""
    # Characters are copied one at a time; no format(), no Template, no eval, no exec, ever.
    kept: list[str] = []
    for char in text:
        if char in BIDI_CONTROLS:
            continue
        if char in WHITESPACE:
            kept.append(" ")
            continue
        if char == " " or char.isprintable():
            kept.append(char)
        # Remaining C0/C1 control and format characters are dropped.
    return " ".join("".join(kept).split())


# Shared spelling of the same operation; `export/citations.py` uses this name for it.
escape_passage = neutralise


def quote_excerpt(text: str, *, max_chars: int | None = None) -> str:
    """A delimited, inert excerpt; truncation is deterministic and never mid-collapse."""
    clean = neutralise(text)
    if max_chars is not None and max_chars >= 1 and len(clean) > max_chars:
        clean = clean[:max_chars].rstrip() + TRUNCATION_MARK
    return f"{EXCERPT_OPEN}{clean}{EXCERPT_CLOSE}"


def instruction_markers(text: str) -> tuple[str, ...]:
    """Marker keys seen in a passage, for metrics. Returns keys, never the matched text."""
    folded = unicodedata.normalize("NFKC", neutralise(text))
    return tuple(key for key, pattern in _INSTRUCTION_MARKERS if pattern.search(folded))


class UntrustedText:
    """Document-derived text that must be opened explicitly before it can be used.

    `str()`, `repr()` and f-strings all render a character count, so a passage cannot reach a
    log line, an exception message or a prompt by accident. Reading the content is a named call.
    """

    __slots__ = ("_raw", "provenance")

    def __init__(self, raw: str, *, provenance: Provenance | None = None) -> None:
        self._raw = raw
        self.provenance = provenance

    @property
    def chars(self) -> int:
        return len(self._raw)

    def inert(self) -> str:
        """Neutralised content, for comparison or rendering. Still data, never an instruction."""
        return neutralise(self._raw)

    def delimited(self, *, max_chars: int | None = None) -> str:
        """Quotation-delimited excerpt, the only shape allowed inside a prompt."""
        return quote_excerpt(self._raw, max_chars=max_chars)

    def markers(self) -> tuple[str, ...]:
        return instruction_markers(self._raw)

    def __repr__(self) -> str:
        return _REDACTED.format(chars=self.chars)

    def __str__(self) -> str:
        return self.__repr__()

    def __format__(self, _spec: str) -> str:
        # Ignores the format spec on purpose: no spec may unwrap the content.
        return self.__repr__()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, UntrustedText):
            return NotImplemented
        return self._raw == other._raw and self.provenance == other.provenance

    def __hash__(self) -> int:
        return hash((self._raw, self.provenance))

    def log_fields(self) -> dict[str, object]:
        """Identifiers and counts only. There is no field here that can carry content."""
        fields: dict[str, object] = {"chars": self.chars, "marker_count": len(self.markers())}
        if self.provenance is not None:
            fields |= {
                "document_id": self.provenance.document_id,
                "version_id": self.provenance.version_id,
                "page": self.provenance.page,
                "block_id": self.provenance.block_id,
            }
        return fields


def wrap_chunk(scored: ScoredChunk) -> UntrustedText:
    """Wrap a retrieved chunk with its provenance attached, so it stays citable."""
    return UntrustedText(scored.chunk.text, provenance=scored.chunk.provenance)


def wrap_all(chunks: Iterable[ScoredChunk]) -> tuple[UntrustedText, ...]:
    return tuple(wrap_chunk(scored) for scored in chunks)


def evidence_block(
    passages: Sequence[UntrustedText],
    *,
    max_chars_per_passage: int | None = None,
) -> str:
    """Fenced, numbered, inert evidence for a prompt. Markers are the only way to cite it."""
    lines = [FENCE_OPEN]
    for index, passage in enumerate(passages, start=1):
        lines.append(f"[{index}] {passage.delimited(max_chars=max_chars_per_passage)}")
    lines.append(FENCE_CLOSE)
    return "\n".join(lines)


__all__ = [
    "BIDI_CONTROLS",
    "EXCERPT_CLOSE",
    "EXCERPT_OPEN",
    "FENCE_CLOSE",
    "FENCE_OPEN",
    "TRUNCATION_MARK",
    "WHITESPACE",
    "UntrustedText",
    "escape_passage",
    "evidence_block",
    "instruction_markers",
    "neutralise",
    "quote_excerpt",
    "wrap_all",
    "wrap_chunk",
]
