"""Liveness and readiness.

`/healthz` touches nothing: a dependency blip must not make the orchestrator restart a healthy API
process. `/readyz` probes database, cache and broker with short timeouts and reports which
dependency is down as a code, so the operator learns the cause without a stack trace.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

Probe = Callable[[], Awaitable[None]]

LIVENESS: Final[dict[str, str]] = {"status": "ok"}


@dataclass(frozen=True, slots=True)
class ProbeResult:
    name: str
    ok: bool
    duration_ms: int
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class Readiness:
    ready: bool
    probes: tuple[ProbeResult, ...]

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(probe.name for probe in self.probes if not probe.ok)


def liveness() -> dict[str, str]:
    """Static by design — no DB, no Redis, no broker, no settings lookup."""
    return dict(LIVENESS)


async def readiness(probes: dict[str, Probe], *, timeout_ms: int = 750) -> Readiness:
    results: list[ProbeResult] = []
    for name, probe in probes.items():
        results.append(await _run_probe(name, probe, timeout_ms))
    return Readiness(ready=all(result.ok for result in results), probes=tuple(results))


async def _run_probe(name: str, probe: Probe, timeout_ms: int) -> ProbeResult:
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        await asyncio.wait_for(probe(), timeout=timeout_ms / 1000)
    except TimeoutError:
        return ProbeResult(name, False, _elapsed_ms(loop.time() - started), "timeout")
    # An arbitrary dependency probe has no narrower exception type, and the exception text
    # could carry a DSN — only the dependency name and a code escape.
    except Exception:  # noqa: BLE001
        return ProbeResult(name, False, _elapsed_ms(loop.time() - started), "unavailable")
    return ProbeResult(name, True, _elapsed_ms(loop.time() - started))


def _elapsed_ms(seconds: float) -> int:
    return int(seconds * 1000)


__all__ = ["LIVENESS", "ProbeResult", "Readiness", "liveness", "readiness"]
