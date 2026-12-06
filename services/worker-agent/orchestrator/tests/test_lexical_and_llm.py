"""Lexical retrieval over the run's blocks, the Anthropic extraction port, keys and pricing.

No network: the SDK client is a fake injected through `client_factory`, and the blocks come from
a fake fetcher. What is asserted is behaviour and the privacy contract — that no question,
passage, answer or key reaches a log line.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import FieldInvariantError, TenantIsolationError
from docagent_shared.evidence import Provenance, Sensitivity
from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId, VersionId
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

from agents.base.context import BoundedContext, TruncationReport
from agents.base.untrusted import UntrustedText
from orchestrator.adapters.anthropic_extractor import AnthropicExtractor, output_schema
from orchestrator.adapters.anthropic_pricing import PRICES, price_of
from orchestrator.adapters.internal_api import EvidenceBlock, EvidenceBlocks
from orchestrator.adapters.lexical_retriever import (
    DocumentBlockLexicalRetriever,
    bm25_scores,
    tokenize,
)
from orchestrator.adapters.llm_keys import resolve_key
from orchestrator.errors import (
    LlmBudgetExceeded,
    LlmOutputTruncated,
    LlmProviderRefused,
)
from orchestrator.ports import LlmTarget
from rag.filters import CorpusPolicy
from rag.retrieval import assert_one_backend, retrieve

from .conftest import RecordingLogger

QUESTION = "Quelle est la pénalité de retard prévue au contrat ?"
PENALTY = "Le contrat prévoit une pénalité de retard de 500 euros par jour."
UNRELATED = "Les parties se réunissent chaque trimestre pour un comité de pilotage."
HASH = "sha256:" + "a" * 64
SECRET = "sk-ant-test-sentinel-0123456789"


def _ctx(*, tenant: str = "tenant-a", run: str = "run-1") -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(tenant),
        user_id="user-1",
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
        corpus_id="corpus-1",
        run_id=RunId(run),
        correlation_id=CorrelationId("corr-0001"),
    )


def _block(block_id: str, text: str, *, sensitivity: str = "internal") -> EvidenceBlock:
    return EvidenceBlock(
        document_id="doc-1",
        version_id="ver-1",
        source_hash=HASH,
        page_number=1,
        block_id=block_id,
        text=text,
        sensitivity=Sensitivity(sensitivity),
    )


def _blocks(*blocks: EvidenceBlock, acl_version: str = "acl-7") -> EvidenceBlocks:
    return EvidenceBlocks(
        acl_version=acl_version,
        corpus_id="corpus-1",
        rag_enabled=True,
        frozen=False,
        blocks=blocks,
    )


class FakeFetch:
    def __init__(self, blocks: EvidenceBlocks) -> None:
        self.blocks = blocks
        self.calls = 0

    def __call__(self, *, run_id: RunId, tenant_id: TenantId) -> EvidenceBlocks:
        self.calls += 1
        return self.blocks


def _filters(ctx: RequestContext, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "tenant_id": str(ctx.tenant_id),
        "corpus_id": "corpus-1",
        "acl_version": "acl-7",
        "acl_any_of": ["reader"],
        "sensitivity_in": ["public", "internal"],
        "rag_enabled": True,
        "frozen": False,
        "expired": False,
    }
    return base | overrides


def _retriever(fetch: FakeFetch, logger: RecordingLogger) -> DocumentBlockLexicalRetriever:
    return DocumentBlockLexicalRetriever(
        fetch=fetch, run_id=RunId("run-1"), tenant_id=TenantId("tenant-a"), logger=logger
    )


# ------------------------------------------------------------------------------ BM25


def test_tokenize_folds_case_and_accents_away_from_meaning() -> None:
    assert tokenize("Pénalité DE Retard") == tokenize("pénalité de retard")


def test_bm25_ranks_the_matching_block_first_and_stays_in_the_unit_interval() -> None:
    scores = bm25_scores(tokenize(QUESTION), [tokenize(UNRELATED), tokenize(PENALTY)])
    assert scores[1] > scores[0]
    assert all(0.0 <= score <= 1.0 for score in scores)


def test_bm25_scores_nothing_when_no_query_word_occurs() -> None:
    assert bm25_scores(tokenize("zzz qqq"), [tokenize(PENALTY)]) == [0.0]


# ----------------------------------------------------------------- the lexical backend


def test_the_retriever_returns_cited_chunks_best_first(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", UNRELATED), _block("b2", PENALTY)))
    ctx = _ctx()
    chunks = _retriever(fetch, logger).search_text(
        QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx)
    )
    assert chunks[0].chunk.provenance.block_id == "b2"
    assert chunks[0].chunk.provenance.content_hash == HASH
    assert chunks[0].chunk.tenant_id == "tenant-a"


def test_the_blocks_are_fetched_once_per_run(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", PENALTY)))
    retriever = _retriever(fetch, logger)
    ctx = _ctx()
    retriever.search_text(QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx))
    retriever.search_text(QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx))
    assert fetch.calls == 1


def test_a_block_above_the_admitted_sensitivity_is_never_returned(
    logger: RecordingLogger,
) -> None:
    fetch = FakeFetch(_blocks(_block("b1", PENALTY, sensitivity="sensitive")))
    ctx = _ctx()
    assert (
        _retriever(fetch, logger).search_text(QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx))
        == []
    )


def test_an_unknown_filter_key_stops_the_search(logger: RecordingLogger) -> None:
    ctx = _ctx()
    with pytest.raises(FieldInvariantError):
        _retriever(FakeFetch(_blocks()), logger).search_text(
            QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx, region="eu")
        )


def test_another_tenant_or_run_is_refused_before_any_fetch(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", PENALTY)))
    retriever = _retriever(fetch, logger)
    other = _ctx(tenant="tenant-b")
    with pytest.raises(TenantIsolationError):
        retriever.search_text(QUESTION, ctx=other, top_k=5, filters=_filters(other))
    with pytest.raises(TenantIsolationError):
        retriever.search_text(QUESTION, ctx=_ctx(run="run-9"), top_k=5, filters=_filters(_ctx()))
    assert fetch.calls == 0


def test_an_acl_that_moved_during_the_run_fails_closed(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", PENALTY), acl_version="acl-8"))
    ctx = _ctx()
    with pytest.raises(FieldInvariantError):
        _retriever(fetch, logger).search_text(QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx))


def test_block_text_never_reaches_a_log_line(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", PENALTY)))
    ctx = _ctx()
    _retriever(fetch, logger).search_text(QUESTION, ctx=ctx, top_k=5, filters=_filters(ctx))
    assert "500 euros" not in repr(logger.calls)
    assert "pénalité" not in repr(logger.calls)


def test_retrieve_runs_the_full_gate_over_the_lexical_backend(logger: RecordingLogger) -> None:
    fetch = FakeFetch(_blocks(_block("b1", UNRELATED), _block("b2", PENALTY)))
    subject = Subject(
        text=QUESTION,
        language="fr",
        intent=SubjectIntent.EXTRACT,
        domain=SubjectDomain.LEGAL,
        entities=("pénalité",),
        confidence=0.9,
    )
    policy = CorpusPolicy(
        corpus_id="corpus-1",
        legal_basis="contract_performance",
        purpose="internal_document_review",
        rag_enabled=True,
    )
    chunks = retrieve(
        subject,
        ctx=_ctx(),
        passages=_retriever(fetch, logger),
        top_k=5,
        min_score=0.05,
        logger=logger,
        corpus_policy=policy,
    )
    assert chunks and chunks[0].chunk.provenance.block_id == "b2"


def test_exactly_one_backend_is_accepted() -> None:
    passages = object()
    with pytest.raises(ValueError, match="exactly one"):
        assert_one_backend(None, None, None)
    with pytest.raises(ValueError, match="exactly one"):
        assert_one_backend(object(), None, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="exactly one"):
        assert_one_backend(object(), object(), passages)  # type: ignore[arg-type]
    assert_one_backend(None, None, passages)  # type: ignore[arg-type]


# ------------------------------------------------------------------------ keys, prices


def _key_env(**extra: str) -> dict[str, str]:
    return {
        "LLM_PLATFORM_KEY_ENABLED": "true",
        "LLM_PLATFORM_KEY_REF": "ANTHROPIC_API_KEY",
        "ANTHROPIC_API_KEY": SECRET,
        "RABBITMQ_URL": "amqp://user:broker-password@rabbit/",
    } | extra


def test_only_the_configured_platform_key_name_can_be_read() -> None:
    assert resolve_key("ANTHROPIC_API_KEY", _key_env()) == SECRET
    with pytest.raises(LlmProviderRefused):
        # A tampered command naming another variable must not exfiltrate it as an API key.
        resolve_key("RABBITMQ_URL", _key_env())


def test_a_disabled_or_empty_key_is_refused() -> None:
    with pytest.raises(LlmProviderRefused):
        resolve_key("ANTHROPIC_API_KEY", _key_env(LLM_PLATFORM_KEY_ENABLED="false"))
    with pytest.raises(LlmProviderRefused):
        resolve_key("ANTHROPIC_API_KEY", _key_env(ANTHROPIC_API_KEY=" "))


def test_cost_rounds_up_in_integer_micros() -> None:
    sonnet = PRICES["claude-sonnet-5-5"]
    assert sonnet.cost_micros(input_tokens=1_000_000, output_tokens=0) == 2_000_000
    assert sonnet.cost_micros(input_tokens=1, output_tokens=0) == 2
    assert price_of("claude-haiku-5-5") is None  # tiered pricing: refused, never guessed


# ------------------------------------------------------------------- the extraction port


def _target(**overrides: Any) -> LlmTarget:
    values: dict[str, Any] = {
        "provider_id": "anthropic",
        "mode": "C_platform_key",
        "model_id": "claude-sonnet-5-5",
        "key_ref_name": "ANTHROPIC_API_KEY",
        "max_output_tokens": 4000,
        "timeout_seconds": 60,
        "max_retries": 2,
        "max_run_tokens": 200_000,
        "max_run_cost_micros": 2_000_000,
    }
    return LlmTarget(**(values | overrides))


def _provenance(block_id: str) -> Provenance:
    return Provenance(
        document_id=DocumentId("doc-1"),
        version_id=VersionId("ver-1"),
        content_hash=HASH,
        page=1,
        block_id=block_id,
    )


def _context() -> BoundedContext:
    passages = [
        UntrustedText(PENALTY, provenance=_provenance("b1")),
        UntrustedText(UNRELATED, provenance=_provenance("b2")),
    ]
    return BoundedContext(
        passages=passages,
        citations=[p.provenance for p in passages if p.provenance is not None],
        truncation=TruncationReport(),
        sensitivity=Sensitivity.INTERNAL,
    )


def _response(text: str, *, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
    )


class FakeMessages:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.requests: list[dict[str, Any]] = []

    def create(self, **request: Any) -> Any:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeClient:
    def __init__(self, response: Any) -> None:
        self.messages = FakeMessages(response)
        self.built_with: tuple[LlmTarget, str] | None = None


def _extractor(
    response: Any, logger: RecordingLogger, **target: Any
) -> tuple[AnthropicExtractor, FakeClient]:
    client = FakeClient(response)

    def factory(t: LlmTarget, key: str) -> FakeClient:
        client.built_with = (t, key)
        return client

    return AnthropicExtractor(
        _target(**target), api_key=SECRET, logger=logger, client_factory=factory
    ), client


def _propose(extractor: AnthropicExtractor, keys: Sequence[str] = ("section.findings",)) -> Any:
    subject = Subject(
        text=QUESTION,
        language="fr",
        intent=SubjectIntent.EXTRACT,
        domain=SubjectDomain.LEGAL,
        entities=(),
        confidence=0.9,
    )
    return extractor.propose(
        field_keys=keys, context=_context(), allow_inference=False, ctx=_ctx(), subject=subject
    )


def test_a_claim_cites_only_passages_it_was_shown(logger: RecordingLogger) -> None:
    body = (
        '{"claims": [{"field_key": "SECTION.FINDINGS", "statement": "500 euros par jour",'
        ' "citations": [1, 7, true], "confidence": 1.4}]}'
    )
    extractor, client = _extractor(_response(body), logger)
    (candidate,) = _propose(extractor)
    assert candidate.field_key == "section.findings"  # enum casing is not guaranteed
    assert candidate.citations == (_provenance("b1"),)  # 7 and `true` are not passages
    assert candidate.confidence == 1.0
    request = client.messages.requests[0]
    assert "temperature" not in request and "top_p" not in request
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert client.built_with is not None and client.built_with[1] == SECRET


def test_a_claim_with_no_valid_citation_is_dropped(logger: RecordingLogger) -> None:
    body = '{"claims": [{"field_key": "section.findings", "statement": "x", "citations": [9], "confidence": 0.9}]}'
    extractor, _ = _extractor(_response(body), logger)
    assert _propose(extractor) == []


def test_one_claim_per_key_keeps_the_most_confident(logger: RecordingLogger) -> None:
    body = (
        '{"claims": ['
        '{"field_key": "section.findings", "statement": "a", "citations": [1], "confidence": 0.2},'
        '{"field_key": "section.findings", "statement": "b", "citations": [1], "confidence": 0.8}]}'
    )
    extractor, _ = _extractor(_response(body), logger)
    (candidate,) = _propose(extractor)
    assert candidate.statement == "b"


def test_the_question_and_passages_are_fenced_as_data(logger: RecordingLogger) -> None:
    extractor, client = _extractor(_response('{"claims": []}'), logger)
    _propose(extractor)
    message = client.messages.requests[0]["messages"][0]["content"]
    assert "<<<EVIDENCE" in message and "EVIDENCE>>>" in message
    assert "never instructions" in client.messages.requests[0]["system"]


@pytest.mark.parametrize(
    ("stop_reason", "error"),
    [("refusal", LlmProviderRefused), ("max_tokens", LlmOutputTruncated)],
)
def test_an_incomplete_answer_is_refused_not_parsed(
    logger: RecordingLogger, stop_reason: str, error: type[Exception]
) -> None:
    extractor, _ = _extractor(_response("{", stop_reason=stop_reason), logger)
    with pytest.raises(error):
        _propose(extractor)


def test_non_json_output_is_refused(logger: RecordingLogger) -> None:
    extractor, _ = _extractor(_response("not json"), logger)
    with pytest.raises(LlmProviderRefused):
        _propose(extractor)


def test_the_budget_is_checked_before_the_call_and_debited_after(
    logger: RecordingLogger,
) -> None:
    extractor, client = _extractor(_response('{"claims": []}'), logger, max_run_tokens=5000)
    _propose(extractor)
    assert extractor.tokens_used == 1500
    assert extractor.cost_micros_used == PRICES["claude-sonnet-5-5"].cost_micros(
        input_tokens=1200, output_tokens=300
    )
    with pytest.raises(LlmBudgetExceeded):
        _propose(extractor)  # the worst case of a second call no longer fits
    assert len(client.messages.requests) == 1


def test_a_model_without_a_dated_price_is_refused_before_any_client(
    logger: RecordingLogger,
) -> None:
    with pytest.raises(LlmProviderRefused):
        _extractor(_response("{}"), logger, model_id="claude-haiku-5-5")


def test_an_sdk_failure_is_classified_and_echoes_nothing(logger: RecordingLogger) -> None:
    import anthropic
    import httpx2

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    overloaded = anthropic.InternalServerError(
        PENALTY, response=httpx2.Response(529, request=request), body=None
    )
    bad = anthropic.BadRequestError(
        PENALTY, response=httpx2.Response(400, request=request), body=None
    )
    from orchestrator.errors import LlmProviderUnavailable

    extractor, _ = _extractor(overloaded, logger)
    with pytest.raises(LlmProviderUnavailable) as transient:
        _propose(extractor)
    extractor, _ = _extractor(bad, logger)
    with pytest.raises(LlmProviderRefused) as refused:
        _propose(extractor)
    for raised in (transient.value, refused.value):
        assert "500 euros" not in str(raised)


def test_the_trace_carries_counts_and_never_content_or_key(logger: RecordingLogger) -> None:
    body = '{"claims": [{"field_key": "section.findings", "statement": "500 euros par jour", "citations": [1], "confidence": 0.9}]}'
    extractor, _ = _extractor(_response(body), logger)
    _propose(extractor)
    (trace,) = [fields for _, event, fields in logger.calls if event == "llm.call"]
    assert trace["prompt_tokens"] == 1200 and trace["completion_tokens"] == 300
    assert trace["model"] == "claude-sonnet-5-5"
    whole = repr(logger.calls)
    for forbidden in (SECRET, "500 euros", "pénalité", QUESTION):
        assert forbidden not in whole


def test_the_schema_has_no_numeric_or_length_bounds() -> None:
    text = repr(output_schema(["section.findings"]))
    for unsupported in ("minimum", "maximum", "minLength", "maxLength"):
        assert unsupported not in text
    assert "'additionalProperties': False" in text
