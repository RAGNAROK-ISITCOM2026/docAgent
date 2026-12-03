"""The fail-closed scanner boundary: nothing here returns CLEAN unless a scanner said so."""

from __future__ import annotations

import asyncio

import pytest

from app.documents.antivirus import (
    ClamdScanner,
    _verdict_from,
    scan_stream_or_unavailable,
    scan_upload,
)
from app.documents.quarantine import AntivirusVerdict, QuarantineReason, evaluate_gate


class _StreamScanner:
    def __init__(self, verdict: object) -> None:
        self.verdict = verdict
        self.seen = 0

    async def scan_stream(self, data: bytes) -> object:
        self.seen = len(data)
        return self.verdict


class _KeyScanner:
    def __init__(self) -> None:
        self.key: str | None = None

    async def scan(self, object_key: str) -> AntivirusVerdict:
        self.key = object_key
        return AntivirusVerdict.CLEAN


def test_no_scanner_configured_is_unavailable_never_clean() -> None:
    """An unconfigured scanner must quarantine: that is the project's fail-closed rule."""
    verdict = asyncio.run(scan_upload(None, data=b"x", object_key="t/d/v"))
    assert verdict is AntivirusVerdict.UNAVAILABLE


def test_no_scanner_configured_quarantines_with_an_operational_alert() -> None:
    """The gate turns an absent scanner into quarantine plus a page for an operator."""
    verdict = asyncio.run(scan_upload(None, data=b"x", object_key="t/d/v"))
    gate = evaluate_gate(verdict=verdict, legal_basis_present=True)
    assert not gate.released
    assert gate.reason is QuarantineReason.SCANNER_UNAVAILABLE
    assert gate.operational_alert
    assert not gate.may_publish_ocr_job


def test_the_stream_port_is_preferred_when_the_adapter_offers_it() -> None:
    """Bytes already in hand need no storage round trip, so no partial document is stored."""
    scanner = _StreamScanner(AntivirusVerdict.CLEAN)
    verdict = asyncio.run(scan_upload(scanner, data=b"abcd", object_key="t/d/v"))
    assert verdict is AntivirusVerdict.CLEAN
    assert scanner.seen == 4


def test_the_object_key_port_is_used_when_there_is_no_stream_port() -> None:
    """A scanner that reads the bucket itself still gets a caller."""
    scanner = _KeyScanner()
    verdict = asyncio.run(scan_upload(scanner, data=b"abcd", object_key="tenant-a/doc-1/v-1"))
    assert verdict is AntivirusVerdict.CLEAN
    assert scanner.key == "tenant-a/doc-1/v-1"


def test_an_object_that_is_not_a_scanner_is_unavailable() -> None:
    """Something wired under the scanner name that cannot scan must not be guessed at."""
    assert (
        asyncio.run(scan_upload(object(), data=b"x", object_key="t/d/v"))
        is AntivirusVerdict.UNAVAILABLE
    )


def test_a_non_verdict_answer_is_unavailable() -> None:
    """A scanner answering "clean" in the wrong type is a broken scanner, not a clean document."""
    scanner = _StreamScanner("definitely-clean")
    assert asyncio.run(scan_stream_or_unavailable(scanner, b"x")) is AntivirusVerdict.UNAVAILABLE


def test_a_hanging_stream_scanner_times_out_as_unavailable() -> None:
    """A slow scanner must not hold a web worker, and must not release the document either."""

    class Hanging:
        async def scan_stream(self, data: bytes) -> AntivirusVerdict:
            await asyncio.sleep(10)
            return AntivirusVerdict.CLEAN

    verdict = asyncio.run(scan_upload(Hanging(), data=b"x", object_key="k", timeout_seconds=0.01))
    assert verdict is AntivirusVerdict.UNAVAILABLE


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b"stream: OK\x00", AntivirusVerdict.CLEAN),
        (b"/t/d/v: Eicar-Test-Signature FOUND\x00", AntivirusVerdict.INFECTED),
        (b"/t/d/v: Can't open file ERROR\x00", AntivirusVerdict.ERROR),
        (b"", AntivirusVerdict.UNAVAILABLE),
        (b"\x00", AntivirusVerdict.UNAVAILABLE),
        (b"something unparseable\x00", AntivirusVerdict.UNAVAILABLE),
        (b"\xff\xfe not ascii", AntivirusVerdict.UNAVAILABLE),
    ],
)
def test_clamd_replies_map_to_verdicts_and_default_to_unavailable(
    reply: bytes, expected: AntivirusVerdict
) -> None:
    """Only OK is clean; every unrecognised answer keeps the document in quarantine."""
    assert _verdict_from(reply) is expected


def test_a_control_character_in_the_object_key_is_refused() -> None:
    """The clamd command is NUL-terminated, so an embedded NUL would smuggle a second command."""
    scanner = ClamdScanner("127.0.0.1", 3310)
    assert asyncio.run(scanner.scan("t/d\x00SHUTDOWN")) is AntivirusVerdict.UNAVAILABLE
    assert asyncio.run(scanner.scan("t/d\nSHUTDOWN")) is AntivirusVerdict.UNAVAILABLE


def test_an_unreachable_clamd_is_unavailable_not_an_exception() -> None:
    """A scanner that is down degrades to quarantine; it never breaks the upload path."""
    scanner = ClamdScanner("127.0.0.1", 1, connect_timeout_seconds=0.05)
    verdict = asyncio.run(scan_upload(scanner, data=b"x", object_key="k", timeout_seconds=0.5))
    assert verdict is AntivirusVerdict.UNAVAILABLE
