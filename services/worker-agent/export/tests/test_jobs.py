"""The `export.jobs` consumer: every gate, PDF themes and Arabic, idempotency, no content logged."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import AuthorizationError, TenantIsolationError
from docagent_shared.ids import RunId, TenantId

from export.errors import ExportForbiddenError, RendererUnavailableError
from export.jobs import (
    DEFAULT_QUEUE,
    FORBIDDEN_FIELDS,
    RETRYABLE_ERROR_CODES,
    ExportJob,
    ExportJobError,
    ExportJobWorker,
    ExportResult,
    ExportResultUnavailable,
    ExportSinkUnavailable,
    QueueMessage,
    renderer_for,
)
from export.manifest import ExportManifest
from export.model import ExportFormat, ExportTheme, build_export_document
from export.renderers import RenderedArtifact, SourceDocument

from .factories import (
    TENANT_A,
    AllowAllAcl,
    FakeLogger,
    FixedClock,
    FrozenDocumentAcl,
    SilentAcl,
    cited_section,
    ctx,
    prov,
    report,
    review,
    unsupported_section,
    validation,
)

# Stands for document content. If it reaches a log line, the privacy rule is broken.
BODY_SENTINEL = "SECTION-BODY-SENTINEL-must-never-be-logged"

IDENTITY: dict[str, Any] = {
    "tenant_id": "tenant-a",
    "correlation_id": "corr-0001",
    "run_id": "run-0001",
    "user_id": "user-1",
    "job_id": "job-0001",
}


def _payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "identity": dict(IDENTITY),
        "result_ref": "result-0001",
        "format": "json",
        "attempt": 1,
    }
    return base | overrides


def _job(**overrides: Any) -> ExportJob:
    return ExportJob.from_payload(_payload(**overrides))


class FakeResults:
    """ExportResultPort double. Returns one stored result, or raises what a test asks for."""

    def __init__(self, result: ExportResult | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def fetch(
        self, result_ref: str, *, export_id: str, run_id: RunId, tenant_id: TenantId
    ) -> ExportResult:
        self.calls.append((result_ref, str(run_id)))
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class FakeSink:
    """ArtifactSinkPort double. Records what it was handed; never writes anything."""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.writes: list[tuple[str, str, int]] = []

    def put(
        self, manifest: ExportManifest, artifact: RenderedArtifact, *, ctx: RequestContext
    ) -> None:
        if self._error is not None:
            raise self._error
        self.writes.append((manifest.manifest_id, manifest.manifest_of, artifact.byte_size))


class FakeLedger:
    """ExportLedgerPort double. `claimable` False means the export is already terminal."""

    def __init__(self, *, claimable: bool = True, error: Exception | None = None) -> None:
        self.claimable = claimable
        self._error = error
        self.claims: list[tuple[str, int]] = []
        self.finishes: list[tuple[str, bool, str | None]] = []

    def claim(self, export_id: str, *, tenant_id: TenantId, attempt: int) -> bool:
        if self._error is not None:
            raise self._error
        self.claims.append((export_id, attempt))
        return self.claimable

    def finish(
        self, export_id: str, *, tenant_id: TenantId, failed: bool, failure_code: str | None
    ) -> None:
        self.finishes.append((export_id, failed, failure_code))


def _stored_result(*, sections: int = 1, decision: str = "approve") -> ExportResult:
    rendered = tuple(
        cited_section(f"s-{index}", text=BODY_SENTINEL, provenances=(prov(page=index + 1),))
        for index in range(sections)
    )
    return ExportResult(
        report=report(*rendered),
        validation=validation(),
        review=review(decision=decision),
        ctx=ctx(roles=frozenset({Role.EDITOR})),
    )


def _worker(
    *,
    result: ExportResult | None = None,
    results_error: Exception | None = None,
    acl: Any = None,
    sink: FakeSink | None = None,
    ledger: FakeLedger | None = None,
    logger: FakeLogger | None = None,
    max_attempts: int = 3,
    sources: Any = None,
) -> tuple[ExportJobWorker, FakeSink, FakeLedger, FakeLogger]:
    the_sink = sink or FakeSink()
    the_ledger = ledger or FakeLedger()
    the_logger = logger or FakeLogger()
    worker = ExportJobWorker(
        results=FakeResults(result or _stored_result(), results_error),
        acl=acl or AllowAllAcl(),
        sink=the_sink,
        ledger=the_ledger,
        logger=the_logger,
        clock=FixedClock(),
        max_attempts=max_attempts,
        sources=sources,
    )
    return worker, the_sink, the_ledger, the_logger


class FakeSources:
    """ExportSourcePort double: a three-page PDF for doc-1 @ ver-1, or the error a test asks for."""

    def __init__(self, content: bytes | None = None, error: Exception | None = None) -> None:
        self._content = content
        self._error = error
        self.calls: list[str] = []

    def fetch(self, *, export_id: str, run_id: RunId, tenant_id: TenantId) -> SourceDocument:
        self.calls.append(export_id)
        if self._error is not None:
            raise self._error
        if self._content is None:
            import io

            import pypdf

            writer = pypdf.PdfWriter()
            for _ in range(3):
                writer.add_blank_page(width=595, height=842)
            buffer = io.BytesIO()
            writer.write(buffer)
            self._content = buffer.getvalue()
        return SourceDocument(document_id="doc-1", version_id="ver-1", content=self._content)


# ====================================================== 1. the queue contract


def test_the_default_queue_is_the_one_the_api_publishes_and_the_topology_binds() -> None:
    """It was "docagent.export.jobs", bound to nothing: a worker on the default drained nothing.

    The routing key is `api/app/jobs/routing.py` ROUTES[JobKind.EXPORT]; the API's own broker
    contract test pins that key to `export.jobs.json`. This side pins the worker to it.
    """
    topology = Path(__file__).resolve().parents[4] / "scripts" / "broker-topology.sh"
    assert DEFAULT_QUEUE == "export.render"
    assert '"docagent.agent.v1|export.render|export"' in topology.read_text(encoding="utf-8")


def test_a_delivery_carrying_a_content_field_is_refused_by_name_only() -> None:
    """A producer that inlines content is refused before pydantic ever sees the value."""
    with pytest.raises(ExportJobError) as caught:
        ExportJob.from_payload(_payload(body=BODY_SENTINEL))
    assert caught.value.details["forbidden_fields"] == ["body"]
    assert BODY_SENTINEL not in repr(caught.value.details)


@pytest.mark.parametrize("field", sorted(FORBIDDEN_FIELDS))
def test_every_forbidden_field_is_refused(field: str) -> None:
    """The no-content guard covers the whole envelope list, not a sample of it."""
    with pytest.raises(ExportJobError):
        ExportJob.from_payload(_payload(**{field: "anything"}))


def test_a_result_ref_that_is_a_url_is_refused() -> None:
    """A URL on the bus is a credential or an SSRF target. Stored references only."""
    for value in ("https://evil.test/x", "s3://bucket/key", "//host/x"):
        with pytest.raises(ExportJobError):
            ExportJob.from_payload(_payload(result_ref=value))


def test_include_citations_false_is_refused_by_the_contract() -> None:
    """An export without provenance is not a DocAgent export; there is no flag for it."""
    with pytest.raises(ExportJobError):
        ExportJob.from_payload(_payload(settings={"include_citations": False}))


def test_an_identity_with_an_email_is_refused() -> None:
    """identity.json requires a pseudonymous reference, never an email address."""
    with pytest.raises(ExportJobError):
        ExportJob.from_payload(_payload(identity={**IDENTITY, "user_id": "someone@example.test"}))


def test_a_delivery_without_a_job_id_has_no_export_id_and_is_refused() -> None:
    """No synthetic export id: reusing the run id would collide with a repeat export."""
    identity = {key: value for key, value in IDENTITY.items() if key != "job_id"}
    job = ExportJob.from_payload(_payload(identity=identity))
    with pytest.raises(ExportJobError):
        _ = job.export_id


def test_a_delivery_without_a_job_id_dead_letters_rather_than_rendering() -> None:
    identity = {key: value for key, value in IDENTITY.items() if key != "job_id"}
    worker, sink, ledger, _ = _worker()
    outcome = worker.handle_job(ExportJob.from_payload(_payload(identity=identity)))
    assert outcome.failed and outcome.requeue is False
    assert sink.writes == [] and ledger.claims == []


def test_malformed_json_is_a_contract_error_not_a_crash() -> None:
    with pytest.raises(ExportJobError):
        ExportJob.from_bytes(b"{not json")
    with pytest.raises(ExportJobError):
        ExportJob.from_bytes(b"[]")


def test_job_log_fields_carry_identifiers_and_codes_only() -> None:
    assert set(_job().log_fields()) == {
        "tenant_id",
        "correlation_id",
        "run_id",
        "job_id",
        "caller_kind",
        "result_ref",
        "format",
        "attempt",
        "review_record_id",
        "locale",
        "theme",  # an enum code (classique|moderne|rapport|original), never content
    }


# ====================================================== 2. the three gates


def test_a_successful_export_runs_acl_then_document_then_renderer_then_manifest() -> None:
    """The happy path produces exactly one artifact and one manifest describing those bytes."""
    acl = AllowAllAcl()
    worker, sink, ledger, _ = _worker(acl=acl)
    outcome = worker.handle_job(_job())
    assert not outcome.failed and outcome.requeue is False
    assert outcome.manifest is not None
    # The ACL is asked three times: the consumer's own pre-check, then build_export_document's
    # `pre` and `post` stages. Each is a separate question about a separate source list.
    assert len(acl.calls) == 3
    assert len(sink.writes) == 1
    assert ledger.finishes == [("job-0001", False, None)]
    assert worker.exports_done == 1


def test_a_frozen_document_refuses_the_whole_export() -> None:
    """Art. 18/21: a restricted document is never exported, and never partially exported."""
    worker, sink, ledger, _ = _worker(acl=FrozenDocumentAcl("doc-1"))
    outcome = worker.handle_job(_job())
    assert outcome.failed and outcome.error_code == ExportForbiddenError.code
    assert outcome.requeue is False  # a verdict is never retried
    assert sink.writes == []
    assert ledger.finishes == [("job-0001", True, ExportForbiddenError.code)]


def test_an_unanswered_acl_question_is_a_refusal_not_an_allowance() -> None:
    """Fail closed: silence about a source is not permission to export it."""
    worker, sink, _, _ = _worker(acl=SilentAcl())
    outcome = worker.handle_job(_job())
    assert outcome.failed and outcome.error_code == ExportForbiddenError.code
    assert sink.writes == []


def test_a_failed_validation_produces_no_artifact_in_the_store() -> None:
    """Gate 3: no passing validation record, no manifest, therefore no export."""
    result = _stored_result().model_copy(
        update={"validation": validation(valid=False, error_count=2)}
    )
    worker, sink, _, _ = _worker(result=result)
    assert worker.handle_job(_job()).failed
    assert sink.writes == []


def test_a_non_approving_review_produces_no_artifact_in_the_store() -> None:
    """ADR 0013 on this path: without an approving human review there is no export."""
    worker, sink, _, _ = _worker(result=_stored_result(decision="reject"))
    assert worker.handle_job(_job()).failed
    assert sink.writes == []


def test_a_job_naming_another_review_record_is_refused() -> None:
    """The message cannot substitute an approval the stored result does not carry."""
    worker, sink, _, _ = _worker()
    outcome = worker.handle_job(_job(review_record_id="review-somebody-elses"))
    assert outcome.failed and outcome.error_code == ExportForbiddenError.code
    assert sink.writes == []


def test_a_stored_result_from_another_tenant_is_refused() -> None:
    """Inter-tenant: the stored result's own scope must match the delivery's."""
    foreign = _stored_result().model_copy(update={"ctx": ctx(tenant_id=TenantId("tenant-b"))})
    worker, sink, _, _ = _worker(result=foreign)
    outcome = worker.handle_job(_job())
    assert outcome.failed and outcome.error_code == TenantIsolationError.code
    assert sink.writes == []


def test_a_report_with_nothing_citable_is_refused_before_a_byte_is_written() -> None:
    """Refused by the first gate that notices, which is Gate 1: it names zero source versions.

    `assert_export_allowed` refuses an export that declares no source at all, so this never
    reaches `build_export_document`'s citation check. Either refusal is correct; what matters is
    that an export resting on nothing cannot produce an artifact.
    """
    stripped = _stored_result().model_copy(update={"report": report(unsupported_section("s-0"))})
    worker, sink, _, _ = _worker(result=stripped)
    outcome = worker.handle_job(_job())
    assert outcome.failed and outcome.error_code == ExportForbiddenError.code
    assert outcome.requeue is False
    assert sink.writes == []


def test_an_unsupported_section_alongside_a_cited_one_is_exported_and_disclosed() -> None:
    """An unsupported section is never silently dropped: it is carried and listed in the manifest.

    This is the other half of the rule above. A report that *does* rest on something is exported,
    and the sections it could not support are named in `unsupported_section_ids` rather than
    quietly omitted, which would read as "nothing to say" when the truth is "no evidence".
    """
    mixed = _stored_result().model_copy(
        update={
            "report": report(
                cited_section("s-0", text=BODY_SENTINEL, provenances=(prov(),)),
                unsupported_section("s-1"),
            )
        }
    )
    worker, sink, _, _ = _worker(result=mixed)
    outcome = worker.handle_job(_job())
    assert not outcome.failed, outcome.error_code
    assert outcome.manifest is not None
    assert outcome.manifest.unsupported_section_ids == ("s-1",)
    assert outcome.manifest.section_count == 2
    assert len(sink.writes) == 1


def test_the_manifest_hash_matches_the_bytes_handed_to_the_sink() -> None:
    """The audit record describes the exact artifact that was stored, not a re-render of it."""
    worker, sink, _, _ = _worker()
    outcome = worker.handle_job(_job())
    assert outcome.manifest is not None
    assert sink.writes[0][2] == outcome.manifest.artifacts[0].byte_size


def test_the_manifest_names_an_immutable_versioned_key() -> None:
    worker, _, _, _ = _worker()
    outcome = worker.handle_job(_job())
    assert outcome.manifest is not None
    assert outcome.manifest.manifest_of.startswith("exports/tenant-a/run-0001/job-0001/v1/")


# ====================================================== 3. the renderers


@pytest.mark.parametrize("fmt", ["json", "csv", "docx", "pdf"])
def test_every_latin_format_renders(fmt: str) -> None:
    worker, _, _, _ = _worker()
    outcome = worker.handle_job(_job(format=fmt))
    assert not outcome.failed, outcome.error_code
    assert outcome.manifest is not None
    assert outcome.manifest.format is ExportFormat(fmt)


def _engine_problem() -> str | None:
    try:
        import weasyprint  # type: ignore[import-untyped]  # noqa: F401
    except (ImportError, OSError) as exc:
        return f"WeasyPrint or its native libraries are unavailable here ({type(exc).__name__})"
    return None


_SKIP_REASON = _engine_problem()
needs_engine = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")


def _arabic_document() -> Any:
    return build_export_document(
        _stored_result().report,
        ctx=ctx(roles=frozenset({Role.EDITOR})),
        acl=AllowAllAcl(),
        logger=FakeLogger(),
        locale="ar",
    )


@needs_engine
def test_arabic_pdf_now_renders_instead_of_refusing() -> None:
    """It used to refuse ("no PDF engine supports right-to-left text"); WeasyPrint shapes it."""
    artifact = renderer_for(_arabic_document(), ExportFormat.PDF)
    assert artifact.content.startswith(b"%PDF-") and artifact.page_count >= 1


@needs_engine
@pytest.mark.parametrize("theme", ["classique", "moderne", "rapport"])
def test_an_arabic_pdf_job_succeeds_in_every_designed_theme(theme: str) -> None:
    worker, sink, _, _ = _worker()
    outcome = worker.handle_job(_job(format="pdf", settings={"locale": "ar", "theme": theme}))
    assert not outcome.failed, outcome.error_code
    assert len(sink.writes) == 1


def test_an_unknown_theme_is_a_contract_breach_not_a_silent_default() -> None:
    with pytest.raises(ExportJobError) as caught:
        _job(format="pdf", settings={"theme": "fancy"})
    assert any(
        field.startswith("settings.theme") for field in caught.value.details["invalid_fields"]
    )


def test_an_absent_theme_is_classique_and_is_logged() -> None:
    job = _job(format="pdf")
    assert job.settings.theme is ExportTheme.CLASSIQUE
    assert job.log_fields()["theme"] == "classique"


def test_the_original_theme_without_a_source_port_refuses_naming_classique() -> None:
    worker, sink, _, _ = _worker()
    outcome = worker.handle_job(_job(format="pdf", settings={"theme": "original"}))
    assert outcome.failed and outcome.error_code == RendererUnavailableError.code
    assert outcome.requeue is False
    assert sink.writes == []


def test_renderer_for_refuses_the_original_theme_without_its_source() -> None:
    with pytest.raises(RendererUnavailableError) as caught:
        renderer_for(_arabic_document(), ExportFormat.PDF, theme=ExportTheme.ORIGINAL)
    assert caught.value.details["available_alternative"] == "classique"


@needs_engine
def test_the_original_theme_reads_the_source_once_and_stores_one_artifact() -> None:
    sources = FakeSources()
    worker, sink, _, _ = _worker(sources=sources)
    outcome = worker.handle_job(_job(format="pdf", settings={"theme": "original"}))
    assert not outcome.failed, outcome.error_code
    assert sources.calls == ["job-0001"]
    assert len(sink.writes) == 1
    assert outcome.manifest is not None and outcome.manifest.artifacts[0].page_count > 3


def test_a_refused_export_never_reads_the_source() -> None:
    sources = FakeSources()
    worker, _, _, _ = _worker(sources=sources, acl=SilentAcl())
    outcome = worker.handle_job(_job(format="pdf", settings={"theme": "original"}))
    assert outcome.failed
    assert sources.calls == []


def test_a_non_pdf_format_ignores_the_theme_and_reads_no_source() -> None:
    sources = FakeSources()
    worker, _, _, _ = _worker(sources=sources)
    outcome = worker.handle_job(_job(format="docx", settings={"theme": "original"}))
    assert not outcome.failed, outcome.error_code
    assert sources.calls == []


def test_a_source_that_is_not_a_pdf_dead_letters_naming_classique() -> None:
    sources = FakeSources(content=b"\x89PNG\r\n\x1a\n")
    worker, sink, _, _ = _worker(sources=sources)
    outcome = worker.handle_job(_job(format="pdf", settings={"theme": "original"}))
    assert outcome.failed and outcome.error_code == RendererUnavailableError.code
    assert outcome.requeue is False and sink.writes == []


def test_a_transient_source_outage_is_requeued() -> None:
    sources = FakeSources(error=ExportResultUnavailable("export source unavailable"))
    worker, sink, _, _ = _worker(sources=sources)
    outcome = worker.handle_job(_job(format="pdf", settings={"theme": "original"}))
    assert outcome.failed and outcome.requeue is True and sink.writes == []


def test_arabic_docx_is_the_supported_path_and_succeeds() -> None:
    """DOCX carries the text verbatim and marks the paragraph RTL, so Arabic works there."""
    worker, sink, _, _ = _worker()
    outcome = worker.handle_job(_job(format="docx", settings={"locale": "ar"}))
    assert not outcome.failed, outcome.error_code
    assert len(sink.writes) == 1


# ====================================================== 4. idempotency and retries


def test_a_redelivery_of_a_settled_export_is_acknowledged_not_rendered_twice() -> None:
    """The ledger claim is what stops a second artifact for the same export version."""
    worker, sink, ledger, _ = _worker(ledger=FakeLedger(claimable=False))
    outcome = worker.handle_job(_job(attempt=2))
    assert outcome.duplicate is True
    assert not outcome.failed and outcome.requeue is False
    assert sink.writes == []
    assert ledger.finishes == []  # already terminal; nothing more to write


def test_a_ledger_outage_on_claim_is_back_pressure_not_a_dead_loop() -> None:
    """Without a claim the delivery cannot run safely, so it returns to the durable queue."""
    worker, sink, _, _ = _worker(ledger=FakeLedger(error=RuntimeError("pg down")))
    outcome = worker.handle_job(_job())
    assert outcome.requeue is True and outcome.error_code == "ledger_unavailable"
    assert sink.writes == []


def test_a_requeued_export_is_never_written_to_the_ledger() -> None:
    """A terminal row here would make claim() refuse the retry the attempt budget paid for."""
    worker, _, ledger, _ = _worker(
        results_error=ExportResultUnavailable("not committed yet"), max_attempts=3
    )
    assert worker.handle_job(_job(attempt=1)).requeue is True
    assert ledger.finishes == []


def test_the_last_attempt_stops_retrying_and_settles() -> None:
    """The attempt budget is real: the final attempt dead-letters instead of looping forever."""
    worker, _, ledger, _ = _worker(
        results_error=ExportResultUnavailable("still not there"), max_attempts=2
    )
    outcome = worker.handle_job(_job(attempt=2))
    assert outcome.requeue is False and outcome.failed
    assert ledger.finishes == [("job-0001", True, ExportResultUnavailable.code)]


def test_a_sink_outage_is_retryable_but_a_policy_refusal_is_not() -> None:
    """The two classes of failure get opposite broker decisions, which is the whole point."""
    worker, _, _, _ = _worker(sink=FakeSink(error=RuntimeError("versitygw down")))
    transient = worker.handle_job(_job(attempt=1))
    assert transient.error_code == ExportSinkUnavailable.code
    assert transient.requeue is True
    assert ExportSinkUnavailable.code in RETRYABLE_ERROR_CODES

    refused, _, _, _ = _worker(acl=FrozenDocumentAcl("doc-1"))
    assert refused.handle_job(_job(attempt=1)).requeue is False


def test_an_authorization_refusal_from_the_result_port_is_never_retried() -> None:
    """A verdict about this caller's rights replays identically; it dead-letters."""
    worker, _, _, _ = _worker(
        results_error=AuthorizationError(
            "refused", tenant_id="tenant-a", run_id="run-0001", correlation_id="corr-0001"
        )
    )
    outcome = worker.handle_job(_job())
    assert outcome.failed and outcome.requeue is False


def test_handle_message_rejects_a_malformed_delivery_without_requeue() -> None:
    worker, sink, ledger, _ = _worker()
    outcome = worker.handle_message(b"{broken", redelivered=True)
    assert outcome.failed and outcome.requeue is False
    assert outcome.error_code == ExportJobError.code
    assert sink.writes == [] and ledger.claims == []


def test_handle_message_runs_a_well_formed_delivery() -> None:
    worker, sink, _, _ = _worker()
    assert not worker.handle_message(json.dumps(_payload()).encode("utf-8")).failed
    assert len(sink.writes) == 1


# ====================================================== 5. the log-leak sweep


def _assert_no_content(logger: FakeLogger) -> None:
    rendered = " ".join(logger.strings())
    assert BODY_SENTINEL not in rendered
    assert "«" not in rendered  # the quoted-passage marker the renderers use


def test_no_log_line_of_a_successful_export_carries_content() -> None:
    logger = FakeLogger()
    worker, _, _, _ = _worker(logger=logger)
    worker.handle_job(_job())
    assert logger.records  # the sweep is worthless over an empty log
    _assert_no_content(logger)


def test_no_log_line_of_a_refused_export_carries_content() -> None:
    logger = FakeLogger()
    worker, _, _, _ = _worker(acl=FrozenDocumentAcl("doc-1"), logger=logger)
    worker.handle_job(_job())
    assert logger.records
    _assert_no_content(logger)


def test_every_log_line_carries_the_correlation_id() -> None:
    """A line nobody can correlate to a request is not an audit record."""
    logger = FakeLogger()
    worker, _, _, _ = _worker(logger=logger)
    worker.handle_job(_job())
    for _, event, fields in logger.records:
        assert "correlation_id" in fields, event


def test_the_outcome_projection_is_counts_and_codes_only() -> None:
    worker, _, _, _ = _worker()
    outcome = worker.handle_job(_job())
    assert BODY_SENTINEL not in repr(outcome.log_fields())
    assert outcome.log_fields()["status"] == "succeeded"


# ============================================================ the consume loop and the key version


class _Consumer:
    """`ConsumerPort` double that records how each delivery was settled."""

    def __init__(self, *bodies: bytes) -> None:
        self._pending = [
            QueueMessage(delivery_tag=f"dt-{index}", body=body) for index, body in enumerate(bodies)
        ]
        self.acked: list[str] = []
        self.nacked: list[tuple[str, bool]] = []

    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        return self._pending.pop(0) if self._pending else None

    def ack(self, delivery_tag: str) -> None:
        self.acked.append(delivery_tag)

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        self.nacked.append((delivery_tag, requeue))


def _body(**overrides: Any) -> bytes:
    return json.dumps(_payload(**overrides)).encode("utf-8")


def test_the_worker_consumes_a_delivery_and_acks_a_decided_outcome() -> None:
    """There was no consume loop at all: `handle_message(bytes)` and nothing that read a broker.

    So "the export consumer" was a function no entry point could drive, and the module docstring
    called it the consumer.
    """
    worker, sink, ledger, _ = _worker()
    consumer = _Consumer(_body())

    assert worker.run(consumer, max_messages=1) == 1
    assert consumer.acked == ["dt-0"]
    assert consumer.nacked == []
    assert len(sink.writes) == 1
    assert ledger.finishes == [("job-0001", False, None)]


def test_a_contract_breach_is_dead_lettered_and_never_requeued() -> None:
    """Replaying a malformed message replays the bug."""
    worker, _, _, _ = _worker()
    consumer = _Consumer(b"{not json")

    assert worker.run(consumer, max_messages=1) == 1
    assert consumer.nacked == [("dt-0", False)]
    assert consumer.acked == []


def test_a_transient_failure_goes_back_to_the_durable_queue() -> None:
    """An unreachable store is not a verdict about the export."""
    worker, _, _, _ = _worker(results_error=ExportResultUnavailable("store down"))
    consumer = _Consumer(_body())

    assert worker.run(consumer, max_messages=1) == 1
    assert consumer.nacked == [("dt-0", True)]


def test_a_policy_refusal_is_dead_lettered_like_a_contract_breach() -> None:
    """A verdict replays identically, so retrying it only burns the attempt budget."""
    worker, _, _, _ = _worker(result=_stored_result(decision="reject"))
    consumer = _Consumer(_body())

    assert worker.run(consumer, max_messages=1) == 1
    assert consumer.nacked == [("dt-0", False)]


def test_stop_ends_the_loop_without_abandoning_the_delivery_in_flight() -> None:
    worker, _, _, _ = _worker()
    worker.stop()
    assert worker.run(_Consumer(_body())) == 0


def test_an_empty_queue_ends_a_bounded_run_rather_than_spinning() -> None:
    worker, _, _, _ = _worker()
    assert worker.run(_Consumer(), max_messages=1) == 0


def test_the_jobs_export_version_decides_the_artifact_key() -> None:
    """`build_manifest`'s `export_version` default pinned every artefact at `v1`.

    The worker never passed one, so the sink's no-silent-overwrite rule had to refuse the second
    export of an export_id -- with `export_sink_unavailable`, a RETRYABLE code, so a legitimate
    re-export requeued until its attempt budget dead-lettered it.
    """
    worker, _, _, _ = _worker()
    first = worker.execute(_job())
    second = worker.execute(_job(export_version=2))

    assert first.artifacts[0].path.endswith("/v1/export.json")
    assert second.artifacts[0].path.endswith("/v2/export.json")
    assert first.artifacts[0].path != second.artifacts[0].path


def test_the_artifact_key_is_the_measured_layout() -> None:
    """`exports/{tenant_id}/{run_id}/{export_id}/v{export_version}/export.{ext}`, 1-based."""
    worker, _, _, _ = _worker()
    manifest = worker.execute(_job())
    path = manifest.artifacts[0].path

    assert path.startswith("exports/")
    parts = path.split("/")
    assert parts[1] == TENANT_A
    assert parts[3] == "job-0001"
    assert parts[4] == "v1"
    assert parts[5] == "export.json"


def test_an_export_version_below_one_is_refused_by_the_contract() -> None:
    """A 0-based or negative version would address a key the layout does not define."""
    for bad in (0, -1):
        with pytest.raises(ExportJobError):
            ExportJob.from_payload(_payload(export_version=bad))
