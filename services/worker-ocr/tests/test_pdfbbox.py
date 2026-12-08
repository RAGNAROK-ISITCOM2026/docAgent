"""Native-layer block positions from `pdftotext -bbox-layout` (worker_ocr/pdfbbox.py).

Pinned: on a real PDF every positioned block has a box in [0, 1] with x1 > x0 and y1 > y0, at
the place the text was drawn; the text, its order and the block count are identical with or
without positions; and every failure (no binary, timeout, non-zero exit, unmatched paragraph)
leaves `bbox=None` and the text untouched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_pdftext import PAGE_HEIGHT, PAGE_WIDTH, _pdf_with_pages, _pdf_with_text

from worker_ocr import pdfbbox
from worker_ocr.pdfbbox import PageLayout, align, normalise, parse_layout, read_layout
from worker_ocr.pdftext import PypdfNativeSource

needs_poppler = pytest.mark.skipif(
    shutil.which("pdftotext") is None,
    reason="poppler-utils (pdftotext) is not installed on this host",
)

REPORT = """<doc>
  <page width="600.0" height="800.0">
    <flow><block><line>
      <word xMin="60.0" yMin="80.0" xMax="120.0" yMax="96.0">Invoice</word>
      <word xMin="124.0" yMin="80.0" xMax="160.0" yMax="96.0">total&amp;due</word>
    </line></block></flow>
    <flow><block><line>
      <word xMin="60.0" yMin="400.0" xMax="140.0" yMax="416.0">Payment</word>
      <word xMin="144.0" yMin="400.0" xMax="190.0" yMax="416.0">terms</word>
    </line></block></flow>
  </page>
  <page width="0" height="800.0"></page>
</doc>"""


def test_the_report_is_parsed_into_pages_and_normalised_words() -> None:
    pages = parse_layout(REPORT)
    assert set(pages) == {1}  # a zero-width page is not a page
    assert [word.token for word in pages[1].words] == ["invoice", "totaldue", "payment", "terms"]
    assert normalise("Écrit,") == "écrit"


def test_each_paragraph_gets_the_union_of_its_words_as_page_fractions() -> None:
    page = parse_layout(REPORT)[1]
    first, second = align(["Invoice total&due", "Payment terms"], page)
    assert first is not None and second is not None
    assert (first.x0, first.y0, first.x1, first.y1) == pytest.approx((0.1, 0.1, 160 / 600, 0.12))
    assert second.y0 == pytest.approx(0.5)


def test_an_unmatched_paragraph_gets_no_box_rather_than_a_wrong_one() -> None:
    page = parse_layout(REPORT)[1]
    assert align(["something else entirely here", "", "Payment terms"], page)[:2] == [None, None]
    assert align(["x"], None) == [None]
    assert align(["x"], PageLayout(width=1, height=1, words=())) == [None]


@needs_poppler
def test_a_real_pdf_gets_boxes_where_the_text_was_drawn() -> None:
    data = _pdf_with_pages(("Invoice total due",), ("Payment terms apply",))
    source = PypdfNativeSource.open(data, language="en")
    assert source is not None
    for page_number in (1, 2):
        page = source.page_text(page_number)
        assert page is not None and page.blocks
        for block in page.blocks:
            box = block.bbox
            assert box is not None
            assert 0 <= box.x0 < box.x1 <= 1 and 0 <= box.y0 < box.y1 <= 1
            # Drawn at x=72pt, y=760pt from the bottom: near the left, near the top.
            assert box.x0 == pytest.approx(72 / PAGE_WIDTH, abs=0.02)
            assert box.y0 == pytest.approx((PAGE_HEIGHT - 760 - 12) / PAGE_HEIGHT, abs=0.03)


@needs_poppler
def test_positions_never_change_the_text_or_its_order() -> None:
    data = _pdf_with_text("premier", "second", "", "troisieme ligne")
    with_boxes = PypdfNativeSource.open(data, language="fr")
    without = PypdfNativeSource.open(data, language="fr", layout_reader=lambda pdf: {})
    assert with_boxes is not None and without is not None
    boxed, plain = with_boxes.page_text(1), without.page_text(1)
    assert boxed is not None and plain is not None
    assert [b.text for b in boxed.blocks] == [b.text for b in plain.blocks]
    assert all(block.bbox is None for block in plain.blocks)


def _child(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


def test_output_over_the_cap_kills_the_child_and_drops_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pdfbbox, "MAX_REPORT_BYTES", 1000)
    started = time.monotonic()
    report = pdfbbox._run_layout(
        _child(
            "import sys,time; sys.stdout.buffer.write(b'x'*100000); sys.stdout.flush(); time.sleep(30)"
        ),
        timeout_seconds=20,
    )
    assert report is None
    assert time.monotonic() - started < 10  # killed at the cap, not after its sleep


def test_a_child_past_its_deadline_or_failing_gives_no_positions() -> None:
    started = time.monotonic()
    assert pdfbbox._run_layout(_child("import time; time.sleep(30)"), timeout_seconds=0.5) is None
    assert time.monotonic() - started < 10
    assert pdfbbox._run_layout(_child("import sys; sys.exit(3)"), timeout_seconds=5) is None
    assert (
        pdfbbox._run_layout(_child("print('<doc></doc>')"), timeout_seconds=5) == b"<doc></doc>\n"
    )


def test_a_child_that_closes_its_output_before_exiting_keeps_its_report() -> None:
    # 2026-12-08: on the VPS stdout reached EOF before poppler had exited, the child was killed
    # (returncode -9) and every document lost its positions. EOF first, exit 0.3 s later.
    code = (
        "import os, sys, time; sys.stdout.write('<doc></doc>'); sys.stdout.flush(); "
        "os.close(1); time.sleep(0.3); sys.exit(0)"
    )
    assert pdfbbox._run_layout(_child(code), timeout_seconds=5) == b"<doc></doc>"


@pytest.mark.skipif(os.name != "posix", reason="rlimits are POSIX-only")
def test_the_child_runs_under_address_space_and_cpu_limits() -> None:
    code = (
        "import resource;"
        "print(resource.getrlimit(resource.RLIMIT_AS)[0], resource.getrlimit(resource.RLIMIT_CPU)[0])"
    )
    out = subprocess.run(
        _child(code), capture_output=True, check=True, preexec_fn=pdfbbox.child_limits(7)
    ).stdout.split()
    assert [int(value) for value in out] == [pdfbbox.CHILD_ADDRESS_SPACE_BYTES, 7]


def test_poppler_is_asked_for_the_jobs_page_range_and_gets_a_budgeted_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], *, timeout_seconds: float) -> bytes:
        seen.update(argv=argv, timeout=timeout_seconds)
        return REPORT.encode()

    monkeypatch.setattr(pdfbbox, "_which", lambda binary: "/usr/bin/pdftotext")
    monkeypatch.setattr(pdfbbox, "_run_layout", run)
    pages = read_layout(b"%PDF-1.4", scratch_dir=tmp_path, max_pages=7, timeout_seconds=12)
    assert set(pages) == {1}
    argv = seen["argv"]
    assert argv[0:2] == ["/usr/bin/pdftotext", "-bbox-layout"]
    assert argv[argv.index("-f") + 1] == "1" and argv[argv.index("-l") + 1] == "7"
    assert seen["timeout"] == 12
    assert list(tmp_path.iterdir()) == []  # the private work directory is gone


def test_the_positions_deadline_is_a_share_of_the_jobs_duration_budget() -> None:
    from conftest import build_job
    from worker_ocr.pdftext import positions_timeout
    from worker_ocr.validation import ValidationLimits

    job = build_job()
    assert positions_timeout(job, ValidationLimits(max_duration_seconds=900)) == pytest.approx(30)
    assert positions_timeout(job, ValidationLimits(max_duration_seconds=50)) == pytest.approx(10)


def test_a_scratch_area_that_cannot_be_created_only_drops_positions(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_bytes(b"not a directory")
    assert read_layout(b"%PDF-1.4", scratch_dir=blocker / "scratch") == {}


def test_a_failed_cleanup_logs_a_code_and_never_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines: list[tuple[str, dict[str, Any]]] = []

    class Logger:
        def warn(self, event: str, **fields: Any) -> None:
            lines.append((event, fields))

    def broken(path: Any) -> None:
        raise OSError("busy")

    monkeypatch.setattr(pdfbbox, "_which", lambda binary: "/usr/bin/pdftotext")
    monkeypatch.setattr(pdfbbox, "_run_layout", lambda argv, timeout_seconds: None)
    monkeypatch.setattr(pdfbbox.shutil, "rmtree", broken)
    assert read_layout(b"%PDF-1.4", scratch_dir=tmp_path, logger=Logger()) == {}  # type: ignore[arg-type]
    assert lines == [("ocr.positions.cleanup_failed", {"reason_code": "scratch_cleanup_failed"})]
    assert str(tmp_path) not in repr(lines)


def test_alignment_work_is_capped_per_page() -> None:
    words = tuple(
        pdfbbox.LayoutWord(f"w{index}", 1.0, 1.0, 2.0, 2.0) for index in range(SEARCH_LIMIT)
    )
    page = PageLayout(width=10, height=10, words=words)
    # A word beyond the search window is not found, however long the page is.
    assert pdfbbox._start(words, f"w{pdfbbox.SEARCH_WINDOW + 10}", 0) is None
    paragraphs = ["w1"] * (pdfbbox.MAX_PARAGRAPHS_ALIGNED + 5)
    boxes = align(paragraphs, page)
    assert len(boxes) == len(paragraphs)
    assert all(box is None for box in boxes[pdfbbox.MAX_PARAGRAPHS_ALIGNED :])
    many = "".join(f'<word xMin="1" yMin="1" xMax="2" yMax="2">w{i}</word>' for i in range(30_000))
    parsed = parse_layout(f'<page width="10" height="10">{many}</page>')
    assert len(parsed[1].words) == pdfbbox.MAX_WORDS_PER_PAGE


SEARCH_LIMIT = 2 * 2_000 + 50


def test_any_layout_failure_keeps_the_text_and_drops_the_box() -> None:
    data = _pdf_with_text("still here")
    source = PypdfNativeSource.open(data, language="en", layout_reader=lambda pdf: {})
    assert source is not None
    page = source.page_text(1)
    assert page is not None and [b.text for b in page.blocks] == ["still here"]
    assert page.blocks[0].bbox is None
    assert read_layout(b"%PDF-1.4", binary="/nonexistent/pdftotext") == {}
