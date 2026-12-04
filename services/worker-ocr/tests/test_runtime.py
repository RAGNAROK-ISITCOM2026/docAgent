"""The composition root: refuse to start rather than silently process nothing.

`main()` used to return 78 on every path — honest, but useless. These tests pin the replacement
contract: a correctly configured worker gets real adapters, and every genuine absence is still a
refusal carrying a stable code and the NAMES of the absent variables.

`build_runtime` is driven down its refusal paths only. Its success path needs a live broker, a
live gateway and a live scanner by definition; the extraction stack it assembles is exercised
instead by `benchmark/runner.py`, which runs the real pipeline over real files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import FakeLogger
from worker_ocr.amqp import URL_ENV as BROKER_URL_ENV
from worker_ocr.antivirus import ENDPOINT_ENV as ANTIVIRUS_ENDPOINT_ENV
from worker_ocr.callback import BASE_URL_ENV as CALLBACK_BASE_URL_ENV
from worker_ocr.engine import LANGUAGES_ENV, OCR_BINARY_ENV, TesseractRunner
from worker_ocr.logs import ALLOWED_FIELDS
from worker_ocr.objectstore import (
    ACCESS_KEY_ENV,
    DOCUMENTS_BUCKET_ENV,
    ENDPOINT_ENV,
    QUARANTINE_BUCKET_ENV,
    SECRET_KEY_ENV,
)
from worker_ocr.ocr import MODEL_DIR_ENV, LiteParseOcriaEngine, OcrEngineDescriptor
from worker_ocr.runtime import (
    ENGINE_KIND_ENV,
    AdaptersUnavailableError,
    EngineKind,
    build_ocr_engine,
    build_runtime,
)
from worker_ocr.worker import WorkerConfig

_FULL_ENV = {
    ENDPOINT_ENV: "https://storage.internal",
    QUARANTINE_BUCKET_ENV: "docagent-quarantine",
    DOCUMENTS_BUCKET_ENV: "docagent-documents",
    ACCESS_KEY_ENV: "AKIAEXAMPLE",
    SECRET_KEY_ENV: "not-a-real-secret",
    BROKER_URL_ENV: "amqp://rabbit:5672/docagent",
    CALLBACK_BASE_URL_ENV: "http://api:8000",
    ANTIVIRUS_ENDPOINT_ENV: "unix:/nonexistent/clamd.sock",
}

_ALL_REQUIRED = {
    ENDPOINT_ENV,
    QUARANTINE_BUCKET_ENV,
    DOCUMENTS_BUCKET_ENV,
    ACCESS_KEY_ENV,
    SECRET_KEY_ENV,
    BROKER_URL_ENV,
    CALLBACK_BASE_URL_ENV,
    ANTIVIRUS_ENDPOINT_ENV,
}


def _config(tmp_path: Path) -> WorkerConfig:
    return WorkerConfig(heartbeat_path=tmp_path / "healthz", scratch_dir=tmp_path / "scratch")


def _without(name: str) -> dict[str, str]:
    env = dict(_FULL_ENV)
    del env[name]
    return env


# -------------------------------------------------------------------- the refusal contract


def test_an_empty_environment_refuses_with_the_stable_code(tmp_path: Path) -> None:
    """`runtime_adapters_unavailable` is what `main()` reports and an operator greps for."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env={}, logger=FakeLogger())
    assert caught.value.code == "runtime_adapters_unavailable"


def test_the_refusal_names_every_absent_variable(tmp_path: Path) -> None:
    """An operator needs to know which ones, and a variable's name is not a secret."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env={}, logger=FakeLogger())
    assert _ALL_REQUIRED <= set(caught.value.details["env_var"])


def test_the_refusal_reports_names_and_never_values(tmp_path: Path) -> None:
    """A misconfiguration report must not leak the configuration that *is* present."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env=_without(BROKER_URL_ENV), logger=FakeLogger())
    rendered = str(caught.value.details)
    for secret in (_FULL_ENV[SECRET_KEY_ENV], _FULL_ENV[ACCESS_KEY_ENV], _FULL_ENV[ENDPOINT_ENV]):
        assert secret not in rendered


def test_a_missing_scanner_is_itself_a_startup_refusal(tmp_path: Path) -> None:
    """No scanner, no processing: a worker with nothing behind the gate must not start."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env=_without(ANTIVIRUS_ENDPOINT_ENV), logger=FakeLogger())
    assert ANTIVIRUS_ENDPOINT_ENV in caught.value.details["env_var"]


def test_a_missing_callback_is_a_refusal_not_a_silent_skip(tmp_path: Path) -> None:
    """A worker that reports nothing leaves every document stuck in its previous state."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env=_without(CALLBACK_BASE_URL_ENV), logger=FakeLogger())
    assert CALLBACK_BASE_URL_ENV in caught.value.details["env_var"]


def test_a_missing_storage_grant_alone_is_enough_to_refuse(tmp_path: Path) -> None:
    """Partial credentials are the configuration most likely to look fine and not be."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env=_without(SECRET_KEY_ENV), logger=FakeLogger())
    assert caught.value.details["env_var"] == [SECRET_KEY_ENV]


def test_an_unreachable_scanner_is_refused_before_a_single_document(tmp_path: Path) -> None:
    """Configured is not the same as reachable, and the difference must not be discovered
    on a tenant's first upload."""
    env = dict(_FULL_ENV, **{ENGINE_KIND_ENV: EngineKind.NONE.value})
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env=env, logger=FakeLogger())
    assert caught.value.details["env_var"] == ANTIVIRUS_ENDPOINT_ENV


def test_every_refusal_field_is_loggable(tmp_path: Path) -> None:
    """`main()` logs these details verbatim, so each key must be on the logging allowlist."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_runtime(_config(tmp_path), env={}, logger=FakeLogger())
    assert set(caught.value.details) <= ALLOWED_FIELDS


# ----------------------------------------------------------------------- the engine choice


def test_the_default_engine_is_the_one_the_current_adr_decided() -> None:
    """This module never quietly substitutes another recogniser for the decided one.

    The assertion moved from OCRIA_NANO_1 to TESSERACT when ADR 0021 superseded 0003 - the
    property under test is unchanged and is the point of the test: an unset `OCR_ENGINE_KIND`
    resolves to the engine the repository has decided on, and a missing binary is reported
    against THAT engine's id rather than falling through to whatever happens to be installed.
    """
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_ocr_engine({OCR_BINARY_ENV: "/nonexistent/recogniser"})
    assert caught.value.details["engine_id"] == EngineKind.TESSERACT.value


def test_the_superseded_engine_is_still_selectable_by_name() -> None:
    """ADR 0021 is reversible: naming OCRia-nano-1 explicitly still resolves to it.

    0021's claim that it can be undone "with no change to pipeline.py, ir.py, review.py or any
    caller" is only true while the enum member and its branch survive. This fails the moment
    someone deletes them as dead code.
    """
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_ocr_engine(
            {
                ENGINE_KIND_ENV: EngineKind.OCRIA_NANO_1.value,
                OCR_BINARY_ENV: "/nonexistent/recogniser",
            }
        )
    assert caught.value.details["engine_id"] == EngineKind.OCRIA_NANO_1.value


def test_an_unknown_engine_kind_is_refused_by_name() -> None:
    """A typo must not fall through to a default that reads documents differently."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_ocr_engine({ENGINE_KIND_ENV: "whatever-is-installed"})
    assert caught.value.details["env_var"] == ENGINE_KIND_ENV


def test_an_absent_recogniser_binary_refuses_rather_than_yielding_no_engine() -> None:
    """A missing binary must not look like a recogniser that finds the pages hard."""
    with pytest.raises(AdaptersUnavailableError) as caught:
        build_ocr_engine(
            {ENGINE_KIND_ENV: EngineKind.TESSERACT.value, OCR_BINARY_ENV: "/nonexistent/bin"}
        )
    assert set(caught.value.details["env_var"]) == {OCR_BINARY_ENV, LANGUAGES_ENV}


def test_the_ocria_path_never_fetches_a_missing_artefact() -> None:
    """Weights are baked at build time; an absent artefact is fixed in the image, not downloaded."""
    env = {
        ENGINE_KIND_ENV: EngineKind.OCRIA_NANO_1.value,
        OCR_BINARY_ENV: "/nonexistent/bin",
        MODEL_DIR_ENV: "https://example.invalid/weights",
    }
    with pytest.raises(AdaptersUnavailableError):
        build_ocr_engine(env)


def test_switching_ocr_off_must_be_said_out_loud_and_is_logged() -> None:
    """A deployment with no recogniser is a declared choice, never an accident of packaging."""
    logger = FakeLogger()
    resolved = build_ocr_engine({ENGINE_KIND_ENV: EngineKind.NONE.value}, logger=logger)
    assert resolved.engine is None
    assert resolved.kind is EngineKind.NONE
    assert "ocr.engine_disabled" in logger.events()


def test_the_engine_disabled_warning_carries_only_allowlisted_fields() -> None:
    """Startup logs are held to the same hygiene as every other log line."""
    logger = FakeLogger()
    build_ocr_engine({ENGINE_KIND_ENV: EngineKind.NONE.value}, logger=logger)
    for record in logger.records:
        assert set(record.fields) <= ALLOWED_FIELDS


def test_a_declared_substitute_names_itself_rather_than_the_adr_engine() -> None:
    """The IR records the engine per page; an IR that misreports its engine is the worse bug."""
    runner = TesseractRunner(
        binary="/usr/bin/recogniser", languages=("fr",), available=frozenset({"fr"})
    )
    engine = LiteParseOcriaEngine(
        descriptor=OcrEngineDescriptor(
            engine_id=runner.runner_id,
            model_id=runner.runner_id,
            model_revision="+".join(runner.languages),
            parser_id="none",
        ),
        runner=runner,
    )
    assert engine.describe().engine_id == runner.runner_id
    assert engine.describe().model_id != EngineKind.OCRIA_NANO_1.value
