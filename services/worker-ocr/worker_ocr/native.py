"""Native text layer first, OCR only where it is actually needed.

A PDF that already carries its author's text does not need recognition: the embedded layer is
exact, costs no CPU and has no confidence to doubt. OCR-everything would be slower *and* less
accurate. So each page is routed independently, and a mixed document — scanned annexes behind a
digitally produced body — only pays for the pages that need it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import PageBudgetExceededError
from .ir import NATIVE_TEXT_CONFIDENCE, BlockDraft, BlockKind, PageDraft, TextSource
from .jobs import OcrProfile
from .textnorm import letter_count

# Below this many characters a page is treated as having no usable text layer: scanned pages
# routinely carry a few characters of header text added by the scanner's own software.
MIN_NATIVE_CHARS = 24

# A text layer with this share of replacement or private-use characters is broken encoding, not
# text. Common in Arabic PDFs produced with non-standard font encodings, where the glyphs render
# but the extracted codepoints are meaningless — rendering and OCR recover what extraction lost.
MAX_GARBLED_RATIO = 0.10
_GARBLED_RANGES = ((0xFFFD, 0xFFFD), (0xE000, 0xF8FF), (0x0000, 0x0008), (0x000E, 0x001F))


class PageRoute(StrEnum):
    NATIVE = "native"
    OCR = "ocr"


class NativePageText(BaseModel):
    """One page as the PDF's own text layer gives it. `blocks` when the extractor reports
    structure, plain `text` when it only yields a flow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_number: int = Field(ge=1)
    text: str = Field(default="", repr=False)  # document content
    blocks: tuple[BlockDraft, ...] = ()
    width: float | None = Field(default=None, gt=0.0)
    height: float | None = Field(default=None, gt=0.0)
    extractor: str = "pdf-text-layer"
    language: str | None = None

    @model_validator(mode="after")
    def _text_or_blocks(self) -> Self:
        if self.blocks and not self.text:
            # Keep one source of truth for the page's characters.
            object.__setattr__(self, "text", "\n".join(block.text for block in self.blocks))
        return self

    @property
    def char_count(self) -> int:
        return len(self.text)

    def __repr__(self) -> str:
        return (
            f"NativePageText(page_number={self.page_number}, block_count={len(self.blocks)}, "
            f"text_chars={self.char_count}, extractor={self.extractor!r})"
        )

    __str__ = __repr__

    def to_page_draft(self, *, duration_ms: int = 0) -> PageDraft:
        """A native page draft. Blocks keep the extractor's order; nothing is reordered."""
        blocks = self.blocks or (
            (
                BlockDraft(
                    kind=BlockKind.PARAGRAPH,
                    text=self.text,
                    confidence=NATIVE_TEXT_CONFIDENCE,
                    language=self.language,
                ),
            )
            if self.text.strip()
            else ()
        )
        return PageDraft(
            page_number=self.page_number,
            source=TextSource.NATIVE_TEXT_LAYER,
            blocks=blocks,
            language=self.language,
            confidence=NATIVE_TEXT_CONFIDENCE if blocks else 0.0,
            width=self.width,
            height=self.height,
            engine_id=self.extractor,
            duration_ms=duration_ms,
            has_text_layer=bool(blocks),
            garbled=is_garbled(self.text),
        )


@runtime_checkable
class NativeTextPort(Protocol):
    """A PDF text-layer reader. Implemented in the runtime image; a fake in the tests."""

    def page_count(self) -> int: ...

    def page_text(self, page_number: int) -> NativePageText | None: ...


def garbled_ratio(text: str) -> float:
    stripped = "".join(text.split())
    if not stripped:
        return 0.0
    suspect = sum(
        1 for char in stripped if any(low <= ord(char) <= high for low, high in _GARBLED_RANGES)
    )
    return suspect / len(stripped)


def is_garbled(text: str) -> bool:
    return garbled_ratio(text) > MAX_GARBLED_RATIO


def is_usable_text_layer(text: str, *, min_chars: int = MIN_NATIVE_CHARS) -> bool:
    """A usable layer has enough characters, real letters, and no broken encoding."""
    if len(text.strip()) < min_chars:
        return False
    if is_garbled(text):
        return False
    return letter_count(text) > 0


class ExtractionPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_count: int = Field(ge=0)
    routes: Mapping[int, PageRoute]
    native_pages: Mapping[int, NativePageText] = Field(default_factory=dict, repr=False)
    unusable_pages: tuple[int, ...] = ()
    garbled_pages: tuple[int, ...] = ()

    @property
    def pages_native(self) -> tuple[int, ...]:
        return tuple(sorted(p for p, route in self.routes.items() if route is PageRoute.NATIVE))

    @property
    def pages_for_ocr(self) -> tuple[int, ...]:
        return tuple(sorted(p for p, route in self.routes.items() if route is PageRoute.OCR))

    def log_fields(self) -> dict[str, object]:
        return {
            "page_count": self.page_count,
            "pages_native": len(self.pages_native),
            "pages_ocr": len(self.pages_for_ocr),
            "pages_unusable_layer": len(self.unusable_pages),
            "pages_garbled_layer": len(self.garbled_pages),
        }


def plan_extraction(
    source: NativeTextPort,
    *,
    profile: OcrProfile,
    max_pages: int,
    min_chars: int = MIN_NATIVE_CHARS,
) -> ExtractionPlan:
    """Decide, page by page, between the native text layer and OCR.

    A document longer than `max_pages` raises instead of producing a truncated IR: half a
    document presented as the document is the kind of quiet lie this pipeline refuses.
    """
    page_count = source.page_count()
    if page_count < 0:
        raise ValueError("page_count must not be negative")
    if page_count > max_pages:
        raise PageBudgetExceededError(
            "document exceeds the per-file page cap",
            page_count=page_count,
            max_pages=max_pages,
        )

    routes: dict[int, PageRoute] = {}
    native_pages: dict[int, NativePageText] = {}
    unusable: list[int] = []
    garbled: list[int] = []

    for page_number in range(1, page_count + 1):
        if profile is OcrProfile.FORCE_OCR:
            # The text layer is not even read: the profile exists for documents whose layer is
            # known to be wrong.
            routes[page_number] = PageRoute.OCR
            continue
        native = source.page_text(page_number)
        text = native.text if native else ""
        if native is not None and is_garbled(text):
            garbled.append(page_number)
        if native is not None and is_usable_text_layer(text, min_chars=min_chars):
            routes[page_number] = PageRoute.NATIVE
            native_pages[page_number] = native
            continue
        unusable.append(page_number)
        if profile is OcrProfile.NATIVE_ONLY:
            # No OCR allowed: the page is kept on the native route and will be flagged for
            # review rather than silently dropped.
            routes[page_number] = PageRoute.NATIVE
            if native is not None:
                native_pages[page_number] = native
        else:
            routes[page_number] = PageRoute.OCR

    return ExtractionPlan(
        page_count=page_count,
        routes=routes,
        native_pages=native_pages,
        unusable_pages=tuple(unusable),
        garbled_pages=tuple(garbled),
    )


def missing_layer_draft(page_number: int, *, error_code: str) -> PageDraft:
    """A page that had no usable text layer and no OCR to fall back on."""
    return PageDraft(
        page_number=page_number,
        source=TextSource.NATIVE_TEXT_LAYER,
        blocks=(),
        confidence=0.0,
        failed=True,
        error_code=error_code,
        has_text_layer=False,
    )


def native_drafts(plan: ExtractionPlan, *, duration_ms: int = 0) -> Sequence[PageDraft]:
    """Page drafts for every natively routed page, in page order."""
    drafts: list[PageDraft] = []
    for page_number in plan.pages_native:
        native = plan.native_pages.get(page_number)
        if native is None:
            drafts.append(missing_layer_draft(page_number, error_code="missing_text_layer"))
            continue
        drafts.append(native.to_page_draft(duration_ms=duration_ms))
    return drafts


__all__ = [
    "MAX_GARBLED_RATIO",
    "MIN_NATIVE_CHARS",
    "ExtractionPlan",
    "NativePageText",
    "NativeTextPort",
    "PageRoute",
    "garbled_ratio",
    "is_garbled",
    "is_usable_text_layer",
    "missing_layer_draft",
    "native_drafts",
    "plan_extraction",
]
