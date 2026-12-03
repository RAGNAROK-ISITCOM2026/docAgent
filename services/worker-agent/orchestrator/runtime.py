"""The run-scoped `PortsFactory`: the one caller of `nodes.default_ports()`.

`default_ports()` is where the real `rag`, `agents` and `export` entry points are bound. It is a
factory rather than a module-level singleton because two of its inputs are *run*-scoped, not
process-scoped: the corpus policy (legal basis and purpose for this corpus) and the review floor
the run executes under. Building the ports once per process would mean one run's policy deciding
another run's retrieval filter.

Nothing here constructs a client. The embedder, the vector store, the Tool Broker and the
Analyzer's extraction port all arrive already built; this module only decides, per run, which of
them the graph may see.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from docagent_shared.context import RequestContext
from docagent_shared.ports import ClockPort, EmbeddingPort, LoggerPort, VectorStorePort

from .decision import PolicySnapshot
from .nodes import Ports, default_ports
from .ports import RunInput

if TYPE_CHECKING:
    from agents.analyzer import ExtractionPort
    from agents.base.tools import ToolBroker
    from rag.filters import CorpusPolicy

# Evidence budget defaults, sized for a 4-vCPU worker: one run must not monopolise it. They mirror
# `agents/retriever.py`'s own defaults so both paths through retrieval agree.
DEFAULT_MIN_SCORE = 0.25
DEFAULT_MAX_EVIDENCE_CHUNKS = 24
DEFAULT_MAX_EVIDENCE_TOKENS = 6000


@dataclass(frozen=True, slots=True)
class RuntimeDependencies:
    """Everything process-scoped the graph needs. Built once at startup, reused for every run."""

    logger: LoggerPort
    clock: ClockPort
    embedder: EmbeddingPort
    store: VectorStorePort
    min_score: float = DEFAULT_MIN_SCORE
    max_evidence_chunks: int = DEFAULT_MAX_EVIDENCE_CHUNKS
    max_evidence_tokens: int = DEFAULT_MAX_EVIDENCE_TOKENS
    # The Tool Broker. Optional only because three of the five agents declare an empty allowlist;
    # without it the Auditor's adapter refuses its own invocation and raises review rather than
    # reporting on a ruleset it could not look up.
    broker: ToolBroker | None = None
    # The Analyzer's LLM Adapter or rule engine. No default and no fallback: without it
    # `extract_claims` stays unbound and a plan selecting the step is refused with
    # `NodePortUnbound`. See `nodes.default_ports`.
    extractor: ExtractionPort | None = None


def corpus_policy_from(policy: PolicySnapshot) -> CorpusPolicy | None:
    """The run command's recorded corpus grounds as a `CorpusPolicy`, or None if it carries none.

    This function is why a run can retrieve at all. Until it existed, `ports_factory` called
    `build_ports` with no `corpus_policy` and nothing else supplied one, so `_validated_policy`
    raised `CorpusBlockedError` at the `retrieve` node of **every** run — measured against a live
    broker and a live internal API, not inferred. The grounds were already travelling inside the
    run command; nothing read them.

    None is returned rather than a permissive default being invented whenever the producer
    supplied no corpus id, legal basis or purpose. That keeps the refusal exactly where the rule
    wants it: a corpus with no recorded legal basis and purpose is blocked, not retrieved.
    `rag.filters` also re-checks the policy against `ctx.corpus_id`, so one naming a different
    corpus than the run's own scope is still refused downstream.
    """
    from rag.filters import CorpusPolicy as _CorpusPolicy

    if not policy.has_corpus_grounds:
        return None
    # Narrowed by `has_corpus_grounds`, which also rejects blank.
    assert policy.corpus_id is not None
    assert policy.legal_basis is not None
    assert policy.purpose is not None
    return _CorpusPolicy(
        corpus_id=policy.corpus_id,
        legal_basis=policy.legal_basis,
        purpose=policy.purpose,
        # Carried, never assumed: this is the tenant's per-corpus opt-in.
        rag_enabled=policy.rag_enabled,
        max_sensitivity=policy.max_sensitivity,
    )


def build_ports(
    deps: RuntimeDependencies,
    ctx: RequestContext,
    run_input: RunInput,
    *,
    corpus_policy: CorpusPolicy | None = None,
) -> Ports:
    """Bind the graph's ports for one run. This is the caller `default_ports()` was written for.

    `corpus_policy` is still never *invented* here. An explicit one wins; otherwise it is derived
    from the run command's own recorded grounds by `corpus_policy_from`, which returns None when
    the command carries none — and None keeps `rag.filters`' refusal. So the fail-closed
    behaviour is unchanged, and a run that genuinely has grounds can now use them.
    """
    del ctx  # the scope travels inside the state and is re-checked per port, not captured here
    if corpus_policy is None:
        corpus_policy = corpus_policy_from(run_input.policy)
    return default_ports(
        logger=deps.logger,
        clock=deps.clock,
        embedder=deps.embedder,
        store=deps.store,
        min_score=deps.min_score,
        max_evidence_chunks=deps.max_evidence_chunks,
        max_evidence_tokens=deps.max_evidence_tokens,
        corpus_policy=corpus_policy,
        broker=deps.broker,
        extractor=deps.extractor,
        # The review floor travels into every agent invocation, so no agent can report a clean
        # outcome for a run whose policy already imposes review.
        policy_requires_review=run_input.policy.review_required,
    )


def ports_factory(deps: RuntimeDependencies) -> Callable[[RequestContext, RunInput], Ports]:
    """Adapt `build_ports` to the `PortsFactory` shape `AgentRunWorker` expects."""

    def factory(ctx: RequestContext, run_input: RunInput) -> Ports:
        return build_ports(deps, ctx, run_input)

    return factory


__all__ = [
    "DEFAULT_MAX_EVIDENCE_CHUNKS",
    "DEFAULT_MAX_EVIDENCE_TOKENS",
    "DEFAULT_MIN_SCORE",
    "RuntimeDependencies",
    "build_ports",
    "corpus_policy_from",
    "ports_factory",
]
