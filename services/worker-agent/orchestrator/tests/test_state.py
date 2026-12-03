"""Supervisor state: immutable, versioned, and never a vector for personal data in logs."""

from __future__ import annotations

import pytest
from docagent_shared.errors import FieldInvariantError
from docagent_shared.evidence import EvidencePack, EvidenceProfile
from docagent_shared.report import Report, ReportStructure
from docagent_shared.subject import Subject
from pydantic import ValidationError

from orchestrator.errors import PlanValidationError
from orchestrator.state import (
    STATE_VERSION,
    NodeTrace,
    ReportRequest,
    RunLimits,
    RunStatus,
    SupervisorState,
)

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL


def test_state_is_versioned_and_starts_pending(state: SupervisorState) -> None:
    assert state.state_version == STATE_VERSION
    assert state.status is RunStatus.PENDING
    assert state.steps_used == 0
    assert state.trace == ()


def test_state_is_frozen(state: SupervisorState) -> None:
    with pytest.raises(ValidationError):
        state.status = RunStatus.COMPLETED


def test_advance_returns_a_new_state(state: SupervisorState, subject: Subject) -> None:
    advanced = state.advance(subject=subject)
    assert advanced is not state
    assert state.subject is None
    assert advanced.subject == subject


def test_advance_rejects_an_unknown_field(state: SupervisorState) -> None:
    with pytest.raises(PlanValidationError):
        state.advance(permissions=["platform_admin"])


def test_record_counts_the_attempt_as_a_step(state: SupervisorState) -> None:
    trace = NodeTrace(node="retrieve", status="error", attempt=1, duration_ms=12)
    recorded = state.record(trace)
    assert recorded.steps_used == 1
    assert recorded.trace == (trace,)


def test_repr_hides_every_text_bearing_field(
    state: SupervisorState,
    subject: Subject,
    pack: EvidencePack,
    structure: ReportStructure,
    report: Report,
) -> None:
    filled = state.advance(subject=subject, evidence=pack, structure=structure, report=report)
    rendered = repr(filled)
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    assert "run-1" in rendered


def test_request_repr_hides_the_subject_text() -> None:
    request = ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr")
    assert SUBJECT_SENTINEL not in repr(request)


def test_request_refuses_an_empty_subject() -> None:
    # FieldInvariantError, not ValidationError: the rejected value must not reach a traceback.
    with pytest.raises(FieldInvariantError):
        ReportRequest(subject_text="   ")


def test_log_fields_are_identifiers_counts_and_status(
    state: SupervisorState, pack: EvidencePack, profile: EvidenceProfile
) -> None:
    fields = state.advance(evidence=pack, profile=profile).log_fields()
    assert set(fields) == {
        "state_version",
        "run_id",
        "correlation_id",
        "tenant_id",
        "corpus_id",
        "acl_version",
        "role_count",
        "status",
        "steps_used",
        "tool_calls_used",
        "review_required",
        "chunk_count",
        "section_count",
        # The agent plane adds counters only. The set stays exact so a field carrying a claim
        # statement, a section body or a finding message cannot be added without failing here.
        "workflow",
        "claim_count",
        "finding_count",
        "written_section_count",
        "agent_step_count",
    }
    rendered = repr(fields)
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered


def test_limits_come_from_the_environment() -> None:
    limits = RunLimits.from_env(
        {
            "AGENT_MAX_CONCURRENT_RUNS": "3",
            "AGENT_RUN_TIMEOUT_SECONDS": "90",
            "AGENT_MAX_TOOL_CALLS": "7",
            "AGENT_MAX_GRAPH_STEPS": "9",
            "AGENT_MAX_NODE_RETRIES": "1",
        }
    )
    assert (limits.max_concurrent_runs, limits.run_timeout_s) == (3, 90.0)
    assert (limits.max_tool_calls, limits.max_graph_steps, limits.max_node_retries) == (7, 9, 1)


def test_limits_fall_back_to_the_capacity_defaults() -> None:
    limits = RunLimits.from_env({})
    assert limits.max_concurrent_runs == 2
    assert limits.run_timeout_s == 600.0
    assert limits.max_tool_calls == 25
    assert limits.max_graph_steps >= len(("analyse", "retrieve", "profile", "select", "render"))


def test_limits_refuse_a_non_positive_bound() -> None:
    with pytest.raises(ValidationError):
        RunLimits.from_env({"AGENT_MAX_GRAPH_STEPS": "0"})
    with pytest.raises(ValidationError):
        RunLimits.from_env({"AGENT_RUN_TIMEOUT_SECONDS": "-1"})
