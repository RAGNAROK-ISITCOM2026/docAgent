"""Fakes and builders for the worker-ocr suite.

Every collaborator is a fake: no OCR model, no PDF library, no broker, no storage, no network.
The OCR engine in particular is only ever exercised through its port, which is the point — the
real adapter cannot be imported on a machine without baked weights, and the suite must still
prove the pipeline's order, caps and invariants.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

# Import bridge until docagent-shared and this package are installed in the same environment.
_ROOT = Path(__file__).resolve().parent
for _path in (_ROOT, _ROOT.parent / "shared"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from worker_ocr.ir import BBox, BlockDraft, BlockKind, PageDraft, TextSource
from worker_ocr.jobs import OcrJob, OcrProfile
from worker_ocr.native import NativePageText
from worker_ocr.ocr import OcrEngineDescriptor, OcrPageResult, PageImageRef
from worker_ocr.pipeline import PipelineDeps
from worker_ocr.ports import ObjectHead, QueueMessage, StoredObject
from worker_ocr.validation import ScanState, ScanVerdict

FIXED_NOW = datetime(2026, 3, 4, 10, 15, 0, tzinfo=UTC)
TENANT_A = "tenant-a"
TENANT_B = "tenant-b"

# Realistic corpus samples. French with accents, Modern Standard Arabic with diacritics and a
# tatweel, and a bilingual line of the kind found in administrative forms.
FRENCH_TEXT = "Procès-verbal de la réunion du conseil d'administration du 4 mars 2026."
ARABIC_TEXT = "مَحْضَرُ اجْتِمَاعِ مَجْلِسِ الإِدَارَةِ لِلسَّنَةِ الـمَالِيَّةِ ٢٠٢٦"
ARABIC_PLAIN = "محضر اجتماع مجلس الإدارة للسنة المالية 2026"
BILINGUAL_LABEL = "Nom / الاسم"
CANARY = "Jean-Pierre Dupont né le 12 avril 1981 à Lyon"


# ----------------------------------------------------------------------------- fake ports


class FixedClock:
    def __init__(self, moment: datetime = FIXED_NOW) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment

    def advance(self, *, seconds: float) -> None:
        self._moment = datetime.fromtimestamp(self._moment.timestamp() + seconds, tz=UTC)


class FakeMonotonic:
    """A monotonic clock the test drives by hand, so duration caps are deterministic."""

    def __init__(self, start: float = 0.0, step: float = 0.0) -> None:
        self.value = start
        self.step = step

    def __call__(self) -> float:
        current = self.value
        self.value += self.step
        return current


class LogRecord:
    __slots__ = ("event", "fields", "level")

    def __init__(self, level: str, event: str, fields: Mapping[str, Any]) -> None:
        self.level = level
        self.event = event
        self.fields = dict(fields)

    def __repr__(self) -> str:
        return f"LogRecord(level={self.level!r}, event={self.event!r}, keys={sorted(self.fields)})"


class FakeLogger:
    """Records every call verbatim, including fields a real logger would drop, so the log-leak
    suite can prove the worker never *passes* content to a logger in the first place."""

    def __init__(self) -> None:
        self.records: list[LogRecord] = []

    def info(self, event: str, **fields: Any) -> None:
        self.records.append(LogRecord("info", event, fields))

    def warn(self, event: str, **fields: Any) -> None:
        self.records.append(LogRecord("warn", event, fields))

    def error(self, event: str, **fields: Any) -> None:
        self.records.append(LogRecord("error", event, fields))

    def events(self) -> list[str]:
        return [record.event for record in self.records]

    def strings(self) -> list[str]:
        out: list[str] = []
        for record in self.records:
            out.extend([record.level, record.event])
            for key, value in record.fields.items():
                out.append(str(key))
                out.extend(_flatten(value))
        return out

    def leaks(self, needle: str) -> list[LogRecord]:
        return [
            record
            for record in self.records
            if any(needle in piece for piece in _flatten(record.fields) + [record.event])
        ]


def _flatten(value: Any, depth: int = 0) -> list[str]:
    if depth > 8:
        return [str(value)]
    if isinstance(value, str):
        return [value]
    if value is None or isinstance(value, bool | int | float):
        return [str(value)]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return _flatten(dump(mode="json"), depth + 1)
        except TypeError:
            return _flatten(dump(), depth + 1)
    if isinstance(value, Mapping):
        out: list[str] = []
        for key, item in value.items():
            out.append(str(key))
            out.extend(_flatten(item, depth + 1))
        return out
    if isinstance(value, Sequence | set | frozenset):
        out = []
        for item in value:
            out.extend(_flatten(item, depth + 1))
        return out
    return [str(value)]


class FakeAntivirus:
    """`verdict=None` is the scanner-unavailable case: the one that must quarantine."""

    def __init__(
        self,
        verdict: ScanVerdict | None = None,
        *,
        raises: bool = False,
    ) -> None:
        self.verdict = verdict
        self.raises = raises
        self.calls = 0

    def scan(self, data: bytes, *, tenant_id: str, correlation_id: str) -> ScanVerdict | None:
        self.calls += 1
        if self.raises:
            raise RuntimeError("scanner socket closed")
        return self.verdict


def clean_verdict(**overrides: Any) -> ScanVerdict:
    defaults: dict[str, Any] = {
        "state": ScanState.CLEAN,
        "scanner_id": "clamav-1",
        "signature_version": "2026-03-04",
        "duration_ms": 12,
    }
    return ScanVerdict(**(defaults | overrides))


class FakeObjectStore:
    def __init__(
        self,
        data: bytes = b"",
        *,
        head: ObjectHead | None = None,
        fetch_raises: bool = False,
    ) -> None:
        self.data = data
        self._head = head
        self.fetch_raises = fetch_raises
        self.heads: list[str] = []
        self.fetches: list[str] = []
        self.puts: list[tuple[str, Mapping[str, object]]] = []

    def head(self, object_ref: str, *, tenant_id: str) -> ObjectHead:
        self.heads.append(object_ref)
        if self._head is not None:
            return self._head
        return ObjectHead(
            object_ref=object_ref,
            size_bytes=len(self.data),
            declared_media_type="application/pdf",
            declared_extension="pdf",
            sensitivity="internal",
        )

    def fetch(self, object_ref: str, *, tenant_id: str, max_bytes: int) -> bytes:
        self.fetches.append(object_ref)
        if self.fetch_raises:
            raise RuntimeError("storage unavailable")
        return self.data[:max_bytes]

    def put_json(
        self, object_ref: str, payload: Mapping[str, object], *, tenant_id: str
    ) -> StoredObject:
        self.puts.append((object_ref, payload))
        # Hashed exactly the way `S3ObjectStore.put_json` hashes it, over the same serialisation,
        # so a test asserting on the digest asserts on the real computation rather than on a
        # constant this fake invented.
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return StoredObject(
            object_ref=object_ref, sha256=f"sha256:{hashlib.sha256(body).hexdigest()}"
        )


class FakeNativeSource:
    """A PDF text layer. `None` in `pages` means that page has no extractable text."""

    def __init__(self, pages: Sequence[NativePageText | None]) -> None:
        self._pages = list(pages)
        self.page_text_calls: list[int] = []

    def page_count(self) -> int:
        return len(self._pages)

    def page_text(self, page_number: int) -> NativePageText | None:
        self.page_text_calls.append(page_number)
        return self._pages[page_number - 1]


class FakeRenderer:
    def __init__(self, *, raises: bool = False) -> None:
        self.raises = raises
        self.rendered: list[int] = []

    def render(self, page_number: int, *, dpi: int = 300) -> PageImageRef:
        if self.raises:
            raise RuntimeError("render failed")
        self.rendered.append(page_number)
        return PageImageRef(
            page_number=page_number, local_path=f"/scratch/page-{page_number}.png", dpi=dpi
        )


class FakeOcrEngine:
    """OcrEnginePort over canned results, so the suite never needs a model or a network."""

    def __init__(
        self,
        results: Mapping[int, OcrPageResult] | None = None,
        *,
        default_confidence: float = 0.95,
        raises: bool = False,
        text: str = FRENCH_TEXT,
    ) -> None:
        self.results = dict(results or {})
        self.default_confidence = default_confidence
        self.raises = raises
        self.text = text
        self.calls: list[int] = []
        self.languages: list[tuple[str, ...]] = []

    def describe(self) -> OcrEngineDescriptor:
        return OcrEngineDescriptor(
            engine_id="fake-ocr", model_id="fake", model_revision="0", baked_at_build=True
        )

    def recognise(self, page: PageImageRef, *, languages: Sequence[str] = ()) -> OcrPageResult:
        self.calls.append(page.page_number)
        self.languages.append(tuple(languages))
        if self.raises:
            raise RuntimeError("inference failed")
        if page.page_number in self.results:
            return self.results[page.page_number]
        return OcrPageResult(
            page_number=page.page_number,
            blocks=(
                BlockDraft(
                    kind=BlockKind.PARAGRAPH,
                    text=self.text,
                    confidence=self.default_confidence,
                    bbox=BBox(x0=10, y0=10, x1=500, y1=80),
                ),
            ),
            confidence=self.default_confidence,
            engine_id="fake-ocr",
            model_revision="0",
            language="fr",
            width=595.0,
            height=842.0,
            duration_ms=40,
        )


class FakeConsumer:
    def __init__(self, messages: Sequence[QueueMessage] = ()) -> None:
        self._messages = list(messages)
        self.acked: list[str] = []
        self.nacked: list[tuple[str, bool]] = []

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        if not self._messages:
            return None
        return self._messages.pop(0)

    def ack(self, delivery_tag: str) -> None:
        self.acked.append(delivery_tag)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        self.nacked.append((delivery_tag, requeue))


class FakeCallback:
    def __init__(self, *, raises: bool = False) -> None:
        self.raises = raises
        self.payloads: list[Mapping[str, object]] = []

    def report(self, payload: Mapping[str, object]) -> None:
        if self.raises:
            raise RuntimeError("api unavailable")
        self.payloads.append(payload)


# ------------------------------------------------------------------------------ builders


def make_pdf(pages: int = 1, *, encrypted: bool = False, body: bytes = b"") -> bytes:
    """A byte string with a real PDF signature and `pages` page objects. Not a valid PDF — the
    validator only reads magic bytes and counts structural tokens, which is the point."""
    parts = [b"%PDF-1.7\n"]
    for index in range(pages):
        parts.append(
            b"%d 0 obj\n<< /Type /Page /Contents %d 0 R >>\nendobj\n" % (index + 2, index + 50)
        )
    parts.append(b"1 0 obj\n<< /Type /Pages /Count %d >>\nendobj\n" % pages)
    if encrypted:
        parts.append(b"trailer\n<< /Encrypt 99 0 R /Root 1 0 R >>\n")
    parts.append(body)
    parts.append(b"startxref\n0\n%%EOF\n")
    return b"".join(parts)


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
TIFF_BYTES = b"II*\x00" + b"\x00" * 64
ZIP_BYTES = b"PK\x03\x04" + b"\x00" * 64


def build_identity(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "tenant_id": TENANT_A,
        "user_id": "user-7",
        "correlation_id": "corr-0000001",
        "run_id": "run-0001",
        "job_id": "job-0001",
    }
    return defaults | overrides


def build_job(**overrides: Any) -> OcrJob:
    identity = overrides.pop("identity", None) or build_identity(
        **overrides.pop("identity_overrides", {})
    )
    defaults: dict[str, Any] = {
        "identity": identity,
        "document_id": "doc-1",
        "version_id": "ver-1",
        "object_ref": "quarantine/tenant-a/doc-1/ver-1",
        "ocr_profile": OcrProfile.NATIVE_FIRST,
        "attempt": 1,
        "languages": ("fr", "ar"),
    }
    return OcrJob.model_validate(defaults | overrides)


def build_block(**overrides: Any) -> BlockDraft:
    defaults: dict[str, Any] = {
        "kind": BlockKind.PARAGRAPH,
        "text": FRENCH_TEXT,
        "confidence": 0.95,
    }
    return BlockDraft(**(defaults | overrides))


def build_page_draft(**overrides: Any) -> PageDraft:
    blocks = overrides.pop("blocks", None)
    if blocks is None:
        blocks = (build_block(),)
    defaults: dict[str, Any] = {
        "page_number": 1,
        "source": TextSource.OCR,
        "blocks": tuple(blocks),
        "language": "fr",
        "confidence": 0.95,
        "width": 595.0,
        "height": 842.0,
        "engine_id": "fake-ocr",
    }
    return PageDraft(**(defaults | overrides))


def build_native_page(**overrides: Any) -> NativePageText:
    defaults: dict[str, Any] = {
        "page_number": 1,
        "text": FRENCH_TEXT,
        "width": 595.0,
        "height": 842.0,
        "language": "fr",
    }
    return NativePageText(**(defaults | overrides))


def build_deps(**overrides: Any) -> PipelineDeps:
    data = overrides.pop("data", make_pdf(1))
    storage = overrides.pop("storage", None) or FakeObjectStore(data)
    native_pages = overrides.pop("native_pages", None)
    native_source = overrides.pop("native_source", None)
    if native_source is None and native_pages is not None:
        source = FakeNativeSource(native_pages)
        native_source = lambda _data, _job: source
    elif native_source is None:
        native_source = lambda _data, _job: FakeNativeSource([build_native_page()])
    renderer = overrides.pop("renderer", None)
    if renderer is None:
        shared_renderer = FakeRenderer()
        renderer = lambda _data, _job: shared_renderer
    defaults: dict[str, Any] = {
        "storage": storage,
        "antivirus": FakeAntivirus(clean_verdict()),
        "native_source": native_source,
        "renderer": renderer,
        "ocr_engine": FakeOcrEngine(),
        "clock": FixedClock(),
        "logger": FakeLogger(),
    }
    return PipelineDeps(**(defaults | overrides))


def fake_store(deps: PipelineDeps) -> FakeObjectStore:
    """Narrow PipelineDeps.storage back to the fake the test injected, so assertions about
    what was written stay type-checked instead of reaching through the port."""
    assert isinstance(deps.storage, FakeObjectStore)
    return deps.storage


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture
def fixed_clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def fake_logger() -> FakeLogger:
    return FakeLogger()


@pytest.fixture
def fake_engine() -> FakeOcrEngine:
    return FakeOcrEngine()


@pytest.fixture
def job() -> OcrJob:
    return build_job()
