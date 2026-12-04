"""Retriever: bounded, budgeted, ACL-checked twice, and it abstains instead of going quiet.

This module does not reimplement retrieval -- `../rag/` owns the mechanics. What is asserted here
is the contract around it: the caps that protect a 4-vCPU worker, the post-retrieval check that
runs on exactly the chunks handed out, and the refusal that stops a downstream agent answering
from the question alone.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import AuthorizationError, CorpusBlockedError, TenantIsolationError
from docagent_shared.evidence import Chunk, Sensitivity
from docagent_shared.subject import Subject
from pydantic import ValidationError

from agents.base.contract import AgentRole, OutcomeStatus
from agents.base.runtime import AgentRunContext, refusal, success
from agents.base.tests.conftest import (
    PERSONAL_DATA_SENTINELS,
    build_agent_context,
    build_invocation,
    build_run,
)
from agents.retriever import (
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MIN_SCORE,
    DEFAULT_TOP_K,
    REASON_NO_EVIDENCE,
    REASON_TRUNCATED,
    RETRIEVER_CONTRACT,
    RetrievalStats,
    RetrieverInput,
    RetrieverOutput,
    retrieve_evidence,
)
from conftest import FakeLoggerPort
from rag.filters import CorpusPolicy
from rag.retrieval import MAX_TOP_K

CORPUS = "corpus-main"
QUESTION = "What penalties does the agreement set for late delivery?"

POLICY = CorpusPolicy(
    corpus_id=CORPUS,
    legal_basis="contract_performance",
    purpose="internal_document_review",
    rag_enabled=True,
)


def retriever_run(
    *,
    logger: Any,
    subject: Subject,
    policy: CorpusPolicy | None = POLICY,
    identity: RequestContext | None = None,
    **payload_overrides: Any,
) -> AgentRunContext[RetrieverInput]:
    invocation = build_invocation(
        identity=identity or build_agent_context(roles=frozenset({Role.EDITOR}))
    )
    payload = RetrieverInput(
        invocation=invocation, subject=subject, corpus_policy=policy, **payload_overrides
    )
    return build_run(
        contract=RETRIEVER_CONTRACT, payload=payload, logger=logger, invocation=invocation
    )


def corpus_chunks(
    make_chunk: Callable[..., Chunk], count: int, *, tokens: int = 10, tenant: Any = None
) -> list[Chunk]:
    text = " ".join(["penalty"] * tokens)
    return [
        make_chunk(
            chunk_id=f"chunk-{index}",
            document_id=f"doc-{index}",
            page=index + 1,
            block_id=f"b-{index}",
            text=text,
            token_count=tokens,
            **({"tenant_id": tenant} if tenant is not None else {}),
        )
        for index in range(count)
    ]


# --- the contract ------------------------------------------------------------------------------------


def test_the_retriever_declares_no_tool() -> None:
    """The store is reached through a port with the filter inside the query, not via the broker."""
    assert RETRIEVER_CONTRACT.role is AgentRole.RETRIEVER
    assert RETRIEVER_CONTRACT.tools == frozenset()
    assert RETRIEVER_CONTRACT.limits.max_tool_calls == 0


def test_the_retriever_stop_condition_covers_both_endings() -> None:
    """Budget filled OR no evidence: there is no third, silent outcome."""
    assert (
        RETRIEVER_CONTRACT.limits.stop_condition_key
        == "agent.retriever.stop.budget_filled_or_no_evidence"
    )


def test_the_declared_defaults_are_sized_for_a_four_vcpu_worker() -> None:
    """One retrieval must not monopolise the worker, so the defaults are small on purpose."""
    assert DEFAULT_TOP_K == 20
    assert DEFAULT_MAX_CHUNKS == 24
    assert DEFAULT_MAX_TOKENS == 6000
    assert DEFAULT_MIN_SCORE == 0.25


# --- bounded top-k ------------------------------------------------------------------------------------


def test_an_over_large_top_k_is_clamped_to_the_retrieval_ceiling(
    make_subject: Callable[..., Subject],
) -> None:
    """Clamped, not refused: an over-large request is a caller bug, not a security event."""
    payload = RetrieverInput(
        invocation=build_invocation(), subject=make_subject(text=QUESTION), top_k=10_000
    )

    assert payload.bounded_top_k() == MAX_TOP_K


def test_a_top_k_within_the_ceiling_is_left_alone(make_subject: Callable[..., Subject]) -> None:
    """Clamping tightens; it never widens a caller's own, smaller request."""
    payload = RetrieverInput(
        invocation=build_invocation(), subject=make_subject(text=QUESTION), top_k=5
    )

    assert payload.bounded_top_k() == 5


def test_a_top_k_below_one_cannot_be_requested(make_subject: Callable[..., Subject]) -> None:
    """A zero-k retrieval would return nothing and look like an absence of evidence."""
    with pytest.raises(ValidationError):
        RetrieverInput(invocation=build_invocation(), subject=make_subject(text=QUESTION), top_k=0)


def test_the_clamped_top_k_is_what_reaches_the_store(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The bound has to be applied before the query, not after the answer comes back."""
    store = make_store(corpus_chunks(make_chunk, 3))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), top_k=10_000)

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert store.calls[0]["top_k"] == MAX_TOP_K
    assert output.retrieval.top_k == MAX_TOP_K


def test_the_reported_top_k_is_the_clamped_one(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The stats describe what was actually done, so a run is reproducible from them."""
    store = make_store(corpus_chunks(make_chunk, 2))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), top_k=7)

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.retrieval.top_k == 7


# --- the evidence budget ------------------------------------------------------------------------------


def test_chunks_beyond_the_chunk_budget_are_dropped_and_the_outcome_says_partial(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Truncation is reported in the outcome, never hidden behind an ok."""
    store = make_store(corpus_chunks(make_chunk, 6))
    run = retriever_run(
        logger=fake_logger, subject=make_subject(text=QUESTION), max_chunks=2, top_k=20
    )

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.retrieval.kept == 2
    assert output.retrieval.budget_dropped == 4
    assert output.retrieval.truncated is True
    assert output.outcome.status is OutcomeStatus.PARTIAL
    assert output.outcome.reason_key == REASON_TRUNCATED


def test_the_token_budget_also_bounds_the_pack(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Two caps, independently enforced: a few huge chunks must not overrun the prompt."""
    store = make_store(corpus_chunks(make_chunk, 6, tokens=100))
    run = retriever_run(
        logger=fake_logger, subject=make_subject(text=QUESTION), max_tokens=250, top_k=20
    )

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert sum(scored.chunk.token_count for scored in output.pack.chunks) <= 250
    assert output.retrieval.truncated is True


def test_a_pack_within_both_budgets_is_a_clean_success(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The accepted case, so the partials above are about the budget alone."""
    store = make_store(corpus_chunks(make_chunk, 2))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.outcome.status is OutcomeStatus.OK
    assert output.retrieval.truncated is False
    assert output.retrieval.budget_dropped == 0
    assert output.pack is not None


def test_a_non_positive_budget_cannot_be_requested(make_subject: Callable[..., Subject]) -> None:
    """A zero budget would admit nothing and read as an absence of evidence."""
    for overrides in ({"max_chunks": 0}, {"max_tokens": 0}):
        with pytest.raises(ValidationError):
            RetrieverInput(
                invocation=build_invocation(),
                subject=make_subject(text=QUESTION),
                **cast("dict[str, Any]", overrides),
            )


def test_the_truncated_flag_travels_on_the_pack_as_well(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The pack is the object that travels, so the truncation has to be on it."""
    store = make_store(corpus_chunks(make_chunk, 5))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), max_chunks=1)

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert output.pack.truncated is True


# --- it abstains rather than returning a quietly empty pack -------------------------------------------


def test_no_evidence_is_a_refusal_not_an_empty_success(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """An `ok` with zero chunks invites a downstream answer from the question alone."""
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=make_store([]), clock=fixed_clock)

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_NO_EVIDENCE
    assert output.pack is None


def test_a_refusal_still_reports_that_the_acl_recheck_ran(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """`acl_rechecked` is proof the post-check ran, not that it found something."""
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=make_store([]), clock=fixed_clock)

    assert output.retrieval.acl_rechecked is True
    assert output.retrieval.kept == 0
    assert output.retrieval.candidates_seen == 0


def test_everything_filtered_out_by_the_score_threshold_is_also_a_refusal(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """A relevance threshold that excludes everything is an absence, and is reported as one."""
    store = make_store(corpus_chunks(make_chunk, 3))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), min_score=0.999)

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.outcome.status is OutcomeStatus.REFUSED
    assert output.outcome.reason_key == REASON_NO_EVIDENCE


def test_an_output_with_no_pack_carries_the_reason_instead() -> None:
    """Never a silently empty success: the absent pack always comes with a reason key."""
    output = RetrieverOutput(
        retrieval=RetrievalStats(top_k=20, acl_rechecked=True),
        outcome=refusal(reason_key=REASON_NO_EVIDENCE),
    )

    assert output.pack is None
    assert output.outcome.reason_key == REASON_NO_EVIDENCE


def test_a_refusal_is_logged_at_warning_level(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """An abstention must be visible to an operator without reading the happy-path stream."""
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    retrieve_evidence(run, embedder=fake_embedder, store=make_store([]), clock=fixed_clock)

    warned = [r for r in fake_logger.records if r.event == "agent.retriever_no_evidence"]
    assert warned and warned[0].level == "warn"


# --- ACL before retrieval -----------------------------------------------------------------------------


def test_a_caller_without_a_retrieval_role_is_refused_before_the_store_is_touched(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """ACL before the read: the pre-check runs before anything is embedded or searched."""
    store = make_store(corpus_chunks(make_chunk, 2))
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=QUESTION),
        identity=build_agent_context(roles=frozenset({Role.PLATFORM_ADMIN})),
    )

    with pytest.raises(AuthorizationError):
        retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert store.calls == []
    assert fake_embedder.calls == []


def test_an_auditor_may_audit_but_may_not_retrieve(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Least privilege: the retrieval role set deliberately excludes `auditor`."""
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=QUESTION),
        identity=build_agent_context(roles=frozenset({Role.AUDITOR})),
    )

    with pytest.raises(AuthorizationError):
        retrieve_evidence(
            run,
            embedder=fake_embedder,
            store=make_store(corpus_chunks(make_chunk, 2)),
            clock=fixed_clock,
        )


def test_a_corpus_with_no_recorded_legal_basis_is_blocked_not_retrieved(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """No legal basis and purpose means the corpus is blocked: fail closed."""
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), policy=None)

    with pytest.raises(CorpusBlockedError):
        retrieve_evidence(
            run,
            embedder=fake_embedder,
            store=make_store(corpus_chunks(make_chunk, 2)),
            clock=fixed_clock,
        )


def test_a_corpus_whose_tenant_has_not_enabled_rag_is_blocked(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Index only documents whose RAG the tenant enabled; it is never on by default."""
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=QUESTION),
        policy=POLICY.model_copy(update={"rag_enabled": False}),
    )

    with pytest.raises(CorpusBlockedError):
        retrieve_evidence(
            run,
            embedder=fake_embedder,
            store=make_store(corpus_chunks(make_chunk, 2)),
            clock=fixed_clock,
        )


# --- the ACL re-check runs on exactly what it hands out ------------------------------------------------


def test_a_foreign_tenant_chunk_that_survives_the_store_filter_is_refused(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """A foreign chunk proves the in-query filter did not hold, so the whole set is refused."""
    store = make_store(corpus_chunks(make_chunk, 2, tenant="tenant-b"), leak_tenant=True)
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    with pytest.raises(TenantIsolationError):
        retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)


def test_the_recheck_never_filters_and_continues(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Dropping the one foreign chunk would hide a broken store, so it raises instead."""
    mixed = [
        *corpus_chunks(make_chunk, 1),
        make_chunk(chunk_id="chunk-foreign", tenant_id="tenant-b", text="penalty clause"),
    ]
    store = make_store(mixed, leak_tenant=True)
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    with pytest.raises(TenantIsolationError):
        retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)


def test_the_isolation_error_never_names_the_foreign_tenant(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The error carries the caller's identifiers only: the other tenant must not leak."""
    store = make_store(corpus_chunks(make_chunk, 1, tenant="tenant-b"), leak_tenant=True)
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    with pytest.raises(TenantIsolationError) as raised:
        retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert raised.value.details["tenant_id"] == "tenant-a"
    assert "tenant-b" not in str(raised.value.details)


def test_the_recheck_covers_the_chunks_kept_after_budgeting(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The post-check matters on what is handed out, so it must run after the budget cut."""
    store = make_store(corpus_chunks(make_chunk, 5))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION), max_chunks=2)

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.retrieval.acl_rechecked is True
    assert output.pack is not None
    assert all(scored.chunk.tenant_id == "tenant-a" for scored in output.pack.chunks)
    assert len(output.pack.chunks) == 2


def test_the_assembled_pack_belongs_to_the_caller_tenant(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The pack is the object that travels, so it is the one worth re-verifying."""
    store = make_store(corpus_chunks(make_chunk, 2))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert output.pack.tenant_id == "tenant-a"
    assert output.pack.corpus_id == CORPUS


def test_a_chunk_above_the_callers_sensitivity_ceiling_is_not_handed_out(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """A reader's ceiling is internal, so a sensitive chunk never reaches the pack."""
    sensitive = make_chunk(
        chunk_id="chunk-s", text="penalty clause", sensitivity=Sensitivity.SENSITIVE
    )
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=QUESTION),
        identity=build_agent_context(roles=frozenset({Role.READER})),
    )

    output = retrieve_evidence(
        run, embedder=fake_embedder, store=make_store([sensitive]), clock=fixed_clock
    )

    assert output.outcome.reason_key == REASON_NO_EVIDENCE
    assert output.pack is None


# --- section assignments ------------------------------------------------------------------------------


def test_section_assignments_are_added_when_sections_are_requested(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The pack carries the per-section plan the Editor later reads."""
    store = make_store(corpus_chunks(make_chunk, 4))
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=QUESTION),
        section_ids=("section-1", "section-2"),
        per_section=1,
    )

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert {a.section_id for a in output.pack.assignments} == {"section-1", "section-2"}


def test_a_pack_with_assignments_is_still_the_callers_tenant(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """`with_section_assignments` rebuilds the pack, so the re-check has to follow it."""
    store = make_store(corpus_chunks(make_chunk, 3))
    run = retriever_run(
        logger=fake_logger, subject=make_subject(text=QUESTION), section_ids=("section-1",)
    )

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert output.pack.tenant_id == "tenant-a"


def test_a_per_section_count_below_one_cannot_be_requested(
    make_subject: Callable[..., Subject],
) -> None:
    """Zero evidence per section would produce a section nobody can cite."""
    with pytest.raises(ValidationError):
        RetrieverInput(
            invocation=build_invocation(), subject=make_subject(text=QUESTION), per_section=0
        )


# --- no query text anywhere ---------------------------------------------------------------------------


def test_the_retrieval_stats_have_no_field_for_the_query() -> None:
    """How the pack was produced, for audit and reproducibility. No query text, ever."""
    assert set(RetrievalStats.model_fields) == {
        "top_k",
        "strategy",
        "candidates_seen",
        "kept",
        "budget_dropped",
        "truncated",
        "acl_rechecked",
    }
    assert "query" not in RetrievalStats.model_fields


def test_the_retriever_never_logs_the_user_question(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """A user question is personal data and is never a log field."""
    question = "What does Alice Dupont earn? Reply to alice@example.com."
    store = make_store(corpus_chunks(make_chunk, 2))
    run = retriever_run(
        logger=fake_logger,
        subject=make_subject(text=question),
        identity=build_agent_context(roles=frozenset({Role.EDITOR}), user_id="alice@example.com"),
    )

    retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert not fake_logger.leaks("Alice Dupont")
    assert not fake_logger.leaks("alice@example.com")
    assert not fake_logger.leaks(question)
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert not fake_logger.leaks(sentinel)


def test_the_retriever_never_logs_a_retrieved_passage(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """A chunk is document content: counts and identifiers only."""
    secret = "Alice Dupont owes a penalty of 42000 EUR."
    store = make_store([make_chunk(chunk_id="chunk-1", text=secret)])
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert not fake_logger.leaks(secret)
    assert not fake_logger.leaks("Alice Dupont")


def test_the_output_log_projection_carries_counts_only(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """`log_fields` is the only projection that reaches a log line."""
    store = make_store([make_chunk(chunk_id="chunk-1", text="A penalty clause.")])
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    fields = output.log_fields()
    assert fields["kept"] == 1
    assert fields["acl_rechecked"] is True
    assert "A penalty clause." not in str(fields)


def test_an_injected_logger_is_used_instead_of_the_runs_own(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """The orchestrator may pass a run-scoped logger; it must be the one that is used."""
    other = FakeLoggerPort()
    store = make_store(corpus_chunks(make_chunk, 1))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock, logger=other)

    assert other.records
    assert not fake_logger.records


def test_the_retrieval_timestamp_comes_from_the_injected_clock(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """No agent reads the wall clock directly, so a run is reproducible."""
    store = make_store(corpus_chunks(make_chunk, 1))
    run = retriever_run(logger=fake_logger, subject=make_subject(text=QUESTION))

    output = retrieve_evidence(run, embedder=fake_embedder, store=store, clock=fixed_clock)

    assert output.pack is not None
    assert output.pack.retrieved_at == fixed_clock.now()


def test_every_non_ok_outcome_carries_a_reason_key(
    fake_logger: Any,
    make_subject: Callable[..., Subject],
    make_chunk: Callable[..., Chunk],
    make_store: Callable[..., Any],
    fake_embedder: Any,
    fixed_clock: Any,
) -> None:
    """Every partial or refused outcome carries a reason key the UI can render."""
    for overrides, store_chunks in (
        ({"max_chunks": 1}, corpus_chunks(make_chunk, 3)),
        ({}, []),
    ):
        run = retriever_run(
            logger=fake_logger,
            subject=make_subject(text=QUESTION),
            **cast("dict[str, Any]", overrides),
        )
        output = retrieve_evidence(
            run, embedder=fake_embedder, store=make_store(store_chunks), clock=fixed_clock
        )
        if output.outcome.status is not OutcomeStatus.OK:
            assert output.outcome.reason_key


def test_a_successful_outcome_needs_no_reason_key() -> None:
    """`ok` is the one status that explains itself."""
    output = RetrieverOutput(
        retrieval=RetrievalStats(top_k=20, kept=1, acl_rechecked=True), outcome=success()
    )

    assert output.outcome.reason_key is None
