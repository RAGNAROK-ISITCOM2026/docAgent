"""Bounded context: what may enter a prompt, how much of it, and what was cut.

Truncation is always reported, never hidden. A dropped passage that nobody records turns into a
confidently incomplete answer, which is worse than a visibly partial one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from docagent_shared.evidence import EvidencePack, Provenance, ScoredChunk, Sensitivity
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contract import IRBlock, citation_key, dedupe_citations
from .errors import ContextBudgetError
from .untrusted import UntrustedText, evidence_block, wrap_chunk

# One prompt must not monopolise a 4-vCPU worker, so the defaults are small on purpose.
DEFAULT_MAX_BLOCKS: Final[int] = 60
DEFAULT_MAX_CHUNKS: Final[int] = 24
DEFAULT_MAX_CHARS_PER_PASSAGE: Final[int] = 1200

# Reason keys for everything the budget can cut. A truncation without a key is not reportable.
REASON_UNCITABLE: Final[str] = "context.dropped_uncitable"
REASON_BLOCK_CAP: Final[str] = "context.dropped_block_cap"
REASON_CHUNK_CAP: Final[str] = "context.dropped_chunk_cap"
REASON_TOKEN_CAP: Final[str] = "context.dropped_token_cap"


class ContextBudget(BaseModel):
    """Per-agent input ceiling. Imposed by the orchestrator; an agent cannot widen it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_blocks: int = Field(default=DEFAULT_MAX_BLOCKS, ge=0)
    max_chunks: int = Field(default=DEFAULT_MAX_CHUNKS, ge=0)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_chars_per_passage: int = Field(default=DEFAULT_MAX_CHARS_PER_PASSAGE, ge=1)

    @model_validator(mode="after")
    def _something_can_enter(self) -> ContextBudget:
        if self.max_blocks == 0 and self.max_chunks == 0:
            # A budget admitting nothing would make every agent abstain for the wrong reason.
            raise ContextBudgetError("a context budget must admit blocks or chunks")
        return self

    def narrowed_to(self, *, max_input_tokens: int | None) -> ContextBudget:
        """Tighten only. Passing a larger token ceiling leaves the budget unchanged."""
        if max_input_tokens is None:
            return self
        current = self.max_input_tokens
        resolved = max_input_tokens if current is None else min(current, max_input_tokens)
        return self.model_copy(update={"max_input_tokens": resolved})

    def log_fields(self) -> dict[str, object]:
        return {
            "max_blocks": self.max_blocks,
            "max_chunks": self.max_chunks,
            "max_input_tokens": self.max_input_tokens,
            "max_chars_per_passage": self.max_chars_per_passage,
        }


class TruncationReport(BaseModel):
    """Exactly what the budget cut. Goes into the agent output, not only into a log line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    blocks_admitted: int = Field(default=0, ge=0)
    chunks_admitted: int = Field(default=0, ge=0)
    blocks_dropped: int = Field(default=0, ge=0)
    chunks_dropped: int = Field(default=0, ge=0)
    uncitable_dropped: int = Field(default=0, ge=0)
    tokens_admitted: int = Field(default=0, ge=0)
    tokens_dropped: int = Field(default=0, ge=0)
    reason_keys: tuple[str, ...] = ()

    @property
    def truncated(self) -> bool:
        return bool(self.blocks_dropped or self.chunks_dropped or self.uncitable_dropped)

    def log_fields(self) -> dict[str, object]:
        return {
            "blocks_admitted": self.blocks_admitted,
            "chunks_admitted": self.chunks_admitted,
            "blocks_dropped": self.blocks_dropped,
            "chunks_dropped": self.chunks_dropped,
            "uncitable_dropped": self.uncitable_dropped,
            "tokens_admitted": self.tokens_admitted,
            "tokens_dropped": self.tokens_dropped,
            "truncated": self.truncated,
            "reason_keys": list(self.reason_keys),
        }


def is_citable(provenance: Provenance | None) -> bool:
    """A passage that cannot be cited must not enter a prompt: nothing could attribute it."""
    if provenance is None:
        return False
    try:
        complete = all(
            bool(str(getattr(provenance, attribute)).strip())
            for attribute in ("document_id", "version_id", "content_hash", "block_id")
        )
        return complete and int(provenance.page) >= 1
    except (AttributeError, TypeError, ValueError):
        return False


class BoundedContext:
    """The admitted passages, their citations and the truncation report. Content stays wrapped."""

    __slots__ = ("_allowed", "citations", "passages", "sensitivity", "truncation")

    def __init__(
        self,
        *,
        passages: Sequence[UntrustedText],
        citations: Sequence[Provenance],
        truncation: TruncationReport,
        sensitivity: Sensitivity,
    ) -> None:
        self.passages = tuple(passages)
        self.citations = tuple(citations)
        self.truncation = truncation
        self.sensitivity = sensitivity
        self._allowed = frozenset(citation_key(citation) for citation in self.citations)

    @property
    def is_empty(self) -> bool:
        return not self.passages

    def allows(self, provenance: Provenance) -> bool:
        """True when this exact location was supplied; the fabricated-citation check uses it."""
        return citation_key(provenance) in self._allowed

    def prompt_block(self, *, max_chars_per_passage: int | None = None) -> str:
        """Fenced, inert evidence. The only shape in which content may reach a prompt."""
        return evidence_block(self.passages, max_chars_per_passage=max_chars_per_passage)

    def passage_for(self, provenance: Provenance) -> UntrustedText | None:
        key = citation_key(provenance)
        for passage in self.passages:
            if passage.provenance is not None and citation_key(passage.provenance) == key:
                return passage
        return None

    def __repr__(self) -> str:
        return (
            f"BoundedContext(passages={len(self.passages)}, citations={len(self.citations)}, "
            f"truncated={self.truncation.truncated}, sensitivity={self.sensitivity.value!r})"
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "passage_count": len(self.passages),
            "citation_count": len(self.citations),
            "sensitivity": self.sensitivity.value,
            **self.truncation.log_fields(),
        }


def assemble_context(
    *,
    budget: ContextBudget,
    blocks: Sequence[IRBlock] = (),
    pack: EvidencePack | None = None,
    section_id: str | None = None,
) -> BoundedContext:
    """Admit blocks then evidence, in deterministic order, up to the budget. Report every cut."""
    reasons: list[str] = []
    passages: list[UntrustedText] = []
    citations: list[Provenance] = []
    sensitivities: list[object] = []

    blocks_admitted = blocks_dropped = uncitable = 0
    chunks_admitted = chunks_dropped = 0
    tokens_admitted = tokens_dropped = 0
    token_cut = False

    def over_token_cap(extra: int) -> bool:
        cap = budget.max_input_tokens
        return cap is not None and tokens_admitted + extra > cap

    for block in blocks:
        if not is_citable(block.provenance):
            uncitable += 1
            continue
        if blocks_admitted >= budget.max_blocks:
            blocks_dropped += 1
            tokens_dropped += block.token_count
            continue
        if over_token_cap(block.token_count):
            blocks_dropped += 1
            tokens_dropped += block.token_count
            token_cut = True
            continue
        passages.append(UntrustedText(block.text, provenance=block.provenance))
        citations.append(block.provenance)
        blocks_admitted += 1
        tokens_admitted += block.token_count

    scored: tuple[ScoredChunk, ...] = ()
    if pack is not None:
        # for_section falls back to the whole ranked pack, so ordering is deterministic either way.
        scored = pack.for_section(section_id) if section_id else pack.ranked()

    for candidate in scored:
        chunk = candidate.chunk
        if not is_citable(chunk.provenance):
            uncitable += 1
            continue
        if chunks_admitted >= budget.max_chunks:
            chunks_dropped += 1
            tokens_dropped += chunk.token_count
            continue
        if over_token_cap(chunk.token_count):
            chunks_dropped += 1
            tokens_dropped += chunk.token_count
            token_cut = True
            continue
        passages.append(wrap_chunk(candidate))
        citations.append(chunk.provenance)
        sensitivities.append(chunk.sensitivity)
        chunks_admitted += 1
        tokens_admitted += chunk.token_count

    if uncitable:
        reasons.append(REASON_UNCITABLE)
    if blocks_dropped:
        reasons.append(REASON_BLOCK_CAP)
    if chunks_dropped:
        reasons.append(REASON_CHUNK_CAP)
    if token_cut:
        reasons.append(REASON_TOKEN_CAP)

    report = TruncationReport(
        blocks_admitted=blocks_admitted,
        chunks_admitted=chunks_admitted,
        blocks_dropped=blocks_dropped,
        chunks_dropped=chunks_dropped,
        uncitable_dropped=uncitable,
        tokens_admitted=tokens_admitted,
        tokens_dropped=tokens_dropped,
        reason_keys=tuple(dict.fromkeys(reasons)),
    )
    return BoundedContext(
        passages=passages,
        citations=dedupe_citations(citations),
        truncation=report,
        # Unknown or empty resolves to SENSITIVE: the context inherits the strictest level it holds.
        sensitivity=Sensitivity.strictest(sensitivities),
    )


__all__ = [
    "DEFAULT_MAX_BLOCKS",
    "DEFAULT_MAX_CHARS_PER_PASSAGE",
    "DEFAULT_MAX_CHUNKS",
    "REASON_BLOCK_CAP",
    "REASON_CHUNK_CAP",
    "REASON_TOKEN_CAP",
    "REASON_UNCITABLE",
    "BoundedContext",
    "ContextBudget",
    "TruncationReport",
    "assemble_context",
    "is_citable",
]
