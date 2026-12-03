"""`AntivirusPort` over clamd, spoken directly and synchronously.

The gate this feeds is the reason the module exists: **no verdict means quarantine.** Every
failure branch here ends in `None` or in a non-`CLEAN` state, and there is no path that returns
`CLEAN` unless a scanner said so. `validation._scan_outcome` then quarantines, and
`worker.RETRYABLE_ERROR_CODES` deliberately excludes the antivirus codes — a scanner outage is
acked and quarantined, never replayed forever.

clamd is spoken over its own two-command protocol rather than through a client library: the
protocol is short, and a dependency whose timeouts we cannot see is the wrong thing to put in
front of a fail-closed gate. `services/api/app/documents/antivirus.py` makes the same choice
asynchronously for the upload path; this worker's consume loop is synchronous and the two
packages do not depend on each other, so the protocol handling is mirrored rather than shared.

A clamd `FOUND` line names the signature *and the scanned path*. Only the trailing verdict token
is read, so neither can reach a log line through here.
"""

from __future__ import annotations

import os
import socket
import struct
import time
from collections.abc import Mapping
from typing import Self

from docagent_shared.ids import CorrelationId, TenantId

from .validation import ScanState, ScanVerdict

ENDPOINT_ENV = "ANTIVIRUS_ENDPOINT"
TIMEOUT_ENV = "ANTIVIRUS_TIMEOUT_SECONDS"

SCANNER_ID = "clamav-clamd"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_PORT = 3310

# clamd refuses a chunk above its StreamMaxLength; 64 KiB is the conventional safe frame.
_INSTREAM_CHUNK = 64 * 1024
# A reply is one short line. Bounded so a wedged or hostile scanner cannot stream into the
# worker's heap — the container budget is 1536m and OCR already owns most of it.
_MAX_REPLY_BYTES = 512


class ClamdAntivirus:
    """`AntivirusPort` over clamd's `zINSTREAM`.

    `scan` never raises and never reports `CLEAN` on a failure. `None` means the scanner could
    not be reached, which the validation gate turns into quarantine.
    """

    __slots__ = ("_host", "_port", "_signature_version", "_socket_path", "_timeout_seconds")

    def __init__(
        self,
        *,
        host: str | None = None,
        port: int = DEFAULT_PORT,
        socket_path: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not host and not socket_path:
            raise ValueError("clamd needs either a host or a unix socket path")
        self._host = host
        self._port = port
        self._socket_path = socket_path
        self._timeout_seconds = timeout_seconds
        self._signature_version: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self | None:
        """Build a scanner, or return None when none is configured.

        None is **not** "scanning is optional": the composition root refuses to start, because a
        worker with no scanner is a worker that could process a document with no scanner at all.
        """
        environ = os.environ if env is None else env
        endpoint = environ.get(ENDPOINT_ENV, "").strip()
        if not endpoint:
            return None
        timeout = _timeout(environ)
        if endpoint.startswith(("unix:", "/")):
            return cls(socket_path=endpoint.removeprefix("unix:"), timeout_seconds=timeout)
        host, separator, raw_port = endpoint.rpartition(":")
        if not separator:
            return cls(host=endpoint, timeout_seconds=timeout)
        try:
            return cls(host=host, port=int(raw_port), timeout_seconds=timeout)
        except ValueError:
            return None

    def describe(self) -> dict[str, object]:
        """Identifier-only description. The endpoint itself is never logged."""
        return {"scanner_id": SCANNER_ID, "duration_seconds": self._timeout_seconds}

    def ping(self) -> bool:
        """`zPING` -> `PONG`, so an unreachable scanner is a startup refusal rather than a
        surprise on the first document."""
        reply = self._exchange(b"zPING\x00", payload=None)
        return reply is not None and reply.strip().rstrip("\x00").strip() == "PONG"

    def signature_version(self) -> str | None:
        """clamd's `VERSION`, cached. An identifier, recorded so a verdict can later be
        re-examined against the signature set that produced it."""
        if self._signature_version is None:
            reply = self._exchange(b"zVERSION\x00", payload=None)
            if reply:
                self._signature_version = reply.strip().rstrip("\x00").strip()[:64] or None
        return self._signature_version

    def scan(
        self, data: bytes, *, tenant_id: TenantId, correlation_id: CorrelationId
    ) -> ScanVerdict | None:
        """Stream the document to clamd. `None` means the scanner could not be reached.

        `tenant_id` and `correlation_id` are part of the port and are deliberately *not* sent to
        the scanner: clamd would record them in its own log beside the scan result, and this
        worker's identifiers belong to its audit trail, not to a third process's.
        """
        started = time.monotonic()
        reply = self._exchange(b"zINSTREAM\x00", payload=data)
        duration_ms = int((time.monotonic() - started) * 1000)
        state = _state_from(reply)
        if state is None:
            return None
        return ScanVerdict(
            state=state,
            scanner_id=SCANNER_ID,
            signature_version=self.signature_version() if state is ScanState.CLEAN else None,
            duration_ms=duration_ms,
        )

    def _exchange(self, command: bytes, *, payload: bytes | None) -> str | None:
        """One command, one reply. Returns None on any transport failure."""
        try:
            connection = self._connect()
        except OSError:
            return None
        try:
            connection.sendall(command)
            if payload is not None:
                for start in range(0, len(payload), _INSTREAM_CHUNK):
                    chunk = payload[start : start + _INSTREAM_CHUNK]
                    connection.sendall(struct.pack("!I", len(chunk)) + chunk)
                connection.sendall(struct.pack("!I", 0))
            raw = connection.recv(_MAX_REPLY_BYTES)
        except OSError:
            # Timeout, reset, broken pipe (clamd closes the stream on a size-limit breach): all
            # "could not be reached", all quarantine.
            return None
        finally:
            try:
                connection.close()
            except OSError:  # pragma: no cover - a failing close must not become a verdict
                pass
        try:
            return raw.decode("ascii", errors="strict")
        except UnicodeDecodeError:
            return None

    def _connect(self) -> socket.socket:
        if self._socket_path:
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.settimeout(self._timeout_seconds)
            connection.connect(self._socket_path)
            return connection
        connection = socket.create_connection(
            (self._host, self._port), timeout=self._timeout_seconds
        )
        connection.settimeout(self._timeout_seconds)
        return connection


def _state_from(reply: str | None) -> ScanState | None:
    """clamd's answer -> a state. Anything unrecognised is `None`, never `CLEAN`.

    Only the trailing token is read. The rest of the line holds the signature name and the
    scanned path, and neither may leave this function.
    """
    if reply is None:
        return None
    line = reply.strip().rstrip("\x00").strip()
    if not line:
        return None
    if line.endswith("ERROR"):
        return ScanState.ERROR
    if line.endswith("FOUND"):
        return ScanState.INFECTED
    if line.endswith("OK"):
        return ScanState.CLEAN
    return None


def _timeout(environ: Mapping[str, str]) -> float:
    raw = environ.get(TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_TIMEOUT_SECONDS


__all__ = [
    "DEFAULT_PORT",
    "DEFAULT_TIMEOUT_SECONDS",
    "ENDPOINT_ENV",
    "SCANNER_ID",
    "TIMEOUT_ENV",
    "ClamdAntivirus",
]
