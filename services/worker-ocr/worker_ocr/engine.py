"""CPU OCR and page rendering: the two system binaries this worker drives, and nothing else.

ADR 0003 fixes the shape of this stage — native PDF text first, a **CPU** recogniser behind an
injected port otherwise, with zero egress because the artefacts are baked into the image. ADR
0004 forbids generative weights here; nothing in this module loads a language model.

Two honesty rules hold the module together.

1. **Absence is detected, never papered over.** `detect()` returns `None` when the binary is not
   in the image. The composition root then refuses to attach an OCR path at all, rather than
   attaching a recogniser that would return empty pages.
   `LiteParseOcriaEngine._require_runner` stays the one place that raises, and it keeps raising
   when nothing was injected.
2. **A page that could not be read fails.** A non-zero exit, a timeout, an unparsable report or
   a page with no recognised word all raise; `pipeline._extract_page` turns them into a `failed`
   page with zero blocks and `review.py` sends it to `needs_review`. An empty string is never
   presented as a page's text.

ADR 0021: Tesseract + pdftoppm supersede OCRia-nano-1 + LiteParse.
ADR 0021 REVERTED: OCRia-nano-1 + LiteParse reinstated as primary engine.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Self

from .errors import OcrEngineUnavailableError, OcrLanguageUnavailableError
from .ir import BBox, BlockDraft, BlockKind
from .ocr import PageImageRef, RenderBackend
from .onnx_runner import OnnxOcrRunner, _parse_languages

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .jobs import OcrJob

OCR_BINARY_ENV = "OCR_RECOGNISER_BIN"
RENDER_BINARY_ENV = "OCR_RENDERER_BIN"
LANGUAGES_ENV = "OCR_LANGUAGES"
RENDER_DPI_ENV = "OCR_RENDER_DPI"
PAGE_TIMEOUT_ENV = "OCR_PAGE_TIMEOUT_SECONDS"
TESSDATA_ENV = "TESSDATA_PREFIX"
MODEL_DIR_ENV = "OCR_MODEL_DIR"
ENGINE_KIND_ENV = "OCR_ENGINE_KIND"

DEFAULT_OCR_BINARY = "tesseract"
DEFAULT_RENDER_BINARY = "pdftoppm"
DEFAULT_LANGUAGES = ("fr", "ar")
DEFAULT_RENDER_DPI = 300
DEFAULT_PAGE_TIMEOUT_SECONDS = 120.0

RUNNER_ID = "tesseract-cli"
RENDERER_ID = "pdftoppm-cli"

# The job's language hints are ISO 639-1 (`jobs.py` pins `^[a-z]{2}$`); the recogniser wants its
# own three-letter names. Only the languages this platform targets are mapped: an unmapped hint
# is dropped rather than guessed, because guessing is how an Arabic page gets read with a French
# model and still reports a confident-looking score.
ISO639_1_TO_TESSERACT: Mapping[str, str] = {
    "ar": "ara",
    "de": "deu",
    "en": "eng",
    "es": "spa",
    "fr": "fra",
    "it": "ita",
    "nl": "nld",
    "pt": "por",
}

# One inference slot. The container budget is 1.0 CPU and 1536m, and an unbounded OpenMP/BLAS
# pool is the fastest way to breach both — worker-ocr.Dockerfile sets the same three values.
_SUBPROCESS_ENV: Mapping[str, str] = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
}

# TSV levels in the recogniser's report. Words carry confidence, blocks and paragraphs carry
# structure.
_TSV_LEVEL_WORD = 5
_TSV_COLUMNS = 12

# A render this large at the configured DPI is a page bomb dressed as a page, and one of them
# would fill the 448m scratch tmpfs on its own.
MAX_RENDER_PIXELS = 50_000_000


def _which(binary: str) -> str | None:
    """Absolute path to `binary`, or None. A configured absolute path is checked as given."""
    candidate = Path(binary)
    if candidate.is_absolute():
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    return shutil.which(binary)


def _run(
    argv: Sequence[str], *, timeout_seconds: float, reason_code: str
) -> subprocess.CompletedProcess[bytes]:
    """Run a binary with a scrubbed environment and a hard timeout.

    The environment is replaced, not inherited: this process holds the broker URI, the storage
    keys and the callback token, and none of them belongs in the environment of a process that
    is being fed an untrusted document.
    """
    try:
        completed = subprocess.run(  # argv is a list, never a shell string; every
            # element is a configured absolute path or a value this module built.
            list(argv),
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            env=dict(_SUBPROCESS_ENV),
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise OcrEngineUnavailableError(
            "page exceeded its recognition timeout",
            reason_code=reason_code,
            duration_seconds=timeout_seconds,
        ) from None
    except OSError:
        raise OcrEngineUnavailableError(
            "could not execute the configured binary", reason_code=reason_code
        ) from None
    if completed.returncode != 0:
        # stderr is deliberately not read into the error: it quotes the page and the scratch
        # path. Only the exit status crosses this boundary.
        raise OcrEngineUnavailableError(
            "binary exited non-zero", reason_code=reason_code, status=completed.returncode
        )
    return completed


# --------------------------------------------------------------------------------- recogniser


class TesseractRunner:
    """The duck-typed runner `LiteParseOcriaEngine` expects: `recognise(local_path=, languages=)`
    returning block-like objects that each carry a `.confidence`.

    It drives one recogniser process per page in TSV mode and rebuilds paragraphs from the
    block/paragraph columns the binary itself reports. Reading order is the binary's own, kept
    verbatim: for Modern Standard Arabic that order is already logical, and re-sorting it here
    would corrupt the page beyond repair.
    """

    def __init__(
        self,
        *,
        binary: str,
        languages: Sequence[str],
        available: frozenset[str],
        timeout_seconds: float = DEFAULT_PAGE_TIMEOUT_SECONDS,
        tessdata_prefix: str | None = None,
    ) -> None:
        if not languages:
            raise OcrEngineUnavailableError("no OCR language is configured", env_var=LANGUAGES_ENV)
        missing = sorted(set(languages) - available)
        if missing:
            # Fail at startup, not on page 180 of a tenant's document.
            raise OcrEngineUnavailableError(
                "the image has no model for a configured OCR language",
                env_var=LANGUAGES_ENV,
                languages=missing,
            )
        self.binary = binary
        self.languages = tuple(languages)
        self.available = available
        self.timeout_seconds = timeout_seconds
        self.tessdata_prefix = tessdata_prefix
        self.runner_id = RUNNER_ID

    @classmethod
    def detect(cls, env: Mapping[str, str] | None = None) -> Self | None:
        """Build a runner, or return None when the recogniser is absent from this image.

        None is the honest answer, and the composition root treats it as a missing adapter. It
        never becomes a runner that returns empty pages.
        """
        environ = os.environ if env is None else env
        # The configuration is parsed before the binary is probed: a typo in OCR_LANGUAGES is an
        # operator error worth naming precisely, and it must not be masked by "no binary" on a
        # host that happens to lack one.
        languages = _language_list(environ.get(LANGUAGES_ENV, ""), DEFAULT_LANGUAGES)
        timeout_seconds = page_timeout(environ)
        binary = _which(environ.get(OCR_BINARY_ENV, "").strip() or DEFAULT_OCR_BINARY)
        if binary is None:
            return None
        available = cls._installed_languages(binary)
        if not available:
            return None
        # A present binary whose models do not cover the configured languages is still "no OCR
        # for this corpus": the constructor raises and the caller reports the gap. It must never
        # fall back to another language.
        return cls(
            binary=binary,
            languages=languages,
            available=available,
            timeout_seconds=timeout_seconds,
            tessdata_prefix=environ.get(TESSDATA_ENV, "").strip() or None,
        )

    @staticmethod
    def _installed_languages(binary: str) -> frozenset[str]:
        """ISO 639-1 codes this installation can actually recognise."""
        try:
            completed = _run(
                [binary, "--list-langs"], timeout_seconds=30.0, reason_code="ocr_probe_failed"
            )
        except OcrEngineUnavailableError:
            return frozenset()
        installed = {
            line.strip()
            for line in completed.stdout.decode("utf-8", "replace").splitlines()
            if line.strip() and not line.strip().endswith(":")
        }
        return frozenset(iso for iso, tess in ISO639_1_TO_TESSERACT.items() if tess in installed)

    def describe(self) -> dict[str, object]:
        """Identifier-only description, safe to log and to record in the extraction report."""
        return {
            "engine_id": self.runner_id,
            "languages": list(self.languages),
            "duration_seconds": self.timeout_seconds,
        }

    def resolve_languages(self, languages: Sequence[str]) -> tuple[str, ...]:
        """Narrow the operator's set to the job's hints, or refuse.

        **A named language is never substituted.** If the job names languages and this image can
        serve none of them, the page fails with `ocr_language_unavailable` rather than being
        recognised with some other model.

        That is the same rule as the antivirus `None`, for the same reason. Falling back looks
        harmless only if you assume the wrong model scores badly enough for `review.py` to catch
        it. For Modern Standard Arabic read with a Latin model, it would. For **French read with
        an English model, it would not**: the two share a script, so the output comes back
        fluent and high-confidence with every accent mangled, sails past the confidence floor,
        and enters the Document IR as certain text. Presenting uncertain text as certain is the
        one failure this product cannot afford, so the page fails instead.

        A job naming no language is not asking for anything, and gets the operator's configured
        set — which `__init__` has already proved is installed.
        """
        if not languages:
            return self.languages
        hinted = tuple(tag for tag in languages if tag in self.available)
        if not hinted:
            raise OcrLanguageUnavailableError(
                "no recognition model for any language this job named",
                languages=sorted(set(languages)),
                engine_id=self.runner_id,
            )
        return hinted

    def recognise(
        self, *, local_path: str, languages: Sequence[str] = ()
    ) -> tuple[BlockDraft, ...]:
        """One page. Raises rather than returning no blocks for a page it could not read."""
        resolved = self.resolve_languages(tuple(languages))
        argv = [self.binary]
        if self.tessdata_prefix:
            argv += ["--tessdata-dir", self.tessdata_prefix]
        argv += [
            local_path,
            "stdout",
            "-l",
            "+".join(ISO639_1_TO_TESSERACT[tag] for tag in resolved),
            # psm 1: automatic segmentation with orientation and script detection. The corpus is
            # mixed French / Modern Standard Arabic, so the script is never assumed.
            "--psm",
            "1",
            "tsv",
        ]
        completed = _run(argv, timeout_seconds=self.timeout_seconds, reason_code="ocr_page_failed")
        report = completed.stdout.decode("utf-8", "replace")
        blocks = tuple(parse_tesseract_tsv(report, language=resolved[0]))
        if not blocks:
            # A page with no recognised word is a page the engine failed on, not a blank page.
            # The caller turns this into `failed`, so the page reaches review instead of
            # entering the IR as confident emptiness.
            raise OcrEngineUnavailableError(
                "recogniser returned no block for the page", reason_code="ocr_page_empty"
            )
        return blocks


def _language_list(raw: str, default: Sequence[str]) -> tuple[str, ...]:
    tags = tuple(
        tag for tag in (part.strip().lower() for part in raw.replace(",", " ").split()) if tag
    )
    chosen = tags or tuple(default)
    unknown = sorted(set(chosen) - set(ISO639_1_TO_TESSERACT))
    if unknown:
        raise OcrEngineUnavailableError(
            "OCR language tag is not one this worker maps",
            env_var=LANGUAGES_ENV,
            languages=unknown,
        )
    return chosen


def page_timeout(env: Mapping[str, str] | None = None) -> float:
    """Per-page wall-clock cap. The per-file cap is enforced separately by the pipeline."""
    environ = os.environ if env is None else env
    raw = environ.get(PAGE_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_PAGE_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        raise OcrEngineUnavailableError("not a number", env_var=PAGE_TIMEOUT_ENV) from None
    if value <= 0:
        raise OcrEngineUnavailableError("must be positive", env_var=PAGE_TIMEOUT_ENV)
    return value


def parse_tesseract_tsv(report: str, *, language: str | None = None) -> Iterator[BlockDraft]:
    """Rebuild paragraphs from a TSV report, in the order the binary emitted them.

    Words are grouped by the binary's own `(block_num, par_num)`, so the paragraph structure is
    the recogniser's and not this module's. Confidence is character-weighted, matching
    `ir.page_confidence`, so one confident stamp cannot outweigh a doubtful paragraph. The bbox
    is the union of the words' boxes in render pixels — the same units as the dimensions the
    renderer reported on the `PageImageRef`, so `review.py`'s out-of-page check compares like
    with like.
    """
    current: tuple[int, int] | None = None
    words: list[tuple[str, float]] = []
    box: list[float] | None = None

    def flush() -> Iterator[BlockDraft]:
        if not words:
            return
        text = " ".join(word for word, _ in words).strip()
        if not text:
            return
        total = sum(max(len(word), 1) for word, _ in words)
        confidence = sum(conf * max(len(word), 1) for word, conf in words) / total
        yield BlockDraft(
            kind=BlockKind.PARAGRAPH,
            text=text,
            confidence=min(max(confidence, 0.0), 1.0),
            bbox=(
                BBox(x0=box[0], y0=box[1], x1=box[2], y1=box[3])
                if box is not None and box[2] > box[0] and box[3] > box[1]
                else None
            ),
            language=language,
        )

    for line in report.splitlines():
        cells = line.split("\t")
        if len(cells) < _TSV_COLUMNS or cells[0] == "level":
            continue
        try:
            level = int(cells[0])
            block_num, par_num = int(cells[2]), int(cells[3])
            left, top, width, height = (float(cells[index]) for index in (6, 7, 8, 9))
            confidence = float(cells[10])
        except ValueError:
            continue
        if level != _TSV_LEVEL_WORD:
            continue
        word = cells[11]
        if confidence < 0 or not word.strip():
            continue
        key = (block_num, par_num)
        if key != current:
            yield from flush()
            current, words, box = key, [], None
        words.append((word, confidence / 100.0))
        corners = [left, top, left + width, top + height]
        box = (
            corners
            if box is None
            else [
                min(box[0], corners[0]),
                min(box[1], corners[1]),
                max(box[2], corners[2]),
                max(box[3], corners[3]),
            ]
        )
    yield from flush()


# ----------------------------------------------------------------------------------- renderer


def png_dimensions(path: Path) -> tuple[int | None, int | None]:
    """Width and height from the PNG IHDR header: 24 bytes read, no image library."""
    try:
        with path.open("rb") as handle:
            header = handle.read(24)
    except OSError:
        return (None, None)
    if len(header) < 24 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
        return (None, None)
    width, height = struct.unpack(">II", header[16:24])
    return (width or None, height or None)


class ScratchPageRenderer:
    """`PageRendererPort` over the page renderer binary, writing into one directory per job.

    **One page image exists at a time.** The previous render is deleted before the next starts,
    so a 300-page document occupies the source plus a single PNG instead of 300 of them — the
    scratch tmpfs is 448m and a 300-DPI A4 render is several megabytes.

    `close()` destroys the directory. That is this worker's temporary-file obligation (worker
    temporary files are destroyed at the end of a job), so the pipeline calls it in a `finally`,
    including on the failure paths.
    """

    def __init__(
        self,
        *,
        source: Path,
        scratch: Path,
        binary: str | None,
        dpi: int = DEFAULT_RENDER_DPI,
        timeout_seconds: float = DEFAULT_PAGE_TIMEOUT_SECONDS,
        backend: RenderBackend = RenderBackend.PDF_PAGE,
    ) -> None:
        self._source = source
        self._scratch = scratch
        self._binary = binary
        self._dpi = dpi
        self._timeout_seconds = timeout_seconds
        self._backend = backend
        self._previous: Path | None = None

    def render(self, page_number: int, *, dpi: int = DEFAULT_RENDER_DPI) -> PageImageRef:
        effective_dpi = self._dpi or dpi
        if self._backend is RenderBackend.IMAGE_FILE:
            # The upload is already one image: it is handed over as it lies in tmpfs. Nothing is
            # re-encoded, so nothing is lost before recognition.
            width, height = png_dimensions(self._source)
            return PageImageRef(
                page_number=page_number,
                local_path=str(self._source),
                backend=RenderBackend.IMAGE_FILE,
                dpi=effective_dpi,
                width_px=width,
                height_px=height,
            )
        if self._binary is None:
            raise OcrEngineUnavailableError(
                "no page renderer in this image", env_var=RENDER_BINARY_ENV
            )
        self._discard_previous()
        prefix = self._scratch / f"page-{page_number:04d}"
        _run(
            [
                self._binary,
                "-f",
                str(page_number),
                "-l",
                str(page_number),
                "-r",
                str(effective_dpi),
                "-png",
                "-singlefile",
                str(self._source),
                str(prefix),
            ],
            timeout_seconds=self._timeout_seconds,
            reason_code="page_render_failed",
        )
        rendered = prefix.with_suffix(".png")
        if not rendered.is_file():
            raise OcrEngineUnavailableError(
                "renderer produced no page image", reason_code="page_render_failed"
            )
        width, height = png_dimensions(rendered)
        if width and height and width * height > MAX_RENDER_PIXELS:
            rendered.unlink(missing_ok=True)
            raise OcrEngineUnavailableError(
                "rendered page exceeds the per-page pixel cap",
                reason_code="page_render_too_large",
                page=page_number,
            )
        self._previous = rendered
        return PageImageRef(
            page_number=page_number,
            local_path=str(rendered),
            backend=RenderBackend.PDF_PAGE,
            dpi=effective_dpi,
            width_px=width,
            height_px=height,
        )

    def _discard_previous(self) -> None:
        if self._previous is not None:
            self._previous.unlink(missing_ok=True)
            self._previous = None

    def close(self) -> None:
        """Destroy every temporary file for this job. Safe to call more than once."""
        self._discard_previous()
        shutil.rmtree(self._scratch, ignore_errors=True)


def renderer_factory(
    *,
    scratch_dir: Path,
    binary: str | None,
    dpi: int = DEFAULT_RENDER_DPI,
    timeout_seconds: float = DEFAULT_PAGE_TIMEOUT_SECONDS,
) -> Callable[[bytes, OcrJob], ScratchPageRenderer | None]:
    """Build the `PipelineDeps.renderer` factory.

    It receives bytes already in tmpfs and writes them to a private per-job directory, so it
    never reaches back to object storage or to the network. The pipeline closes the renderer in
    a `finally`, so the directory does not outlive the job even when the job fails.
    """

    def build(data: bytes, job: OcrJob) -> ScratchPageRenderer | None:
        from .validation import MediaType, sniff_media_type

        media_type = sniff_media_type(data)
        if media_type is None:
            return None
        try:
            scratch_dir.mkdir(parents=True, exist_ok=True)
            scratch = Path(tempfile.mkdtemp(prefix="ocr-", dir=str(scratch_dir)))
        except OSError:
            return None
        source = scratch / ("source.pdf" if media_type is MediaType.PDF else "source.img")
        try:
            source.write_bytes(data)
        except OSError:
            shutil.rmtree(scratch, ignore_errors=True)
            return None
        return ScratchPageRenderer(
            source=source,
            scratch=scratch,
            binary=binary,
            dpi=dpi,
            timeout_seconds=timeout_seconds,
            backend=(
                RenderBackend.PDF_PAGE if media_type is MediaType.PDF else RenderBackend.IMAGE_FILE
            ),
        )

    return build


def detect_render_binary(env: Mapping[str, str] | None = None) -> str | None:
    """Absolute path to the page renderer, or None when the image does not carry it."""
    environ = os.environ if env is None else env
    return _which(environ.get(RENDER_BINARY_ENV, "").strip() or DEFAULT_RENDER_BINARY)


def detect_onnx_ocr_runner(env: Mapping[str, str] | None = None) -> OnnxOcrRunner | None:
    """Detect and build ONNX OCRia-nano-1 runner, or None if not available."""
    return OnnxOcrRunner.detect(env)


def render_dpi(env: Mapping[str, str] | None = None) -> int:
    environ = os.environ if env is None else env
    raw = environ.get(RENDER_DPI_ENV, "").strip()
    if not raw:
        return DEFAULT_RENDER_DPI
    try:
        value = int(raw)
    except ValueError:
        raise OcrEngineUnavailableError("not an integer", env_var=RENDER_DPI_ENV) from None
    if not 72 <= value <= 600:
        # PageImageRef's own bounds: below 72 recognition collapses, above 600 a single page
        # fills the scratch tmpfs.
        raise OcrEngineUnavailableError("outside 72..600", env_var=RENDER_DPI_ENV)
    return value


__all__ = [
    "DEFAULT_LANGUAGES",
    "DEFAULT_OCR_BINARY",
    "DEFAULT_PAGE_TIMEOUT_SECONDS",
    "DEFAULT_RENDER_BINARY",
    "DEFAULT_RENDER_DPI",
    "ISO639_1_TO_TESSERACT",
    "LANGUAGES_ENV",
    "MAX_RENDER_PIXELS",
    "MODEL_DIR_ENV",
    "ENGINE_KIND_ENV",
    "OCR_BINARY_ENV",
    "PAGE_TIMEOUT_ENV",
    "RENDERER_ID",
    "RENDER_BINARY_ENV",
    "RENDER_DPI_ENV",
    "RUNNER_ID",
    "ScratchPageRenderer",
    "TesseractRunner",
    "OnnxOcrRunner",
    "detect_render_binary",
    "detect_onnx_ocr_runner",
    "page_timeout",
    "parse_tesseract_tsv",
    "png_dimensions",
    "render_dpi",
    "renderer_factory",
]
