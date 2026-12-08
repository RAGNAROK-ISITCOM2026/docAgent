"""Console entry point `docagent-worker-agent`, expected by worker-agent.Dockerfile.

The rule this file exists to enforce has not changed: **refuse to start rather than run with
nothing wired.** What changed is that there is now something to wire. The four adapters are real
(`adapters/`), so a configured worker consumes, and an unconfigured one still exits `EX_CONFIG`
(78) with a stable code instead of reporting itself healthy while consuming nothing.

Startup order is deliberate — cheapest and most certain refusals first, so a misconfigured
deployment fails before it opens a socket:

  1. the plan schema carries no authority (a pure assertion, no I/O);
  2. the consume configuration parses and sits inside the budget envelope;
  3. the `runtime` extra is installed;
  4. the required environment variables are present;
  5. the retrieval and LLM settings parse: the lexical threshold; when `QDRANT_URL` is set, the
     `qdrant_client` and `fastembed` modules are installed; and — only when the platform key is
     enabled — a key reference whose secret is present and the `anthropic` client;
  6. connect, consume, and close on the way out.

Exactly one retrieval backend is wired, chosen by `QDRANT_URL`:

- unset: in-document BM25 over the run's own OCR blocks, read through the internal API
  (`adapters/lexical_retriever.py`);
- set: local multilingual-e5-small embeddings (`adapters/embedder.py`) and Qdrant. Each run
  indexes its own document on its first search and searches only that document
  (`adapters/run_vector_store.py`). The model is loaded at startup, so a missing model refuses
  to start instead of failing the first run.

Qdrant is optional by ADR 0005; there is no automatic fallback from one backend to the other. The
LLM is optional: with `LLM_PLATFORM_KEY_ENABLED` unset, runs use the deterministic agents only.
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import FrameType
from typing import TYPE_CHECKING

from docagent_shared.errors import DocAgentError

from .adapters import (
    DEFAULT_SERVICE_ID,
    AdapterUnavailable,
    AmqpConsumer,
    AmqpSettings,
    InternalApiClient,
    InternalApiSettings,
    InternalEvidenceBlocks,
    InternalRunCallback,
    InternalRunInput,
    InternalRunLedger,
    InternalRunOutputs,
    InternalRunProgress,
    missing_runtime_clients,
)
from .adapters.anthropic_assistant import AnthropicAssistant
from .adapters.anthropic_extractor import AnthropicExtractor
from .adapters.assistant_api import InternalAssistantApi
from .adapters.availability import require_client
from .adapters.clock import SystemClock
from .adapters.embedder import build_e5_embedders
from .adapters.lexical_retriever import DocumentBlockLexicalRetriever
from .adapters.llm_keys import ENV_PLATFORM_KEY_REF, platform_key_enabled, resolve_key
from .adapters.run_vector_store import RunDocumentVectorStore
from .assistant import DEFAULT_ASSISTANT_QUEUE, AssistantModelPort, AssistantWorker
from .consumer import AgentRunWorker, ConsumerConfig, describe_startup
from .decision import assert_plan_grants_nothing
from .errors import LlmProviderRefused, WorkerConfigError
from .logs import StderrJsonLogger
from .ports import LlmTarget, RunInput
from .runtime import DEFAULT_MIN_SCORE, RuntimeDependencies, ports_factory

if TYPE_CHECKING:
    from docagent_shared.context import RequestContext
    from docagent_shared.ports import EmbeddingPort, PassageSearchPort, VectorStorePort

    from agents.analyzer import ExtractionPort

EX_CONFIG = 78
EX_OK = 0

# Operator-supplied, names only. No service credential appears here: the API's internal surface
# authenticates on peer CIDR plus `Remote-Service` (see adapters/internal_api.py), so this worker
# holds no shared secret for it.
ENV_BROKER_URL = "RABBITMQ_URL"
ENV_INTERNAL_API_URL = "INTERNAL_API_URL"
ENV_INTERNAL_API_SERVICE_ID = "INTERNAL_API_SERVICE_ID"
# Unset in production, where the worker and the edge sit on different docker networks. Set on a
# single-host developer stack so this worker's peer address differs from the browser plane's.
ENV_INTERNAL_API_LOCAL_ADDRESS = "INTERNAL_API_LOCAL_ADDRESS"
# BM25 scores are normalised to [0, 1]; below this a block is not evidence. Lower than the vector
# default because a lexical score is spread thinner across a question's words.
ENV_LEXICAL_MIN_SCORE = "AGENT_LEXICAL_MIN_SCORE"
DEFAULT_LEXICAL_MIN_SCORE = 0.15
# Optional vector backend (P2, extras `qdrant` and `embeddings`). Unset means BM25 only, and then
# neither the qdrant client nor fastembed is ever imported.
ENV_QDRANT_URL = "QDRANT_URL"
# The assistant's queue, consumed in this same process (ADR 0023). Must equal the API's
# `ASSISTANT_ROUTE.routing_key`; overridable only so a test broker can use another name.
ENV_ASSISTANT_QUEUE = "ASSISTANT_REPLY_QUEUE"

REQUIRED_ENV: tuple[str, ...] = (
    ENV_BROKER_URL,
    ENV_INTERNAL_API_URL,
)


@dataclass(frozen=True, slots=True)
class Refusal:
    """A startup refusal: a stable code and the reason behind it. Never a configuration value."""

    code: str
    detail: str


def _refuse(message: str) -> int:
    # stderr only, and only stable codes and names. A rejected environment value is never echoed.
    sys.stderr.write(f"docagent-worker-agent: {message}\n")
    return EX_CONFIG


def missing_env(env: Mapping[str, str]) -> tuple[str, ...]:
    """Which required variables are absent or blank. Names only."""
    return tuple(name for name in REQUIRED_ENV if not (env.get(name) or "").strip())


@dataclass(frozen=True, slots=True)
class RetrievalSettings:
    """What step 5 validated. Names and numbers only; never a key value."""

    lexical_min_score: float
    llm_enabled: bool
    vector_enabled: bool = False


def check_retrieval_settings(env: Mapping[str, str]) -> RetrievalSettings | Refusal:
    """Parse the lexical threshold and the LLM switch, refusing anything half-configured."""
    raw = (env.get(ENV_LEXICAL_MIN_SCORE) or "").strip()
    try:
        min_score = float(raw) if raw else DEFAULT_LEXICAL_MIN_SCORE
    except ValueError:
        return Refusal("lexical_min_score_invalid", f"{ENV_LEXICAL_MIN_SCORE} is not a number")
    if not 0.0 <= min_score <= 1.0:
        return Refusal("lexical_min_score_invalid", f"{ENV_LEXICAL_MIN_SCORE} is outside [0, 1]")
    vector = _check_vector_backend(env)
    if isinstance(vector, Refusal):
        return vector
    if not platform_key_enabled(env):
        return RetrievalSettings(
            lexical_min_score=min_score, llm_enabled=False, vector_enabled=vector
        )
    ref = (env.get(ENV_PLATFORM_KEY_REF) or "").strip()
    if not ref or not (env.get(ref) or "").strip():
        # Enabled with no usable key: refuse at boot, never at the first paid call.
        return Refusal(
            "llm_platform_key_misconfigured",
            f"LLM_PLATFORM_KEY_ENABLED is set but {ENV_PLATFORM_KEY_REF} names no present secret",
        )
    try:
        require_client("anthropic")
    except AdapterUnavailable:
        return Refusal("llm_client_not_installed", "the anthropic client is not installed")
    return RetrievalSettings(lexical_min_score=min_score, llm_enabled=True, vector_enabled=vector)


def _check_vector_backend(env: Mapping[str, str]) -> bool | Refusal:
    """True when `QDRANT_URL` selects the vector backend and both its clients are installed.

    Fail closed at boot: a configured vector store must never be skipped silently, and half of
    one (a store without an embedder) used to pass startup and then fail every run at its first
    search with `exactly one retrieval backend must be wired`.
    """
    if not _qdrant_configured(env):
        return False
    for module, code in (
        ("qdrant_client", "qdrant_client_not_installed"),
        ("fastembed", "embeddings_client_not_installed"),
    ):
        try:
            require_client(module)
        except AdapterUnavailable:
            return Refusal(code, f"{module} is not installed")
    return True


def extractor_factory(
    env: Mapping[str, str], logger: StderrJsonLogger, *, enabled: bool
) -> Callable[[RequestContext, RunInput], ExtractionPort | None]:
    """One extraction port per run, bound to the target the API resolved for that run."""

    def build(ctx: RequestContext, run_input: RunInput) -> ExtractionPort | None:
        del ctx
        target = run_input.llm
        if target is None:
            return None
        if not enabled:
            # The API issued a target this worker was not configured to honour. Refused, so the
            # run fails with a code an operator can act on rather than silently dropping the LLM.
            raise LlmProviderRefused("provider_key_unavailable", reason="platform_key_disabled")
        return AnthropicExtractor(
            target, api_key=resolve_key(target.key_ref_name, env), logger=logger
        )

    return build


def assistant_model_factory(
    env: Mapping[str, str], logger: StderrJsonLogger, *, enabled: bool
) -> Callable[[LlmTarget], AssistantModelPort]:
    """One Claude client per reply, bound to the target the API resolved for that message."""

    def build(target: LlmTarget) -> AssistantModelPort:
        if not enabled:
            # The API resolved a target this worker is not configured to honour: refused, so the
            # turn is stored `unavailable` with a code instead of silently getting no reply.
            raise LlmProviderRefused("provider_key_unavailable", reason="platform_key_disabled")
        return AnthropicAssistant(
            target, api_key=resolve_key(target.key_ref_name, env), logger=logger
        )

    return build


def _qdrant_configured(env: Mapping[str, str]) -> bool:
    return bool((env.get(ENV_QDRANT_URL) or "").strip())


def _vector_store_factory(
    logger: StderrJsonLogger, env: Mapping[str, str], blocks: InternalEvidenceBlocks
) -> tuple[EmbeddingPort, Callable[[RequestContext], VectorStorePort]]:
    """The query embedder and a per-run vector store over one Qdrant client and one model."""
    # Function-scoped on purpose: `rag.qdrant_store` imports qdrant_client at module scope, and a
    # module-level import here crash-looped every image built without the `qdrant` extra.
    from rag.qdrant_store import build_qdrant_store

    store = build_qdrant_store(env)
    if store is None:  # checked at step 5; kept so a refactor cannot wire half a backend
        raise AdapterUnavailable("vector_store_unconfigured", missing_module="qdrant")
    query_embedder, passage_embedder = build_e5_embedders(env)

    def per_run(ctx: RequestContext) -> VectorStorePort:
        return RunDocumentVectorStore(
            fetch=blocks.fetch,
            store=store,
            passage_embedder=passage_embedder,
            run=(ctx.run_id, ctx.tenant_id),
            logger=logger,
        )

    return query_embedder, per_run


def build_dependencies(
    logger: StderrJsonLogger,
    env: Mapping[str, str],
    *,
    api: InternalApiClient,
    settings: RetrievalSettings,
) -> RuntimeDependencies:
    """The process-scoped dependencies: one retrieval backend (BM25 or Qdrant) and optional LLM."""
    blocks = InternalEvidenceBlocks(api)
    extractors = extractor_factory(env, logger, enabled=settings.llm_enabled)
    if settings.vector_enabled:
        embedder, store_factory = _vector_store_factory(logger, env, blocks)
        return RuntimeDependencies(
            logger=logger,
            clock=SystemClock(),
            embedder=embedder,
            store_factory=store_factory,
            # Not the BM25 threshold: cosine scores live on another scale. The runtime default
            # until a RAG benchmark sets one (rag/README.md section 4 lists that work).
            min_score=DEFAULT_MIN_SCORE,
            extractor_factory=extractors,
        )

    def passages(ctx: RequestContext) -> PassageSearchPort:
        return DocumentBlockLexicalRetriever(
            fetch=blocks.fetch, run_id=ctx.run_id, tenant_id=ctx.tenant_id, logger=logger
        )

    return RuntimeDependencies(
        logger=logger,
        clock=SystemClock(),
        passages_factory=passages,
        min_score=settings.lexical_min_score,
        extractor_factory=extractors,
    )


def main(argv: list[str] | None = None) -> int:
    """Validate, wire, consume. EX_CONFIG for every refusal, EX_OK after a clean stop."""
    del argv
    env = os.environ

    # 1. Nothing in the plan schema can carry a right, a tool or a limit. Asserted before any
    #    I/O: a worker that could execute an authority-bearing plan must not start at all.
    assert_plan_grants_nothing()

    # 2. The consume configuration, including the budget envelope.
    try:
        config = ConsumerConfig.from_env(env)
    except WorkerConfigError as exc:
        return _refuse(f"configuration invalid ({exc.code})")

    logger = StderrJsonLogger()
    startup = describe_startup(config) | {
        "heartbeat_path_set": bool(env.get("WORKER_HEARTBEAT_PATH")),
    }

    # 3. The runtime extra.
    absent = missing_runtime_clients()
    if absent:
        logger.error(
            "worker.startup_refused",
            error_code="runtime_extra_not_installed",
            invalid_fields=list(absent),
            **startup,
        )
        return _refuse(
            "runtime extra not installed (missing: " + ", ".join(absent) + "), refusing to start"
        )

    # 4. The operator environment.
    unset = missing_env(env)
    if unset:
        logger.error(
            "worker.startup_refused",
            error_code="required_env_missing",
            invalid_fields=list(unset),
            **startup,
        )
        return _refuse(
            "required configuration missing (" + ", ".join(unset) + "), refusing to start"
        )

    # 5. Retrieval and LLM settings.
    settings = check_retrieval_settings(env)
    if isinstance(settings, Refusal):
        logger.error("worker.startup_refused", error_code=settings.code, **startup)
        return _refuse(f"{settings.code}: {settings.detail}, refusing to start")
    startup = dict(startup) | {
        "llm_bound": settings.llm_enabled,
        "vector_backend": settings.vector_enabled,
    }

    # 6. Wire and run.
    try:
        return consume(config, settings, logger, env, startup)
    except AdapterUnavailable as exc:
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"runtime adapter unavailable ({exc.code}), refusing to start")
    except DocAgentError as exc:
        # A typed startup failure. Code only: a message can quote a configuration value.
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"startup failed ({exc.code}), refusing to start")


def consume(
    config: ConsumerConfig,
    settings: RetrievalSettings,
    logger: StderrJsonLogger,
    env: Mapping[str, str],
    startup: Mapping[str, object],
) -> int:
    """Build the adapters, consume until a signal, then close everything."""
    api = InternalApiClient(
        InternalApiSettings(
            base_url=env[ENV_INTERNAL_API_URL],
            service_id=env.get(ENV_INTERNAL_API_SERVICE_ID) or DEFAULT_SERVICE_ID,
            local_address=(env.get(ENV_INTERNAL_API_LOCAL_ADDRESS) or "").strip() or None,
        ),
        logger=logger,
    )
    try:
        deps = build_dependencies(logger, env, api=api, settings=settings)
        broker = AmqpConsumer(
            AmqpSettings(url=env[ENV_BROKER_URL], queue=config.queue, prefetch=config.prefetch),
            logger=logger,
        )
        worker = AgentRunWorker(
            config,
            ports_factory=ports_factory(deps),
            run_input=InternalRunInput(api),
            ledger=InternalRunLedger(api),
            logger=logger,
            callback=InternalRunCallback(api),
            outputs=InternalRunOutputs(api),
            progress=InternalRunProgress(api),
        )
        # The assistant shares this process, this API client and this loop (ADR 0023): a second
        # prefetch-1 consumer on `assistant.reply`, polled alternately with `agent.run`.
        assistant_broker = AmqpConsumer(
            AmqpSettings(
                url=env[ENV_BROKER_URL],
                queue=(env.get(ENV_ASSISTANT_QUEUE) or DEFAULT_ASSISTANT_QUEUE).strip(),
                prefetch=1,
            ),
            logger=logger,
        )
        assistant = AssistantWorker(
            api=InternalAssistantApi(api),
            models=assistant_model_factory(env, logger, enabled=settings.llm_enabled),
            logger=logger,
        )
        _install_signal_handlers(worker, logger, startup)
        with broker, assistant_broker:
            logger.info("worker.started", **startup)
            worker.run(
                broker,
                side=lambda timeout: assistant.poll_once(assistant_broker, timeout_seconds=timeout),
            )
            logger.info(
                "worker.stopped",
                runs_done=worker.runs_done,
                runs_failed=worker.runs_failed,
                replies_done=assistant.replies_done,
                replies_failed=assistant.replies_failed,
                **startup,
            )
    finally:
        api.close()
    return EX_OK


def _install_signal_handlers(
    worker: AgentRunWorker, logger: StderrJsonLogger, startup: Mapping[str, object]
) -> None:
    """SIGTERM finishes the delivery in flight and returns; it never kills a run mid-graph.

    Killing one would leave an open claim in the ledger for its lease to expire, delaying the
    retry by the whole lease window for no gain.
    """

    def stop(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        logger.info("worker.shutdown_requested", **startup)
        worker.stop()

    for received in (signal.SIGTERM, signal.SIGINT):
        signal.signal(received, stop)


if __name__ == "__main__":
    raise SystemExit(main())
