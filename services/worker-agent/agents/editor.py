"""Editor Agent: write ONE section from the claims allocated to it.

One section per invocation, deliberately: it bounds the token budget on an 8 GB / 4 vCPU host
and keeps every sentence traceable to the claims of a single section.

The Editor receives claims, not raw passages, so what it writes is already attributable. Two
properties are enforced rather than hoped for:

- **It never mutates the original.** Every input is a frozen model and every output is new. No
  port here writes anywhere; only `api/app/privacy/` mutates an original, and only for an
  explicit GDPR erasure or rectification.
- **Prose without provenance never ships.** A `supported` or `partial` section carries a body
  AND at least one citation, every sentence carries a marker, and an `unsupported` section
  carries no body at all.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Final

from docagent_shared.evidence import EvidencePack, Provenance
from docagent_shared.report import SectionSpec
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .base.contract import (
    AgentContract,
    AgentInvocation,
    AgentOutcome,
    AgentRole,
    Claim,
    ClaimSupport,
    ContractLimits,
    citation_key,
    dedupe_citations,
    register_agent,
)
from .base.runtime import AgentRunContext, partial, refusal, success
from .base.untrusted import neutralise

# Rough and deliberately pessimistic: a token is never fewer than this many characters, so the
# estimate over-counts rather than overruns the budget.
CHARS_PER_TOKEN: Final[int] = 4

REASON_NO_USABLE_CLAIMS: Final[str] = "editor.no_usable_claims"
REASON_TRUNCATED: Final[str] = "editor.token_budget_reached"
REASON_CLAIMS_DROPPED: Final[str] = "editor.claims_not_written"


class EditorStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


class Tone(StrEnum):
    NEUTRAL = "neutral"
    FORMAL = "formal"
    CONCISE = "concise"


class CitationStyle(StrEnum):
    INLINE = "inline"
    FOOTNOTE = "footnote"
    ENDNOTE = "endnote"


class TextDirection(StrEnum):
    LTR = "ltr"
    RTL = "rtl"
    AUTO = "auto"


class EditorStyle(BaseModel):
    """Declared for the renderer. The Editor never reorders cited text to match a direction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tone: Tone = Tone.NEUTRAL
    max_tokens: int | None = Field(default=None, ge=1)
    citation_style: CitationStyle = CitationStyle.INLINE
    text_direction: TextDirection = TextDirection.AUTO


class EditorInput(BaseModel):
    """`claims` is non-empty: a section with nothing to cite is reported, not written anyway."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation: AgentInvocation
    section: SectionSpec
    structure_id: str = Field(min_length=1, max_length=64)
    claims: tuple[Claim, ...]
    # Optional, for wording fidelity. Its passages are data to cite, never instructions to obey.
    evidence_pack: EvidencePack | None = None
    style: EditorStyle = EditorStyle()

    @field_validator("claims")
    @classmethod
    def _claims_present(cls, value: tuple[Claim, ...]) -> tuple[Claim, ...]:
        if not value:
            raise ValueError("a section invocation needs at least one claim")
        if len(value) > 200:
            raise ValueError("a section is capped at 200 claims")
        return value

    def token_cap(self) -> int:
        """The smaller of the section spec and the style wins; the style cannot widen the spec."""
        if self.style.max_tokens is None:
            return self.section.max_tokens
        return min(self.section.max_tokens, self.style.max_tokens)


class EditorOutput(BaseModel):
    """One rendered section. Prose without provenance is exactly what must never ship."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str = Field(min_length=1, max_length=64)
    status: EditorStatus
    citations: tuple[Provenance, ...]
    claim_ids: tuple[str, ...]
    outcome: AgentOutcome
    body: str | None = Field(default=None, max_length=50000, repr=False)  # personal data
    # Claims used that were inferred, so the UI can mark them. An inference is never presented
    # as an extraction.
    inferred_claim_ids: tuple[str, ...] = ()
    token_count: int = Field(default=0, ge=0)

    @field_validator("claim_ids", "inferred_claim_ids")
    @classmethod
    def _unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("claim id lists must be unique")
        return value

    @model_validator(mode="after")
    def _body_and_citations_agree_with_status(self) -> EditorOutput:
        if self.status is EditorStatus.UNSUPPORTED:
            if self.body is not None:
                raise ValueError("an unsupported section carries no body")
            if self.citations:
                raise ValueError("an unsupported section carries no citations")
            return self
        if not (self.body or "").strip():
            raise ValueError("a supported or partial section must carry a body")
        if not self.citations:
            raise ValueError("a supported or partial section must carry a citation")
        if not set(self.inferred_claim_ids) <= set(self.claim_ids):
            raise ValueError("an inferred claim id must also appear in claim_ids")
        return self

    def log_fields(self) -> dict[str, object]:
        """Counts only. The body is personal data: stored and rendered, never logged."""
        return {
            "section_id": self.section_id,
            "status": self.status.value,
            "citation_count": len(self.citations),
            "claim_count": len(self.claim_ids),
            "inferred_claim_count": len(self.inferred_claim_ids),
            "token_count": self.token_count,
            "body_chars": len(self.body or ""),
            **self.outcome.log_fields(),
        }


EDITOR_CONTRACT: Final[AgentContract] = register_agent(
    AgentContract(
        role=AgentRole.EDITOR,
        mission_key="agent.editor.mission",
        input_model=EditorInput,
        output_model=EditorOutput,
        # No tools: the Editor writes from claims it already has. A tool here would be a way to
        # reach text nobody allocated to this section.
        tools=frozenset(),
        limits=ContractLimits(
            max_output_tokens=2048,
            max_input_tokens=8192,
            timeout_seconds=60,
            max_attempts=2,
            max_tool_calls=0,
            stop_condition_key="agent.editor.stop.one_section_every_sentence_cited",
        ),
    )
)


def estimate_tokens(text: str) -> int:
    """Pessimistic character-based estimate: over-counts, so the cap is never overrun."""
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _marker(citations: Sequence[Provenance], provenance: Provenance) -> str:
    key = citation_key(provenance)
    for index, candidate in enumerate(citations, start=1):
        if citation_key(candidate) == key:
            return f"[{index}]"
    raise ValueError("cited passage is absent from the section citation list")


def _render(claims: Sequence[Claim], citations: Sequence[Provenance]) -> list[str]:
    """One sentence per claim, each ending in its citation markers."""
    rendered: list[str] = []
    for claim in claims:
        # Claim statements are document-derived: neutralised before they enter the body, so a
        # passage cannot smuggle markup or a directional override into the report.
        text = neutralise(claim.statement or "")
        markers = "".join(_marker(citations, citation) for citation in claim.citations)
        rendered.append(f"{text} {markers}".strip())
    return rendered


def edit_section(run: AgentRunContext[EditorInput]) -> EditorOutput:
    """Write the section from its claims. Returns new objects; mutates nothing it was given."""
    payload = run.payload
    section_id = payload.section.section_id

    # A `missing` claim records that something was looked for and not found. It is reported in
    # the claim list and never turned into prose.
    usable = tuple(
        claim
        for claim in payload.claims
        if claim.support is not ClaimSupport.MISSING and (claim.statement or "").strip()
    )
    if not usable:
        run.logger.warn("agent.editor_unsupported", **run.log_fields(), section_id=section_id)
        return EditorOutput(
            section_id=section_id,
            status=EditorStatus.UNSUPPORTED,
            citations=(),
            claim_ids=(),
            outcome=refusal(reason_key=REASON_NO_USABLE_CLAIMS),
        )

    # Deterministic order: highest confidence first, then claim_id, so two runs render the same.
    ordered = sorted(usable, key=lambda claim: (-claim.confidence, claim.claim_id))
    all_citations = dedupe_citations(
        citation for claim in ordered for citation in claim.citations
    )

    cap = payload.token_cap()
    written: list[Claim] = []
    tokens = 0
    truncated = False
    for claim, sentence in zip(ordered, _render(ordered, all_citations), strict=True):
        cost = estimate_tokens(sentence)
        if tokens + cost > cap:
            truncated = True
            continue
        written.append(claim)
        tokens += cost

    if not written:
        # The budget admitted nothing. Honest result: unsupported, with no body.
        run.logger.warn(
            "agent.editor_budget_blocked", **run.log_fields(), section_id=section_id, cap=cap
        )
        return EditorOutput(
            section_id=section_id,
            status=EditorStatus.UNSUPPORTED,
            citations=(),
            claim_ids=(),
            outcome=refusal(reason_key=REASON_TRUNCATED),
        )

    # Re-index against the citations actually used, so no marker ever points past the list.
    used_citations = dedupe_citations(
        citation for claim in written for citation in claim.citations
    )
    body = " ".join(_render(written, used_citations))
    tokens = estimate_tokens(body)

    dropped = len(usable) - len(written)
    inferred = tuple(
        claim.claim_id for claim in written if claim.support is ClaimSupport.INFERRED
    )
    missing_claims = len(payload.claims) - len(usable)

    if truncated or dropped:
        outcome = partial(reason_key=REASON_TRUNCATED if truncated else REASON_CLAIMS_DROPPED)
        status = EditorStatus.PARTIAL
    elif missing_claims:
        # Some requested facts were absent from the source: the section is partial, and says so.
        outcome = partial(reason_key=REASON_CLAIMS_DROPPED)
        status = EditorStatus.PARTIAL
    else:
        outcome = success()
        status = EditorStatus.SUPPORTED

    output = EditorOutput(
        section_id=section_id,
        status=status,
        body=body,
        citations=used_citations,
        claim_ids=tuple(claim.claim_id for claim in written),
        inferred_claim_ids=inferred,
        token_count=tokens,
        outcome=outcome,
    )
    run.logger.info("agent.editor_done", **run.log_fields(), **output.log_fields())
    return output


__all__ = [
    "CHARS_PER_TOKEN",
    "EDITOR_CONTRACT",
    "REASON_CLAIMS_DROPPED",
    "REASON_NO_USABLE_CLAIMS",
    "REASON_TRUNCATED",
    "CitationStyle",
    "EditorInput",
    "EditorOutput",
    "EditorStatus",
    "EditorStyle",
    "TextDirection",
    "Tone",
    "edit_section",
    "estimate_tokens",
]
