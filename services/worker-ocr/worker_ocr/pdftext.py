"""`NativeTextPort` over pypdf: the text layer a PDF already carries.

This is the **first** extraction path, not a fallback. A PDF whose author embedded text needs no
recognition: the characters are exact, there is no character error rate to measure, and on a
0-GPU VPS the difference is milliseconds against seconds per page (ADR 0003). OCR runs only on
the pages this module cannot read.

pypdf is pure Python: no system binary, no network, no model. It is the one extraction
dependency this package declares, which is why the OCR engine can stay absent without the
native path going with it.

Block POSITIONS come from poppler (`pdfbbox.py`, `pdftotext -bbox-layout`, already in the image
for `pdftoppm`). They are attached to pypdf's paragraphs after the fact; the text, its order and
the block ids are unchanged, and a page poppler cannot position keeps `bbox=None` (fail open for
positions only).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .ir import NATIVE_TEXT_CONFIDENCE, BlockDraft, BlockKind
from .native import NativePageText, NativeTextPort
from .pdfbbox import LAYOUT_TIMEOUT_SECONDS, PageLayout, align, read_layout
from .validation import ValidationLimits

LayoutReader = Callable[[bytes], Mapping[int, PageLayout]]

if TYPE_CHECKING:  # pragma: no cover - typing only
    from docagent_shared.ports import LoggerPort

    from .jobs import OcrJob

EXTRACTOR_ID = "pypdf-text-layer"
IMAGE_EXTRACTOR_ID = "image-no-text-layer"

# Above this many paragraphs the page is kept as one block: the split exists to preserve the
# extractor's own paragraph breaks, not to manufacture a layout the PDF never declared.
MAX_BLOCKS_PER_PAGE = 512


def paragraph_blocks(text: str, *, language: str | None = None) -> tuple[BlockDraft, ...]:
    """Split on the extractor's own blank lines. Nothing is reordered, nothing is normalised.

    Blank-line separation is information pypdf read out of the page, so keeping it is extraction
    rather than invention. No `bbox` is attached: pypdf's flow extraction produces no
    coordinates, and a coordinate this module guessed would be worse than none at all.
    """
    paragraphs: list[str] = []
    buffer: list[str] = []
    for line in text.splitlines():
        if line.strip():
            buffer.append(line)
            continue
        if buffer:
            paragraphs.append("\n".join(buffer))
            buffer = []
    if buffer:
        paragraphs.append("\n".join(buffer))
    kept = [paragraph for paragraph in paragraphs if paragraph.strip()]
    if len(kept) > MAX_BLOCKS_PER_PAGE:
        kept = ["\n\n".join(kept)]
    return tuple(
        BlockDraft(
            kind=BlockKind.PARAGRAPH,
            text=paragraph,
            confidence=NATIVE_TEXT_CONFIDENCE,
            language=language,
        )
        for paragraph in kept
    )


class PypdfNativeSource:
    """`NativeTextPort` backed by pypdf, reading bytes already in the worker's tmpfs.

    Every failure to read a page returns `None` rather than raising: "this page has no usable
    text layer" is a routing fact, and `native.plan_extraction` turns it into an OCR page or a
    `needs_review` page. An exception here would lose a whole document over one bad page.
    """

    def __init__(
        self,
        reader: Any,
        *,
        language: str | None = None,
        layout: Mapping[int, PageLayout] | None = None,
    ) -> None:
        self._reader = reader
        self._language = language
        self._layout: Mapping[int, PageLayout] = layout or {}

    @classmethod
    def open(
        cls,
        data: bytes,
        *,
        language: str | None = None,
        layout_reader: LayoutReader | None = None,
    ) -> PypdfNativeSource | None:
        """Return a source, or None when these bytes are not a readable, unencrypted PDF.

        None becomes `source_unreadable` upstream: the pipeline fails the job loudly instead of
        reporting a zero-page document as extracted.
        """
        try:
            from pypdf import PdfReader
        except ImportError:  # pragma: no cover - declared dependency; absent only in a
            # mis-built image, where "no native path" must still not crash the consumer.
            return None
        try:
            reader = PdfReader(BytesIO(data), strict=False)
            if reader.is_encrypted:
                # validation.looks_encrypted_pdf refuses these first; this is the second gate.
                return None
            if len(reader.pages) < 1:
                return None
        except Exception:  # noqa: BLE001 - pypdf raises a wide family on malformed input and
            # its messages quote file structure. Only "unreadable" crosses this boundary.
            return None
        # One poppler run for the whole document, AFTER pypdf accepted the bytes. `{}` on any
        # failure: positions are optional, the text layer is not.
        layout = (layout_reader or read_layout)(data)
        return cls(reader, language=language, layout=layout)

    def _positioned(
        self, blocks: tuple[BlockDraft, ...], page_number: int
    ) -> tuple[BlockDraft, ...]:
        return _positioned_blocks(blocks, self._layout.get(page_number))

    def page_count(self) -> int:
        try:
            return len(self._reader.pages)
        except Exception:  # noqa: BLE001 - a lazily parsed page tree can fail here.
            return 0

    def page_text(self, page_number: int) -> NativePageText | None:
        try:
            page = self._reader.pages[page_number - 1]
        except Exception:  # noqa: BLE001
            return None
        width, height = _mediabox(page)
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - a broken font map or a damaged content stream: this
            # page has no usable layer, so it is routed to OCR.
            text = ""
        blocks = self._positioned(paragraph_blocks(text, language=self._language), page_number)
        if not blocks:
            # An empty layer is reported as an empty page, not as a missing page: the router
            # needs to know the page exists in order to send it to OCR.
            return NativePageText(
                page_number=page_number,
                text="",
                width=width,
                height=height,
                extractor=EXTRACTOR_ID,
                language=self._language,
            )
        return NativePageText(
            page_number=page_number,
            blocks=blocks,
            width=width,
            height=height,
            extractor=EXTRACTOR_ID,
            language=self._language,
        )


def _positioned_blocks(
    blocks: tuple[BlockDraft, ...], layout: PageLayout | None
) -> tuple[BlockDraft, ...]:
    """The same blocks, in the same order, with a box where poppler confirms where they are."""
    boxes = align([block.text for block in blocks], layout)
    return tuple(
        block if box is None else block.model_copy(update={"bbox": box})
        for block, box in zip(blocks, boxes, strict=True)
    )


def _mediabox(page: Any) -> tuple[float | None, float | None]:
    """Page size in PDF points, or (None, None) when the box is absent or degenerate.

    `PageDraft` requires a positive size, and a zero-width mediabox is a malformed page rather
    than a page of size zero.
    """
    try:
        box = page.mediabox
        width = float(box.width)
        height = float(box.height)
    except Exception:  # noqa: BLE001
        return (None, None)
    return (width if width > 0 else None, height if height > 0 else None)


class ImageSource:
    """`NativeTextPort` for a single-image upload: one page, never a text layer.

    A PNG, JPEG or TIFF carries no author text, so the honest answer is "no usable layer", which
    routes the page to OCR. Reporting an empty string as *extracted text* would present a blank
    page as a successfully read one.
    """

    def page_count(self) -> int:
        return 1

    def page_text(self, page_number: int) -> NativePageText | None:
        return NativePageText(page_number=page_number, text="", extractor=IMAGE_EXTRACTOR_ID)


# Positions may spend at most this share of the job's duration budget (and never more than
# LAYOUT_TIMEOUT_SECONDS): they run before the per-page loop, which checks the same budget.
POSITIONS_BUDGET_SHARE = 0.2


def positions_timeout(job: OcrJob, limits: ValidationLimits) -> float:
    effective = limits.narrowed(
        max_pages=job.max_pages, max_duration_seconds=job.max_duration_seconds
    )
    return min(LAYOUT_TIMEOUT_SECONDS, effective.max_duration_seconds * POSITIONS_BUDGET_SHARE)


def native_source_factory(
    *,
    languages: Sequence[str] = (),
    scratch_dir: Path | None = None,
    limits: ValidationLimits | None = None,
    logger: LoggerPort | None = None,
) -> Callable[[bytes, OcrJob], NativeTextPort | None]:
    """Build the `PipelineDeps.native_source` factory.

    The factory receives bytes already fetched into tmpfs, so neither it nor the reader it
    builds ever reaches back to object storage or to the network.
    """
    operator_default = languages[0] if languages else None

    def build(data: bytes, job: OcrJob) -> NativeTextPort | None:
        from .validation import MediaType, sniff_media_type

        media_type = sniff_media_type(data)
        if media_type is MediaType.PDF:
            hint = job.languages[0] if job.languages else operator_default
            caps = limits or ValidationLimits()
            pages = caps.narrowed(
                max_pages=job.max_pages, max_duration_seconds=job.max_duration_seconds
            ).max_pages
            return PypdfNativeSource.open(
                data,
                language=hint,
                layout_reader=lambda pdf: read_layout(
                    pdf,
                    scratch_dir=scratch_dir,
                    timeout_seconds=positions_timeout(job, caps),
                    max_pages=pages,
                    logger=logger,
                ),
            )
        if media_type is not None:
            return ImageSource()
        # Validation has already refused anything else; reaching here means the bytes are not
        # what was validated, which is `source_unreadable`, not a document.
        return None

    return build


__all__ = [
    "EXTRACTOR_ID",
    "IMAGE_EXTRACTOR_ID",
    "MAX_BLOCKS_PER_PAGE",
    "ImageSource",
    "PypdfNativeSource",
    "native_source_factory",
    "paragraph_blocks",
]
