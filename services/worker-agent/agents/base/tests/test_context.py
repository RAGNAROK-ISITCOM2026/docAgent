"""Bounded context: every cut is counted under a named reason, and nothing enters uncitable.

A dropped passage nobody records turns into a confidently incomplete answer, which is worse
than a visibly partial one. So the assertions here are mostly about the TruncationReport being
right, not about the admitted set being large.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from docagent_shared.evidence import EvidencePack, Provenance, ScoredChunk, Sensitivity
from pydantic import ValidationError

from agents.base.context import (
    DEFAULT_MAX_BLOCKS,
    DEFAULT_MAX_CHARS_PER_PASSAGE,
    DEFAULT_MAX_CHUNKS,
    REASON_BLOCK_CAP,
    REASON_CHUNK_CAP,
    REASON_TOKEN_CAP,
    REASON_UNCITABLE,
    BoundedContext,
    ContextBudget,
    TruncationReport,
    assemble_context,
    is_citable,
)
from agents.base.contract import IRBlock
from agents.base.errors import ContextBudgetError
from agents.base.untrusted import EXCERPT_OPEN, FENCE_CLOSE, FENCE_OPEN, TRUNCATION_MARK

from .conftest import build_agent_provenance, build_ir_block


def blocks(count: int, *, tokens: int = 1, needs_review: bool = False) -> list[IRBlock]:
    return [
        build_ir_block(
            page=index + 1,
            block_id=f"b-{index + 1}",
            text=f"Block number {index + 1} of the document.",
            token_count=tokens,
            needs_review=needs_review,
        )
        for index in range(count)
    ]


class Uncitable:
    """A block-shaped object whose provenance is absent, which `IRBlock` itself would refuse."""

    def __init__(self, text: str = "orphan passage", token_count: int = 5) -> None:
        self.provenance = None
        self.text = text
        self.token_count = token_count


class PartialLocation:
    """A citation-shaped object with one component blank, built outside `Provenance`."""

    def __init__(self, **blanks: object) -> None:
        self.document_id = "doc-1"
        self.version_id = "ver-1"
        self.content_hash = "sha256:" + "0" * 64
        self.page = 1
        self.block_id = "b-1"
        for name, value in blanks.items():
            setattr(self, name, value)


# --- the declared caps ---------------------------------------------------------------------------


def test_the_default_caps_are_the_declared_vps_sized_ones() -> None:
    """Small on purpose: one prompt must not monopolise a 4-vCPU worker."""
    assert DEFAULT_MAX_BLOCKS == 60
    assert DEFAULT_MAX_CHUNKS == 24
    assert DEFAULT_MAX_CHARS_PER_PASSAGE == 1200

    budget = ContextBudget()
    assert budget.max_blocks == 60
    assert budget.max_chunks == 24
    assert budget.max_chars_per_passage == 1200
    assert budget.max_input_tokens is None


def test_a_budget_admitting_nothing_at_all_is_refused() -> None:
    """Zero blocks and zero chunks would make every agent abstain for the wrong reason."""
    with pytest.raises(ContextBudgetError):
        ContextBudget(max_blocks=0, max_chunks=0)


def test_a_budget_may_admit_only_blocks_or_only_chunks() -> None:
    """One source alone is a legitimate scope; it is the empty intersection that is refused."""
    assert ContextBudget(max_blocks=0, max_chunks=4).max_chunks == 4
    assert ContextBudget(max_blocks=4, max_chunks=0).max_blocks == 4


def test_a_budget_is_frozen_and_forbids_extra_fields() -> None:
    """Imposed by the orchestrator: an agent cannot widen or extend it at runtime."""
    budget = ContextBudget()

    with pytest.raises(ValidationError):
        budget.max_blocks = 999
    with pytest.raises(ValidationError):
        ContextBudget(max_passages=999)  # type: ignore[call-arg]


def test_a_negative_cap_cannot_be_declared() -> None:
    """A negative cap would make the admitted-count comparisons meaningless."""
    with pytest.raises(ValidationError):
        ContextBudget(max_blocks=-1)
    with pytest.raises(ValidationError):
        ContextBudget(max_chars_per_passage=0)


# --- narrowed_to tightens only -------------------------------------------------------------------


def test_narrowing_lowers_the_token_ceiling() -> None:
    """The clamped agent limit has to reach the context budget."""
    narrowed = ContextBudget(max_input_tokens=5000).narrowed_to(max_input_tokens=100)

    assert narrowed.max_input_tokens == 100


def test_narrowing_with_a_larger_ceiling_leaves_the_budget_unchanged() -> None:
    """Tighten only: passing a wider token ceiling is not a way to widen the budget."""
    budget = ContextBudget(max_input_tokens=100)

    assert budget.narrowed_to(max_input_tokens=99_999).max_input_tokens == 100


def test_narrowing_an_unset_ceiling_adopts_the_supplied_one() -> None:
    """An unset ceiling is unspecified, not unlimited, so the supplied limit becomes the bound."""
    assert ContextBudget().narrowed_to(max_input_tokens=256).max_input_tokens == 256


def test_narrowing_to_none_changes_nothing() -> None:
    """An agent with no token limit must not clear a budget that has one."""
    budget = ContextBudget(max_input_tokens=100)

    assert budget.narrowed_to(max_input_tokens=None) is budget


def test_narrowing_is_idempotent() -> None:
    """There is no ratchet upwards across repeated narrowing."""
    once = ContextBudget(max_input_tokens=500).narrowed_to(max_input_tokens=100)

    assert once.narrowed_to(max_input_tokens=100) == once


def test_narrowing_returns_a_new_budget_and_mutates_nothing() -> None:
    """The orchestrator's budget object is shared; narrowing must not edit it in place."""
    budget = ContextBudget(max_input_tokens=500)

    narrowed = budget.narrowed_to(max_input_tokens=10)

    assert budget.max_input_tokens == 500
    assert narrowed is not budget


# --- is_citable ----------------------------------------------------------------------------------


def test_a_passage_with_no_provenance_is_not_citable() -> None:
    """Nothing could attribute it, so nothing may found a claim on it."""
    assert not is_citable(None)


@pytest.mark.parametrize(
    "blanks",
    [
        {"document_id": " "},
        {"version_id": ""},
        {"content_hash": "  "},
        {"block_id": ""},
        {"page": 0},
        {"page": "four"},
    ],
)
def test_a_location_missing_any_component_is_not_citable(blanks: dict[str, object]) -> None:
    """Document, version, hash, block and a one-based page: all five or it is not a location."""
    assert not is_citable(PartialLocation(**blanks))  # type: ignore[arg-type]


def test_a_complete_location_is_citable() -> None:
    """The accepted case, so the rejections above are about the blank component alone."""
    assert is_citable(build_agent_provenance())


# --- REASON_UNCITABLE: dropped, never truncated --------------------------------------------------


def test_a_non_citable_block_is_dropped_and_counted_not_truncated() -> None:
    """Truncating it would put unattributable text into the prompt at a shorter length."""
    context = assemble_context(
        budget=ContextBudget(),
        blocks=[Uncitable(), *blocks(1)],  # type: ignore[list-item]
    )

    assert context.truncation.uncitable_dropped == 1
    assert context.truncation.blocks_admitted == 1
    assert len(context.passages) == 1
    assert REASON_UNCITABLE in context.truncation.reason_keys
    # Not truncated: the dropped passage contributed no characters at all.
    assert "orphan passage" not in context.prompt_block()


def test_a_non_citable_block_does_not_consume_the_block_cap() -> None:
    """It never entered, so it must not displace a citable block."""
    context = assemble_context(
        budget=ContextBudget(max_blocks=2),
        blocks=[Uncitable(), *blocks(2)],  # type: ignore[list-item]
    )

    assert context.truncation.blocks_admitted == 2
    assert context.truncation.blocks_dropped == 0
    assert context.truncation.uncitable_dropped == 1


def test_a_non_citable_block_contributes_no_dropped_tokens() -> None:
    """Dropped-token accounting is about the budget; an uncitable passage is a different cut."""
    context = assemble_context(
        budget=ContextBudget(),
        blocks=[Uncitable()],  # type: ignore[list-item]
    )

    assert context.truncation.tokens_dropped == 0
    assert context.truncation.uncitable_dropped == 1
    assert context.is_empty


def test_a_non_citable_chunk_is_dropped_too(
    make_scored_chunk: Callable[..., ScoredChunk],
    make_evidence_pack: Callable[..., EvidencePack],
) -> None:
    """The same rule on the retrieval side: unattributable evidence is not evidence."""
    scored = make_scored_chunk(text="retrieved passage")
    broken = ScoredChunk.model_construct(
        chunk=scored.chunk.model_construct(**(scored.chunk.model_dump() | {"provenance": None})),
        score=scored.score,
        rerank_score=None,
    )
    pack = EvidencePack.model_construct(
        **(make_evidence_pack().model_dump() | {"chunks": (broken,)})
    )

    context = assemble_context(budget=ContextBudget(), blocks=blocks(1), pack=pack)

    assert context.truncation.uncitable_dropped == 1
    assert context.truncation.chunks_admitted == 0
    assert REASON_UNCITABLE in context.truncation.reason_keys


# --- REASON_BLOCK_CAP -----------------------------------------------------------------------------


def test_blocks_above_the_block_cap_are_dropped_and_counted() -> None:
    """The cap is a hard stop, and the overflow is reported rather than hidden."""
    context = assemble_context(budget=ContextBudget(max_blocks=3), blocks=blocks(5, tokens=2))

    assert context.truncation.blocks_admitted == 3
    assert context.truncation.blocks_dropped == 2
    assert context.truncation.tokens_admitted == 6
    assert context.truncation.tokens_dropped == 4
    assert context.truncation.reason_keys == (REASON_BLOCK_CAP,)
    assert context.truncation.truncated is True


def test_the_default_block_cap_admits_sixty_blocks_and_drops_the_sixty_first() -> None:
    """The declared default, exercised at its boundary."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(61))

    assert context.truncation.blocks_admitted == 60
    assert context.truncation.blocks_dropped == 1


def test_blocks_are_admitted_in_the_order_supplied() -> None:
    """Deterministic order, so two runs cite the same markers for the same sources."""
    context = assemble_context(budget=ContextBudget(max_blocks=2), blocks=blocks(4))

    assert [citation.page for citation in context.citations] == [1, 2]


# --- REASON_CHUNK_CAP -----------------------------------------------------------------------------


def test_chunks_above_the_chunk_cap_are_dropped_and_counted(
    make_scored_chunk: Callable[..., ScoredChunk],
    make_evidence_pack: Callable[..., EvidencePack],
) -> None:
    """Retrieval overflow is its own named reason, separate from the block cap."""
    chunks = [
        make_scored_chunk(
            chunk_id=f"chunk-{index}", page=index + 1, block_id=f"c-{index}", score=0.9
        )
        for index in range(5)
    ]

    context = assemble_context(
        budget=ContextBudget(max_chunks=2), pack=make_evidence_pack(chunks=chunks)
    )

    assert context.truncation.chunks_admitted == 2
    assert context.truncation.chunks_dropped == 3
    assert context.truncation.reason_keys == (REASON_CHUNK_CAP,)


def test_the_block_and_chunk_caps_are_independent(
    make_scored_chunk: Callable[..., ScoredChunk],
    make_evidence_pack: Callable[..., EvidencePack],
) -> None:
    """Both cuts can happen in one assembly, and both reasons are then reported."""
    chunks = [
        make_scored_chunk(chunk_id=f"chunk-{i}", page=i + 10, block_id=f"c-{i}") for i in range(3)
    ]

    context = assemble_context(
        budget=ContextBudget(max_blocks=1, max_chunks=1),
        blocks=blocks(3),
        pack=make_evidence_pack(chunks=chunks),
    )

    assert context.truncation.blocks_dropped == 2
    assert context.truncation.chunks_dropped == 2
    assert set(context.truncation.reason_keys) == {REASON_BLOCK_CAP, REASON_CHUNK_CAP}


# --- REASON_TOKEN_CAP -----------------------------------------------------------------------------


def test_a_block_that_would_overrun_the_token_cap_is_dropped_whole() -> None:
    """Token accounting is per block; a half-admitted block would be uncitable in part."""
    context = assemble_context(
        budget=ContextBudget(max_input_tokens=10), blocks=blocks(5, tokens=4)
    )

    assert context.truncation.blocks_admitted == 2
    assert context.truncation.tokens_admitted == 8
    assert context.truncation.blocks_dropped == 3
    assert REASON_TOKEN_CAP in context.truncation.reason_keys


def test_the_token_cap_reason_is_distinct_from_the_block_cap_reason() -> None:
    """Two different cuts: an operator needs to know which ceiling bit."""
    by_tokens = assemble_context(
        budget=ContextBudget(max_input_tokens=3), blocks=blocks(3, tokens=2)
    )
    by_count = assemble_context(budget=ContextBudget(max_blocks=1), blocks=blocks(3, tokens=2))

    assert REASON_TOKEN_CAP in by_tokens.truncation.reason_keys
    assert REASON_TOKEN_CAP not in by_count.truncation.reason_keys
    assert REASON_BLOCK_CAP in by_count.truncation.reason_keys


def test_an_unset_token_cap_admits_every_block_within_the_count_cap() -> None:
    """None means unset; it must not behave as a zero ceiling."""
    context = assemble_context(
        budget=ContextBudget(max_input_tokens=None), blocks=blocks(5, tokens=1000)
    )

    assert context.truncation.blocks_admitted == 5
    assert REASON_TOKEN_CAP not in context.truncation.reason_keys


def test_the_four_reason_keys_are_distinct_and_namespaced() -> None:
    """A truncation without its own key is not reportable, so none of them may collide."""
    keys = {REASON_UNCITABLE, REASON_BLOCK_CAP, REASON_CHUNK_CAP, REASON_TOKEN_CAP}

    assert len(keys) == 4
    assert all(key.startswith("context.dropped_") for key in keys)


def test_reason_keys_are_deduplicated_and_ordered_deterministically() -> None:
    """Many blocks hitting one cap is one reason, reported once."""
    context = assemble_context(budget=ContextBudget(max_blocks=1), blocks=blocks(10))

    assert context.truncation.reason_keys == (REASON_BLOCK_CAP,)


# --- nothing cut means nothing reported ----------------------------------------------------------


def test_an_assembly_within_every_cap_reports_no_truncation() -> None:
    """`truncated` is the flag an agent turns into a partial outcome; it must not over-report."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(3))

    assert context.truncation.truncated is False
    assert context.truncation.reason_keys == ()
    assert context.truncation.blocks_dropped == 0
    assert context.truncation.uncitable_dropped == 0


def test_an_empty_assembly_is_empty_and_not_truncated() -> None:
    """Nothing supplied is not the same as something cut."""
    context = assemble_context(budget=ContextBudget())

    assert context.is_empty
    assert context.truncation.truncated is False


# --- BoundedContext -------------------------------------------------------------------------------


def test_allows_is_true_only_for_a_location_that_was_actually_supplied() -> None:
    """This is the check the fabricated-citation refusal rests on."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(2))

    assert context.allows(build_agent_provenance(page=1, block_id="b-1"))
    assert not context.allows(build_agent_provenance(page=99, block_id="b-99"))


def test_allows_is_false_for_a_location_that_was_dropped_by_the_cap() -> None:
    """A dropped block is not citable: the agent never saw it."""
    context = assemble_context(budget=ContextBudget(max_blocks=1), blocks=blocks(3))

    assert context.allows(build_agent_provenance(page=1, block_id="b-1"))
    assert not context.allows(build_agent_provenance(page=2, block_id="b-2"))


def test_citations_are_deduplicated() -> None:
    """One location cited twice is one citation, so markers stay stable."""
    duplicate = build_ir_block(page=1, block_id="b-1", text="Same block, twice.")

    context = assemble_context(budget=ContextBudget(), blocks=[duplicate, duplicate])

    assert len(context.citations) == 1
    assert len(context.passages) == 2  # both admitted, both pointing at one location


def test_the_prompt_block_is_the_only_shape_content_reaches_a_prompt_in() -> None:
    """Fenced and inert, with a numbered marker per passage."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(2))

    block = context.prompt_block()

    assert block.startswith(FENCE_OPEN)
    assert block.endswith(FENCE_CLOSE)
    assert f"[1] {EXCERPT_OPEN}" in block
    assert f"[2] {EXCERPT_OPEN}" in block


def test_the_prompt_block_applies_a_per_passage_character_cap() -> None:
    """The budget's character cap has to reach the rendered passage."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(1))

    assert TRUNCATION_MARK in context.prompt_block(max_chars_per_passage=4)


def test_a_passage_can_be_resolved_back_from_its_citation() -> None:
    """A verifier needs the exact passage a claim cited, not a similar one."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(2))

    passage = context.passage_for(build_agent_provenance(page=2, block_id="b-2"))

    assert passage is not None
    assert passage.inert() == "Block number 2 of the document."
    assert context.passage_for(build_agent_provenance(page=99, block_id="b-99")) is None


def test_a_bounded_context_repr_carries_counts_and_no_passage_text() -> None:
    """A context reaching a debug line must not print the document."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(2))

    rendered = repr(context)
    assert "passages=2" in rendered
    assert "Block number 1" not in rendered


def test_log_fields_are_counts_and_a_sensitivity_label_only() -> None:
    """Identifiers and counts; there is no field here that can carry a passage."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(2))

    fields = context.log_fields()

    assert fields["passage_count"] == 2
    assert fields["citation_count"] == 2
    assert "Block number 1" not in str(fields)
    assert set(TruncationReport().log_fields()) <= set(fields)


# --- sensitivity inherits the strictest level it holds -------------------------------------------


def test_a_context_with_no_evidence_resolves_to_the_strictest_sensitivity() -> None:
    """Unknown sensitivity is treated as the strictest: fail closed, per the project rule."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(1))

    assert context.sensitivity is Sensitivity.strictest([])


def test_a_context_inherits_the_strictest_sensitivity_among_its_chunks(
    make_scored_chunk: Callable[..., ScoredChunk],
    make_evidence_pack: Callable[..., EvidencePack],
) -> None:
    """One sensitive passage makes the whole assembled context sensitive."""
    low = make_scored_chunk(
        chunk_id="chunk-1", page=1, block_id="c-1", sensitivity=Sensitivity.PUBLIC
    )
    high = make_scored_chunk(
        chunk_id="chunk-2", page=2, block_id="c-2", sensitivity=Sensitivity.SENSITIVE
    )

    context = assemble_context(budget=ContextBudget(), pack=make_evidence_pack(chunks=[low, high]))

    assert context.sensitivity is Sensitivity.SENSITIVE


# --- the truncation report is the thing that travels ---------------------------------------------


def test_the_truncation_report_is_frozen_and_closed() -> None:
    """It goes into the agent output, so nothing downstream may edit or extend it."""
    report = TruncationReport()

    with pytest.raises(ValidationError):
        report.blocks_dropped = 5
    with pytest.raises(ValidationError):
        TruncationReport(silently_dropped=5)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "overrides",
    [{"blocks_dropped": 1}, {"chunks_dropped": 1}, {"uncitable_dropped": 1}],
)
def test_any_drop_at_all_sets_the_truncated_flag(overrides: dict[str, Any]) -> None:
    """Every kind of cut counts as truncation, including the uncitable one."""
    assert TruncationReport(**overrides).truncated is True


def test_admitted_counts_alone_do_not_set_the_truncated_flag() -> None:
    """Admitting passages is not a cut."""
    report = TruncationReport(blocks_admitted=9, chunks_admitted=9, tokens_admitted=99)

    assert report.truncated is False


def test_a_bounded_context_keeps_its_passages_wrapped() -> None:
    """Content stays inside UntrustedText, so it cannot reach a log line by interpolation."""
    context = assemble_context(budget=ContextBudget(), blocks=blocks(1))

    assert "Block number 1" not in f"{context.passages[0]}"
    assert context.passages[0].provenance is not None


def test_a_context_built_directly_derives_its_allowed_set_from_its_citations() -> None:
    """`allows` is driven by the citation list, not by the passage list."""
    citation = build_agent_provenance()

    context = BoundedContext(
        passages=(),
        citations=(citation,),
        truncation=TruncationReport(),
        sensitivity=Sensitivity.INTERNAL,
    )

    assert context.allows(citation)
    assert isinstance(citation, Provenance)
