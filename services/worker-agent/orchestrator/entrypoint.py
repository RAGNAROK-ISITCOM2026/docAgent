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
  5. the retrieval stack is wired  <- the one piece that can still be absent today;
  6. connect, consume, and close on the way out.
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from types import FrameType

from docagent_shared.errors import DocAgentError

from .adapters import (
    DEFAULT_SERVICE_ID,
    AdapterUnavailable,
    AmqpConsumer,
    AmqpSettings,
    InternalApiClient,
    InternalApiSettings,
    InternalRunCallback,
    InternalRunInput,
    InternalRunLedger,
    missing_runtime_clients,
)
from .consumer import AgentRunWorker, ConsumerConfig, describe_startup
from .decision import assert_plan_grants_nothing
from .errors import WorkerConfigError
from .logs import StderrJsonLogger
from .runtime import RuntimeDependencies, ports_factory

EX_CONFIG = 78
EX_OK = 0

# Operator-supplied, names only. No service credential appears here: the API's internal surface
# authenticates on peer CIDR plus `Remote-Service` (see adapters/internal_api.py), so this worker
# holds no shared secret for it.
ENV_BROKER_URL = "RABBITMQ_URL"
ENV_INTERNAL_API_URL = "INTERNAL_API_URL"
ENV_INTERNAL_API_SERVICE_ID = "INTERNAL_API_SERVICE_ID"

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


def build_dependencies(
    logger: StderrJsonLogger, env: Mapping[str, str]
) -> RuntimeDependencies | Refusal:
    """Assemble the retrieval stack, or say precisely which part of it is missing.

    This is the honest remaining gap in the startup path, and the reason `main()` can still exit
    78 with a correctly configured broker and API. The graph's retrieval needs an `EmbeddingPort`
    and a `VectorStorePort`, and this unit declares neither client: Qdrant is optional by ADR
    0005, and which embedder runs is a capacity decision, not a worker's. There is deliberately
    no in-process default — a stub embedder would return plausible vectors and the run would cite
    the wrong passages, which is far worse than not starting.
    """
    del logger, env
    return Refusal(
        code="retrieval_stack_not_wired",
        detail=(
            "no EmbeddingPort or VectorStorePort adapter exists in this unit "
            "(Qdrant is optional per ADR 0005; the embedder is a capacity decision)"
        ),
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

    # 5. The retrieval stack. Still the one piece that cannot be built here.
    deps = build_dependencies(logger, env)
    if isinstance(deps, Refusal):
        logger.error("worker.startup_refused", error_code=deps.code, **startup)
        return _refuse(f"{deps.code}: {deps.detail}, refusing to start")

    # 6. Wire and run.
    try:
        return consume(config, deps, logger, env, startup)
    except AdapterUnavailable as exc:
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"runtime adapter unavailable ({exc.code}), refusing to start")
    except DocAgentError as exc:
        # A typed startup failure. Code only: a message can quote a configuration value.
        logger.error("worker.startup_refused", error_code=exc.code, **startup)
        return _refuse(f"startup failed ({exc.code}), refusing to start")


def consume(
    config: ConsumerConfig,
    deps: RuntimeDependencies,
    logger: StderrJsonLogger,
    env: Mapping[str, str],
    startup: Mapping[str, object],
) -> int:
    """Build the four adapters, consume until a signal, then close everything."""
    api = InternalApiClient(
        InternalApiSettings(
            base_url=env[ENV_INTERNAL_API_URL],
            service_id=env.get(ENV_INTERNAL_API_SERVICE_ID) or DEFAULT_SERVICE_ID,
        ),
        logger=logger,
    )
    try:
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
        )
        _install_signal_handlers(worker, logger, startup)
        with broker:
            logger.info("worker.started", **startup)
            worker.run(broker)
            logger.info(
                "worker.stopped",
                runs_done=worker.runs_done,
                runs_failed=worker.runs_failed,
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
