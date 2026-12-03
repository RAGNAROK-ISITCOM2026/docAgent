"""Is the `runtime` extra installed? Asked once, answered the same way every time.

The point of this module is that the answer is a *configuration* verdict, not an ImportError in
the middle of a consume loop. `entrypoint.main()` asks before it builds anything and exits
`EX_CONFIG` with a stable code, so an image built without the extra fails loudly at startup
instead of looking healthy while consuming nothing.

Same `importlib.util.find_spec` idiom as `graph.langgraph_available()`, which answers the
equivalent question for the optional graph engine: nothing is imported to find out, and there is
never a silent fallback.
"""

from __future__ import annotations

import importlib.util
from typing import ClassVar, Final

from docagent_shared.errors import DocAgentError

# The two clients the runtime adapters need. Names only: nothing is imported to find out.
RUNTIME_CLIENTS: Final[tuple[str, ...]] = ("aio_pika", "httpx")


class AdapterUnavailable(DocAgentError):
    """A runtime adapter cannot be constructed in this deployment. There is no fallback.

    Raised at construction, never mid-run, and it carries the missing module *names* only.
    """

    code: ClassVar[str] = "runtime_adapter_unavailable"


def missing_runtime_clients() -> tuple[str, ...]:
    """Which of `RUNTIME_CLIENTS` are absent. Uses find_spec: imports nothing, runs nothing."""
    return tuple(name for name in RUNTIME_CLIENTS if importlib.util.find_spec(name) is None)


def require_client(name: str) -> None:
    """Fail closed before a client is used, naming the module and nothing else."""
    if importlib.util.find_spec(name) is None:
        raise AdapterUnavailable("runtime_adapter_unavailable", missing_module=name)


__all__ = [
    "RUNTIME_CLIENTS",
    "AdapterUnavailable",
    "missing_runtime_clients",
    "require_client",
]
