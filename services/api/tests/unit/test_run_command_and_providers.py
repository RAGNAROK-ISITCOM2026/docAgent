"""`PostgresRunCommandRepository` and `PostgresProviderRepository` against a recording connection.

What is pinned: every statement binds the tenant first and runs inside the tenant scope; a row
from another tenant raises instead of being returned; the command is bounded before it reaches
the CHECK; an activation save revokes before it inserts, and deactivation inserts nothing; a
Sensitive authorisation the row cannot attribute is refused rather than persisted half-filled.
Plus the run-command mirror the worker validates (`orchestrator.ports.RunInput`).
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import CorrelationId, RequestContext, Role, RunId, Sensitivity, TenantId
from docagent_shared.errors import TenantIsolationError

from app.composition import PostgresProviderRepository, PostgresRunCommandRepository
from app.errors import ValidationFailed
from app.jobs.run_command import build_run_command, envelope_of
from app.llm.modes import Activation, ProviderMode

TENANT = "00000000-0000-0000-0000-00000000000a"
OTHER = "00000000-0000-0000-0000-00000000000b"
QUESTION = "Quelle est la pénalité de retard ?"


class RecordingConnection:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> None:
        self.statements.append((query, args))

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.statements.append((query, args))
        return list(self.rows)

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield self


class RecordingPool:
    def __init__(self, connection: RecordingConnection) -> None:
        self.connection = connection

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self.connection


def _context() -> RequestContext:
    return RequestContext(
        tenant_id=TenantId(TENANT),
        user_id="user-1",
        roles=frozenset({Role.READER, Role.EDITOR}),
        acl_version="7",
        corpus_id="corpus-1",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("cid-0123456789abcdef"),
    )


def _command(subject: str = QUESTION) -> dict[str, Any]:
    return build_run_command(
        _context(),
        subject=subject,
        document_ids=["doc-1"],
        corpus_id="corpus-1",
        sensitivity=Sensitivity.INTERNAL,
        rag_enabled=True,
        legal_basis="contract",
        purpose="analysis",
    )


# ------------------------------------------------------------------------- run commands


def test_a_command_is_written_inside_the_tenant_scope_with_tenant_first() -> None:
    connection = RecordingConnection([{"tenant_id": TENANT}])
    repository = PostgresRunCommandRepository(RecordingPool(connection))
    asyncio.run(
        repository.insert(
            tenant_id=TENANT,
            run_id="run-1",
            job_id="job-1",
            plan_ref="plan:run-1",
            command=_command(),
        )
    )
    (guc, guc_args), (insert, args) = connection.statements
    assert "set_config" in guc and guc_args == (TENANT,)
    assert "INSERT INTO run_commands" in insert
    assert args[0] == TENANT and args[1] == "run-1"
    assert json.loads(args[4])["request"]["subject_text"] == QUESTION
    assert args[5] == ["editor", "reader"] and args[6] == "7"


def test_an_oversized_command_is_refused_before_any_statement() -> None:
    connection = RecordingConnection()
    repository = PostgresRunCommandRepository(RecordingPool(connection))
    command = _command() | {"padding": "x" * 20_000}
    with pytest.raises(ValidationFailed):
        asyncio.run(
            repository.insert(
                tenant_id=TENANT, run_id="run-1", job_id="job-1", plan_ref="p", command=command
            )
        )
    assert connection.statements == []


def test_a_command_read_from_another_tenant_raises() -> None:
    connection = RecordingConnection([{"tenant_id": OTHER, "payload": json.dumps(_command())}])
    repository = PostgresRunCommandRepository(RecordingPool(connection))
    with pytest.raises(TenantIsolationError):
        asyncio.run(repository.get(filters={"tenant_id": TENANT, "run_id": "run-1"}))


def test_an_unscoped_command_read_raises_before_any_statement() -> None:
    connection = RecordingConnection()
    repository = PostgresRunCommandRepository(RecordingPool(connection))
    with pytest.raises(TenantIsolationError):
        asyncio.run(repository.get(filters={"run_id": "run-1"}))
    assert connection.statements == []


def test_the_envelope_carries_only_the_worker_fields() -> None:
    envelope = envelope_of(_command())
    assert set(envelope) == {"request", "policy", "plan", "roles", "acl_version"}
    assert "doc-1" not in json.dumps(envelope) and "user-1" not in json.dumps(envelope)


# The worker's own field sets (`orchestrator.state.ReportRequest`, `decision.PolicySnapshot`,
# `decision.WorkflowPlan`), restated because that unit is not importable from here. The worker's
# suite validates the SAME literal shape with the real models (test_outputs_and_routing.py).
WORKER_REQUEST = {"subject_text", "language", "top_k", "per_section_evidence"}
WORKER_POLICY = {
    "review_required",
    "rag_enabled",
    "sensitivity",
    "corpus_id",
    "legal_basis",
    "purpose",
    "max_sensitivity",
    "llm_extraction_enabled",
}
WORKER_PLAN = {
    "plan_version",
    "workflow",
    "steps",
    "review_required",
    "review_reason_key",
    "rationale_key",
}


def test_the_stored_command_fits_the_worker_models_and_imposes_review() -> None:
    envelope = envelope_of(_command())
    assert set(envelope["request"]) <= WORKER_REQUEST
    assert set(envelope["policy"]) <= WORKER_POLICY
    assert set(envelope["plan"]) == WORKER_PLAN
    assert envelope["plan"] == {
        "plan_version": 1,
        "workflow": "subject_report",
        "steps": [
            "analyse_subject",
            "retrieve",
            "profile_evidence",
            "select_structure",
            "render_report",
        ],
        "review_required": True,
        "review_reason_key": "review.reason.policy_imposed",
        "rationale_key": "plan.rationale.api_baseline",
    }
    assert envelope["policy"]["review_required"] is True


# --------------------------------------------------------------------- provider activations


def _activation(**overrides: Any) -> Activation:
    return Activation(
        provider_id="anthropic",
        tenant_id=TENANT,
        mode=ProviderMode.PLATFORM_KEY,
        endpoint_url="https://api.anthropic.com",
        active=True,
        confirmed_by="user-admin",
        confirmed_at=datetime(2026, 12, 5, tzinfo=UTC),
        displayed_text_hash="c" * 64,
        dpa_on_file=True,
        region="us",
        retention_days=30,
    ).model_copy(update=overrides)


def test_an_activation_revokes_the_current_row_then_inserts_a_new_one() -> None:
    connection = RecordingConnection([{"tenant_id": TENANT}])
    asyncio.run(PostgresProviderRepository(RecordingPool(connection)).save(_activation()))
    queries = [query for query, _ in connection.statements]
    assert "UPDATE provider_activations" in queries[1]
    assert "INSERT INTO provider_activations" in queries[2]
    insert_args = connection.statements[2][1]
    assert insert_args[0] == TENANT and insert_args[2] == "managed"


def test_a_deactivation_only_revokes() -> None:
    connection = RecordingConnection([{"tenant_id": TENANT}])
    asyncio.run(
        PostgresProviderRepository(RecordingPool(connection)).save(_activation(active=False))
    )
    queries = [query for query, _ in connection.statements]
    assert not any("INSERT" in query for query in queries)


@pytest.mark.parametrize(
    "overrides",
    [{"external_sensitive_authorised": True}, {"region": None}],
    ids=["sensitive_unattributed", "remote_without_region"],
)
def test_an_activation_the_row_cannot_record_honestly_is_refused(
    overrides: dict[str, Any],
) -> None:
    connection = RecordingConnection()
    with pytest.raises(ValidationFailed):
        asyncio.run(
            PostgresProviderRepository(RecordingPool(connection)).save(_activation(**overrides))
        )
    assert connection.statements == []


def test_a_stored_row_reads_back_as_an_active_activation() -> None:
    connection = RecordingConnection(
        [
            {
                "tenant_id": TENANT,
                "provider_id": "anthropic",
                "mode": "managed",
                "region": "us",
                "external_sensitive_authorised": False,
                "activated_at": datetime(2026, 12, 5, tzinfo=UTC),
                "endpoint_url": "https://api.anthropic.com",
                "dpa_on_file": True,
                "displayed_text_hash": "c" * 64,
                "retention_days": 30,
                "confirmed_by": "user-admin",
            }
        ]
    )
    activation = asyncio.run(
        PostgresProviderRepository(RecordingPool(connection)).get(
            tenant_id=TENANT, provider_id="anthropic"
        )
    )
    assert activation is not None
    assert activation.active and activation.mode is ProviderMode.PLATFORM_KEY
    assert activation.endpoint_url == "https://api.anthropic.com"


def test_an_activation_row_from_another_tenant_raises() -> None:
    connection = RecordingConnection([{"tenant_id": OTHER}])
    with pytest.raises(TenantIsolationError):
        asyncio.run(PostgresProviderRepository(RecordingPool(connection)).list(tenant_id=TENANT))
