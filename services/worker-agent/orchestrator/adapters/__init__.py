"""The runtime adapters for the four Protocol-only ports. Optional by construction.

`orchestrator` itself depends on pydantic and `docagent-shared` and nothing else, which is what
lets the library and its tests run with no broker, no database and no network. The clients
needed to actually consume — `aio-pika`, `httpx` and, for the optional LLM, `anthropic` — live
in the `runtime` extra, and **every
import of them in this package is function-scoped**, the same idiom the API uses
(`api/app/composition.py:206`, `api/app/privacy/erasure_queue.py:338`).

The consequence is deliberate: importing `orchestrator.adapters` always works, and a missing
client surfaces at *construction* time as `AdapterUnavailable`, which `entrypoint.main()` turns
into a stable `EX_CONFIG` exit rather than a stack trace, or worse, a worker that reports itself
healthy while consuming nothing.
"""

from __future__ import annotations

from .amqp import AmqpConsumer, AmqpSettings
from .availability import RUNTIME_CLIENTS, AdapterUnavailable, missing_runtime_clients
from .internal_api import (
    DEFAULT_SERVICE_ID,
    InternalApiClient,
    InternalApiSettings,
    InternalEvidenceBlocks,
    InternalRunCallback,
    InternalRunInput,
    InternalRunLedger,
    InternalRunOutputs,
    InternalRunProgress,
)

__all__ = [
    "DEFAULT_SERVICE_ID",
    "RUNTIME_CLIENTS",
    "AdapterUnavailable",
    "AmqpConsumer",
    "AmqpSettings",
    "InternalApiClient",
    "InternalApiSettings",
    "InternalEvidenceBlocks",
    "InternalRunCallback",
    "InternalRunInput",
    "InternalRunLedger",
    "InternalRunOutputs",
    "InternalRunProgress",
    "missing_runtime_clients",
]
