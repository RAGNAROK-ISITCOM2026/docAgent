"""Semantic, provenance-bound chunking of a validated Document IR (strategy `semantic-block-v1`)."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Sequence
from enum import StrEnum
from typing import ClassVar

from docagent_shared.context import RequestContext
from docagent_shared.errors import DocAgentError, TenantIsolationError
from docagent_shared.evidence import Chunk, Provenance, Sensitivity
from docagent_shared.ids import ChunkId, DocumentId, TenantId, VersionId
from docagent_shared.ports import LoggerPort
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CHUNKING_STRATEGY_ID",
    "MAX_CHUNKS_PER_DOCUMENT",
    "BlockKind",
    "ChunkingError",
    "DocumentBlock",
    "chunk_document",
    "estimate_tokens",
    "split_sentences",
]

# Bumped whenever the algorithm changes; part of every chunk_id so a reindex is reproducible.
CHUNKING_STRATEGY_ID = "semantic-block-v1"

# Bounds the worst case on an adversarial document; the worker has 768 MB.
MAX_CHUNKS_PER_DOCUMENT = 20_000


class ChunkingError(DocAgentError):
    """A block cannot be chunked without losing provenance or breaking a limit."""

    code: ClassVar[str] = "chunking_refused"


class BlockKind(StrEnum):
    PARAGRAPH = "paragraph"
    HEADING = "heading"
    TABLE = "table"
    LIST = "list"
    CAPTION = "caption"


class DocumentBlock(BaseModel):
    """One Document IR block. Local type: the shared contract has no block model yet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    document_id: DocumentId
    version_id: VersionId
    content_hash: str
    page: int = Field(ge=1)
    block_id: str
    text: str
    heading: str | None = None
    kind: BlockKind = BlockKind.PARAGRAPH
    sensitivity: Sensitivity | None = None  # unknown sensitivity is treated as Sensitive


_PROVENANCE_FIELDS = ("document_id", "version_id", "content_hash", "block_id")


# --------------------------------------------------------------------------- tokens

# Script ranges, not a language tag: a block may mix French and Arabic.
_ARABIC_RANGES = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x0870, 0x089F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)
_CJK_RANGES = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
)

_LATIN_CHARS_PER_TOKEN = 4
_ARABIC_CHARS_PER_TOKEN = 2


def _in_ranges(ch: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    code = ord(ch)
    return any(low <= code <= high for low, high in ranges)


def _word_tokens(word: str) -> int:
    latin = arabic = cjk = other = 0
    for ch in word:
        if _in_ranges(ch, _ARABIC_RANGES):
            arabic += 1
        elif _in_ranges(ch, _CJK_RANGES):
            cjk += 1
        elif ch.isalnum():
            latin += 1
        elif ch.isspace():
            continue
        else:
            other += 1  # punctuation and symbols cost about one token each
    tokens = (
        -(-latin // _LATIN_CHARS_PER_TOKEN) + -(-arabic // _ARABIC_CHARS_PER_TOKEN) + cjk + other
    )
    return max(1, tokens)


def estimate_tokens(text: str) -> int:
    """Deterministic, dependency-free token estimate; rounds every word up, so it over-counts."""
    return sum(_word_tokens(word) for word in text.split())


# ------------------------------------------------------------------- sentence split

# Latin plus Arabic full stop, question mark, triple-dot.
_HARD_TERMINATORS = frozenset(".!?…۔؟؞‽")
# Weak boundaries, used only when one sentence still exceeds the budget.
_SOFT_TERMINATORS = frozenset(",;:،؛:—–")
# Closing punctuation belongs to the sentence that ends.
_TRAILING = frozenset('"»”’‘“«)]}…')

# Lowercased French abbreviations that do not end a sentence.
_ABBREVIATIONS = frozenset(
    {
        "m",
        "mm",
        "mme",
        "mmes",
        "mr",
        "dr",
        "drs",
        "prof",
        "art",
        "arts",
        "al",
        "cf",
        "ex",
        "p",
        "pp",
        "fig",
        "no",
        "nos",
        "vol",
        "chap",
        "env",
        "av",
        "bd",
        "st",
        "ste",
        "ed",
        "ibid",
        "op",
        "tel",
        "ref",
        "min",
        "max",
        "janv",
        "fevr",
        "avr",
        "juil",
        "sept",
        "oct",
        "nov",
        "dec",
    }
)


def _preceding_word(text: str, dot_index: int) -> str:
    start = dot_index
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "'’"):
        start -= 1
    return text[start:dot_index]


def _is_false_boundary(text: str, index: int) -> bool:
    if text[index] != ".":
        return False
    word = _preceding_word(text, index)
    if not word:
        return False
    if len(word) == 1 and word.isalpha():
        return True  # initial such as "J. Dupont"
    stripped = "".join(c for c in word.casefold() if c.isalpha())
    return stripped in _ABBREVIATIONS


def split_sentences(text: str) -> list[str]:
    """Split on French and Arabic sentence terminators. Slices only: never reorders RTL text."""
    pieces: list[str] = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        if text[index] not in _HARD_TERMINATORS:
            index += 1
            continue
        if _is_false_boundary(text, index):
            index += 1
            continue
        end = index + 1
        while end < length and (text[end] in _HARD_TERMINATORS or text[end] in _TRAILING):
            end += 1
        if end < length and not text[end].isspace():
            index = end  # "3.14" or "a.b": not a boundary
            continue
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        start = end
        index = end
    tail = text[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def _split_on_soft(text: str) -> list[str]:
    pieces: list[str] = []
    start = 0
    for index, ch in enumerate(text):
        if ch in _SOFT_TERMINATORS and index + 1 < len(text) and text[index + 1].isspace():
            piece = text[start : index + 1].strip()
            if piece:
                pieces.append(piece)
            start = index + 1
    tail = text[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def _split_on_words(text: str, max_tokens: int) -> list[str]:
    pieces: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for word in text.split():
        word_tokens = _word_tokens(word)
        if current and current_tokens + word_tokens > max_tokens:
            pieces.append(" ".join(current))
            current, current_tokens = [], 0
        current.append(word)
        current_tokens += word_tokens
    if current:
        pieces.append(" ".join(current))
    return pieces


def _fit(pieces: Sequence[str], max_tokens: int) -> list[str]:
    """Break any piece still over budget: soft boundaries first, then whole words."""
    fitted: list[str] = []
    for piece in pieces:
        if estimate_tokens(piece) <= max_tokens:
            fitted.append(piece)
            continue
        for soft in _split_on_soft(piece) or [piece]:
            if estimate_tokens(soft) <= max_tokens:
                fitted.append(soft)
            else:
                fitted.extend(_split_on_words(soft, max_tokens))
    return [piece for piece in fitted if piece]


def _units(block: DocumentBlock, max_tokens: int) -> list[str]:
    text = block.text.strip()
    if not text:
        return []
    if estimate_tokens(text) <= max_tokens:
        return [text]  # a paragraph or table that fits stays whole
    if block.kind is BlockKind.TABLE:
        rows = [row.strip() for row in text.splitlines() if row.strip()]
        return _fit(rows, max_tokens)  # a table is split between rows, never inside one
    return _fit(split_sentences(text) or [text], max_tokens)


def _pack(units: Sequence[str], max_tokens: int, overlap_tokens: int) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for unit in units:
        unit_tokens = estimate_tokens(unit)
        if current and current_tokens + unit_tokens > max_tokens:
            groups.append(current)
            current = _overlap_tail(current, overlap_tokens, max_tokens - unit_tokens)
            current_tokens = sum(estimate_tokens(piece) for piece in current)
        current.append(unit)
        current_tokens += unit_tokens
    if current:
        groups.append(current)
    return groups


def _overlap_tail(group: Sequence[str], overlap_tokens: int, room: int) -> list[str]:
    """Carry whole trailing units over, for continuity only: overlap never splits a sentence."""
    budget = min(overlap_tokens, max(room, 0))
    tail: list[str] = []
    total = 0
    for piece in reversed(group):
        piece_tokens = estimate_tokens(piece)
        if total + piece_tokens > budget:
            break
        tail.insert(0, piece)
        total += piece_tokens
    return tail


# -------------------------------------------------------------------- provenance


def _provenance(block: DocumentBlock) -> Provenance:
    for field in _PROVENANCE_FIELDS:
        value = getattr(block, field)
        if not str(value).strip():
            raise ChunkingError(
                "block provenance field is empty; chunk refused",
                field=field,
                document_id=block.document_id,
                block_id=block.block_id,
            )
    if block.page < 1:
        raise ChunkingError(
            "block page must be >= 1",
            document_id=block.document_id,
            block_id=block.block_id,
        )
    return Provenance(
        document_id=block.document_id,
        version_id=block.version_id,
        content_hash=block.content_hash,
        page=block.page,
        block_id=block.block_id,
    )


def _assert_provenance(chunk: Chunk) -> None:
    provenance = chunk.provenance
    if provenance is None:
        raise ChunkingError("chunk carries no provenance", chunk_id=chunk.chunk_id)
    for field in _PROVENANCE_FIELDS:
        if not str(getattr(provenance, field)).strip():
            raise ChunkingError(
                "chunk is missing a provenance field", chunk_id=chunk.chunk_id, field=field
            )
    if provenance.page < 1:
        raise ChunkingError("chunk has no page number", chunk_id=chunk.chunk_id)


def _chunk_id(block: DocumentBlock, sequence: int, text: str) -> ChunkId:
    digest = hashlib.sha256()
    for part in (
        CHUNKING_STRATEGY_ID,
        str(block.tenant_id),
        str(block.document_id),
        str(block.version_id),
        block.content_hash,
        str(block.page),
        block.block_id,
        str(sequence),
        text,
    ):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x1f")
    return ChunkId(digest.hexdigest()[:32])


# ------------------------------------------------------------------------ public


def chunk_document(
    blocks: Sequence[DocumentBlock],
    *,
    ctx: RequestContext,
    max_tokens: int,
    overlap_tokens: int,
    logger: LoggerPort | None = None,
) -> list[Chunk]:
    """Chunk Document IR blocks into provenance-bound chunks, deterministically."""
    if max_tokens < 1:
        raise ChunkingError("max_tokens must be >= 1")
    if overlap_tokens < 0:
        raise ChunkingError("overlap_tokens must be >= 0")
    if overlap_tokens >= max_tokens:
        raise ChunkingError("overlap_tokens must be smaller than max_tokens")

    started = time.perf_counter()
    chunks: list[Chunk] = []
    for block in blocks:
        if block.tenant_id != ctx.tenant_id:
            raise TenantIsolationError(
                "block tenant_id does not match the request context",
                document_id=block.document_id,
                block_id=block.block_id,
                correlation_id=ctx.correlation_id,
            )
        provenance = _provenance(block)
        separator = "\n" if block.kind is BlockKind.TABLE else " "
        # No merging across blocks: Provenance holds one page and one block_id, so a
        # multi-block chunk could not cite all its sources.
        groups = _pack(_units(block, max_tokens), max_tokens, overlap_tokens)
        for sequence, group in enumerate(groups):
            text = separator.join(group)
            chunk = Chunk(
                chunk_id=_chunk_id(block, sequence, text),
                tenant_id=ctx.tenant_id,
                text=text,
                provenance=provenance,
                token_count=estimate_tokens(text),
                # Sensitivity.resolve fails closed: an unlabelled block becomes SENSITIVE.
                sensitivity=Sensitivity.resolve(block.sensitivity),
            )
            _assert_provenance(chunk)
            chunks.append(chunk)
            if len(chunks) > MAX_CHUNKS_PER_DOCUMENT:
                raise ChunkingError(
                    "document exceeds the chunk cap; indexing refused",
                    document_id=block.document_id,
                    chunk_cap=MAX_CHUNKS_PER_DOCUMENT,
                )

    if logger is not None:
        logger.info(
            "rag.chunking.completed",
            correlation_id=ctx.correlation_id,
            run_id=ctx.run_id,
            tenant_id=ctx.tenant_id,
            corpus_id=ctx.corpus_id,
            strategy_id=CHUNKING_STRATEGY_ID,
            block_count=len(blocks),
            chunk_count=len(chunks),
            token_total=sum(chunk.token_count for chunk in chunks),
            max_tokens=max_tokens,
            overlap_tokens=overlap_tokens,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
    return chunks
