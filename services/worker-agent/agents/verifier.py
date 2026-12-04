"""Verifier Agent: does this section say only what its claims and citations support?

The verifier is the last gate before a human, so it is deliberately the least powerful agent
here. It may DEMOTE — supported to partial, partial to unsupported, anything to contradicted —
and it may never promote. `ClaimVerdict` has no `support` and no `inference_basis` field, so an
inferred claim cannot be laundered into an extracted one at the final step, and
`assert_no_promotion` re-checks the ladder before the output leaves.

It approves nothing. `requires_human_review` is raised when anything is contradicted or
uncited, and there is no field anywhere below that lowers it.

A contradiction is a finding, not a weak degree of support, so it is not reduced against the
other cited passages: one contradicting passage decides the claim even when another supports it.
Only an injected `SupportCheckPort` can assert one — the built-in `_match` is token overlap and
cannot distinguish denial from silence.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Final, Protocol

from docagent_shared.evidence import EvidencePack, Provenance
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .base.contract import (
    AgentContract,
    AgentInvocation,
    AgentOutcome,
    AgentRole,
    Claim,
    ClaimSupport,
    ContractLimits,
    Verification,
    citation_key,
    dedupe_citations,
    register_agent,
)
from .base.errors import AgentOutputError
from .base.runtime import AgentRunContext, success
from .base.untrusted import neutralise

# A sentence needs a marker like "[2]" to be attributable. Counted, never rewritten away.
_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"\[\d{1,3}\]")
_SENTENCE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?؟。])\s+")
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[^\W_]+", re.UNICODE)

# Below this share of a statement's tokens present in the cited passage, support is not partial
# but absent. A threshold, not a judgement: policy supplies min_confidence separately.
PARTIAL_TOKEN_RATIO: Final[float] = 0.6

REASON_CLAIM_MISSING: Final[str] = "verifier.claim_reported_missing"
REASON_CITATION_NOT_SUPPLIED: Final[str] = "verifier.citation_not_supplied"
REASON_NO_PASSAGE: Final[str] = "verifier.cited_passage_absent"
REASON_NOT_IN_SOURCE: Final[str] = "verifier.statement_absent_from_source"
REASON_PARTIAL_MATCH: Final[str] = "verifier.statement_partially_present"
REASON_BELOW_MIN_CONFIDENCE: Final[str] = "verifier.below_min_confidence"
REASON_INFERENCE_CAP: Final[str] = "verifier.inference_never_verbatim"
REASON_PRIOR_VERDICT: Final[str] = "verifier.prior_verdict_kept"
REASON_UNCITED: Final[str] = "verifier.uncited_sentences"
REASON_CONTRADICTED: Final[str] = "verifier.contradiction_found"


class Verdict(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"

    @property
    def rank(self) -> int:
        return _VERDICT_RANK[self]

    def as_verification(self) -> Verification:
        return Verification(self.value)


_VERDICT_RANK: Final[dict[Verdict, int]] = {
    Verdict.SUPPORTED: 3,
    Verdict.PARTIAL: 2,
    Verdict.UNSUPPORTED: 1,
    Verdict.CONTRADICTED: 0,
}


class SectionStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"


class ClaimVerdict(BaseModel):
    """A verdict judges a claim; it never relabels how the claim was obtained.

    `extra="forbid"` is the enforcement: there is no `support` and no `inference_basis` field to
    write, so this type cannot be used to rewrite a claim's origin.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str = Field(min_length=1, max_length=64)
    verdict: Verdict
    confidence: float = Field(ge=0.0, le=1.0)
    citations: tuple[Provenance, ...] = ()  # what the verdict was checked against
    reason_key: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _non_supported_explains_itself(self) -> ClaimVerdict:
        if self.verdict is not Verdict.SUPPORTED and not self.reason_key:
            raise ValueError("every non-supported verdict must carry a reason key")
        return self

    def log_fields(self) -> dict[str, object]:
        return {
            "claim_id": self.claim_id,
            "verdict": self.verdict.value,
            "reason_key": self.reason_key,
            "confidence": round(self.confidence, 4),
            "citation_count": len(self.citations),
        }


class VerifierCounts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    supported: int = Field(ge=0)
    partial: int = Field(ge=0)
    unsupported: int = Field(ge=0)
    contradicted: int = Field(ge=0)
    uncited_sentences: int = Field(default=0, ge=0)

    def log_fields(self) -> dict[str, object]:
        return dict(self.model_dump())


class VerifierInput(BaseModel):
    """The section as written plus the claims it was built from. Both are needed to compare."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation: AgentInvocation
    section_id: str = Field(min_length=1, max_length=64)
    body: str = Field(min_length=1, max_length=50000, repr=False)  # personal data, never logged
    claims: tuple[Claim, ...]
    citations: tuple[Provenance, ...] = ()
    evidence_pack: EvidencePack | None = None
    # Supplied by policy. There is no code path here that moves it.
    min_confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("claims")
    @classmethod
    def _claims_present(cls, value: tuple[Claim, ...]) -> tuple[Claim, ...]:
        if not value:
            raise ValueError("verification needs at least one claim to compare against")
        if len(value) > 200:
            raise ValueError("verification is capped at 200 claims per section")
        return value


class VerifierOutput(BaseModel):
    """A verdict per claim plus one for the section. Nothing here approves anything."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: str = Field(min_length=1, max_length=64)
    section_status: SectionStatus
    verdicts: tuple[ClaimVerdict, ...]
    counts: VerifierCounts
    requires_human_review: bool
    outcome: AgentOutcome

    @field_validator("verdicts")
    @classmethod
    def _verdicts_present(cls, value: tuple[ClaimVerdict, ...]) -> tuple[ClaimVerdict, ...]:
        if not value:
            raise ValueError("a verification reports at least one verdict")
        return value

    @model_validator(mode="after")
    def _status_cannot_outrank_its_verdicts(self) -> VerifierOutput:
        if self.section_status is SectionStatus.SUPPORTED:
            if self.counts.contradicted or self.counts.uncited_sentences:
                raise ValueError(
                    "a section with a contradiction or an uncited sentence is not supported"
                )
            if self.counts.partial or self.counts.unsupported:
                raise ValueError("a section is supported only when every verdict is supported")
        if (self.counts.contradicted or self.counts.uncited_sentences) and not (
            self.requires_human_review
        ):
            raise ValueError("a contradiction or an uncited sentence always raises review")
        if self.requires_human_review and not self.outcome.needs_review:
            raise ValueError("requires_human_review must be reflected in the outcome")
        return self

    def log_fields(self) -> dict[str, object]:
        return {
            "section_id": self.section_id,
            "section_status": self.section_status.value,
            "verdict_count": len(self.verdicts),
            "requires_human_review": self.requires_human_review,
            **self.counts.log_fields(),
            **self.outcome.log_fields(),
        }


class SupportCheckPort(Protocol):
    """Optional NLI or a stronger matcher. P3 only, and it may still only demote."""

    def check(self, *, statement: str, passage: str) -> Verdict: ...


VERIFIER_CONTRACT: Final[AgentContract] = register_agent(
    AgentContract(
        role=AgentRole.VERIFIER,
        mission_key="agent.verifier.mission",
        input_model=VerifierInput,
        output_model=VerifierOutput,
        # No tools: the verifier compares what it was handed. Letting it fetch more evidence
        # would let it verify a claim against something the author never saw.
        tools=frozenset(),
        limits=ContractLimits(
            max_output_tokens=2048,
            max_input_tokens=16384,
            timeout_seconds=60,
            max_attempts=2,
            max_tool_calls=0,
            stop_condition_key="agent.verifier.stop.one_verdict_per_claim",
        ),
    )
)


def count_uncited_sentences(body: str) -> int:
    """Sentences with no reachable citation marker. Counted, never rewritten away."""
    sentences = [part.strip() for part in _SENTENCE_SPLIT_RE.split(body) if part.strip()]
    return sum(1 for sentence in sentences if not _MARKER_RE.search(sentence))


def assert_no_promotion(claims: Sequence[Claim], verdicts: Sequence[ClaimVerdict]) -> None:
    """A verdict may never rank above the claim's existing verification. Hard error if it does."""
    prior = {claim.claim_id: claim.verification for claim in claims}
    for verdict in verdicts:
        existing = prior.get(verdict.claim_id)
        if existing is None:
            raise AgentOutputError(
                "verdict names a claim that was not submitted", claim_id=verdict.claim_id
            )
        if verdict.verdict.as_verification().rank > existing.rank:
            raise AgentOutputError(
                "a verdict may demote a claim and never promote it",
                claim_id=verdict.claim_id,
                prior=existing.value,
                proposed=verdict.verdict.value,
            )


def _passages_by_citation(
    pack: EvidencePack | None,
) -> Mapping[tuple[str, str, int, str, str], str]:
    """Inert source text, keyed by citation. Built once, read as data and nothing else."""
    if pack is None:
        return {}
    return {
        citation_key(scored.chunk.provenance): neutralise(scored.chunk.text)
        for scored in pack.chunks
    }


def _match(statement: str, passage: str) -> tuple[Verdict, str | None]:
    """Exact containment, then token overlap. Deterministic, no model, no network."""
    needle = neutralise(statement).casefold()
    haystack = passage.casefold()
    if needle and needle in haystack:
        return Verdict.SUPPORTED, None
    tokens = [token for token in _TOKEN_RE.findall(needle) if len(token) > 2]
    if not tokens:
        return Verdict.UNSUPPORTED, REASON_NOT_IN_SOURCE
    present = sum(1 for token in tokens if token in haystack)
    if present / len(tokens) >= PARTIAL_TOKEN_RATIO:
        return Verdict.PARTIAL, REASON_PARTIAL_MATCH
    return Verdict.UNSUPPORTED, REASON_NOT_IN_SOURCE


# A checker reports a verdict, not a reason, so the reason key is derived here. Before this
# existed every checker verdict borrowed REASON_PARTIAL_MATCH, which labelled a contradiction
# and a verbatim match with the same key.
_CHECKER_REASON: Final[dict[Verdict, str | None]] = {
    Verdict.SUPPORTED: None,
    Verdict.PARTIAL: REASON_PARTIAL_MATCH,
    Verdict.UNSUPPORTED: REASON_NOT_IN_SOURCE,
    Verdict.CONTRADICTED: REASON_CONTRADICTED,
}


def _demote(
    current: tuple[Verdict, str | None], proposed: Verdict, reason_key: str
) -> tuple[Verdict, str | None]:
    """Keep the weaker of the two. The only direction this function can move a verdict."""
    verdict, reason = current
    if proposed.rank < verdict.rank:
        return proposed, reason_key
    return verdict, reason


def verify(
    run: AgentRunContext[VerifierInput],
    *,
    checker: SupportCheckPort | None = None,
) -> VerifierOutput:
    """One verdict per claim, demotion only, plus the section verdict and the review flag."""
    payload = run.payload
    supplied = dedupe_citations(
        list(payload.citations)
        + [
            scored.chunk.provenance
            for scored in (payload.evidence_pack.chunks if payload.evidence_pack else ())
        ]
    )
    allowed = {citation_key(citation) for citation in supplied}
    passages = _passages_by_citation(payload.evidence_pack)

    verdicts: list[ClaimVerdict] = []
    for claim in payload.claims:
        checked: tuple[Provenance, ...] = ()
        if claim.support is ClaimSupport.MISSING:
            # A claim that reports absence is unsupported, never contradicted: "not found here"
            # is not evidence that the opposite is true.
            current: tuple[Verdict, str | None] = (Verdict.UNSUPPORTED, REASON_CLAIM_MISSING)
        elif any(citation_key(c) not in allowed for c in claim.citations):
            # Nothing was supplied to check this against, so nothing is asserted about it.
            current = (Verdict.UNSUPPORTED, REASON_CITATION_NOT_SUPPLIED)
        else:
            checked = tuple(c for c in claim.citations if citation_key(c) in passages)
            if not checked:
                current = (Verdict.UNSUPPORTED, REASON_NO_PASSAGE)
            else:
                # Support is a best-of across the cited passages: one passage carrying the
                # statement is enough to support it. A CONTRADICTION is not a weaker degree of
                # support and therefore does not belong in that reduction — if one cited passage
                # contradicts the statement, the conflict IS the finding, and another passage
                # supporting it does not cure it. So a contradiction overrides the best-of
                # instead of losing to it on rank.
                best: tuple[Verdict, str | None] = (Verdict.UNSUPPORTED, REASON_NOT_IN_SOURCE)
                contradiction: tuple[Verdict, str | None] | None = None
                statement = claim.statement or ""
                for citation in checked:
                    passage = passages[citation_key(citation)]
                    if checker is not None:
                        verdict = checker.check(statement=statement, passage=passage)
                        candidate = (verdict, _CHECKER_REASON[verdict])
                    else:
                        # `_match` cannot return CONTRADICTED by design: token overlap cannot
                        # tell "this passage denies the statement" from "this passage does not
                        # mention it", and calling the second one a contradiction would turn
                        # absence of evidence into proof of falsehood. Only an injected
                        # SupportCheckPort (the P3 NLI) may assert a contradiction.
                        candidate = _match(statement, passage)
                    if candidate[0] is Verdict.CONTRADICTED:
                        contradiction = candidate
                        break  # absorbing: no later passage can lift it, so stop paying the checker
                    if candidate[0].rank > best[0].rank:
                        best = candidate
                current = contradiction if contradiction is not None else best
                if claim.support is ClaimSupport.INFERRED:
                    # An inference is derived from the source, so it is never verbatim-supported.
                    current = _demote(current, Verdict.PARTIAL, REASON_INFERENCE_CAP)

        if claim.confidence < payload.min_confidence:
            current = _demote(current, Verdict.UNSUPPORTED, REASON_BELOW_MIN_CONFIDENCE)
        # Whatever a previous pass decided stands unless this one is harsher.
        prior = (
            Verdict(claim.verification.value)
            if claim.verification is not Verification.UNVERIFIED
            else None
        )
        if prior is not None:
            current = _demote(current, prior, REASON_PRIOR_VERDICT)

        verdicts.append(
            ClaimVerdict(
                claim_id=claim.claim_id,
                verdict=current[0],
                confidence=min(claim.confidence, 1.0),
                citations=checked or claim.citations,
                reason_key=current[1],
            )
        )

    assert_no_promotion(payload.claims, verdicts)

    uncited = count_uncited_sentences(payload.body)
    counts = VerifierCounts(
        supported=sum(1 for v in verdicts if v.verdict is Verdict.SUPPORTED),
        partial=sum(1 for v in verdicts if v.verdict is Verdict.PARTIAL),
        unsupported=sum(1 for v in verdicts if v.verdict is Verdict.UNSUPPORTED),
        contradicted=sum(1 for v in verdicts if v.verdict is Verdict.CONTRADICTED),
        uncited_sentences=uncited,
    )

    if counts.contradicted or uncited:
        status = (
            SectionStatus.UNSUPPORTED
            if not (counts.supported or counts.partial)
            else SectionStatus.PARTIAL
        )
    elif counts.supported and not (counts.partial or counts.unsupported):
        status = SectionStatus.SUPPORTED
    elif counts.supported or counts.partial:
        status = SectionStatus.PARTIAL
    else:
        status = SectionStatus.UNSUPPORTED

    raised = bool(counts.contradicted or uncited)
    output = VerifierOutput(
        section_id=payload.section_id,
        section_status=status,
        verdicts=tuple(verdicts),
        counts=counts,
        requires_human_review=raised,
        outcome=success(needs_review=raised),
    )
    run.logger.info("agent.verifier_done", **run.log_fields(), **output.log_fields())
    return output


def apply_verdicts(claims: Sequence[Claim], verdicts: Sequence[ClaimVerdict]) -> tuple[Claim, ...]:
    """Stamp verdicts onto claims. Uses Claim.demoted_to, so it can only ever demote."""
    by_id = {verdict.claim_id: verdict for verdict in verdicts}
    return tuple(
        claim.demoted_to(by_id[claim.claim_id].verdict.as_verification())
        if claim.claim_id in by_id
        else claim
        for claim in claims
    )


__all__ = [
    "PARTIAL_TOKEN_RATIO",
    "REASON_BELOW_MIN_CONFIDENCE",
    "REASON_CITATION_NOT_SUPPLIED",
    "REASON_CLAIM_MISSING",
    "REASON_CONTRADICTED",
    "REASON_INFERENCE_CAP",
    "REASON_NOT_IN_SOURCE",
    "REASON_NO_PASSAGE",
    "REASON_PARTIAL_MATCH",
    "REASON_PRIOR_VERDICT",
    "REASON_UNCITED",
    "VERIFIER_CONTRACT",
    "ClaimVerdict",
    "SectionStatus",
    "SupportCheckPort",
    "Verdict",
    "VerifierCounts",
    "VerifierInput",
    "VerifierOutput",
    "apply_verdicts",
    "assert_no_promotion",
    "count_uncited_sentences",
    "verify",
]
