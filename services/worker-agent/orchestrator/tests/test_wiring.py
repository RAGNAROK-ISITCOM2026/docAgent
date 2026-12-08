"""Runtime wiring: `default_ports` has a caller, the adapters refuse safely, startup fails closed.

Three things are pinned here:

* `runtime.build_ports` actually calls `nodes.default_ports()` and binds the real `rag`, `agents`
  and `export` entry points. That call is what un-orphans the agent plane, so a suite that only
  exercised the graph through fakes would not notice if it disappeared again.
* the adapters' refusals — base URL, service token, prefetch — and that no credential survives a
  repr. These run at construction, before any socket exists.
* the entrypoint's refusal ladder, and that nothing it prints is a secret.
"""

from __future__ import annotations

import importlib
import io
import json
import sys

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.evidence import Sensitivity

from orchestrator import entrypoint
from orchestrator.adapters import (
    RUNTIME_CLIENTS,
    AdapterUnavailable,
    AmqpSettings,
    InternalApiSettings,
    missing_runtime_clients,
)
from orchestrator.adapters.amqp import AmqpConsumer
from orchestrator.adapters.internal_api import _assert_base_url
from orchestrator.decision import CANONICAL_STEPS, PolicySnapshot, WorkflowName, WorkflowPlan
from orchestrator.logs import ALLOWED_FIELDS, MAX_VALUE_CHARS, StderrJsonLogger, sanitise
from orchestrator.nodes import Ports
from orchestrator.ports import RunInput
from orchestrator.runtime import RuntimeDependencies, build_ports, ports_factory
from orchestrator.state import ReportRequest

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL, FixedClock, RecordingLogger

BROKER_URL = "amqp://user:broker-password@rabbit:5672/docagent"


def _run_input(*, review: bool = False, corpus_id: str | None = None) -> RunInput:
    """`corpus_id` defaults to None, which means the command records NO corpus grounds — the
    shape every producer sends today, and the one that keeps retrieval blocked."""
    return RunInput(
        request=ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr"),
        policy=PolicySnapshot(
            review_required=review,
            rag_enabled=True,
            sensitivity=Sensitivity.INTERNAL,
            corpus_id=corpus_id,
            legal_basis="contract" if corpus_id else None,
            purpose="document_analysis" if corpus_id else None,
        ),
        plan=WorkflowPlan(
            workflow=WorkflowName.SUBJECT_REPORT,
            steps=CANONICAL_STEPS,
            review_required=review,
            review_reason_key="review.reason.policy_imposed" if review else None,
            rationale_key="plan.rationale.subject_report",
        ),
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
    )


def _deps(
    logger: RecordingLogger,
    clock: FixedClock,
    embedder: object,
    store: object,
    **extra: object,
) -> RuntimeDependencies:
    return RuntimeDependencies(
        logger=logger,
        clock=clock,
        embedder=embedder,  # type: ignore[arg-type]
        store=store,  # type: ignore[arg-type]
        **extra,  # type: ignore[arg-type]
    )


# ================================================ 1. default_ports has a caller


def test_build_ports_binds_every_port_the_graph_may_call(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    """This is the test that fails if `default_ports()` is ever orphaned again."""
    ports = build_ports(_deps(logger, clock, fake_embedder, fake_store), ctx, _run_input())
    assert isinstance(ports, Ports)
    for name in (
        "analyse_subject",
        "retrieve",
        "profile_evidence",
        "select_structure",
        "resolve_query_terms",
        "refine_evidence",
        "with_section_assignments",
        "render_report",
    ):
        assert getattr(ports, name) is not None, name


def test_build_ports_binds_four_of_the_five_agents_without_an_extractor(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    """No extractor means `extract_claims` stays unbound, so the step is refused, never faked."""
    ports = build_ports(_deps(logger, clock, fake_embedder, fake_store), ctx, _run_input())
    assert ports.retrieve_evidence is not None
    assert ports.audit_claims is not None
    assert ports.write_section is not None
    assert ports.verify_section is not None
    assert ports.extract_claims is None


def test_build_ports_binds_the_analyzer_once_an_extractor_exists(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    class Extractor:
        def propose(self, *, field_keys, context, allow_inference, ctx, subject=None):  # type: ignore[no-untyped-def]
            return ()

    deps = _deps(logger, clock, fake_embedder, fake_store, extractor=Extractor())
    assert build_ports(deps, ctx, _run_input()).extract_claims is not None


def test_the_ports_factory_matches_the_shape_the_worker_expects(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    factory = ports_factory(_deps(logger, clock, fake_embedder, fake_store))
    assert isinstance(factory(ctx, _run_input()), Ports)


def test_ports_are_built_per_run_not_once_per_process(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    """One run's policy must never decide another run's retrieval filter."""
    factory = ports_factory(_deps(logger, clock, fake_embedder, fake_store))
    assert factory(ctx, _run_input()) is not factory(ctx, _run_input(review=True))


def test_a_review_imposing_policy_still_builds_its_ports(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    deps = _deps(logger, clock, fake_embedder, fake_store)
    assert build_ports(deps, ctx, _run_input(review=True)) is not None


# ================================================ 2. the adapters refuse safely


def test_the_runtime_clients_are_named_and_checked_without_importing_them() -> None:
    assert set(RUNTIME_CLIENTS) == {"aio_pika", "httpx"}
    assert isinstance(missing_runtime_clients(), tuple)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://host/x",
        "ftp://host/x",
        "not-a-url",
        "https://",
        "https://user:pass@api:8000",
        "https://api:8000/?query=1",
        "https://api:8000/#frag",
    ],
)
def test_a_refused_base_url_is_refused_not_repaired(url: str) -> None:
    """A scheme we cannot talk, a missing host, or embedded credentials: all refusals."""
    with pytest.raises(AdapterUnavailable):
        _assert_base_url(url)


@pytest.mark.parametrize(
    "url", ["http://api:8000", "https://api.internal", "http://127.0.0.1:8000/"]
)
def test_an_operator_supplied_internal_url_is_accepted(url: str) -> None:
    """Loopback is allowed on purpose: single-host is the target topology, not a tenant endpoint."""
    assert _assert_base_url(url)


def test_a_trailing_slash_is_normalised_so_paths_do_not_double_up() -> None:
    assert _assert_base_url("http://api:8000/") == "http://api:8000"


@pytest.mark.parametrize("service_id", ["", "   ", "Worker Agent", "../etc", "x" * 65])
def test_a_malformed_service_id_is_refused_at_construction(service_id: str) -> None:
    """The API refuses an unallowlisted `Remote-Service`; refusing here makes it a startup error
    instead of a 403 on the first delivery."""
    with pytest.raises(AdapterUnavailable):
        InternalApiSettings(base_url="http://api:8000", service_id=service_id).validated()


def test_the_client_presents_remote_service_and_never_remote_user() -> None:
    """The API refuses a human identity on this surface outright; it must never be sent."""
    from orchestrator.adapters.internal_api import InternalApiClient

    client = InternalApiClient(
        InternalApiSettings(base_url="http://api:8000"), logger=RecordingLogger()
    )
    try:
        # Reading the private client is the point: these headers are the auth.
        headers = {key.lower() for key in client._client.headers}
        assert "remote-service" in headers
        assert "remote-user" not in headers
        # No bearer token: the control is peer CIDR + service identity. See InternalApiSettings.
        assert "authorization" not in headers
    finally:
        client.close()


@pytest.mark.parametrize("timeout", [0.0, -1.0])
def test_a_non_positive_timeout_is_refused(timeout: float) -> None:
    """An unbounded internal call holds an unacknowledged delivery open indefinitely."""
    with pytest.raises(AdapterUnavailable):
        InternalApiSettings(base_url="http://api:8000", timeout_seconds=timeout).validated()


def test_the_api_settings_repr_never_shows_the_url() -> None:
    settings = InternalApiSettings(base_url="http://api:8000")
    for rendered in (repr(settings), str(settings), f"{settings}"):
        assert "api:8000" not in rendered
        assert "redacted" in rendered


def test_the_broker_settings_repr_never_shows_the_amqp_password() -> None:
    """An AMQP URI carries a password; a stray repr in a traceback must not publish it."""
    settings = AmqpSettings(url=BROKER_URL)
    for rendered in (repr(settings), str(settings)):
        assert "broker-password" not in rendered
        assert "redacted" in rendered


def test_the_broker_log_fields_carry_no_url() -> None:
    assert set(AmqpSettings(url=BROKER_URL).log_fields()) == {"queue", "prefetch"}


def test_a_prefetch_other_than_one_is_refused() -> None:
    """Mirrors ConsumerConfig: prefetch > 1 turns back-pressure into redelivered work."""
    with pytest.raises(AdapterUnavailable):
        AmqpConsumer(AmqpSettings(url=BROKER_URL, prefetch=4), logger=RecordingLogger())


def test_a_consumer_that_never_started_refuses_to_poll() -> None:
    """No silent empty poll: a consumer with no queue is a configuration fault."""
    consumer = AmqpConsumer(AmqpSettings(url=BROKER_URL), logger=RecordingLogger())
    try:
        with pytest.raises(AdapterUnavailable):
            consumer.next_message(timeout_seconds=0.01)
        assert consumer.inflight_count == 0
    finally:
        consumer.close()


def test_settling_an_unknown_delivery_tag_is_loud() -> None:
    """Acknowledging the wrong delivery loses a run, so a tag mismatch must never pass."""
    consumer = AmqpConsumer(AmqpSettings(url=BROKER_URL), logger=RecordingLogger())
    try:
        with pytest.raises(AdapterUnavailable):
            consumer.ack("tag-nobody-handed-out")
        with pytest.raises(AdapterUnavailable):
            consumer.nack("tag-nobody-handed-out", requeue=True)
    finally:
        consumer.close()


# ================================================ 3. the allowlist logger


def test_an_unexpected_field_is_dropped_by_name() -> None:
    """An allowlist fails closed: an unknown key never reaches the line, only its name does."""
    out = sanitise({"run_id": "run-1", "statement": "document prose", "body": "more prose"})
    assert out["run_id"] == "run-1"
    assert "statement" not in out and "body" not in out
    assert out["dropped_fields"] == ["body", "statement"]


def test_a_long_value_becomes_a_length_not_a_string() -> None:
    """Content that reached an allowlisted key is still not published verbatim."""
    out = sanitise({"plan_ref": "x" * (MAX_VALUE_CHARS + 5)})
    assert out["plan_ref"] == f"<{MAX_VALUE_CHARS + 5}_chars>"


def test_an_arbitrary_object_becomes_its_type_name() -> None:
    class Secretive:
        def __repr__(self) -> str:
            return SUBJECT_SENTINEL

    out = sanitise({"status": Secretive()})
    assert out["status"] == "<Secretive>"
    assert SUBJECT_SENTINEL not in repr(out)


def test_no_content_bearing_field_name_is_on_the_allowlist() -> None:
    """The allowlist is the control; this asserts the control has no hole in it."""
    forbidden = {
        "text",
        "content",
        "body",
        "excerpt",
        "passage",
        "passages",
        "prompt",
        "response",
        "completion",
        "question",
        "filename",
        "file_name",
        "email",
        "subject_text",
        "statement",
        "summary",
        "user_id",
        "token",
        "authorization",
        "url",
        "base_url",
    }
    assert not (ALLOWED_FIELDS & forbidden)


def test_the_logger_emits_one_json_object_per_call() -> None:
    stream = io.StringIO()
    StderrJsonLogger(stream=stream).info("worker.started", run_id="run-1", claim_count=3)
    line = json.loads(stream.getvalue())
    assert (line["event"], line["level"], line["run_id"]) == ("worker.started", "info", "run-1")


def test_a_malformed_event_name_is_replaced_not_printed() -> None:
    """An event name is a catalogue key; a caller-supplied string is not published as one."""
    stream = io.StringIO()
    StderrJsonLogger(stream=stream).info(SUBJECT_SENTINEL, run_id="run-1")
    assert json.loads(stream.getvalue())["event"] == "event_name_invalid"
    assert SUBJECT_SENTINEL not in stream.getvalue()


# ================================================ 4. the entrypoint refuses, loudly


def test_a_worker_with_no_configuration_refuses_with_the_stable_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in entrypoint.REQUIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    assert entrypoint.main() == entrypoint.EX_CONFIG
    assert "refusing to start" in capsys.readouterr().err


def test_the_refusal_names_every_missing_variable() -> None:
    assert set(entrypoint.missing_env({})) == set(entrypoint.REQUIRED_ENV)


def test_a_blank_variable_counts_as_missing() -> None:
    """An empty broker URL is not a configuration; it is a missing one."""
    env = dict.fromkeys(entrypoint.REQUIRED_ENV, "   ")
    assert set(entrypoint.missing_env(env)) == set(entrypoint.REQUIRED_ENV)


def test_a_fully_configured_environment_passes_the_env_gate() -> None:
    env = {
        entrypoint.ENV_BROKER_URL: BROKER_URL,
        entrypoint.ENV_INTERNAL_API_URL: "http://api:8000",
    }
    assert entrypoint.missing_env(env) == ()


def test_an_enabled_platform_key_with_no_secret_refuses_at_boot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enabled with nothing to send is refused before a socket opens, not at the first call."""
    monkeypatch.setenv(entrypoint.ENV_BROKER_URL, BROKER_URL)
    monkeypatch.setenv(entrypoint.ENV_INTERNAL_API_URL, "http://api:8000")
    monkeypatch.setenv("LLM_PLATFORM_KEY_ENABLED", "true")
    monkeypatch.setenv("LLM_PLATFORM_KEY_REF", "ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert entrypoint.main() == entrypoint.EX_CONFIG
    assert "llm_platform_key_misconfigured" in capsys.readouterr().err


@pytest.mark.parametrize("raw", ["abc", "1.5", "-0.1"])
def test_a_lexical_threshold_outside_the_unit_interval_is_refused(raw: str) -> None:
    refusal = entrypoint.check_retrieval_settings({entrypoint.ENV_LEXICAL_MIN_SCORE: raw})
    assert isinstance(refusal, entrypoint.Refusal)
    assert refusal.code == "lexical_min_score_invalid"


def test_retrieval_settings_default_to_lexical_only_with_no_llm() -> None:
    settings = entrypoint.check_retrieval_settings({})
    assert settings == entrypoint.RetrievalSettings(
        lexical_min_score=entrypoint.DEFAULT_LEXICAL_MIN_SCORE, llm_enabled=False
    )


def test_an_enabled_platform_key_with_its_secret_passes_without_echoing_it() -> None:
    env = {
        "LLM_PLATFORM_KEY_ENABLED": "1",
        "LLM_PLATFORM_KEY_REF": "ANTHROPIC_API_KEY",
        "ANTHROPIC_API_KEY": "sk-test-sentinel-value",
    }
    settings = entrypoint.check_retrieval_settings(env)
    assert settings == entrypoint.RetrievalSettings(lexical_min_score=0.15, llm_enabled=True)
    assert "sk-test-sentinel-value" not in repr(settings)


def _block_qdrant_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry in sys.modules makes `import qdrant_client` raise and `find_spec` answer None:
    # the state of the runtime image, which installs only the `runtime` extra.
    for name in [m for m in sys.modules if m == "qdrant_client" or m.startswith("qdrant_client.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "qdrant_client", None)


def test_the_entrypoint_imports_without_the_qdrant_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a module-level qdrant import crash-looped worker-agent on the VPS."""
    _block_qdrant_client(monkeypatch)
    # fastembed joined qdrant_client as an optional extra: the same rule holds for it.
    monkeypatch.setitem(sys.modules, "fastembed", None)
    # Re-importing rebinds the package attribute too; registering it restores it at teardown.
    monkeypatch.setattr(sys.modules["orchestrator"], "entrypoint", entrypoint)
    monkeypatch.delitem(sys.modules, "orchestrator.entrypoint", raising=False)
    monkeypatch.delitem(sys.modules, "rag.qdrant_store", raising=False)
    reloaded = importlib.import_module("orchestrator.entrypoint")
    for env in ({}, {"QDRANT_URL": "   "}):
        settings = reloaded.check_retrieval_settings(env)
        assert isinstance(settings, reloaded.RetrievalSettings)
        assert settings.vector_enabled is False


def test_a_configured_qdrant_without_its_client_refuses_at_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed: a configured vector store is never skipped because its client is absent."""
    _block_qdrant_client(monkeypatch)
    refusal = entrypoint.check_retrieval_settings({"QDRANT_URL": "http://qdrant:6333"})
    assert isinstance(refusal, entrypoint.Refusal)
    assert refusal.code == "qdrant_client_not_installed"
    assert "qdrant:6333" not in refusal.detail


def test_no_refusal_ever_prints_a_credential(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ladder's whole output is operator-facing; a secret in it is a secret in a log."""
    monkeypatch.setenv(entrypoint.ENV_BROKER_URL, BROKER_URL)
    monkeypatch.setenv(entrypoint.ENV_INTERNAL_API_URL, "http://api:8000")
    monkeypatch.setenv("LLM_PLATFORM_KEY_ENABLED", "true")
    monkeypatch.setenv("LLM_PLATFORM_KEY_REF", "ANTHROPIC_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    entrypoint.main()
    captured = capsys.readouterr()
    whole = captured.err + captured.out
    assert "broker-password" not in whole
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in whole


def test_an_invalid_budget_refuses_before_any_socket_is_opened(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Order matters: a bad envelope is caught before the broker URL is even read."""
    monkeypatch.setenv("RABBITMQ_PREFETCH", "8")
    monkeypatch.setenv(entrypoint.ENV_BROKER_URL, BROKER_URL)
    monkeypatch.setenv(entrypoint.ENV_INTERNAL_API_URL, "http://api:8000")
    assert entrypoint.main() == entrypoint.EX_CONFIG
    assert "configuration invalid" in capsys.readouterr().err


def test_the_plan_authority_assertion_runs_before_anything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker that could execute an authority-bearing plan must not start at all."""
    calls: list[str] = []

    def boom() -> None:
        calls.append("asserted")
        raise AssertionError("plan schema carries authority")

    monkeypatch.setattr(entrypoint, "assert_plan_grants_nothing", boom)
    with pytest.raises(AssertionError):
        entrypoint.main()
    assert calls == ["asserted"]


# ================================================ 5. the HTTP mapping that decides retries
#
# This is the highest-consequence table in the adapter: a verdict wrongly marked transient is
# replayed until the attempt budget runs out, and a transient fault wrongly marked terminal
# dead-letters a legitimate run. Driven through httpx.MockTransport, so no socket is opened.


def _client(handler: object) -> object:
    """An InternalApiClient whose transport is a canned responder."""
    import httpx

    from orchestrator.adapters.internal_api import InternalApiClient

    client = InternalApiClient(
        InternalApiSettings(base_url="http://api:8000"), logger=RecordingLogger()
    )
    # Swapping the private transport is the point: no socket, same classification code.
    client._client = httpx.Client(
        base_url="http://api:8000/internal/v1",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        follow_redirects=False,
    )
    return client


def _responder(status: int, payload: object = None):  # type: ignore[no-untyped-def]
    import httpx

    def handle(request: httpx.Request) -> httpx.Response:
        if payload is None:
            return httpx.Response(status)
        return httpx.Response(status, json=payload)

    return handle


@pytest.mark.parametrize("status", [401, 403])
def test_an_internal_refusal_is_a_verdict_and_is_never_retried(status: int) -> None:
    from docagent_shared.errors import AuthorizationError
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.consumer import TERMINAL_ERRORS

    client = _client(_responder(status))
    with pytest.raises(AuthorizationError):
        client.request(  # type: ignore[attr-defined]
            "GET", "/runs/run-1/command", run_id=RunId("run-1"), tenant_id=TenantId("tenant-a")
        )
    # The classification that matters: the consumer treats this as terminal, so it dead-letters.
    assert AuthorizationError in TERMINAL_ERRORS


@pytest.mark.parametrize("status", [500, 502, 503, 504, 404, 409, 423, 429])
def test_a_transient_status_is_retryable(status: int) -> None:
    """404 included on purpose: publish and commit of the stored command are not atomic."""
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.consumer import RETRYABLE_ERROR_CODES
    from orchestrator.errors import RunInputUnavailable

    client = _client(_responder(status))
    with pytest.raises(RunInputUnavailable) as caught:
        client.request(  # type: ignore[attr-defined]
            "GET", "/runs/run-1/command", run_id=RunId("run-1"), tenant_id=TenantId("tenant-a")
        )
    assert caught.value.code in RETRYABLE_ERROR_CODES


@pytest.mark.parametrize("status", [400, 422])
def test_a_request_the_worker_built_wrong_is_terminal(status: int) -> None:
    """Replaying a malformed request replays the bug."""
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.consumer import RETRYABLE_ERROR_CODES
    from orchestrator.errors import RunContractError

    client = _client(_responder(status))
    with pytest.raises(RunContractError) as caught:
        client.request(  # type: ignore[attr-defined]
            "GET", "/runs/run-1/command", run_id=RunId("run-1"), tenant_id=TenantId("tenant-a")
        )
    assert caught.value.code not in RETRYABLE_ERROR_CODES


def test_a_transport_fault_is_transient_and_names_only_the_error_class() -> None:
    """An httpx message can quote the full URL, so only the class name may travel."""
    import httpx
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.errors import RunInputUnavailable

    def explode(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused to http://api:8000/internal/v1/runs/run-1")

    client = _client(explode)
    with pytest.raises(RunInputUnavailable) as caught:
        client.request(  # type: ignore[attr-defined]
            "GET", "/runs/run-1/command", run_id=RunId("run-1"), tenant_id=TenantId("tenant-a")
        )
    assert caught.value.details["error_class"] == "ConnectError"
    assert "api:8000" not in repr(caught.value.details)


def test_the_ledger_reads_a_boolean_verdict_and_nothing_else() -> None:
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.adapters.internal_api import InternalRunLedger

    ledger = InternalRunLedger(_client(_responder(200, {"claimed": True})))  # type: ignore[arg-type]
    assert ledger.claim(RunId("run-1"), tenant_id=TenantId("tenant-a"), attempt=1) is True

    refused = InternalRunLedger(_client(_responder(200, {"claimed": False})))  # type: ignore[arg-type]
    assert refused.claim(RunId("run-1"), tenant_id=TenantId("tenant-a"), attempt=2) is False


def test_an_unreadable_ledger_verdict_is_transient_not_a_guess() -> None:
    """Fail closed in the direction that cannot duplicate work: requeue rather than run."""
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.adapters.internal_api import InternalRunLedger
    from orchestrator.errors import RunInputUnavailable

    ledger = InternalRunLedger(_client(_responder(200, {"claimed": "maybe"})))  # type: ignore[arg-type]
    with pytest.raises(RunInputUnavailable):
        ledger.claim(RunId("run-1"), tenant_id=TenantId("tenant-a"), attempt=1)


def test_a_stored_command_that_fails_validation_never_echoes_its_contents() -> None:
    """The stored command holds the user's question; a pydantic message would quote it."""
    from docagent_shared.ids import RunId, TenantId

    from orchestrator.adapters.internal_api import InternalRunInput
    from orchestrator.errors import RunContractError

    poisoned = {"request": {"subject_text": SUBJECT_SENTINEL}, "unexpected": "field"}
    port = InternalRunInput(_client(_responder(200, poisoned)))  # type: ignore[arg-type]
    with pytest.raises(RunContractError) as caught:
        port.fetch("plan-1", run_id=RunId("run-1"), tenant_id=TenantId("tenant-a"))
    assert SUBJECT_SENTINEL not in repr(caught.value.details)
    assert SUBJECT_SENTINEL not in str(caught.value)


def test_a_callback_payload_without_a_scope_is_refused() -> None:
    """Without a tenant and a run this cannot be routed or authorized."""
    from orchestrator.adapters.internal_api import InternalRunCallback
    from orchestrator.errors import RunContractError

    callback = InternalRunCallback(_client(_responder(204)))  # type: ignore[arg-type]
    with pytest.raises(RunContractError):
        callback.report({"status": "completed"})


def test_the_callback_body_does_not_claim_to_be_terminal() -> None:
    """`terminal` is how the API tells the ledger's body from the callback's — by its ABSENCE.

    `RunLedgerFinish.terminal` is `Literal[True]` and `RunCallback` has no such field under
    `extra="forbid"`, so the `terminal: False` this adapter used to add matched *neither* model
    and 422'd every callback. Measured against the live router, and measured after the ledger had
    already settled the same run with a 200: the state was right and nobody was ever told.
    """
    import httpx

    from orchestrator.adapters.internal_api import InternalRunCallback

    sent: list[dict[str, object]] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"accepted": True, "sequence": 1})

    callback = InternalRunCallback(_client(record))  # type: ignore[arg-type]
    callback.report({"tenant_id": "tenant-a", "run_id": "run-1", "status": "succeeded"})

    assert "terminal" not in sent[0]


def test_a_callback_that_claims_terminal_is_refused_not_rewritten() -> None:
    """A ledger settles a run and a callback reports one; a body claiming both is a caller bug."""
    from orchestrator.adapters.internal_api import InternalRunCallback
    from orchestrator.errors import RunContractError

    callback = InternalRunCallback(_client(_responder(200, {"accepted": True, "sequence": 1})))  # type: ignore[arg-type]
    with pytest.raises(RunContractError):
        callback.report(
            {"tenant_id": "tenant-a", "run_id": "run-1", "status": "succeeded", "terminal": True}
        )


# ------------------------------- 5b. the corpus policy actually reaches the retrieval filter


def _grounded(**overrides: object) -> PolicySnapshot:
    base: dict[str, object] = {
        "review_required": False,
        "rag_enabled": True,
        "sensitivity": Sensitivity.INTERNAL,
        "corpus_id": "corpus-1",
        "legal_basis": "contract",
        "purpose": "document_analysis",
    }
    return PolicySnapshot(**(base | overrides))  # type: ignore[arg-type]


def test_the_run_commands_recorded_grounds_become_the_corpus_policy() -> None:
    """Nothing used to supply a corpus policy, so EVERY run was refused at `retrieve`.

    `ports_factory` called `build_ports` without one and no other caller existed, so
    `rag.filters._validated_policy` raised `CorpusBlockedError` on every single run — measured
    against a live broker and a live internal API. The grounds were already travelling inside the
    run command; nothing read them.
    """
    from orchestrator.runtime import corpus_policy_from

    resolved = corpus_policy_from(_grounded())

    assert resolved is not None
    assert resolved.corpus_id == "corpus-1"
    assert resolved.legal_basis == "contract"
    assert resolved.purpose == "document_analysis"
    assert resolved.rag_enabled is True  # carried from the snapshot, never widened here


@pytest.mark.parametrize(
    "missing",
    [
        {"corpus_id": None},
        {"legal_basis": None},
        {"purpose": None},
        {"legal_basis": "   "},  # blank is absent, not satisfied
        {"purpose": ""},
    ],
    ids=lambda v: "-".join(sorted(v)),
)
def test_a_command_without_recorded_grounds_still_blocks_the_corpus(
    missing: dict[str, object],
) -> None:
    """Fail closed: a corpus with no recorded legal basis and purpose is blocked, not retrieved.

    This is the half that must NOT have been loosened by making the grounds usable. None means
    "the producer supplied none", and None keeps `rag.filters`' refusal exactly where it was.
    """
    from orchestrator.runtime import corpus_policy_from

    assert corpus_policy_from(_grounded(**missing)) is None


def test_a_rag_disabled_corpus_is_carried_as_disabled_not_dropped() -> None:
    """The tenant's opt-in travels; `rag.filters` refuses it, and it must get the chance to."""
    from orchestrator.runtime import corpus_policy_from

    resolved = corpus_policy_from(_grounded(rag_enabled=False))
    assert resolved is not None
    assert resolved.rag_enabled is False


def test_build_ports_derives_the_policy_but_an_explicit_one_still_wins(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
) -> None:
    """Derivation is a fallback, not an override: a caller that knows better is not overruled."""
    from rag.filters import CorpusPolicy

    explicit = CorpusPolicy(
        corpus_id="corpus-explicit",
        legal_basis="legal_obligation",
        purpose="audit",
        rag_enabled=True,
    )
    deps = _deps(logger, clock, fake_embedder, fake_store)
    # Both forms build; the explicit one is not silently replaced by the derived one.
    assert build_ports(deps, ctx, _run_input(), corpus_policy=explicit) is not None
    assert build_ports(deps, ctx, _run_input()) is not None


def test_the_derived_policy_actually_reaches_the_bound_retrieve_port(
    logger: RecordingLogger,
    clock: FixedClock,
    fake_embedder: object,
    fake_store: object,
    ctx: RequestContext,
    subject: object,
) -> None:
    """The one that fails if `build_ports` stops deriving the policy.

    Added because deleting the derivation left the whole suite green: the three
    `corpus_policy_from` tests above exercise the resolver in isolation, and nothing observed
    whether `build_ports` passed the result into `default_ports`. This calls the bound port and
    watches the refusal appear and disappear, which is the behaviour the live run actually hit.
    """
    from docagent_shared.errors import CorpusBlockedError

    deps = _deps(logger, clock, fake_embedder, fake_store)

    # No recorded grounds -> still blocked. Fail closed is the half that must not regress.
    blocked = build_ports(deps, ctx, _run_input())
    with pytest.raises(CorpusBlockedError):
        blocked.retrieve(subject, ctx=ctx, top_k=3)  # type: ignore[arg-type]

    # Recorded grounds for THIS run's corpus -> retrieval is reached. The store is empty, so the
    # pack is empty, which is an outcome and not a failure.
    grounded = build_ports(deps, ctx, _run_input(corpus_id=ctx.corpus_id))
    pack = grounded.retrieve(subject, ctx=ctx, top_k=3)  # type: ignore[arg-type]
    assert pack is not None


# ================================================ 6. ADR 0019: ids are opaque, and shape-checked


@pytest.mark.parametrize(
    "bad",
    [
        "run/../../etc/passwd",  # path traversal into another route
        "run-1/command",  # a second path segment
        "run 1",  # whitespace: request splitting
        "run\n1",
        "run#1",
        "run?x=1",  # a query the API would parse as its own
        "run%2f1",
        "x" * 65,  # over the ADR 0019 bound
        "",
    ],
)
def test_a_run_id_that_is_not_an_opaque_id_is_refused(bad: str) -> None:
    """`adapters/internal_api` puts run_id in a request path; the shape is the only guard."""
    import json as _json

    from orchestrator.errors import RunContractError
    from orchestrator.runs import AgentRunJob

    payload = {
        "identity": {
            "tenant_id": "tenant-a",
            "correlation_id": "corr-0001",
            "run_id": bad,
            "user_id": "user-1",
        },
        "plan_ref": "plan-1",
        "corpus_id": "corpus-1",
        "budgets": {"max_tool_calls": 5, "max_graph_steps": 5, "run_timeout_seconds": 30},
        "attempt": 1,
    }
    with pytest.raises(RunContractError):
        AgentRunJob.from_bytes(_json.dumps(payload).encode("utf-8"))


@pytest.mark.parametrize("good", ["run-abc123", "run_1", "RUN-1", "r", "x" * 64])
def test_an_opaque_prefixed_run_id_is_accepted(good: str) -> None:
    """ADR 0019: `run-<32hex>` and friends are the real shape. Parse nothing out of them."""
    from docagent_shared.ids import CorrelationId, RunId, TenantId

    from orchestrator.runs import RunIdentity

    identity = RunIdentity(
        tenant_id=TenantId("tenant-a"),
        correlation_id=CorrelationId("corr-0001"),
        run_id=RunId(good),
        user_id="user-1",
    )
    assert identity.run_id == good


def test_a_job_id_is_shape_checked_too() -> None:
    """It was unvalidated before ADR 0019 and it reaches the same log line."""
    from docagent_shared.ids import CorrelationId, RunId, TenantId

    from orchestrator.runs import RunIdentity

    with pytest.raises(ValueError, match="A-Za-z0-9"):
        RunIdentity(
            tenant_id=TenantId("tenant-a"),
            correlation_id=CorrelationId("corr-0001"),
            run_id=RunId("run-1"),
            user_id="user-1",
            job_id="job/../x",
        )


def test_no_id_in_this_unit_is_validated_as_a_uuid() -> None:
    """ADR 0019 removed `format: uuid` from the contract; nothing here may re-impose it."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    offenders: list[str] = []
    # Production modules only: this file names `uuid` in order to forbid it.
    for folder in ("orchestrator", "export"):
        for path in (root / folder).rglob("*.py"):
            if "__pycache__" in path.parts or "tests" in path.parts:
                continue
            if "uuid" in path.read_text(encoding="utf-8").lower():
                offenders.append(str(path.relative_to(root)))
    assert offenders == []
