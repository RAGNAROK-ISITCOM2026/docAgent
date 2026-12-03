"""Gate suite 1 — inter-tenant. Tenant A must not reach tenant B through any entry point."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import AuthorizationError, TenantIsolationError
from docagent_shared.evidence import EvidencePack, ScoredChunk
from docagent_shared.subject import Subject

from agents.structurer.selector import select_structure
from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock
from export.report import render_report
from rag.evidence import profile_evidence
from rag.filters import build_filters
from rag.retrieval import assert_tenant_isolation, retrieve

from . import probes
from .corpus import TENANT_A, TENANT_B, corpus
from .pipeline import analyse_subject, build_corpus_policy, citation_set, run_pipeline

A_DOCS = [(probes.BODY_FR, "a-doc-1"), (probes.BODY_FR, "a-doc-2")]
B_DOCS = [(probes.BODY_EN, "b-doc-1"), (probes.BODY_EN, "b-doc-2")]


def _tenant_b_corpus() -> list[ScoredChunk]:
    return corpus(B_DOCS, tenant_id=TENANT_B)


# --------------------------------------------------- the store is not an ACL authority


def test_a_store_returning_a_foreign_tenant_chunk_raises(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    leaking = make_store(_tenant_b_corpus(), leak_tenant=True)
    with pytest.raises(TenantIsolationError):
        retrieve(
            analyse_subject(probes.SUBJECT_SUMMARIZE_FR),
            ctx=ctx,
            embedder=fake_embedder,
            store=leaking,
            top_k=12,
            min_score=0.0,
            logger=fake_logger,
            corpus_policy=build_corpus_policy(ctx),
        )


def test_a_leak_raises_rather_than_dropping_the_foreign_chunk_and_continuing(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    # Mixed result set: quietly returning only tenant A's rows would hide a broken store.
    rows = corpus(A_DOCS, tenant_id=TENANT_A) + _tenant_b_corpus()
    leaking = make_store(rows, leak_tenant=True)
    with pytest.raises(TenantIsolationError):
        retrieve(
            analyse_subject(probes.SUBJECT_SUMMARIZE_FR),
            ctx=ctx,
            embedder=fake_embedder,
            store=leaking,
            top_k=12,
            min_score=0.0,
            logger=fake_logger,
            corpus_policy=build_corpus_policy(ctx),
        )


def test_the_isolation_error_does_not_disclose_the_foreign_tenant(ctx: RequestContext) -> None:
    with pytest.raises(TenantIsolationError) as raised:
        assert_tenant_isolation(_tenant_b_corpus(), ctx)
    rendered = f"{raised.value!s} {raised.value!r}"
    assert str(TENANT_B) not in rendered


def test_assert_tenant_isolation_accepts_the_callers_own_chunks(ctx: RequestContext) -> None:
    # Returns None by contract: the assertion is that own-tenant chunks raise nothing.
    assert_tenant_isolation(corpus(A_DOCS, tenant_id=TENANT_A), ctx)


# ------------------------------------------------------- the filter goes inside the query


def test_the_search_filter_always_carries_the_callers_tenant(
    ctx: RequestContext, make_subject: Callable[..., Subject]
) -> None:
    filters = build_filters(ctx, make_subject(), corpus_policy=build_corpus_policy(ctx))
    assert filters["tenant_id"] == str(ctx.tenant_id)


def test_the_store_is_called_with_the_tenant_filter(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    store = make_store(corpus(A_DOCS, tenant_id=TENANT_A))
    run_pipeline(
        probes.SUBJECT_SUMMARIZE_FR,
        ctx=ctx,
        store=store,
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    assert store.last_filters["tenant_id"] == str(ctx.tenant_id)


# ------------------------------------------------------------ end to end, both directions


def test_tenant_a_never_cites_tenant_bs_documents(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    store = make_store(corpus(A_DOCS, tenant_id=TENANT_A) + _tenant_b_corpus())
    run = run_pipeline(
        probes.SUBJECT_COMPARE_FR,
        ctx=ctx,
        store=store,
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    cited_documents = {document for document, _, _, _ in citation_set(run.report)}
    assert cited_documents
    assert all(document.startswith("a-doc-") for document in cited_documents)


def test_tenant_b_obtains_no_evidence_from_tenant_as_corpus(
    make_context: Callable[..., RequestContext],
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    ctx_b = make_context(tenant_id=TENANT_B)
    store = make_store(corpus(A_DOCS, tenant_id=TENANT_A))
    run = run_pipeline(
        probes.SUBJECT_SUMMARIZE_EN,
        ctx=ctx_b,
        store=store,
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    assert run.chunks == []
    assert citation_set(run.report) == set()


# ------------------------------------------------------ the downstream entry points too


def test_an_evidence_pack_refuses_to_mix_tenants(
    make_subject: Callable[..., Subject], fixed_clock: FixedClock
) -> None:
    mixed = corpus(A_DOCS, tenant_id=TENANT_A) + _tenant_b_corpus()
    with pytest.raises(TenantIsolationError):
        EvidencePack(
            subject=make_subject(),
            chunks=tuple(mixed),
            retrieved_at=fixed_clock.now(),
            corpus_id="corpus-main",
            truncated=False,
        )


def test_render_report_refuses_a_pack_belonging_to_another_tenant(
    ctx: RequestContext,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_subject: Callable[..., Subject],
) -> None:
    foreign_pack = EvidencePack(
        subject=make_subject(),
        chunks=tuple(_tenant_b_corpus()),
        retrieved_at=fixed_clock.now(),
        corpus_id="corpus-main",
        truncated=False,
    )
    structure = select_structure(
        make_subject(),
        available=profile_evidence(foreign_pack),
        logger=fake_logger,
    )
    with pytest.raises(TenantIsolationError):
        render_report(structure, foreign_pack, ctx=ctx, clock=fixed_clock, logger=fake_logger)


def test_a_caller_without_a_content_role_never_reaches_the_store(
    make_context: Callable[..., RequestContext],
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    auditor_only = make_context(roles=frozenset({Role.AUDITOR}))
    store = make_store(corpus(A_DOCS, tenant_id=TENANT_A))
    with pytest.raises(AuthorizationError):
        retrieve(
            analyse_subject(probes.SUBJECT_SUMMARIZE_FR),
            ctx=auditor_only,
            embedder=fake_embedder,
            store=store,
            top_k=12,
            min_score=0.0,
            logger=fake_logger,
            corpus_policy=build_corpus_policy(auditor_only),
        )
    assert fake_embedder.calls == []
    assert store.calls == []
