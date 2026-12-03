"""The scanner client boundary. Mandatory and fail-closed: a timeout, a connection error or an
unparseable answer becomes `UNAVAILABLE`, which keeps the document in quarantine. There is no
"scan skipped" path to find here.

Two ports, because a real deployment has two moments to scan in and they are not interchangeable:

* `Scanner.scan(object_key)` — the object is already in VersityGW and the scanner shares the
  bucket. This is the rescan / release-later path.
* `StreamScanner.scan_stream(data)` — the upload is still in the request, bounded by
  `quota_policy.max_file_bytes`, and nothing has been stored yet. Scanning here is what lets the
  quarantine gate decide *before* a document row claims a state.

`ClamdScanner` implements both over clamd's native protocol. Nothing in this module can return
`CLEAN` unless a scanner said so: every failure branch ends in `UNAVAILABLE`, and the *absence* of
a configured scanner is itself a failure — see `scan_upload`.
"""

from __future__ import annotations

import asyncio
import struct
from typing import Final, Protocol

from ..core.logging import StructuredLogger
from .quarantine import AntivirusVerdict

_log = StructuredLogger()

DEFAULT_TIMEOUT_SECONDS = 20.0

# clamd refuses a chunk larger than its StreamMaxLength; 64 KiB is the conventional safe frame.
_INSTREAM_CHUNK: Final[int] = 64 * 1024
# A clamd reply is one short line. Bounded so a wedged or hostile scanner cannot stream into
# API memory.
_MAX_REPLY_BYTES: Final[int] = 512


class Scanner(Protocol):
    async def scan(self, object_key: str) -> AntivirusVerdict: ...


class StreamScanner(Protocol):
    async def scan_stream(self, data: bytes) -> AntivirusVerdict: ...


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


async def scan_stream_or_unavailable(
    scanner: StreamScanner, data: bytes, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
) -> AntivirusVerdict:
    """The same fail-closed contract, for bytes that are still in the request."""
    try:
        verdict = await asyncio.wait_for(scanner.scan_stream(data), timeout=timeout_seconds)
    except Exception:  # noqa: BLE001
        return AntivirusVerdict.UNAVAILABLE
    if not isinstance(verdict, AntivirusVerdict):
        return AntivirusVerdict.UNAVAILABLE
    return verdict


async def scan_upload(
    scanner: object | None,
    *,
    data: bytes,
    object_key: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> AntivirusVerdict:
    """The single entry point the upload route uses. **No scanner means UNAVAILABLE.**

    This is the fail-closed rule in force rather than described: unconfigured, unreachable and
    slow all produce the same verdict, and `evaluate_gate` turns that verdict into quarantine plus
    an operational alert. No argument makes this function return `CLEAN` on its own.

    The stream port is preferred when the adapter offers it: the bytes are already in memory and
    already capped, so scanning them needs no object-storage round trip and leaves no partially
    stored document behind if the verdict refuses it.
    """
    if scanner is None:
        _log.error("document.scan.no_scanner", reason_code="antivirus_unavailable")
        return AntivirusVerdict.UNAVAILABLE
    if hasattr(scanner, "scan_stream"):
        return await scan_stream_or_unavailable(
            scanner,  # type: ignore[arg-type]
            data,
            timeout_seconds=timeout_seconds,
        )
    if hasattr(scanner, "scan"):
        return await scan_or_unavailable(
            scanner,  # type: ignore[arg-type]
            object_key,
            timeout_seconds=timeout_seconds,
        )
    # Something is wired under the scanner name that is not a scanner. Refuse rather than guess.
    _log.error("document.scan.bad_adapter", reason_code="antivirus_unavailable")
    return AntivirusVerdict.UNAVAILABLE


class ClamdScanner:
    """`Scanner` + `StreamScanner` over clamd's TCP protocol.

    clamd is spoken directly rather than through a client library: the protocol is two commands
    long, and a dependency whose own timeouts we cannot see is the wrong thing to put in front of
    a fail-closed gate.

    The reply is parsed into a verdict and never echoed. A clamd `FOUND` line names the signature
    *and the scanned path*, and the path contains the object key, so `_verdict_from` reads only the
    trailing token and discards the rest — no key or filename can reach a log line through here.
    """

    __slots__ = ("_connect_timeout", "_host", "_port")

    def __init__(self, host: str, port: int, *, connect_timeout_seconds: float = 5.0) -> None:
        self._host = host
        self._port = port
        self._connect_timeout = connect_timeout_seconds

    async def scan(self, object_key: str) -> AntivirusVerdict:
        """`zSCAN <path>`: the scanner reads the object itself from the shared bucket mount."""
        if "\x00" in object_key or "\n" in object_key:
            # The command is NUL-terminated, so an embedded NUL would truncate it into a
            # different command. Refuse rather than sanitise.
            return AntivirusVerdict.UNAVAILABLE
        return await self._exchange(f"zSCAN {object_key}\x00".encode(), payload=None)

    async def scan_stream(self, data: bytes) -> AntivirusVerdict:
        """`zINSTREAM`: length-prefixed chunks, terminated by a zero-length chunk."""
        return await self._exchange(b"zINSTREAM\x00", payload=data)

    async def _exchange(self, command: bytes, *, payload: bytes | None) -> AntivirusVerdict:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port), timeout=self._connect_timeout
        )
        try:
            writer.write(command)
            if payload is not None:
                for start in range(0, len(payload), _INSTREAM_CHUNK):
                    chunk = payload[start : start + _INSTREAM_CHUNK]
                    writer.write(struct.pack("!I", len(chunk)) + chunk)
                writer.write(struct.pack("!I", 0))
            await writer.drain()
            reply = await reader.read(_MAX_REPLY_BYTES)
        finally:
            writer.close()
            # A failing close must not turn a verdict into an exception, nor hang the request:
            # the scan has already happened and its answer is the thing that matters.
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                _log.warn("document.scan.close_failed", reason_code="scanner_disconnect")
        return _verdict_from(reply)


def _verdict_from(reply: bytes) -> AntivirusVerdict:
    """clamd's answer -> a verdict. Anything unrecognised is UNAVAILABLE, never CLEAN."""
    try:
        line = reply.decode("ascii", errors="strict").strip().rstrip("\x00").strip()
    except UnicodeDecodeError:
        return AntivirusVerdict.UNAVAILABLE
    if not line:
        return AntivirusVerdict.UNAVAILABLE
    # Only the verdict token is read; the rest of the line holds the scanned path.
    if line.endswith("OK"):
        return AntivirusVerdict.CLEAN
    if line.endswith("FOUND"):
        return AntivirusVerdict.INFECTED
    if line.endswith("ERROR"):
        return AntivirusVerdict.ERROR
    return AntivirusVerdict.UNAVAILABLE


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "ClamdScanner",
    "Scanner",
    "StreamScanner",
    "scan_or_unavailable",
    "scan_stream_or_unavailable",
    "scan_upload",
]
