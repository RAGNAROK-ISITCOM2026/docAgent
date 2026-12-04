"""The `agent.runs` message contract.

`runs.py` carries privacy properties that nothing else in the suite guards, and they are the kind
that regress silently: swap `from_payload` for the generated pydantic model and every one of them
disappears while the rest of the tests still pass. So the central assertions here are negative — a
refusal must report *field names and error types only*, never the value it refused, because on this
queue the rejected value can be a user question or a document excerpt.

The queue carries references only. `_reject_content_fields` runs **before** pydantic for exactly
that reason, and `from_payload` re-raises with `from None` so pydantic's own input-quoting message
never reaches a log.
"""

from __future__ import annotations

import json

import pytest

from orchestrator.errors import RunContractError
from orchestrator.runs import (
    FORBIDDEN_FIELDS,
    MAX_DOCUMENT_IDS,
    AgentRunJob,
    RunBudgets,
    RunIdentity,
    error_locations,
)
from orchestrator.state import RunLimits

from .conftest import PERSONAL_DATA_SENTINELS

IDENTITY = {
    "tenant_id": "tenant-a",
    "correlation_id": "cid-0123456789ab",
    "run_id": "run-1",
    "user_id": "user-1",
    "job_id": "job-1",
}
BUDGETS = {"max_tool_calls": 8, "max_graph_steps": 20, "run_timeout_seconds": 300}


def _payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "identity": dict(IDENTITY),
        "plan_ref": "plan/abc123",
        "corpus_id": "corpus-main",
        "budgets": dict(BUDGETS),
        "attempt": 1,
        "document_ids": ["doc-1", "doc-2"],
    }
    base.update(overrides)
    return base


def _assert_no_sentinel_anywhere(exc: RunContractError, *extra: str) -> None:
    """The whole point of the module: nothing user-supplied escapes into the error."""
    rendered = f"{exc} {exc.message} {exc.details}"
    for needle in (*PERSONAL_DATA_SENTINELS, *extra):
        assert needle not in rendered


# ------------------------------------------------------------------ happy path


def test_a_reference_only_payload_parses() -> None:
    job = AgentRunJob.from_payload(_payload())
    assert job.run_id == "run-1"
    assert job.tenant_id == "tenant-a"
    assert job.attempt == 1


def test_from_bytes_round_trips_json() -> None:
    job = AgentRunJob.from_bytes(json.dumps(_payload()).encode("utf-8"))
    assert job.run_id == "run-1"


# -------------------------------------------------- forbidden content fields


@pytest.mark.parametrize("field", sorted(FORBIDDEN_FIELDS))
def test_every_forbidden_field_is_refused_at_the_root(field: str) -> None:
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(_payload(**{field: "SENTINEL-must-never-be-logged"}))
    assert caught.value.details["forbidden_fields"] == [field]
    assert caught.value.details["location"] == "root"
    _assert_no_sentinel_anywhere(caught.value, "SENTINEL-must-never-be-logged")


@pytest.mark.parametrize("section", ["identity", "budgets"])
def test_a_forbidden_field_nested_in_a_section_is_refused(section: str) -> None:
    payload = _payload()
    nested = dict(payload[section])  # type: ignore[call-overload]
    nested["excerpt"] = "SENTINEL-must-never-be-logged"
    payload[section] = nested
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(payload)
    assert caught.value.details["location"] == section
    _assert_no_sentinel_anywhere(caught.value, "SENTINEL-must-never-be-logged")


def test_the_refusal_names_the_field_and_never_reads_the_value() -> None:
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(_payload(question="Quel est le salaire de la personne ?"))
    assert caught.value.details["forbidden_fields"] == ["question"]
    assert "salaire" not in f"{caught.value} {caught.value.details}"


def test_content_fields_are_refused_before_pydantic_sees_the_payload() -> None:
    # Both a forbidden field AND a schema violation. If pydantic ran first the report would be
    # about `attempt` and would carry the excerpt; the content guard must win.
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(_payload(attempt=0, ocr_text="SENTINEL-must-never-be-logged"))
    assert caught.value.details["forbidden_fields"] == ["ocr_text"]
    assert "invalid_fields" not in caught.value.details
    _assert_no_sentinel_anywhere(caught.value, "SENTINEL-must-never-be-logged")


def test_several_forbidden_fields_are_all_named_sorted() -> None:
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(_payload(prompt="p", response="r"))
    assert caught.value.details["forbidden_fields"] == ["prompt", "response"]


# ------------------------------------------- no input echo on validation error


def test_a_validation_failure_reports_locations_and_types_only() -> None:
    # `user_id` holding an email is refused by a validator; pydantic's own message would quote it.
    bad = _payload()
    bad["identity"] = {**IDENTITY, "user_id": "personne@example.test"}
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(bad)
    assert "personne@example.test" not in f"{caught.value} {caught.value.details}"
    assert all(":" in entry for entry in caught.value.details["invalid_fields"])


def test_an_invalid_value_containing_personal_data_is_never_echoed() -> None:
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_payload(_payload(corpus_id="contrat-salarie-2024.pdf"))
    _assert_no_sentinel_anywhere(caught.value)


def test_error_locations_returns_paths_and_types_never_messages() -> None:
    class FakeValidationError(Exception):
        def errors(self) -> list[dict[str, object]]:
            return [
                {"loc": ("identity", "user_id"), "type": "value_error", "input": "SECRET"},
                {"loc": (), "type": "missing", "msg": "SECRET"},
            ]

    out = error_locations(FakeValidationError())
    assert out == ["<root>:missing", "identity.user_id:value_error"]
    assert "SECRET" not in str(out)


def test_error_locations_survives_a_malformed_errors_payload() -> None:
    class Hostile(Exception):
        def errors(self) -> list[dict[str, object]]:
            raise RuntimeError("SECRET")

    assert error_locations(Hostile()) == []


def test_error_locations_of_a_plain_exception_is_empty() -> None:
    assert error_locations(ValueError("SECRET")) == []


# ----------------------------------------------------------------- the envelope


def test_an_unknown_top_level_field_is_refused() -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(surprise="x"))


def test_a_non_object_payload_is_refused() -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_bytes(b"[1, 2, 3]")


def test_invalid_json_is_refused_without_quoting_it() -> None:
    with pytest.raises(RunContractError) as caught:
        AgentRunJob.from_bytes(b'{"not json"')
    assert "not json" not in f"{caught.value} {caught.value.details}"


def test_invalid_utf8_is_refused() -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_bytes(b"\xff\xfe{}")


# -------------------------------------------------------------------- identity


def test_exactly_one_caller_is_required() -> None:
    for identity in ({**IDENTITY, "service_id": "svc-1"}, {**IDENTITY, "user_id": None}):
        with pytest.raises(RunContractError):
            AgentRunJob.from_payload(_payload(identity=identity))


def test_a_service_caller_is_accepted() -> None:
    identity = {k: v for k, v in IDENTITY.items() if k != "user_id"} | {"service_id": "svc-1"}
    job = AgentRunJob.from_payload(_payload(identity=identity))
    assert job.identity.log_fields()["caller_kind"] == "service"


@pytest.mark.parametrize("field", ["user_id", "service_id"])
def test_an_email_is_refused_as_a_principal(field: str) -> None:
    identity = {k: v for k, v in IDENTITY.items() if k != "user_id"} | {
        field: "personne@example.test"
    }
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(identity=identity))


def test_a_tenant_id_outside_the_pattern_is_refused() -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(identity={**IDENTITY, "tenant_id": "tenant a/../b"}))


@pytest.mark.parametrize("length", [7, 65])
def test_correlation_id_length_is_bounded(length: int) -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(identity={**IDENTITY, "correlation_id": "c" * length}))


@pytest.mark.parametrize("length", [8, 64])
def test_correlation_id_accepts_the_boundaries(length: int) -> None:
    job = AgentRunJob.from_payload(_payload(identity={**IDENTITY, "correlation_id": "c" * length}))
    assert len(job.identity.correlation_id) == length


@pytest.mark.parametrize("run_id", ["", "   ", "r" * 65])
def test_run_id_must_be_a_usable_idempotency_key(run_id: str) -> None:
    # Without a run_id the delivery cannot be deduplicated, so it is refused outright.
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(identity={**IDENTITY, "run_id": run_id}))


def test_identity_log_fields_omit_the_user_id() -> None:
    fields = RunIdentity.model_validate(IDENTITY).log_fields()
    assert "user_id" not in fields
    assert fields["caller_kind"] == "user"
    assert set(fields) == {"tenant_id", "correlation_id", "run_id", "job_id", "caller_kind"}


# --------------------------------------------------------------------- budgets

LIMITS = RunLimits(
    max_concurrent_runs=2,
    run_timeout_s=600.0,
    max_tool_calls=10,
    max_graph_steps=30,
    max_node_retries=3,
)


def test_budgets_narrow_to_the_tighter_of_each_field() -> None:
    narrowed = RunBudgets(**BUDGETS).narrow(LIMITS)
    assert narrowed.run_timeout_s == 300.0  # message tighter
    assert narrowed.max_tool_calls == 8  # message tighter
    assert narrowed.max_graph_steps == 20  # message tighter
    assert narrowed.max_concurrent_runs == 2  # never message-controlled


def test_a_message_can_never_widen_the_environment_limits() -> None:
    greedy = RunBudgets(max_tool_calls=99, max_graph_steps=999, run_timeout_seconds=9999)
    narrowed = greedy.narrow(LIMITS)
    assert narrowed.max_tool_calls == LIMITS.max_tool_calls
    assert narrowed.max_graph_steps == LIMITS.max_graph_steps
    assert narrowed.run_timeout_s == LIMITS.run_timeout_s


def test_an_absent_retry_budget_leaves_the_environment_limit_standing() -> None:
    assert RunBudgets(**BUDGETS).narrow(LIMITS).max_node_retries == LIMITS.max_node_retries


def test_a_retry_budget_of_zero_narrows_to_zero() -> None:
    assert RunBudgets(**BUDGETS, max_node_retries=0).narrow(LIMITS).max_node_retries == 0


@pytest.mark.parametrize(
    "override",
    [{"max_tool_calls": 0}, {"max_graph_steps": 0}, {"run_timeout_seconds": 0}],
)
def test_a_non_positive_budget_is_refused(override: dict[str, int]) -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(budgets={**BUDGETS, **override}))


def test_cost_is_carried_for_audit_and_not_enforced_here() -> None:
    # This worker has no meter; the gateway in api/app/llm enforces spend.
    budgets = RunBudgets(**BUDGETS, max_cost_micros=5000)
    assert budgets.log_fields()["budget_max_cost_micros"] == 5000
    assert not hasattr(budgets.narrow(LIMITS), "max_cost_micros")


# ------------------------------------------------------------------- plan_ref


@pytest.mark.parametrize(
    "plan_ref",
    ["http://evil.test/plan", "https://evil.test/plan", "s3://bucket/plan", "//evil.test/plan"],
)
def test_a_url_is_refused_as_a_plan_reference(plan_ref: str) -> None:
    # A URL on the bus is an SSRF target or a credential. Stored references only.
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(plan_ref=plan_ref))


def test_a_stored_reference_is_accepted() -> None:
    assert AgentRunJob.from_payload(_payload(plan_ref="plan/2026/abc")).plan_ref == "plan/2026/abc"


# --------------------------------------------------------------- document_ids


def test_document_references_are_capped() -> None:
    too_many = [f"doc-{i}" for i in range(MAX_DOCUMENT_IDS + 1)]
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(document_ids=too_many))


def test_the_cap_itself_is_accepted() -> None:
    at_cap = [f"doc-{i}" for i in range(MAX_DOCUMENT_IDS)]
    assert len(AgentRunJob.from_payload(_payload(document_ids=at_cap)).document_ids) == 100


@pytest.mark.parametrize("bad", [[""], ["  "], ["d" * 65]])
def test_each_document_reference_is_bounded(bad: list[str]) -> None:
    with pytest.raises(RunContractError):
        AgentRunJob.from_payload(_payload(document_ids=bad))


def test_no_documents_is_allowed() -> None:
    assert AgentRunJob.from_payload(_payload(document_ids=[])).document_ids == ()


# ------------------------------------------------------------------ log fields


def test_job_log_fields_count_documents_rather_than_listing_them() -> None:
    fields = AgentRunJob.from_payload(_payload()).log_fields()
    assert fields["document_count"] == 2
    assert "document_ids" not in fields


def test_no_log_field_name_is_itself_a_forbidden_content_field() -> None:
    fields = AgentRunJob.from_payload(_payload()).log_fields()
    assert not FORBIDDEN_FIELDS.intersection(fields)
