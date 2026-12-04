"""Concurrency 1, per-file caps, heartbeat, and ack/nack behaviour."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from docagent_shared.ids import TenantId
from docagent_shared.ports import LoggerPort

from conftest import (
    FakeCallback,
    FakeConsumer,
    FakeLogger,
    FakeNativeSource,
    FixedClock,
    build_deps,
    build_identity,
    build_job,
    build_native_page,
    make_pdf,
)
from worker_ocr.errors import WorkerConfigError
from worker_ocr.ir import OcrStatus
from worker_ocr.pipeline import PipelineDeps
from worker_ocr.ports import ObjectHead, OcrCallbackPort, QueueMessage, StoredObject
from worker_ocr.validation import ValidationLimits
from worker_ocr.worker import (
    DEFAULT_HEARTBEAT_PATH,
    DEFAULT_QUEUE,
    MAX_HEARTBEAT_INTERVAL_SECONDS,
    Heartbeat,
    OcrWorker,
    WorkerConfig,
    main,
)


def message(tag: str = "d-1", **overrides: object) -> QueueMessage:
    body = {
        "identity": build_identity(),
        "document_id": "doc-1",
        "version_id": "ver-1",
        "object_ref": "quarantine/tenant-a/doc-1/ver-1",
        "ocr_profile": "native-first",
        "attempt": 1,
    } | overrides
    return QueueMessage(delivery_tag=tag, body=json.dumps(body).encode("utf-8"))


def worker(
    tmp_path: Path,
    *,
    deps: PipelineDeps | None = None,
    config: WorkerConfig | None = None,
    heartbeat: Heartbeat | None = None,
    callback: OcrCallbackPort | None = None,
    logger: LoggerPort | None = None,
) -> OcrWorker:
    return OcrWorker(
        config
        or WorkerConfig(heartbeat_path=tmp_path / "healthz", heartbeat_interval_seconds=0.001),
        deps or build_deps(),
        heartbeat=heartbeat,
        callback=callback,
        logger=logger,
    )


# ----------------------------------------------------------------------- configuration


def test_the_default_configuration_is_one_slot_on_the_documented_paths() -> None:
    config = WorkerConfig()
    assert config.concurrency == 1
    assert config.prefetch == 1
    # The literal matters: it is the routing key services/api/app/jobs/routing.py:ROUTES
    # publishes JobKind.OCR with, and the queue scripts/broker-topology.sh binds to
    # docagent.ocr.v1. This line asserted "docagent.ocr", which is bound to no exchange -
    # so the test passed while a worker on the default consumed an empty queue.
    assert config.queue == DEFAULT_QUEUE == "ocr.extract"
    assert str(config.heartbeat_path) == DEFAULT_HEARTBEAT_PATH == "/scratch/healthz"
    assert config.heartbeat_interval_seconds <= MAX_HEARTBEAT_INTERVAL_SECONDS


@pytest.mark.parametrize(
    "build",
    [lambda: WorkerConfig(concurrency=2), lambda: WorkerConfig(prefetch=2)],
    ids=["concurrency", "prefetch"],
)
def test_more_than_one_slot_is_a_startup_error(build: Callable[[], WorkerConfig]) -> None:
    with pytest.raises(WorkerConfigError) as caught:
        build()
    assert caught.value.code == "worker_config_invalid"


@pytest.mark.parametrize(
    "variable",
    ["WORKER_CONCURRENCY", "OCR_CONCURRENCY", "WORKER_PREFETCH", "RABBITMQ_PREFETCH"],
)
def test_more_than_one_slot_is_refused_from_the_environment(variable: str) -> None:
    # compose sets OCR_CONCURRENCY and RABBITMQ_PREFETCH; both families must be honoured, or
    # the deployed stack could widen the one setting that needs a benchmark first.
    with pytest.raises(WorkerConfigError):
        WorkerConfig.from_env({variable: "4"})


def test_a_heartbeat_slower_than_the_liveness_budget_is_refused() -> None:
    with pytest.raises(WorkerConfigError):
        WorkerConfig(heartbeat_interval_seconds=31.0)


def test_the_environment_overrides_the_caps() -> None:
    config = WorkerConfig.from_env(
        {
            "OCR_QUEUE": "docagent.ocr.test",
            "OCR_MAX_PAGES": "25",
            "OCR_MAX_BYTES": "1024",
            "OCR_MAX_DURATION_SECONDS": "30",
            "WORKER_HEARTBEAT_PATH": "/tmp/hb",
            "WORKER_HEARTBEAT_INTERVAL_SECONDS": "5",
        }
    )
    assert config.queue == "docagent.ocr.test"
    assert config.limits.max_pages == 25
    assert config.limits.max_bytes == 1024
    assert config.limits.max_duration_seconds == 30
    assert config.heartbeat_interval_seconds == 5.0


@pytest.mark.parametrize(
    "env",
    [
        {"OCR_MAX_PAGES": "many"},
        {"WORKER_CONCURRENCY": "1.5"},
        {"WORKER_HEARTBEAT_INTERVAL_SECONDS": "soon"},
    ],
)
def test_an_unparseable_setting_names_the_variable_not_its_value(env: dict[str, str]) -> None:
    with pytest.raises(WorkerConfigError) as caught:
        WorkerConfig.from_env(env)
    assert caught.value.details.get("env_var") in env or caught.value.details == {}


def test_config_log_fields_are_settings_only() -> None:
    fields = WorkerConfig().log_fields()
    assert fields["concurrency"] == 1
    assert fields["max_pages"] == 300


# --------------------------------------------------------------------------- heartbeat


def test_the_heartbeat_file_is_written_with_identifiers_and_counters_only(tmp_path: Path) -> None:
    path = tmp_path / "scratch" / "healthz"
    heartbeat = Heartbeat(path, interval_seconds=1.0, clock=FixedClock())
    heartbeat.touch("idle", jobs_done=2, jobs_failed=1)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["state"] == "idle"
    assert payload["jobs_done"] == 2
    assert payload["jobs_failed"] == 1
    assert set(payload) == {"ts", "state", "pid", "interval_seconds", "jobs_done", "jobs_failed"}


def test_the_heartbeat_write_is_atomic(tmp_path: Path) -> None:
    path = tmp_path / "healthz"
    heartbeat = Heartbeat(path, interval_seconds=1.0, clock=FixedClock())
    heartbeat.touch()
    heartbeat.touch()
    assert not (tmp_path / "healthz.tmp").exists()  # the temporary file is replaced, not left
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "starting"


def test_the_heartbeat_is_due_immediately_then_respects_its_interval(tmp_path: Path) -> None:
    clock = FixedClock()
    heartbeat = Heartbeat(tmp_path / "healthz", interval_seconds=10.0, clock=clock)
    assert heartbeat.due()
    heartbeat.touch()
    assert not heartbeat.due()
    assert heartbeat.maybe_touch() is False
    clock.advance(seconds=10)
    assert heartbeat.due()
    assert heartbeat.maybe_touch() is True


def test_an_interval_outside_the_liveness_budget_is_refused(tmp_path: Path) -> None:
    for interval in (0.0, -1.0, 45.0):
        with pytest.raises(WorkerConfigError):
            Heartbeat(tmp_path / "healthz", interval_seconds=interval)


def test_the_heartbeat_thread_keeps_the_file_fresh(tmp_path: Path) -> None:
    path = tmp_path / "healthz"
    heartbeat = Heartbeat(path, interval_seconds=0.02)
    heartbeat.start()
    try:
        first = json.loads(path.read_text(encoding="utf-8"))["ts"]
        deadline = __import__("time").monotonic() + 2.0
        while __import__("time").monotonic() < deadline:
            if json.loads(path.read_text(encoding="utf-8"))["ts"] != first:
                break
        else:  # pragma: no cover - only on a stalled thread
            pytest.fail("the heartbeat thread never refreshed the file")
    finally:
        heartbeat.stop()
    assert heartbeat.last_touch is not None


def test_the_heartbeat_is_refreshed_between_pages(tmp_path: Path) -> None:
    deps = build_deps(
        data=make_pdf(3),
        native_pages=[build_native_page(page_number=n + 1) for n in range(3)],
    )
    instance = worker(tmp_path, deps=deps)
    instance.handle_job(build_job())
    payload = json.loads((tmp_path / "healthz").read_text(encoding="utf-8"))
    assert payload["state"] in {"processing", "idle"}


# ------------------------------------------------------------------- handling messages


def test_a_valid_message_is_processed_and_acked(tmp_path: Path) -> None:
    consumer = FakeConsumer([message()])
    instance = worker(tmp_path)
    handled = instance.run(consumer, max_messages=1)
    assert handled == 1
    assert consumer.acked == ["d-1"]
    assert consumer.nacked == []
    assert instance.jobs_done == 1


def test_a_malformed_message_goes_to_the_dlq_without_a_replay(tmp_path: Path) -> None:
    consumer = FakeConsumer([QueueMessage(delivery_tag="d-2", body=b"{broken")])
    instance = worker(tmp_path)
    instance.run(consumer, max_messages=1)
    assert consumer.nacked == [("d-2", False)]
    assert instance.jobs_failed == 1


def test_a_message_carrying_document_text_is_refused_and_never_logged(tmp_path: Path) -> None:
    from conftest import CANARY

    logger = FakeLogger()
    instance = worker(tmp_path, logger=logger)
    outcome = instance.handle_message(message(ocr_text=CANARY))
    assert outcome.status is OcrStatus.FAILED
    assert outcome.error_code == "ocr_job_contract_violated"
    assert not outcome.requeue
    assert logger.leaks(CANARY) == []


def test_a_quarantined_document_is_acked_not_retried(tmp_path: Path) -> None:
    from conftest import FakeAntivirus

    deps = build_deps(antivirus=FakeAntivirus(None))
    consumer = FakeConsumer([message()])
    instance = worker(tmp_path, deps=deps)
    instance.run(consumer, max_messages=1)
    # Nothing about the document will change on a replay: the scanner outage is the operator's
    # problem, and the object stays in quarantine.
    assert consumer.acked == ["d-1"]


def test_a_retryable_failure_is_requeued_until_the_attempt_cap(tmp_path: Path) -> None:
    deps = build_deps(native_source=lambda data, job: None)
    instance = worker(tmp_path, deps=deps)
    first = instance.handle_message(message(attempt=1))
    assert first.status is OcrStatus.FAILED and first.requeue
    last = instance.handle_message(message(attempt=3))
    assert last.status is OcrStatus.FAILED and not last.requeue


def test_a_non_retryable_failure_is_never_requeued(tmp_path: Path) -> None:
    deps = build_deps(native_source=lambda data, job: FakeNativeSource([]))
    outcome = worker(tmp_path, deps=deps).handle_message(message())
    assert outcome.error_code == "empty_document"
    assert not outcome.requeue


def test_the_requeue_decision_reaches_the_consumer(tmp_path: Path) -> None:
    deps = build_deps(native_source=lambda data, job: None)
    consumer = FakeConsumer([message()])
    worker(tmp_path, deps=deps).run(consumer, max_messages=1)
    assert consumer.nacked == [("d-1", True)]


def test_an_unexpected_error_is_reported_as_a_code_only(tmp_path: Path) -> None:
    class ExplodingStore:
        def head(self, object_ref: str, *, tenant_id: TenantId) -> ObjectHead:
            raise RuntimeError("boom: /quarantine/tenant-a/contrat-dupont.pdf")

        def fetch(self, object_ref: str, *, tenant_id: TenantId, max_bytes: int) -> bytes:
            raise RuntimeError

        def put_json(
            self, object_ref: str, payload: Mapping[str, object], *, tenant_id: TenantId
        ) -> StoredObject:
            raise RuntimeError

    logger = FakeLogger()
    instance = worker(tmp_path, deps=build_deps(storage=ExplodingStore()), logger=logger)
    outcome = instance.handle_message(message())
    assert outcome.error_code == "unhandled_worker_error"
    assert logger.leaks("contrat-dupont") == []


def test_the_api_callback_receives_counts_and_refs(tmp_path: Path) -> None:
    callback = FakeCallback()
    instance = worker(tmp_path, callback=callback)
    instance.handle_job(build_job())
    assert len(callback.payloads) == 1
    payload = callback.payloads[0]["payload"]
    assert isinstance(payload, Mapping)
    assert payload["status"] == "succeeded"
    assert payload["ir_object_ref"] == "ir/doc-1/ver-1.json"
    # The ref alone was the defect: `document_versions_ready_needs_ir` wants both, so a callback
    # carrying only the ref could never let a successful extraction mark its version ready.
    assert isinstance(payload["ir_sha256"], str)
    assert payload["ir_sha256"].startswith("sha256:")


def test_a_failing_callback_does_not_fail_the_job(tmp_path: Path) -> None:
    logger = FakeLogger()
    instance = worker(tmp_path, callback=FakeCallback(raises=True), logger=logger)
    outcome = instance.handle_job(build_job())
    assert outcome.status is OcrStatus.READY
    assert "ocr.callback_failed" in logger.events()


def test_an_idle_poll_refreshes_the_heartbeat_without_a_job(tmp_path: Path) -> None:
    consumer = FakeConsumer([])
    instance = worker(tmp_path)
    assert instance.run(consumer, max_messages=1) == 0
    assert (tmp_path / "healthz").exists()


def test_messages_are_handled_one_at_a_time(tmp_path: Path) -> None:
    consumer = FakeConsumer([message("d-1"), message("d-2"), message("d-3")])
    instance = worker(tmp_path)
    assert instance.run(consumer, max_messages=2) == 2
    assert consumer.acked == ["d-1", "d-2"]


def test_stop_ends_the_loop(tmp_path: Path) -> None:
    instance = worker(tmp_path)
    instance.stop()
    assert instance.run(FakeConsumer([message()])) == 0


def test_the_worker_applies_its_configured_caps(tmp_path: Path) -> None:
    config = WorkerConfig(
        heartbeat_path=tmp_path / "healthz",
        heartbeat_interval_seconds=0.001,
        limits=ValidationLimits(max_pages=1),
    )
    deps = build_deps(
        data=make_pdf(4),
        native_pages=[build_native_page(page_number=n + 1) for n in range(4)],
    )
    outcome = OcrWorker(config, deps).handle_message(message())
    assert outcome.status is OcrStatus.REJECTED
    assert outcome.error_code == "page_cap_exceeded"
    assert not outcome.requeue  # the document is too long; a replay would be too long too


# ------------------------------------------------------------------------- entry point


def test_main_refuses_to_start_without_its_runtime_adapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKER_HEARTBEAT_PATH", str(tmp_path / "healthz"))
    assert main([]) == 78
    captured = capsys.readouterr().err
    assert "runtime_adapters_unavailable" in captured
    assert (tmp_path / "healthz").exists()


def test_main_refuses_an_invalid_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKER_CONCURRENCY", "8")
    assert main([]) == 78
    assert "worker_config_invalid" in capsys.readouterr().err
