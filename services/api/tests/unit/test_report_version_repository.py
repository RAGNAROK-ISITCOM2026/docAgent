"""`PostgresReportVersionRepository` against a recording connection.

Pinned: every statement runs in the tenant scope with the tenant bound first; a version-1 row
written by the run-outputs route (`decisions = []`) reads back with every section pending, as
`jobs.patches.initial_version` would build it; a patched version round-trips with its attribution;
an insert that lands no row (the primary key already holds that version) is a 409; a row from
another tenant raises rather than being returned.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared.errors import TenantIsolationError

from app.composition import PostgresReportVersionRepository
from app.errors import Conflict
from app.jobs.patches import apply_patch, initial_version
from app.jobs.schemas import (
    BlockDecision,
    BlockPatch,
    Report,
    ReportPatchRequest,
    ReportSection,
    ReportVersionOrigin,
)

TENANT = "00000000-0000-0000-0000-00000000000a"
OTHER = "00000000-0000-0000-0000-00000000000b"
RUN = "run-0123456789abcdef"
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
SCOPE = {"tenant_id": TENANT, "run_id": RUN}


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


def _report() -> Report:
    return Report(
        run_id=RUN,
        structure_id="subject_report",
        sections=(
            ReportSection(
                section_id="s1",
                kind="summary",
                title_key="report.section.summary",
                status="supported",
            ),
            ReportSection(
                section_id="s2", kind="risks", title_key="report.section.risks", status="supported"
            ),
        ),
        generated_at=NOW,
    )


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "tenant_id": TENANT,
        "run_id": RUN,
        "version": 1,
        "origin": "generated",
        "parent_version": None,
        "report": _report().model_dump_json(),
        "decisions": "[]",
        "created_at": NOW,
        "restored_from": None,
        "decided_by": None,
        "reason_key": None,
        "note": None,
        "patch_id": None,
    }
    row.update(overrides)
    return row


def test_version_one_from_the_outputs_route_reads_back_all_pending() -> None:
    connection = RecordingConnection([_row()])
    repository = PostgresReportVersionRepository(RecordingPool(connection))

    head = asyncio.run(repository.head(filters=SCOPE))

    assert head is not None
    assert head.origin is ReportVersionOrigin.GENERATED
    assert [(d.section_id, d.decision) for d in head.decisions] == [
        ("s1", BlockDecision.PENDING),
        ("s2", BlockDecision.PENDING),
    ]
    # The tenant GUC first, then the read bound to the tenant before anything else.
    assert connection.statements[0][1] == (TENANT,)
    assert connection.statements[1][1][:2] == (TENANT, RUN)


def test_a_patched_version_is_appended_with_its_attribution() -> None:
    connection = RecordingConnection([{"tenant_id": TENANT}])
    repository = PostgresReportVersionRepository(RecordingPool(connection))
    head = initial_version(_report(), created_at=NOW)
    nextv = apply_patch(
        head,
        ReportPatchRequest(
            base_version=1,
            decisions=(
                BlockPatch(
                    section_id="s2", decision="rejected", reason_key="editor.section.rejected"
                ),
            ),
            reason_key="editor.patch.reason.saved",
        ),
        decided_by="user-1",
        decided_at=NOW,
        patch_id="patch-0123456789abcdef",
    )

    asyncio.run(repository.append(filters=SCOPE, version=nextv))

    query, args = connection.statements[-1]
    assert "INSERT INTO report_versions" in query
    assert args[:5] == (TENANT, RUN, 2, "patched", 1)
    assert args[9:] == ("user-1", "editor.patch.reason.saved", None, "patch-0123456789abcdef")
    decisions = {d["section_id"]: d["decision"] for d in json.loads(args[6])}
    assert decisions == {"s1": "pending", "s2": "rejected"}


def test_the_round_trip_restores_the_patched_version() -> None:
    head = initial_version(_report(), created_at=NOW)
    nextv = apply_patch(
        head,
        ReportPatchRequest(
            base_version=1,
            decisions=(BlockPatch(section_id="s1", decision="accepted", reason_key="editor.ok"),),
            reason_key="editor.patch.reason.saved",
        ),
        decided_by="user-1",
        decided_at=NOW,
        patch_id="patch-aa",
    )
    row = _row(
        version=2,
        origin="patched",
        parent_version=1,
        decisions=json.dumps([d.model_dump(mode="json") for d in nextv.decisions]),
        decided_by="user-1",
        reason_key="editor.patch.reason.saved",
        patch_id="patch-aa",
    )
    repository = PostgresReportVersionRepository(RecordingPool(RecordingConnection([row])))

    read = asyncio.run(repository.get(filters=SCOPE, version=2))

    assert read == nextv.model_copy(update={"created_at": NOW})


def test_an_insert_that_lands_no_row_is_a_conflict() -> None:
    repository = PostgresReportVersionRepository(RecordingPool(RecordingConnection([])))
    with pytest.raises(Conflict):
        asyncio.run(
            repository.append(filters=SCOPE, version=initial_version(_report(), created_at=NOW))
        )


def test_a_row_from_another_tenant_raises() -> None:
    repository = PostgresReportVersionRepository(
        RecordingPool(RecordingConnection([_row(tenant_id=OTHER)]))
    )
    with pytest.raises(TenantIsolationError):
        asyncio.run(repository.list(filters=SCOPE))


def test_an_unscoped_read_is_refused_before_any_statement() -> None:
    connection = RecordingConnection([_row()])
    repository = PostgresReportVersionRepository(RecordingPool(connection))
    with pytest.raises(TenantIsolationError):
        asyncio.run(repository.head(filters={"run_id": RUN}))
    assert connection.statements == []
