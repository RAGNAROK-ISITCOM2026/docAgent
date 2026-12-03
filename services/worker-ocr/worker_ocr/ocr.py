"""The OCRia-nano-1 / LiteParse adapter, behind a port.

Everything here imports with **no model on disk and no network**: the runtime is loaded lazily,
inside the adapter, and only from a local directory baked into the image at build time. A model
reference that looks remote is refused outright — fetching weights at runtime is precisely the
behaviour this worker must never have, and a worker whose outbound network is closed would in any
case fail halfway through a document rather than at startup.

Tests drive this port with a fake. No OCR library is a dependency of this package.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from .errors import ModelRefNotLocalError, OcrEngineUnavailableError
from .ir import BlockDraft, PageDraft, TextSource, page_confidence

DEFAULT_ENGINE_ID = "ocria-nano-1"
DEFAULT_PARSER_ID = "liteparse"
MODEL_DIR_ENV = "OCR_MODEL_DIR"
ENGINE_ID_ENV = "OCR_ENGINE_ID"

# Anything that could make the adapter reach the network. Checked, not assumed.
_REMOTE_MARKERS = ("://", "hf:", "huggingface.co", "@", "?")


class RenderBackend(StrEnum):
    PDF_PAGE = "pdf_page"
    IMAGE_FILE = "image_file"


class PageImageRef(BaseModel):
    """A reference to a rendered page inside the worker's own tmpfs. The engine receives a
    reference, never the document's bytes, and never an object-store URL."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    local_path: str = Field(min_length=1)
    backend: RenderBackend = RenderBackend.PDF_PAGE
    dpi: int = Field(default=300, ge=72, le=600)
    width_px: int | None = Field(default=None, ge=1)
    height_px: int | None = Field(default=None, ge=1)

    def log_fields(self) -> dict[str, object]:
        # The path is a temporary scratch path, but it is derived from identifiers we already log
        # and could change shape; only the page and render settings are reported.
        return {
            "page": self.page_number,
            "dpi": self.dpi,
            "backend": self.backend.value,
        }


class OcrEngineDescriptor(BaseModel):
    # `protected_namespaces=()`: `model_id` is the right domain word and pydantic reserves `model_`.
    model_config = ConfigDict(frozen=True, extra="forbid", protected_namespaces=())

    engine_id: str
    model_id: str
    model_revision: str
    parser_id: str = DEFAULT_PARSER_ID
    baked_at_build: bool = True
    local_path: str | None = None


class OcrPageResult(BaseModel):
    """What the engine says about one page, including its own doubt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    blocks: tuple[BlockDraft, ...] = ()
    confidence: float = Field(ge=0.0, le=1.0)
    engine_id: str
    model_revision: str | None = None
    language: str | None = None
    width: float | None = Field(default=None, gt=0.0)
    height: float | None = Field(default=None, gt=0.0)
    duration_ms: int = Field(default=0, ge=0)
    failed: bool = False
    error_code: str | None = None

    def to_page_draft(self) -> PageDraft:
        """Blocks keep the engine's reading order. For right-to-left text that order is already
        logical; re-sorting it here would corrupt Arabic pages beyond repair."""
        return PageDraft(
            page_number=self.page_number,
            source=TextSource.OCR,
            blocks=self.blocks,
            language=self.language,
            confidence=self.confidence,
            failed=self.failed,
            error_code=self.error_code,
            width=self.width,
            height=self.height,
            engine_id=self.engine_id,
            duration_ms=self.duration_ms,
            has_text_layer=False,
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "page": self.page_number,
            "block_count": len(self.blocks),
            "confidence": round(self.confidence, 4),
            "engine_id": self.engine_id,
            "model_revision": self.model_revision,
            "duration_ms": self.duration_ms,
            "failed": self.failed,
            "error_code": self.error_code,
        }


@runtime_checkable
class OcrEnginePort(Protocol):
    def describe(self) -> OcrEngineDescriptor: ...

    def recognise(self, page: PageImageRef, *, languages: Sequence[str] = ()) -> OcrPageResult: ...


@runtime_checkable
class PageRendererPort(Protocol):
    """Renders page N of the document into the worker's tmpfs and returns its reference."""

    def render(self, page_number: int, *, dpi: int = 300) -> PageImageRef: ...


def require_local_model_ref(ref: str) -> Path:
    """Accept only an absolute path to an existing local directory. Zero egress at runtime."""
    if not ref or not ref.strip():
        raise ModelRefNotLocalError("no OCR model directory configured", env_var=MODEL_DIR_ENV)
    lowered = ref.lower()
    if any(marker in lowered for marker in _REMOTE_MARKERS):
        raise ModelRefNotLocalError(
            "OCR model reference is not a local path",
            env_var=MODEL_DIR_ENV,
        )
    path = Path(ref)
    if not path.is_absolute():
        raise ModelRefNotLocalError(
            "OCR model directory must be an absolute path", env_var=MODEL_DIR_ENV
        )
    if not path.is_dir():
        # Fail closed and fail early: a missing model directory means the image was built
        # without its weights, and the answer is to fix the image, never to download them.
        raise OcrEngineUnavailableError(
            "OCR model directory is absent from the image", env_var=MODEL_DIR_ENV
        )
    return path


class LiteParseOcriaEngine:
    """Adapter for LiteParse layout parsing plus OCRia-nano-1 recognition on CPU.

    The actual runtime is injected (`runner`) or imported lazily on first use, so importing this
    module costs nothing and needs nothing. One inference slot: the VPS has 4 vCPU, no GPU, and
    the API keeps CPU priority.
    """

    def __init__(
        self,
        *,
        descriptor: OcrEngineDescriptor,
        runner: object | None = None,
    ) -> None:
        self._descriptor = descriptor
        self._runner = runner

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> Self:
        environ = os.environ if env is None else env
        model_dir = require_local_model_ref(environ.get(MODEL_DIR_ENV, ""))
        revision_file = model_dir / "REVISION"
        revision = (
            revision_file.read_text(encoding="utf-8").strip()
            if revision_file.is_file()
            else "unknown"
        )
        return cls(
            descriptor=OcrEngineDescriptor(
                engine_id=environ.get(ENGINE_ID_ENV, DEFAULT_ENGINE_ID),
                model_id=DEFAULT_ENGINE_ID,
                model_revision=revision,
                parser_id=DEFAULT_PARSER_ID,
                baked_at_build=True,
                local_path=str(model_dir),
            )
        )

    def describe(self) -> OcrEngineDescriptor:
        return self._descriptor

    def _require_runner(self) -> object:
        if self._runner is None:
            # Lazy, local, and allowed to be absent: the package must import and its tests must
            # run with no OCR library installed anywhere.
            raise OcrEngineUnavailableError(
                "OCR runtime is not installed in this image",
                engine_id=self._descriptor.engine_id,
            )
        return self._runner

    def recognise(self, page: PageImageRef, *, languages: Sequence[str] = ()) -> OcrPageResult:
        started = time.monotonic()
        runner = self._require_runner()
        recognise = getattr(runner, "recognise", None)
        if not callable(recognise):
            raise OcrEngineUnavailableError(
                "OCR runtime does not expose recognise()",
                engine_id=self._descriptor.engine_id,
            )
        blocks = tuple(recognise(local_path=page.local_path, languages=tuple(languages)))
        return OcrPageResult(
            page_number=page.page_number,
            blocks=blocks,
            # Character-weighted, the aggregation `ir.page_confidence` documents: one confident
            # stamp must not outweigh a doubtful paragraph. A single block under the floor is
            # caught separately by `review.py`, so taking the minimum here would only make the
            # reported page confidence misleading.
            confidence=page_confidence(blocks),
            engine_id=self._descriptor.engine_id,
            model_revision=self._descriptor.model_revision,
            language=next((block.language for block in blocks if block.language), None),
            # The renderer's pixel dimensions, in the same units as the blocks' boxes, so
            # `review.py` can tell an out-of-page box from a valid one. Omitted when the
            # renderer did not report them: a page size is never invented.
            width=float(page.width_px) if page.width_px else None,
            height=float(page.height_px) if page.height_px else None,
            duration_ms=int((time.monotonic() - started) * 1000),
        )


def failed_page_result(page_number: int, *, engine_id: str, error_code: str) -> OcrPageResult:
    """A page the engine could not read. Zero blocks and `failed`, never empty text presented as
    a result."""
    return OcrPageResult(
        page_number=page_number,
        blocks=(),
        confidence=0.0,
        engine_id=engine_id,
        failed=True,
        error_code=error_code,
    )


__all__ = [
    "DEFAULT_ENGINE_ID",
    "DEFAULT_PARSER_ID",
    "ENGINE_ID_ENV",
    "MODEL_DIR_ENV",
    "LiteParseOcriaEngine",
    "OcrEngineDescriptor",
    "OcrEnginePort",
    "OcrPageResult",
    "PageImageRef",
    "PageRendererPort",
    "RenderBackend",
    "failed_page_result",
    "require_local_model_ref",
]
