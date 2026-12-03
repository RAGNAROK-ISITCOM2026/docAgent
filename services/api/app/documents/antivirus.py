"""The scanner client boundary. Mandatory and fail-closed: a timeout, a connection error or an
unparseable answer becomes `UNAVAILABLE`, which keeps the document in quarantine. There is no
"scan skipped" path to find here.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from .quarantine import AntivirusVerdict

DEFAULT_TIMEOUT_SECONDS = 20.0


class Scanner(Protocol):
    async def scan(self, object_key: str) -> AntivirusVerdict: ...


async def scan_or_unavailable(
    scanner: Scanner, object_key: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
) -> AntivirusVerdict:
    try:
        verdict = await asyncio.wait_for(scanner.scan(object_key), timeout=timeout_seconds)
    # Fail closed: any scanner failure — timeout, transport, bad payload — becomes
    # UNAVAILABLE so the document stays quarantined.
    except Exception:  # noqa: BLE001
        return AntivirusVerdict.UNAVAILABLE
    if not isinstance(verdict, AntivirusVerdict):
        return AntivirusVerdict.UNAVAILABLE
    return verdict


__all__ = ["DEFAULT_TIMEOUT_SECONDS", "Scanner", "scan_or_unavailable"]
