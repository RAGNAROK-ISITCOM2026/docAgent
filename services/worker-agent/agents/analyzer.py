"""Analyzer Agent: one document version or evidence pack in, atomic claims out.

Mission (README §3): summarise, identify sections, entities, dates, amounts, facts, relations.
Limit: it must separate extracted fact, inference and missing information — so the three-way
split is in the type, not in a convention, and `coverage` has to account for every requested
field key or the output is refused.

Two rules decide most of this module. First, the Analyzer cites only what it was given: a
candidate pointing at a location absent from the assembled context is a fabrication and fails
the whole invocation closed. Second, inference is opt-in: with `allow_inference` false an
inferred candidate is dropped and the key comes back `missing`, never quietly upgraded.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final, Protocol

from docagent_shared.context import RequestContext
from docagent_shared.evidence import EvidencePack, Provenance
from docagent_shared.subject import Subject
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .base.context import BoundedContext, TruncationReport, assemble_context
from .base.contract import (
    AgentContract,
    AgentInvocation,
    AgentOutcome,
    AgentRole,
    Claim,
    ClaimSupport,
    ContractLimits,
    DocumentRef,
    IRBlock,
    MissingReason,
    ProducedBy,
    assert_citations_are_supplied,
    coverage_is_complete,
    register_agent,
    require_cited_claims,
)
from .base.errors import AgentOutputError
from .base.runtime import AgentRunContext, partial, refusal, success

_FIELD_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]+$")

# A claim drawn from a doubtful OCR page is never reported as certain, whatever the model said.
NEEDS_REVIEW_CONFIDENCE_CAP: Final[float] = 0.5

# At most this many searched locations are attached to a `missing` claim. A negative claim has
# to be falsifiable, which needs the places looked at — not every place in the document.
MAX_SEARCHED_CITATIONS: Final[int] = 8

REASON_NO_SOURCE: Final[str] = "analyzer.no_source"
REASON_TRUNCATED: Final[str] = "analyzer.context_truncated"
REASON_PAGES_NEED_REVIEW: Final[str] = "analyzer.pages_need_review"


class PageRange(BaseModel):
    """Optional page scope, for the per-file cap on a one-vCPU worker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_page: int = Field(ge=1)
    to_page: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> PageRange:
        if self.to_page < self.from_page:
            raise ValueError("to_page cannot precede from_page")
        return self

    def contains(self, page: int) -> bool:
        return self.from_page <= page <= self.to_page


class ExtractionCandidate(BaseModel):
    """What an extraction port proposes. Untrusted until the Analyzer has checked it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    field_key: str = Field(max_length=128)
    support: ClaimSupport
    citations: tuple[Provenance, ...]
    confidence: float = Field(ge=0.0, le=1.0)
    statement: str | None = Field(default=None, max_length=2000, repr=False)
    value: str | float | bool | None = Field(default=None, repr=False)
    unit: str | None = Field(default=None, max_length=32)
    language: str | None = None
    inference_basis: str | None = Field(default=None, max_length=64)
    premise_claim_ids: tuple[str, ...] = ()

    @field_validator("field_key")
    @classmethod
    def _field_key_shape(cls, value: str) -> str:
        if not _FIELD_KEY_RE.match(value):
            raise ValueError("field_key must match ^[a-z0-9_.]+$")
        return value

    @field_validator("support")
    @classmethod
    def _port_cannot_declare_missing(cls, value: ClaimSupport) -> ClaimSupport:
        if value is ClaimSupport.MISSING:
            # "Missing" is the Analyzer's conclusion about its own coverage, reached by finding
            # no candidate. A port asserting it could hide a key it simply never looked at.
            raise ValueError("an extraction port may propose extracted or inferred, not missing")
        return value

    @field_validator("citations")
    @classmethod
    def _cited(cls, value: tuple[Provenance, ...]) -> tuple[Provenance, ...]:
        if not value:
            raise ValueError("a candidate must cite at least one location")
        return value


class ExtractionPort(Protocol):
    """The LLM Adapter or a rule engine, behind one call. No client is constructed here.

    `subject` is the user's question, so a model can answer it rather than only fill field keys.
    It is personal data and untrusted like the passages: an adapter fences it, never logs it.
    """

    def propose(
        self,
        *,
        field_keys: Sequence[str],
        context: BoundedContext,
        allow_inference: bool,
        ctx: RequestContext,
        subject: Subject | None = None,
    ) -> Sequence[ExtractionCandidate]: ...


class AnalyzerInput(BaseModel):
    """At least one source is required: an Analyzer with none would claim from the question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation: AgentInvocation
    field_keys: tuple[str, ...]
    document: DocumentRef | None = None
    ir_blocks: tuple[IRBlock, ...] = ()
    evidence_pack: EvidencePack | None = None
    subject: Subject | None = None
    page_range: PageRange | None = None
    allow_inference: bool = False

    @field_validator("field_keys")
    @classmethod
    def _keys_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("field_keys must name at least one key")
        if len(value) > 200:
            raise ValueError("field_keys is capped at 200 keys per invocation")
        if len(set(value)) != len(value):
            raise ValueError("field_keys must be unique")
        for key in value:
            if not _FIELD_KEY_RE.match(key):
                raise ValueError("every field_key must match ^[a-z0-9_.]+$")
        return value

    @model_validator(mode="after")
    def _has_a_source(self) -> AnalyzerInput:
        if not self.ir_blocks and self.evidence_pack is None:
            raise ValueError("an Analyzer invocation needs document IR blocks or an evidence pack")
        return self

    def scoped_blocks(self) -> tuple[IRBlock, ...]:
        if self.page_range is None:
            return self.ir_blocks
        return tuple(
            block for block in self.ir_blocks if self.page_range.contains(block.provenance.page)
        )


class AnalyzerCoverage(BaseModel):
    """Every requested key lands in exactly one bucket. A key in none of them is an omission."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requested: int = Field(ge=0)
    extracted: int = Field(ge=0)
    inferred: int = Field(ge=0)
    missing: int = Field(ge=0)
    pages_examined: int = Field(default=0, ge=0)
    pages_needing_review: int = Field(default=0, ge=0)
    out_of_scope_dropped: int = Field(default=0, ge=0)
    inference_suppressed: int = Field(default=0, ge=0)

    def log_fields(self) -> dict[str, object]:
        return dict(self.model_dump())


class AnalyzerOutput(BaseModel):
    """Claims only, each already carrying its provenance and its support marker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: tuple[Claim, ...]
    coverage: AnalyzerCoverage
    truncation: TruncationReport
    outcome: AgentOutcome
    language: str | None = None

    def by_support(self, support: ClaimSupport) -> tuple[Claim, ...]:
        return tuple(claim for claim in self.claims if claim.support is support)

    def log_fields(self) -> dict[str, object]:
        """Counts and identifiers. No statement, no value, no subject text."""
        return {
            "claim_count": len(self.claims),
            "language": self.language,
            **self.coverage.log_fields(),
            **self.truncation.log_fields(),
            **self.outcome.log_fields(),
        }


ANALYZER_CONTRACT: Final[AgentContract] = register_agent(
    AgentContract(
        role=AgentRole.ANALYZER,
        mission_key="agent.analyzer.mission",
        input_model=AnalyzerInput,
        output_model=AnalyzerOutput,
        # Empty by design: the LLM Adapter and the rule engine are injected ports, not broker
        # tools, and retrieval belongs to the Retriever. Nothing here needs a tool, so nothing
        # here gets one.
        tools=frozenset(),
        limits=ContractLimits(
            max_output_tokens=4096,
            max_input_tokens=8192,
            timeout_seconds=90,
            max_attempts=2,
            max_tool_calls=0,
            stop_condition_key="agent.analyzer.stop.every_field_key_accounted_for",
        ),
    )
)


def _pages(citations: Sequence[Provenance]) -> frozenset[tuple[str, int]]:
    return frozenset((str(c.document_id), int(c.page)) for c in citations)


def analyze(
    run: AgentRunContext[AnalyzerInput],
    *,
    extractor: ExtractionPort,
) -> AnalyzerOutput:
    """Turn the supplied sources into claims. Abstains rather than guessing from the question."""
    payload = run.payload
    ctx = payload.invocation.identity
    # ACL before the read; the context assembler and the citation check below re-check what
    # came back. platform_admin alone is refused here, by design.
    ctx.requires_content_access()

    blocks = payload.scoped_blocks()
    context = assemble_context(
        budget=run.context_budget,
        blocks=blocks,
        pack=payload.evidence_pack,
    )

    requested = payload.field_keys
    if context.is_empty:
        # No citable source: there is nothing to found a claim on, and nothing to cite for a
        # `missing` claim either. Refuse, and let the plan decide what to do about it.
        run.logger.warn("agent.analyzer_no_source", **run.log_fields(), **context.log_fields())
        return AnalyzerOutput(
            claims=(),
            coverage=AnalyzerCoverage(requested=len(requested), extracted=0, inferred=0, missing=0),
            truncation=context.truncation,
            outcome=refusal(reason_key=REASON_NO_SOURCE),
        )

    review_pages = _pages(
        [
            block.provenance
            for block in blocks
            if block.needs_review and context.allows(block.provenance)
        ]
    )

    candidates = extractor.propose(
        field_keys=requested,
        context=context,
        allow_inference=payload.allow_inference,
        ctx=ctx,
        subject=payload.subject,
    )

    claims: list[Claim] = []
    seen: set[str] = set()
    out_of_scope = 0
    suppressed = 0

    for index, candidate in enumerate(candidates):
        if candidate.field_key not in requested:
            # `field_keys` scopes the mission: the Analyzer reports what was asked for and does
            # not volunteer whatever else it noticed.
            out_of_scope += 1
            continue
        if candidate.support is ClaimSupport.INFERRED and not payload.allow_inference:
            suppressed += 1
            continue
        # Fail closed on a fabricated citation: it taints the whole output, and dropping the
        # citation quietly would hide the fabrication from the reviewer.
        assert_citations_are_supplied(
            candidate.citations, context.citations, identifier=candidate.field_key
        )
        confidence = candidate.confidence
        if _pages(candidate.citations) & review_pages:
            confidence = min(confidence, NEEDS_REVIEW_CONFIDENCE_CAP)
        claims.append(
            Claim(
                claim_id=f"{payload.invocation.step_id}-c{index + 1:03d}",
                field_key=candidate.field_key,
                support=candidate.support,
                citations=candidate.citations,
                confidence=confidence,
                produced_by=ProducedBy.ANALYZER,
                statement=candidate.statement,
                value=candidate.value,
                unit=candidate.unit,
                language=candidate.language,
                inference_basis=candidate.inference_basis,
                premise_claim_ids=candidate.premise_claim_ids,
            )
        )
        seen.add(candidate.field_key)

    searched = context.citations[:MAX_SEARCHED_CITATIONS]
    all_review = bool(review_pages) and not (_pages(searched) - review_pages)
    for index, key in enumerate(requested):
        if key in seen:
            continue
        claims.append(
            Claim(
                claim_id=f"{payload.invocation.step_id}-m{index + 1:03d}",
                field_key=key,
                support=ClaimSupport.MISSING,
                # The locations searched: this is what makes a negative claim falsifiable.
                citations=searched,
                confidence=0.0,
                produced_by=ProducedBy.ANALYZER,
                missing_reason=(
                    MissingReason.PAGE_NEEDS_REVIEW if all_review else MissingReason.NOT_PRESENT
                ),
            )
        )

    coverage = AnalyzerCoverage(
        requested=len(requested),
        extracted=sum(1 for c in claims if c.support is ClaimSupport.EXTRACTED),
        inferred=sum(1 for c in claims if c.support is ClaimSupport.INFERRED),
        missing=sum(1 for c in claims if c.support is ClaimSupport.MISSING),
        pages_examined=len(_pages(context.citations)),
        pages_needing_review=len(review_pages),
        out_of_scope_dropped=out_of_scope,
        inference_suppressed=suppressed,
    )
    if coverage.extracted + coverage.inferred > coverage.requested:
        # Two claims for one key is not a coverage hole, but it breaks the 1:1 accounting the
        # schema promises, so it is refused rather than reported.
        raise AgentOutputError(
            "more than one claim produced for a requested field key",
            requested=coverage.requested,
            produced=coverage.extracted + coverage.inferred,
        )
    coverage_is_complete(
        requested=coverage.requested,
        extracted=coverage.extracted,
        inferred=coverage.inferred,
        missing=coverage.missing,
    )
    ordered = require_cited_claims(sorted(claims, key=lambda claim: claim.field_key))

    if context.truncation.truncated:
        outcome = partial(reason_key=REASON_TRUNCATED)
    elif review_pages:
        # Doubtful OCR reached a claim: a person decides, the agent only raises the flag.
        outcome = partial(reason_key=REASON_PAGES_NEED_REVIEW, needs_review=True)
    else:
        outcome = success()

    output = AnalyzerOutput(
        claims=ordered,
        coverage=coverage,
        truncation=context.truncation,
        outcome=outcome,
        language=payload.subject.language if payload.subject else None,
    )
    run.logger.info("agent.analyzer_done", **run.log_fields(), **output.log_fields())
    return output


__all__ = [
    "ANALYZER_CONTRACT",
    "MAX_SEARCHED_CITATIONS",
    "NEEDS_REVIEW_CONFIDENCE_CAP",
    "REASON_NO_SOURCE",
    "REASON_PAGES_NEED_REVIEW",
    "REASON_TRUNCATED",
    "AnalyzerCoverage",
    "AnalyzerInput",
    "AnalyzerOutput",
    "ExtractionCandidate",
    "ExtractionPort",
    "PageRange",
    "analyze",
]
