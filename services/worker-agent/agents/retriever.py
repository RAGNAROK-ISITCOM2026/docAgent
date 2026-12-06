"""Retriever Agent: find reliable passages in the authorized corpus.

This module does **not** reimplement retrieval. `../rag/` already owns the mechanics and the
security filter; the Retriever is the contract around it: typed input, bounded top-k, an
evidence budget, the ACL re-check on exactly what it hands out, and an outcome that abstains
instead of returning a quietly empty pack.

The vector store is reached through the injected `EmbeddingPort`/`VectorStorePort` with the
filter inside the query (`rag/filters.py`), not through the Tool Broker: the broker governs
agent-initiated tool use, and a retrieval whose filter could be chosen per call is exactly what
`build_filters` exists to prevent. So this role declares no tools.
"""

from __future__ import annotations

from typing import Final

from docagent_shared.errors import TenantIsolationError
from docagent_shared.evidence import EvidencePack
from docagent_shared.ports import (
    ClockPort,
    EmbeddingPort,
    LoggerPort,
    PassageSearchPort,
    VectorStorePort,
)
from docagent_shared.subject import Subject
from pydantic import BaseModel, ConfigDict, Field

from rag.budget import apply_budget
from rag.evidence import build_evidence_pack, with_section_assignments
from rag.filters import CorpusPolicy, require_retrieval_access
from rag.retrieval import MAX_TOP_K, assert_tenant_isolation, retrieve

from .base.contract import (
    AgentContract,
    AgentInvocation,
    AgentOutcome,
    AgentRole,
    ContractLimits,
    register_agent,
)
from .base.runtime import AgentRunContext, partial, refusal, success

# Defaults sized for a 4-vCPU worker: one retrieval must not monopolise it.
DEFAULT_TOP_K: Final[int] = 20
DEFAULT_MAX_CHUNKS: Final[int] = 24
DEFAULT_MAX_TOKENS: Final[int] = 6000
DEFAULT_MIN_SCORE: Final[float] = 0.25

REASON_NO_EVIDENCE: Final[str] = "retriever.no_evidence"
REASON_TRUNCATED: Final[str] = "retriever.budget_truncated"


class RetrieverInput(BaseModel):
    """Query, tenant, collection and document filter. The filter is built, never supplied."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation: AgentInvocation
    subject: Subject
    # Without a recorded legal basis and purpose the corpus is blocked, not retrieved: this is
    # passed through to `rag.filters`, which refuses a missing policy.
    corpus_policy: CorpusPolicy | None = None
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1)
    min_score: float = Field(default=DEFAULT_MIN_SCORE, ge=0.0, le=1.0)
    max_chunks: int = Field(default=DEFAULT_MAX_CHUNKS, ge=1)
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1)
    section_ids: tuple[str, ...] = ()
    per_section: int | None = Field(default=None, ge=1)

    def bounded_top_k(self) -> int:
        """Clamped, not refused: an over-large request is a caller bug, not a security event."""
        return min(self.top_k, MAX_TOP_K)


class RetrievalStats(BaseModel):
    """How the pack was produced, for audit and reproducibility. No query text, ever."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    top_k: int = Field(ge=0)
    strategy: str = "dense"
    candidates_seen: int = Field(default=0, ge=0)
    kept: int = Field(default=0, ge=0)
    budget_dropped: int = Field(default=0, ge=0)
    truncated: bool = False
    acl_rechecked: bool = False  # proof the post-retrieval check ran, not that it found nothing

    def log_fields(self) -> dict[str, object]:
        return dict(self.model_dump())


class RetrieverOutput(BaseModel):
    """The Evidence Pack, or none of it plus the reason. Never a silently empty success."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    retrieval: RetrievalStats
    outcome: AgentOutcome
    pack: EvidencePack | None = None

    def log_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {**self.retrieval.log_fields(), **self.outcome.log_fields()}
        if self.pack is not None:
            fields |= self.pack.log_fields()
        return fields


RETRIEVER_CONTRACT: Final[AgentContract] = register_agent(
    AgentContract(
        role=AgentRole.RETRIEVER,
        mission_key="agent.retriever.mission",
        input_model=RetrieverInput,
        output_model=RetrieverOutput,
        tools=frozenset(),  # see the module docstring: ports with a built-in filter, not tools
        limits=ContractLimits(
            max_output_tokens=1024,
            max_input_tokens=2048,
            timeout_seconds=30,
            max_attempts=2,
            max_tool_calls=0,
            stop_condition_key="agent.retriever.stop.budget_filled_or_no_evidence",
        ),
    )
)


def retrieve_evidence(
    run: AgentRunContext[RetrieverInput],
    *,
    embedder: EmbeddingPort | None = None,
    store: VectorStorePort | None = None,
    passages: PassageSearchPort | None = None,
    clock: ClockPort,
    logger: LoggerPort | None = None,
) -> RetrieverOutput:
    """Retrieve, budget, re-check the ACL on what is kept, and report the pack or the absence."""
    payload = run.payload
    ctx = payload.invocation.identity
    log = logger or run.logger

    # ACL before retrieval. `rag.retrieve` checks again internally; both are deliberate.
    require_retrieval_access(ctx)

    top_k = payload.bounded_top_k()
    candidates = retrieve(
        payload.subject,
        ctx=ctx,
        embedder=embedder,
        store=store,
        passages=passages,
        top_k=top_k,
        min_score=payload.min_score,
        logger=log,
        corpus_policy=payload.corpus_policy,
    )

    kept, truncated = apply_budget(
        candidates, max_chunks=payload.max_chunks, max_tokens=payload.max_tokens
    )

    # The post-check that matters: it runs on exactly the chunks this agent hands out, after
    # budgeting, not on the store's raw answer.
    assert_tenant_isolation(kept, ctx)

    stats = RetrievalStats(
        top_k=top_k,
        candidates_seen=len(candidates),
        kept=len(kept),
        budget_dropped=len(candidates) - len(kept),
        truncated=truncated,
        acl_rechecked=True,
    )

    if not kept:
        # Refusal, not an empty success: downstream must abstain rather than answer from the
        # question alone, and an `ok` with zero chunks invites exactly that.
        log.warn("agent.retriever_no_evidence", **run.log_fields(), **stats.log_fields())
        return RetrieverOutput(retrieval=stats, outcome=refusal(reason_key=REASON_NO_EVIDENCE))

    pack = build_evidence_pack(
        payload.subject,
        kept,
        corpus_id=ctx.corpus_id,
        clock=clock,
        truncated=truncated,
    )
    if payload.section_ids:
        pack = with_section_assignments(pack, payload.section_ids, per_section=payload.per_section)

    # Re-checked on the assembled pack too: `with_section_assignments` rebuilds it, and the pack
    # is the object that actually travels, so it is the one worth re-verifying.
    if pack.tenant_id is not None and pack.tenant_id != ctx.tenant_id:
        raise TenantIsolationError(
            "assembled evidence pack is not the caller's tenant",
            tenant_id=ctx.tenant_id,
            corpus_id=ctx.corpus_id,
            correlation_id=ctx.correlation_id,
        )

    outcome = partial(reason_key=REASON_TRUNCATED) if truncated else success()
    output = RetrieverOutput(pack=pack, retrieval=stats, outcome=outcome)
    # Merged, not double-splatted: both projections carry `corpus_id` (the caller's scope and the
    # pack's own), and passing them as two keyword sets would be a duplicate argument.
    log.info("agent.retriever_done", **(run.log_fields() | output.log_fields()))
    return output


__all__ = [
    "DEFAULT_MAX_CHUNKS",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_MIN_SCORE",
    "DEFAULT_TOP_K",
    "REASON_NO_EVIDENCE",
    "REASON_TRUNCATED",
    "RETRIEVER_CONTRACT",
    "RetrievalStats",
    "RetrieverInput",
    "RetrieverOutput",
    "retrieve_evidence",
]
