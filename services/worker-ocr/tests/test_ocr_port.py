"""The OCR adapter stays behind a port: no model, no network, no import cost."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from conftest import FRENCH_TEXT, FakeOcrEngine, build_block
from worker_ocr.errors import ModelRefNotLocalError, OcrEngineUnavailableError
from worker_ocr.ir import BlockDraft, TextSource
from worker_ocr.ocr import (
    MODEL_DIR_ENV,
    LiteParseOcriaEngine,
    OcrEnginePort,
    OcrPageResult,
    PageImageRef,
    failed_page_result,
    require_local_model_ref,
)


def test_the_module_imports_with_no_model_and_no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the OCR module must not open a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    import importlib

    import worker_ocr.ocr as module

    importlib.reload(module)
    assert module.DEFAULT_ENGINE_ID == "ocria-nano-1"


def test_a_fake_engine_satisfies_the_port() -> None:
    assert isinstance(FakeOcrEngine(), OcrEnginePort)


def test_no_configured_model_directory_fails_closed() -> None:
    with pytest.raises(ModelRefNotLocalError):
        require_local_model_ref("")


@pytest.mark.parametrize(
    "ref",
    [
        "https://models.example/ocria-nano-1",
        "hf:org/ocria-nano-1",
        "s3://bucket/ocria",
        "git@example:models/ocria",
        "/models/ocria?revision=main",
    ],
)
def test_a_remote_model_reference_is_refused(ref: str) -> None:
    with pytest.raises(ModelRefNotLocalError):
        require_local_model_ref(ref)


def test_a_relative_model_path_is_refused() -> None:
    with pytest.raises(ModelRefNotLocalError):
        require_local_model_ref("models/ocria")


def test_a_missing_local_model_directory_is_unavailable_not_downloaded(tmp_path: Path) -> None:
    with pytest.raises(OcrEngineUnavailableError):
        require_local_model_ref(str(tmp_path / "absent"))


def test_a_baked_model_directory_is_accepted(tmp_path: Path) -> None:
    assert require_local_model_ref(str(tmp_path)) == tmp_path


def test_from_environment_reads_the_baked_revision(tmp_path: Path) -> None:
    (tmp_path / "REVISION").write_text("2026-02-01-a1b2c3\n", encoding="utf-8")
    engine = LiteParseOcriaEngine.from_environment({MODEL_DIR_ENV: str(tmp_path)})
    descriptor = engine.describe()
    assert descriptor.model_revision == "2026-02-01-a1b2c3"
    assert descriptor.baked_at_build
    assert descriptor.local_path == str(tmp_path)


def test_from_environment_without_a_model_directory_fails_closed() -> None:
    with pytest.raises(ModelRefNotLocalError):
        LiteParseOcriaEngine.from_environment({})


def test_recognise_without_a_runtime_raises_instead_of_returning_empty_text(tmp_path: Path) -> None:
    engine = LiteParseOcriaEngine.from_environment({MODEL_DIR_ENV: str(tmp_path)})
    with pytest.raises(OcrEngineUnavailableError):
        engine.recognise(PageImageRef(page_number=1, local_path="/scratch/p1.png"))


def test_a_runtime_without_recognise_is_refused(tmp_path: Path) -> None:
    from worker_ocr.ocr import OcrEngineDescriptor

    engine = LiteParseOcriaEngine(
        descriptor=OcrEngineDescriptor(engine_id="e", model_id="m", model_revision="1"),
        runner=object(),
    )
    with pytest.raises(OcrEngineUnavailableError):
        engine.recognise(PageImageRef(page_number=1, local_path="/scratch/p1.png"))


def test_an_injected_runtime_is_driven_through_the_port() -> None:
    from worker_ocr.ocr import OcrEngineDescriptor

    class Runner:
        def recognise(self, *, local_path: str, languages: tuple[str, ...]) -> list[BlockDraft]:
            return [build_block(text=FRENCH_TEXT, confidence=0.91)]

    engine = LiteParseOcriaEngine(
        descriptor=OcrEngineDescriptor(
            engine_id="ocria-nano-1", model_id="ocria-nano-1", model_revision="1"
        ),
        runner=Runner(),
    )
    result = engine.recognise(
        PageImageRef(page_number=4, local_path="/scratch/p4.png"), languages=("fr",)
    )
    assert result.page_number == 4
    assert result.confidence == pytest.approx(0.91)
    assert result.blocks[0].text == FRENCH_TEXT


def test_a_failed_page_has_no_blocks_and_an_error_code() -> None:
    result = failed_page_result(3, engine_id="fake", error_code="ocr_page_failed")
    assert result.failed and result.blocks == () and result.confidence == 0.0
    draft = result.to_page_draft()
    assert draft.failed and draft.error_code == "ocr_page_failed"


def test_an_ocr_draft_is_marked_as_ocr_sourced_and_keeps_block_order() -> None:
    result = OcrPageResult(
        page_number=1,
        blocks=(build_block(text="الأول"), build_block(text="الثاني")),
        confidence=0.9,
        engine_id="fake",
    )
    draft = result.to_page_draft()
    assert draft.source is TextSource.OCR
    assert [block.text for block in draft.blocks] == ["الأول", "الثاني"]


def test_page_image_ref_log_fields_exclude_the_scratch_path() -> None:
    ref = PageImageRef(page_number=2, local_path="/scratch/doc-1/p2.png", dpi=200)
    assert ref.log_fields() == {"page": 2, "dpi": 200, "backend": "pdf_page"}


def test_render_dpi_is_bounded() -> None:
    with pytest.raises(ValueError):
        PageImageRef(page_number=1, local_path="/scratch/p.png", dpi=1200)
