"""Block positions for the native text layer, from poppler's `pdftotext -bbox-layout`.

The native path (`pdftext.py`) reads text with pypdf, which yields characters in flow order and no
coordinates. The document page draws extracted blocks over the original PDF, so each block needs a
box. This module adds one WITHOUT touching the text: pypdf's paragraphs stay exactly as they were
(same text, same order, same block ids), and each is aligned to the words poppler reports with
their positions. The box is the union of the matched words, as fractions of the page size poppler
reports (0 = left/top, 1 = right/bottom), which is what `document-ir.json#/$defs/bbox` requires.

**Fail open, for positions only.** A missing binary, a timeout, a non-zero exit, an oversized or
unparseable report, a page poppler did not describe, or a paragraph that cannot be matched well
enough leaves that block's `bbox` as None and changes nothing else. Positions are a display aid;
the text is the extraction, and losing the text — or failing the document — over a box would be
the wrong trade. A wrong box is worse than none, hence the match threshold.

Subprocess rules: argv list, never a shell; a scrubbed environment (this process holds broker,
storage and callback secrets); stdin closed; stderr discarded unread; output read in chunks and
the child KILLED once it passes `MAX_REPORT_BYTES` or the deadline; address-space and CPU rlimits
set in the child; only the first `max_pages` pages asked for; the deadline is a share of the job's
own duration budget, so positions can never spend more than the job may. The source is written to
a private temp directory under the scratch tmpfs and removed afterwards. Alignment work is capped
per page. Nothing here logs content or a path: a failed cleanup logs a code only.
"""

from __future__ import annotations

import html
import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final

from docagent_shared.ports import LoggerPort

from .ir import BBox

LAYOUT_BINARY: Final = "pdftotext"
LAYOUT_TIMEOUT_SECONDS: Final = 30.0
# A report larger than this is not a text layer, it is a decompression bomb dressed as one. The
# child is killed the moment its output passes it: nothing past the cap is ever held in memory.
MAX_REPORT_BYTES: Final = 32 * 1024 * 1024
_CHUNK: Final = 64 * 1024
# The child's own ceilings (POSIX only), on top of the wall-clock deadline: address space and
# CPU seconds. poppler on a hostile PDF must fail inside its box, not take the worker with it.
CHILD_ADDRESS_SPACE_BYTES: Final = 512 * 1024 * 1024
# Share of a page's words that must be found in poppler's report for its box to be kept.
MIN_MATCH_RATIO: Final = 0.6
# How far ahead the aligner looks to re-synchronise after a word the two extractors split
# differently (ligatures, hyphenation, a stray glyph).
_LOOKAHEAD: Final = 3
# Alignment work bounds: a crafted page with a million words or one enormous paragraph costs at
# most these many comparisons per page, after which the rest of the page simply has no boxes.
MAX_WORDS_PER_PAGE: Final = 20_000
MAX_PARAGRAPHS_ALIGNED: Final = 512
MAX_TOKENS_ALIGNED: Final = 500
SEARCH_WINDOW: Final = 2_000

_ENV: Final[Mapping[str, str]] = {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
_PAGE: Final = re.compile(
    r'<page\s+width="([0-9.]+)"\s+height="([0-9.]+)"\s*>(.*?)</page>', re.DOTALL
)
_WORD: Final = re.compile(
    r'<word\s+xMin="([0-9.]+)"\s+yMin="([0-9.]+)"\s+xMax="([0-9.]+)"\s+yMax="([0-9.]+)"\s*>'
    r"(.*?)</word>",
    re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class LayoutWord:
    token: str  # normalised for matching; document content, never logged
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True, slots=True)
class PageLayout:
    width: float
    height: float
    words: tuple[LayoutWord, ...]


def normalise(word: str) -> str:
    """Case-folded letters and digits only: what both extractors agree on for the same glyphs."""
    return "".join(char for char in word.casefold() if char.isalnum())


def parse_layout(report: str) -> dict[int, PageLayout]:
    """`-bbox-layout` XHTML -> {page_number: PageLayout}. Pages are numbered in report order."""
    pages: dict[int, PageLayout] = {}
    for number, match in enumerate(_PAGE.finditer(report), start=1):
        width, height = float(match.group(1)), float(match.group(2))
        if width <= 0 or height <= 0:
            continue
        words: list[LayoutWord] = []
        for found in _WORD.finditer(match.group(3)):
            if len(words) >= MAX_WORDS_PER_PAGE:
                break
            x0, y0, x1, y1, raw = found.groups()
            if token := normalise(html.unescape(raw)):
                words.append(LayoutWord(token, float(x0), float(y0), float(x1), float(y1)))
        pages[number] = PageLayout(width=width, height=height, words=tuple(words))
    return pages


def _which(binary: str) -> str | None:
    candidate = Path(binary)
    if candidate.is_absolute():
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    return shutil.which(binary)


def child_limits(cpu_seconds: int) -> Callable[[], None] | None:
    """`preexec_fn` capping the child's address space and CPU time; None off POSIX."""
    if os.name != "posix":  # pragma: no cover - the image is Linux; Windows has no rlimits
        return None
    import resource

    def apply() -> None:  # runs in the child, between fork and exec
        resource.setrlimit(
            resource.RLIMIT_AS, (CHILD_ADDRESS_SPACE_BYTES, CHILD_ADDRESS_SPACE_BYTES)
        )
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))

    return apply


def collect(stream: IO[bytes], *, deadline: float, cap: int) -> bytes | None:
    """Read a pipe in chunks until EOF. None past the deadline or past `cap` bytes."""
    chunks: list[bytes] = []
    total = 0
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not selector.select(timeout=remaining):
                continue
            chunk = os.read(stream.fileno(), _CHUNK)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > cap:
                return None
            chunks.append(chunk)


def _run_layout(argv: list[str], *, timeout_seconds: float) -> bytes | None:
    """Spawn poppler, collect its report under the cap and deadline, kill it on any overrun."""
    process = subprocess.Popen(  # argv list, never a shell; every element is ours.
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,  # it quotes the scratch path and file structure: never read
        env=dict(_ENV),
        preexec_fn=child_limits(int(timeout_seconds) + 1),  # noqa: PLW1509 - single-threaded
        # consumer (OCR concurrency 1); the limits must be set in the child before exec.
    )
    deadline = time.monotonic() + timeout_seconds
    try:
        assert process.stdout is not None
        report = collect(process.stdout, deadline=deadline, cap=MAX_REPORT_BYTES)
        if report is not None:
            # EOF on stdout comes BEFORE the process has exited. Killing it here (as the finally
            # does for a still-running child) turned every successful run on the VPS's slow CPU
            # share into returncode -9, so no document ever got positions (2026-12-08). A child
            # that finished writing is given the rest of its deadline to exit on its own.
            try:
                process.wait(timeout=max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                report = None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
    return report if report is not None and process.returncode == 0 else None


def read_layout(
    data: bytes,
    *,
    scratch_dir: Path | None = None,
    binary: str = LAYOUT_BINARY,
    timeout_seconds: float = LAYOUT_TIMEOUT_SECONDS,
    max_pages: int | None = None,
    logger: LoggerPort | None = None,
) -> dict[int, PageLayout]:
    """Run poppler once for the document's first `max_pages` pages. Any failure is `{}`.

    `{}` means "no positions"; the text layer is unaffected (fail open for positions only). The
    work directory is created inside the try, so a full or missing scratch area only drops
    positions too.
    """
    executable = _which(binary)
    if executable is None or timeout_seconds <= 0:
        return {}
    workdir: Path | None = None
    try:
        if scratch_dir is not None:
            scratch_dir.mkdir(parents=True, exist_ok=True)
        workdir = Path(
            tempfile.mkdtemp(prefix="bbox-", dir=None if scratch_dir is None else str(scratch_dir))
        )
        source = workdir / "source.pdf"
        source.write_bytes(data)
        argv = [executable, "-bbox-layout", "-enc", "UTF-8", "-q", "-f", "1"]
        if max_pages is not None:
            argv += ["-l", str(max_pages)]
        report = _run_layout([*argv, str(source), "-"], timeout_seconds=timeout_seconds)
    except (OSError, subprocess.SubprocessError):
        return {}
    finally:
        if workdir is not None:
            _remove(workdir, logger)
    if report is None:
        return {}
    return parse_layout(report.decode("utf-8", errors="replace"))


def _remove(workdir: Path, logger: LoggerPort | None) -> None:
    try:
        shutil.rmtree(workdir)
    except OSError:
        # A code only, never the path: it names the scratch area and the job's temp directory.
        if logger is not None:
            logger.warn("ocr.positions.cleanup_failed", reason_code="scratch_cleanup_failed")


def _box(words: Sequence[LayoutWord], page: PageLayout) -> BBox | None:
    x0 = max(0.0, min(word.x0 for word in words) / page.width)
    y0 = max(0.0, min(word.y0 for word in words) / page.height)
    x1 = min(1.0, max(word.x1 for word in words) / page.width)
    y1 = min(1.0, max(word.y1 for word in words) / page.height)
    if x1 <= x0 or y1 <= y0:
        return None
    return BBox(x0=x0, y0=y0, x1=x1, y1=y1)


def _start(words: Sequence[LayoutWord], token: str, cursor: int) -> int | None:
    """First occurrence in a window after the cursor, else in a window before it (the two
    extractors' orders can differ). Bounded: a crafted page cannot make this scan everything."""
    ahead = range(cursor, min(len(words), cursor + SEARCH_WINDOW))
    behind = range(max(0, cursor - SEARCH_WINDOW), min(cursor, len(words)))
    for scope in (ahead, behind):
        for index in scope:
            if words[index].token == token:
                return index
    return None


def _match(
    tokens: Sequence[str], words: Sequence[LayoutWord], start: int
) -> tuple[list[LayoutWord], int]:
    """Greedy alignment from `start`, re-synchronising within a small lookahead on either side."""
    matched: list[LayoutWord] = []
    i, k = 0, start
    while i < len(tokens) and k < len(words):
        if words[k].token == tokens[i]:
            matched.append(words[k])
            i, k = i + 1, k + 1
        elif any(
            words[k + d].token == tokens[i] for d in range(1, _LOOKAHEAD + 1) if k + d < len(words)
        ):
            k += 1
        else:
            i += 1
    return matched, k


def align(paragraphs: Sequence[str], page: PageLayout | None) -> list[BBox | None]:
    """One box (or None) per paragraph, in the paragraphs' own order. The text is not touched."""
    if page is None or not page.words:
        return [None] * len(paragraphs)
    boxes: list[BBox | None] = []
    cursor = 0
    for number, paragraph in enumerate(paragraphs):
        if number >= MAX_PARAGRAPHS_ALIGNED:
            boxes.append(None)
            continue
        tokens = [token for word in paragraph.split() if (token := normalise(word))]
        tokens = tokens[:MAX_TOKENS_ALIGNED]
        start = _start(page.words, tokens[0], cursor) if tokens else None
        if start is None:
            boxes.append(None)
            continue
        matched, end = _match(tokens, page.words, start)
        if len(matched) / len(tokens) < MIN_MATCH_RATIO:
            boxes.append(None)
            continue
        boxes.append(_box(matched, page))
        cursor = end
    return boxes


__all__ = [
    "CHILD_ADDRESS_SPACE_BYTES",
    "LAYOUT_BINARY",
    "LAYOUT_TIMEOUT_SECONDS",
    "MAX_PARAGRAPHS_ALIGNED",
    "MAX_REPORT_BYTES",
    "MAX_TOKENS_ALIGNED",
    "MAX_WORDS_PER_PAGE",
    "MIN_MATCH_RATIO",
    "SEARCH_WINDOW",
    "LayoutWord",
    "PageLayout",
    "align",
    "child_limits",
    "collect",
    "normalise",
    "parse_layout",
    "read_layout",
]
