"""Console entry point `docagent-worker-agent`, expected by worker-agent.Dockerfile."""

from __future__ import annotations

import os
import sys

from .consumer import ConsumerConfig, describe_startup
from .decision import assert_plan_grants_nothing
from .errors import WorkerConfigError

EX_CONFIG = 78


def main(argv: list[str] | None = None) -> int:
    """Validate the run configuration, then refuse to start without the runtime adapters.

    The consume loop itself is implemented (`consumer.AgentRunWorker`), but it is driven by four
    injected adapters — broker, run-command reader, run ledger and callback — which the runtime
    image supplies. None can be constructed here: this unit deliberately depends on no broker
    client and no HTTP client. Starting anyway would give the stack a worker that consumes
    nothing while reporting itself healthy, so this exits with a configuration error instead.
    """
    del argv
    assert_plan_grants_nothing()
    try:
        config = ConsumerConfig.from_env()
    except WorkerConfigError as exc:
        # stderr only, and only the stable code. No logger port exists this early, and a
        # rejected environment value is never echoed.
        sys.stderr.write(f"docagent-worker-agent: configuration invalid ({exc.code})\n")
        return EX_CONFIG

    fields = describe_startup(config) | {
        "heartbeat_path_set": bool(os.environ.get("WORKER_HEARTBEAT_PATH")),
    }
    rendered = ", ".join(f"{key}={value}" for key, value in sorted(fields.items()))
    sys.stderr.write(
        f"docagent-worker-agent: configuration valid ({rendered}); "
        "runtime adapters (broker, run command, ledger, callback) are not wired, "
        "refusing to start.\n"
    )
    return EX_CONFIG


if __name__ == "__main__":
    raise SystemExit(main())
