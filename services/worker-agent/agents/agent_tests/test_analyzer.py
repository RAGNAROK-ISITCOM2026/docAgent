"""Analyzer: the three-way split is in the type, coverage is total, a fabrication fails closed.

The invariant this agent exists for is that it cannot quietly answer from the question. Either a
field key is grounded in a supplied, citable location, or it comes back `missing` with the
locations that were searched -- and a candidate citing something it was never given taints the
whole invocation rather than being dropped behind the reviewer's back.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import AuthorizationError
from docagent_shared.evidence import EvidencePack, Provenance, ScoredChunk
from pydantic import ValidationError

from agents.analyzer import (
    ANALYZER_CONTRACT,
    MAX_SEARCHED_CITATIONS,
    NEEDS_REVIEW_CONFIDENCE_CAP,
    REASON_NO_SOURCE,
    REASON_PAGES_NEED_REVIEW,
    REASON_TRUNCATED,
    AnalyzerCoverage,
    AnalyzerInput,
    AnalyzerOutput,
    ExtractionCandidate,
    PageRange,
    analyze,
)
from agents.base.context import ContextBudget, TruncationReport
from agents.base.contract import (
    AgentRole,
    ClaimSupport,
    IRBlock,
    MissingReason,
    OutcomeStatus,
    ProducedBy,
)
from agents.base.errors import AgentOutputError
from agents.base.runtime import AgentRunContext, success
from agents.base.tests.conftest import (
    PERSONAL_DATA_SENTINELS,
    build_agent_context,
    build_agent_provenance,
    build_invocation,
    build_ir_block,
    build_run,
)

FIELD = "contract.end_date"
OTHER_FIELD = "contract.amount"
STATEMENT = "The contract ends on 2026-12-31."


class FakeExtractor:
    """An ExtractionPort returning a fixed candidate list. Records what it was asked."""

    def __init__(self, *candidates: ExtractionCandidate) -> None:
        self._candidates = candidates
        self.calls: list[dict[str, Any]] = []

    def propose(
        self,
        *,
        field_keys: Sequence[str],
        context: Any,
        allow_inference: bool,
        ctx: RequestContext,
        subject: Any = None,
    ) -> Sequence[ExtractionCandidate]:
        self.calls.append(
            {
                "field_keys": tuple(field_keys),
                "allow_inference": allow_inference,
                "tenant_id": ctx.tenant_id,
                "subject_bound": subject is not None,
            }
        )
        return self._candidates


class UncitableBlock:
    """A block-shaped object with no provenance, which `IRBlock` itself would refuse."""

    provenance = None
    text = "orphan passage"
    token_count = 1


def candidate(**overrides: Any) -> ExtractionCandidate:
    citations = overrides.pop("citations", None) or (build_agent_provenance(),)
    defaults: dict[str, Any] = {
        "field_key": FIELD,
        "support": ClaimSupport.EXTRACTED,
        "citations": tuple(citations),
        "confidence": 0.9,
        "statement": STATEMENT,
    }
    return ExtractionCandidate(**(defaults | overrides))


def analyzer_run(
    *,
    logger: Any,
    field_keys: tuple[str, ...] = (FIELD,),
    ir_blocks: tuple[IRBlock, ...] | None = None,
    context_budget: ContextBudget | None = None,
    identity: RequestContext | None = None,
    **payload_overrides: Any,
) -> AgentRunContext[AnalyzerInput]:
    invocation = build_invocation(identity=identity or build_agent_context())
    payload = AnalyzerInput(
        invocation=invocation,
        field_keys=field_keys,
        ir_blocks=ir_blocks if ir_blocks is not None else (build_ir_block(text=STATEMENT),),
        **payload_overrides,
    )
    return build_run(
        contract=ANALYZER_CONTRACT,
        payload=payload,
        logger=logger,
        invocation=invocation,
        context_budget=context_budget,
    )


# --- the contract --------------------------------------------------------------------------------


def test_the_analyzer_declares_no_tool_and_therefore_no_tool_budget() -> None:
    """The LLM Adapter is an injected port, not a broker tool; retrieval is another agent's job."""
    assert ANALYZER_CONTRACT.role is AgentRole.ANALYZER
    assert ANALYZER_CONTRACT.tools == frozenset()
    assert ANALYZER_CONTRACT.limits.max_tool_calls == 0


def test_the_analyzer_stop_condition_is_total_coverage() -> None:
    """Its stop condition names the invariant it is built around."""
    assert (
        ANALYZER_CONTRACT.limits.stop_condition_key
        == "agent.analyzer.stop.every_field_key_accounted_for"
    )


# --- the three-way split is in the type -----------------------------------------------------------


def test_every_claim_carries_one_of_the_three_supports(fake_logger: Any) -> None:
    """Fact, inference and absence are distinguishable without reading any prose."""
    run = analyzer_run(
        logger=fake_logger,
        field_keys=(FIELD, OTHER_FIELD, "contract.signatory"),
        allow_inference=True,
    )
    extractor = FakeExtractor(
        candidate(field_key=FIELD),
        candidate(
            field_key=OTHER_FIELD,
            support=ClaimSupport.INFERRED,
            inference_basis="rule.amount_from_total",
            statement="The amount appears to be 500 EUR.",
        ),
    )

    output = analyze(run, extractor=extractor)

    assert {claim.support for claim in output.claims} == set(ClaimSupport)
    assert len(output.by_support(ClaimSupport.EXTRACTED)) == 1
    assert len(output.by_support(ClaimSupport.INFERRED)) == 1
    assert len(output.by_support(ClaimSupport.MISSING)) == 1


def test_an_extraction_port_may_not_declare_a_field_missing() -> None:
    """Absence is the Analyzer's conclusion about its own coverage, not a port's assertion."""
    with pytest.raises(ValidationError):
        candidate(support=ClaimSupport.MISSING, statement=None)


def test_a_candidate_must_cite_at_least_one_location() -> None:
    """An uncited candidate could never be checked against the context."""
    with pytest.raises(ValidationError):
        ExtractionCandidate(
            field_key=FIELD, support=ClaimSupport.EXTRACTED, citations=(), confidence=0.5
        )


def test_every_produced_claim_is_attributed_to_the_analyzer(fake_logger: Any) -> None:
    """Provenance of authorship, so a later agent knows what it is looking at."""
    output = analyze(analyzer_run(logger=fake_logger), extractor=FakeExtractor(candidate()))

    assert all(claim.produced_by is ProducedBy.ANALYZER for claim in output.claims)


# --- coverage accounts for every requested field key ----------------------------------------------


def test_a_field_key_with_no_candidate_comes_back_missing(fake_logger: Any) -> None:
    """A key in no bucket is an omission; the Analyzer reports absence instead."""
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD, OTHER_FIELD))

    output = analyze(run, extractor=FakeExtractor(candidate(field_key=FIELD)))

    assert output.coverage.requested == 2
    assert output.coverage.extracted == 1
    assert output.coverage.missing == 1
    missing = output.by_support(ClaimSupport.MISSING)
    assert [claim.field_key for claim in missing] == [OTHER_FIELD]
    assert missing[0].missing_reason is MissingReason.NOT_PRESENT


def test_coverage_sums_to_the_number_of_requested_keys(fake_logger: Any) -> None:
    """The accounting identity the output schema promises, checked on the way out."""
    keys = tuple(f"contract.field_{index}" for index in range(5))
    run = analyzer_run(logger=fake_logger, field_keys=keys)

    output = analyze(run, extractor=FakeExtractor(candidate(field_key=keys[0])))

    coverage = output.coverage
    assert coverage.extracted + coverage.inferred + coverage.missing == coverage.requested == 5
    assert len(output.claims) == 5


def test_no_requested_key_is_left_without_a_claim(fake_logger: Any) -> None:
    """One claim per requested key, whatever happened to it."""
    keys = (FIELD, OTHER_FIELD, "contract.signatory")
    run = analyzer_run(logger=fake_logger, field_keys=keys)

    output = analyze(run, extractor=FakeExtractor(candidate(field_key=FIELD)))

    assert {claim.field_key for claim in output.claims} == set(keys)


def test_two_claims_for_one_requested_key_is_refused(fake_logger: Any) -> None:
    """Not a coverage hole, but it breaks the 1:1 accounting, so it is refused not reported."""
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD,))
    extractor = FakeExtractor(
        candidate(field_key=FIELD, statement="First reading."),
        candidate(field_key=FIELD, statement="Second reading."),
    )

    with pytest.raises(AgentOutputError):
        analyze(run, extractor=extractor)


def test_a_candidate_outside_the_requested_keys_is_dropped_and_counted(fake_logger: Any) -> None:
    """`field_keys` scopes the mission: the Analyzer does not volunteer what it noticed."""
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD,))
    extractor = FakeExtractor(
        candidate(field_key=FIELD), candidate(field_key="salary.amount", statement="42000 EUR.")
    )

    output = analyze(run, extractor=extractor)

    assert output.coverage.out_of_scope_dropped == 1
    assert {claim.field_key for claim in output.claims} == {FIELD}


def test_the_claims_are_ordered_by_field_key(fake_logger: Any) -> None:
    """Deterministic order, so two runs produce the same report."""
    keys = ("contract.c", "contract.a", "contract.b")
    run = analyzer_run(logger=fake_logger, field_keys=keys)

    output = analyze(run, extractor=FakeExtractor())

    assert [claim.field_key for claim in output.claims] == sorted(keys)


def test_the_coverage_counters_are_non_negative_by_construction() -> None:
    """A negative count would make the accounting identity unprovable."""
    with pytest.raises(ValidationError):
        AnalyzerCoverage(requested=1, extracted=-1, inferred=0, missing=0)


# --- a fabricated citation fails the whole invocation closed ---------------------------------------


def test_a_candidate_citing_a_location_absent_from_the_context_fails_closed(
    fake_logger: Any,
) -> None:
    """Fail closed: the fabrication taints the whole output, and dropping it would hide it."""
    run = analyzer_run(logger=fake_logger, ir_blocks=(build_ir_block(page=1, block_id="b-1"),))
    fabricated = build_agent_provenance(page=99, block_id="b-99")

    with pytest.raises(AgentOutputError):
        analyze(run, extractor=FakeExtractor(candidate(citations=(fabricated,))))


def test_one_fabricated_citation_among_valid_ones_still_fails_the_invocation(
    fake_logger: Any,
) -> None:
    """Partial fabrication is not a partial result: nothing from this invocation is trustworthy."""
    run = analyzer_run(
        logger=fake_logger,
        field_keys=(FIELD, OTHER_FIELD),
        ir_blocks=(build_ir_block(page=1, block_id="b-1"),),
    )
    extractor = FakeExtractor(
        candidate(field_key=FIELD),
        candidate(
            field_key=OTHER_FIELD,
            citations=(build_agent_provenance(page=42, block_id="b-42"),),
            statement="A number from nowhere.",
        ),
    )

    with pytest.raises(AgentOutputError):
        analyze(run, extractor=extractor)


def test_a_citation_to_a_block_the_budget_dropped_fails_closed(fake_logger: Any) -> None:
    """A dropped block was never in the prompt, so citing it is a fabrication too."""
    run = analyzer_run(
        logger=fake_logger,
        ir_blocks=(
            build_ir_block(page=1, block_id="b-1"),
            build_ir_block(page=2, block_id="b-2"),
        ),
        context_budget=ContextBudget(max_blocks=1),
    )
    dropped = build_agent_provenance(page=2, block_id="b-2")

    with pytest.raises(AgentOutputError):
        analyze(run, extractor=FakeExtractor(candidate(citations=(dropped,))))


def test_a_citation_to_a_page_outside_the_requested_range_fails_closed(fake_logger: Any) -> None:
    """The page scope is a real bound: text outside it never entered the context."""
    run = analyzer_run(
        logger=fake_logger,
        ir_blocks=(
            build_ir_block(page=1, block_id="b-1"),
            build_ir_block(page=5, block_id="b-5"),
        ),
        page_range=PageRange(from_page=1, to_page=1),
    )
    out_of_range = build_agent_provenance(page=5, block_id="b-5")

    with pytest.raises(AgentOutputError):
        analyze(run, extractor=FakeExtractor(candidate(citations=(out_of_range,))))


def test_a_candidate_citing_a_supplied_location_is_accepted(fake_logger: Any) -> None:
    """The accepted case, so the refusals above are about the absent location alone."""
    block = build_ir_block(page=3, block_id="b-3", text=STATEMENT)
    run = analyzer_run(logger=fake_logger, ir_blocks=(block,))

    output = analyze(run, extractor=FakeExtractor(candidate(citations=(block.provenance,))))

    assert output.claims[0].citations == (block.provenance,)


# --- abstention rather than guessing from the question ---------------------------------------------


def test_a_well_formed_ir_block_is_always_citable() -> None:
    """`Provenance` forbids a blank identifier, so the uncitable path belongs to retrieval."""
    from agents.base.context import is_citable

    assert is_citable(build_ir_block().provenance)
    with pytest.raises(ValidationError):
        AnalyzerInput(
            invocation=build_invocation(),
            field_keys=(FIELD,),
            ir_blocks=(UncitableBlock(),),  # type: ignore[arg-type]
        )


def test_an_analyzer_whose_page_scope_selects_nothing_refuses(fake_logger: Any) -> None:
    """Nothing to found a claim on, and nothing to cite for a `missing` claim either."""
    run = analyzer_run(
        logger=fake_logger,
        ir_blocks=(build_ir_block(page=1, block_id="b-1"),),
        page_range=PageRange(from_page=50, to_page=60),
    )

    output = analyze(run, extractor=FakeExtractor(candidate()))

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_NO_SOURCE
    assert output.claims == ()
    assert output.coverage.requested == 1
    assert output.coverage.missing == 0  # nothing claimed at all, not "claimed absent"


def test_an_empty_evidence_pack_is_a_refusal_not_an_empty_success(
    fake_logger: Any, make_evidence_pack: Callable[..., EvidencePack]
) -> None:
    """An `ok` with no claims invites a downstream answer from the question alone."""
    invocation = build_invocation()
    payload = AnalyzerInput(
        invocation=invocation,
        field_keys=(FIELD,),
        evidence_pack=make_evidence_pack(chunks=()),
    )
    run = build_run(
        contract=ANALYZER_CONTRACT, payload=payload, logger=fake_logger, invocation=invocation
    )

    output = analyze(run, extractor=FakeExtractor(candidate()))

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_NO_SOURCE


def test_a_refusal_never_calls_the_extraction_port(fake_logger: Any) -> None:
    """No source means no prompt: the port is not asked to guess."""
    run = analyzer_run(
        logger=fake_logger,
        ir_blocks=(build_ir_block(page=1, block_id="b-1"),),
        page_range=PageRange(from_page=50, to_page=60),
    )
    extractor = FakeExtractor(candidate())

    analyze(run, extractor=extractor)

    assert extractor.calls == []


def test_an_invocation_with_no_source_at_all_cannot_be_constructed() -> None:
    """An Analyzer with no source would claim from the question."""
    with pytest.raises(ValidationError):
        AnalyzerInput(invocation=build_invocation(), field_keys=(FIELD,))


def test_field_keys_must_name_at_least_one_key_and_be_unique() -> None:
    """A duplicated key would make the 1:1 coverage accounting impossible."""
    with pytest.raises(ValidationError):
        AnalyzerInput(invocation=build_invocation(), field_keys=(), ir_blocks=(build_ir_block(),))
    with pytest.raises(ValidationError):
        AnalyzerInput(
            invocation=build_invocation(),
            field_keys=(FIELD, FIELD),
            ir_blocks=(build_ir_block(),),
        )


def test_field_keys_are_capped_per_invocation() -> None:
    """A per-file cap on a one-vCPU worker, declared rather than discovered under load."""
    with pytest.raises(ValidationError):
        AnalyzerInput(
            invocation=build_invocation(),
            field_keys=tuple(f"k.{index}" for index in range(201)),
            ir_blocks=(build_ir_block(),),
        )


# --- a negative claim has to be falsifiable --------------------------------------------------------


def test_a_missing_claim_cites_the_locations_that_were_searched(fake_logger: Any) -> None:
    """This is what makes not-found contestable rather than an assertion."""
    run = analyzer_run(
        logger=fake_logger,
        field_keys=(FIELD,),
        ir_blocks=(
            build_ir_block(page=1, block_id="b-1"),
            build_ir_block(page=2, block_id="b-2"),
        ),
    )

    output = analyze(run, extractor=FakeExtractor())

    missing = output.by_support(ClaimSupport.MISSING)[0]
    assert len(missing.citations) == 2
    assert {citation.page for citation in missing.citations} == {1, 2}
    assert missing.confidence == 0.0


def test_the_searched_citation_list_is_capped(fake_logger: Any) -> None:
    """A negative claim needs the places looked at, not every place in the document."""
    many = tuple(build_ir_block(page=index + 1, block_id=f"b-{index + 1}") for index in range(20))
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD,), ir_blocks=many)

    output = analyze(run, extractor=FakeExtractor())

    assert MAX_SEARCHED_CITATIONS == 8
    assert len(output.by_support(ClaimSupport.MISSING)[0].citations) == MAX_SEARCHED_CITATIONS


# --- inference is opt-in ---------------------------------------------------------------------------


def test_an_inferred_candidate_is_dropped_when_inference_is_not_allowed(fake_logger: Any) -> None:
    """With inference off the key comes back missing, never quietly upgraded to a fact."""
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD,), allow_inference=False)
    extractor = FakeExtractor(
        candidate(
            support=ClaimSupport.INFERRED,
            inference_basis="rule.date_from_duration",
            statement="It appears to end in December 2026.",
        )
    )

    output = analyze(run, extractor=extractor)

    assert output.coverage.inference_suppressed == 1
    assert output.coverage.inferred == 0
    assert output.by_support(ClaimSupport.MISSING)[0].field_key == FIELD


def test_inference_is_off_by_default() -> None:
    """The safe default: an inference has to be asked for."""
    payload = AnalyzerInput(
        invocation=build_invocation(), field_keys=(FIELD,), ir_blocks=(build_ir_block(),)
    )

    assert payload.allow_inference is False


def test_the_allow_inference_flag_is_passed_to_the_port_verbatim(fake_logger: Any) -> None:
    """The port must know, so it does not waste a call producing something that is dropped."""
    run = analyzer_run(logger=fake_logger, allow_inference=True)
    extractor = FakeExtractor(candidate())

    analyze(run, extractor=extractor)

    assert extractor.calls[0]["allow_inference"] is True


def test_an_accepted_inference_keeps_its_named_basis(fake_logger: Any) -> None:
    """An inference whose basis is unnamed cannot be contested."""
    run = analyzer_run(logger=fake_logger, allow_inference=True)
    extractor = FakeExtractor(
        candidate(
            support=ClaimSupport.INFERRED,
            inference_basis="rule.date_from_duration",
            statement="It appears to end in December 2026.",
        )
    )

    output = analyze(run, extractor=extractor)

    assert output.by_support(ClaimSupport.INFERRED)[0].inference_basis == "rule.date_from_duration"


# --- doubtful OCR never produces a certain claim ---------------------------------------------------


def test_a_claim_from_a_page_needing_review_has_its_confidence_capped(fake_logger: Any) -> None:
    """Whatever the model said, a doubtful page is not a certain fact."""
    block = build_ir_block(page=1, block_id="b-1", needs_review=True)
    run = analyzer_run(logger=fake_logger, ir_blocks=(block,))

    output = analyze(
        run, extractor=FakeExtractor(candidate(citations=(block.provenance,), confidence=0.99))
    )

    assert output.claims[0].confidence == NEEDS_REVIEW_CONFIDENCE_CAP
    assert NEEDS_REVIEW_CONFIDENCE_CAP == 0.5


def test_a_doubtful_page_reaching_a_claim_raises_review(fake_logger: Any) -> None:
    """A person decides; the agent only raises the flag."""
    block = build_ir_block(page=1, block_id="b-1", needs_review=True)
    run = analyzer_run(logger=fake_logger, ir_blocks=(block,))

    output = analyze(run, extractor=FakeExtractor(candidate(citations=(block.provenance,))))

    assert output.outcome.status is OutcomeStatus.PARTIAL
    assert output.outcome.reason_key == REASON_PAGES_NEED_REVIEW
    assert output.outcome.needs_review is True


def test_a_confident_claim_from_a_clean_page_is_untouched(fake_logger: Any) -> None:
    """The cap applies to doubtful pages only, so a clean extraction keeps its confidence."""
    output = analyze(
        analyzer_run(logger=fake_logger), extractor=FakeExtractor(candidate(confidence=0.99))
    )

    assert output.claims[0].confidence == 0.99
    assert output.outcome.status is OutcomeStatus.OK
    assert output.outcome.needs_review is False


def test_a_missing_claim_from_an_all_doubtful_document_says_so(fake_logger: Any) -> None:
    """Not-present and the-page-was-illegible are different answers to a reviewer."""
    block = build_ir_block(page=1, block_id="b-1", needs_review=True)
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD,), ir_blocks=(block,))

    output = analyze(run, extractor=FakeExtractor())

    assert output.by_support(ClaimSupport.MISSING)[0].missing_reason is (
        MissingReason.PAGE_NEEDS_REVIEW
    )


# --- truncation is reported ------------------------------------------------------------------------


def test_a_truncated_context_yields_a_partial_outcome(fake_logger: Any) -> None:
    """Truncation is in the outcome and in the report, never hidden behind an ok."""
    run = analyzer_run(
        logger=fake_logger,
        ir_blocks=(
            build_ir_block(page=1, block_id="b-1", text=STATEMENT),
            build_ir_block(page=2, block_id="b-2"),
        ),
        context_budget=ContextBudget(max_blocks=1),
    )

    output = analyze(run, extractor=FakeExtractor(candidate()))

    assert output.outcome.status is OutcomeStatus.PARTIAL
    assert output.outcome.reason_key == REASON_TRUNCATED
    assert output.truncation.truncated is True
    assert output.truncation.blocks_dropped == 1


# --- ACL before the read ---------------------------------------------------------------------------


def test_a_caller_without_content_access_is_refused_before_anything_is_read(
    fake_logger: Any,
) -> None:
    """platform_admin alone has no tenant content access, by design."""
    run = analyzer_run(
        logger=fake_logger, identity=build_agent_context(roles=frozenset({Role.PLATFORM_ADMIN}))
    )
    extractor = FakeExtractor(candidate())

    with pytest.raises(AuthorizationError):
        analyze(run, extractor=extractor)

    assert extractor.calls == []


def test_a_caller_with_no_role_at_all_is_refused(fake_logger: Any) -> None:
    """Fail closed on an empty role set rather than defaulting to read."""
    run = analyzer_run(logger=fake_logger, identity=build_agent_context(roles=frozenset()))

    with pytest.raises(AuthorizationError):
        analyze(run, extractor=FakeExtractor(candidate()))


@pytest.mark.parametrize(
    "role", [Role.READER, Role.EDITOR, Role.REVIEWER, Role.AUDITOR, Role.TENANT_ADMIN]
)
def test_every_content_role_may_run_the_analyzer(fake_logger: Any, role: Role) -> None:
    """The accepted roles, so the refusals above are about the missing role alone."""
    run = analyzer_run(logger=fake_logger, identity=build_agent_context(roles=frozenset({role})))

    assert analyze(run, extractor=FakeExtractor(candidate())).claims


def test_the_callers_tenant_reaches_the_extraction_port(fake_logger: Any) -> None:
    """The port needs the scope to apply its own filter; it is never inferred downstream."""
    run = analyzer_run(logger=fake_logger)
    extractor = FakeExtractor(candidate())

    analyze(run, extractor=extractor)

    assert extractor.calls[0]["tenant_id"] == "tenant-a"


# --- evidence packs are an accepted source ---------------------------------------------------------


def test_evidence_pack_chunks_are_citable_sources(
    fake_logger: Any,
    make_scored_chunk: Callable[..., ScoredChunk],
    make_evidence_pack: Callable[..., EvidencePack],
) -> None:
    """The Analyzer works from retrieved evidence as well as from document IR."""
    scored = make_scored_chunk(page=7, block_id="c-7", text=STATEMENT)
    invocation = build_invocation()
    payload = AnalyzerInput(
        invocation=invocation,
        field_keys=(FIELD,),
        evidence_pack=make_evidence_pack(chunks=[scored]),
    )
    run = build_run(
        contract=ANALYZER_CONTRACT, payload=payload, logger=fake_logger, invocation=invocation
    )

    output = analyze(run, extractor=FakeExtractor(candidate(citations=(scored.chunk.provenance,))))

    assert output.claims[0].citations == (scored.chunk.provenance,)
    assert output.coverage.pages_examined == 1


# --- logging ----------------------------------------------------------------------------------------


def test_the_analyzer_logs_counts_and_never_a_statement_or_a_subject(
    fake_logger: Any, make_subject: Callable[..., Any]
) -> None:
    """Counts and identifiers. No statement, no value, no subject text."""
    run = analyzer_run(
        logger=fake_logger,
        subject=make_subject(text="What does Alice Dupont earn? alice@example.com"),
    )
    extractor = FakeExtractor(candidate(statement="Alice Dupont earns 42000 EUR.", value="42000"))

    analyze(run, extractor=extractor)

    assert not fake_logger.leaks("Alice Dupont")
    assert not fake_logger.leaks("42000")
    assert not fake_logger.leaks("alice@example.com")
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert not fake_logger.leaks(sentinel)


def test_the_output_log_projection_carries_no_content() -> None:
    """`log_fields` is the only projection that reaches a log line."""
    output = AnalyzerOutput(
        claims=(),
        coverage=AnalyzerCoverage(requested=0, extracted=0, inferred=0, missing=0),
        truncation=TruncationReport(),
        outcome=success(),
        language="fr",
    )

    fields = output.log_fields()

    assert fields["claim_count"] == 0
    assert fields["language"] == "fr"
    assert "claims" not in fields
    assert "statement" not in str(fields)


def test_a_page_range_cannot_run_backwards() -> None:
    """A reversed range would silently select nothing."""
    with pytest.raises(ValidationError):
        PageRange(from_page=5, to_page=2)
    assert PageRange(from_page=2, to_page=5).contains(3)
    assert not PageRange(from_page=2, to_page=5).contains(6)


def test_provenance_is_required_on_every_claim_the_analyzer_emits(fake_logger: Any) -> None:
    """`require_cited_claims` runs on the way out, including on the `missing` claims."""
    run = analyzer_run(logger=fake_logger, field_keys=(FIELD, OTHER_FIELD))

    output = analyze(run, extractor=FakeExtractor(candidate(field_key=FIELD)))

    assert all(claim.citations for claim in output.claims)
    assert all(isinstance(claim.citations[0], Provenance) for claim in output.claims)
