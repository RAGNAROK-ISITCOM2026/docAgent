"""The findings and analysis reads: the post-check, the counters, and the stores behind them.

The pre-check (`authorize_subscribe` over the run's documents) is already covered by
`test_run_access_join.py` and the realtime suite, because it is the same call the stream makes.
What is new here is the **post**-check: `assert_evidence_within` compares what came back against
the document set the pre-check actually authorized, and raises rather than filtering.

Why raising matters enough to pin it twice: a finding is an accusation. Dropping the one whose
evidence the caller cannot see would show a reviewer a partial case and present it as the whole
one, and it would hide a store that answered outside its scope while still having read it.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import TenantIsolationError
from docagent_shared.errors import FieldInvariantError
from factories import TENANT_A, make_record

from app.composition import (
    InMemoryAnalysisRepository,
    InMemoryFindingRepository,
    InMemoryRunDocuments,
    PostgresAnalysisRepository,
)
from app.errors import ValidationFailed
from app.jobs.findings import (
    assert_evidence_within,
    count_findings,
    readable_document_ids,
)
from app.jobs.schemas import (
    Analysis,
    AnalysisCoverage,
    Claim,
    ClaimSupport,
    DetectedBy,
    Finding,
    FindingStatus,
    FindingType,
    MissingReason,
    ProducedBy,
    Severity,
)
from app.realtime.authorization import RunAccess

NOW = datetime(2026, 12, 3, 18, 29, tzinfo=UTC)
RUN = "run-1"
HASH = "sha256:" + "a" * 64


def provenance(document_id: str = "doc-1") -> dict[str, object]:
    return {
        "document_id": document_id,
        "version_id": "ver-1",
        "source_hash": HASH,
        "page_number": 3,
        "block_id": "blk-7",
    }


def make_finding(
    *,
    finding_id: str = "find-1",
    severity: Severity = Severity.HIGH,
    status: FindingStatus = FindingStatus.OPEN,
    document_id: str = "doc-1",
    requires_human_review: bool = False,
    review_record_id: str | None = None,
    detected_at: datetime = NOW,
) -> Finding:
    return Finding(
        finding_id=finding_id,
        type=FindingType.INCONSISTENT_AMOUNT,
        severity=severity,
        status=status,
        summary_key="audit.finding.inconsistent_amount",
        evidence=(provenance(document_id),),
        confidence=0.8,
        detected_by=DetectedBy.AUDITOR,
        detected_at=detected_at,
        requires_human_review=requires_human_review,
        review_record_id=review_record_id,
    )


def access_over(*document_ids: str) -> RunAccess:
    return RunAccess(
        run_id=RUN,
        tenant_id=TENANT_A,
        documents=tuple(make_record(resource_id=doc) for doc in document_ids),
        review_required=False,
    )


# --- the post-check -----------------------------------------------------------------------------


def test_evidence_inside_the_authorised_set_passes() -> None:
    assert_evidence_within([make_finding()], access=access_over("doc-1"), run_id=RUN)


def test_evidence_naming_an_unauthorised_document_raises_rather_than_filters() -> None:
    findings = [
        make_finding(finding_id="find-1"),
        make_finding(finding_id="find-2", document_id="doc-other"),
    ]

    with pytest.raises(TenantIsolationError) as excinfo:
        assert_evidence_within(findings, access=access_over("doc-1"), run_id=RUN)
    assert excinfo.value.details["reason_code"] == "evidence_not_authorised"


def test_a_run_with_no_authorised_document_admits_no_finding() -> None:
    """Fail closed: an empty authorised set is not a wildcard."""
    with pytest.raises(TenantIsolationError):
        assert_evidence_within([make_finding()], access=access_over(), run_id=RUN)


def test_the_authorised_set_is_exactly_the_records_the_pre_check_evaluated() -> None:
    assert readable_document_ids(access_over("doc-1", "doc-2")) == frozenset({"doc-1", "doc-2"})


# --- the counters ------------------------------------------------------------------------------


def test_the_counters_are_derived_and_not_taken_from_the_store() -> None:
    """A store reporting its own totals is a store that can report a wrong one."""
    counts = count_findings(
        [
            make_finding(finding_id="f1", severity=Severity.CRITICAL),
            make_finding(finding_id="f2", severity=Severity.LOW),
            make_finding(
                finding_id="f3",
                severity=Severity.LOW,
                status=FindingStatus.DISMISSED,
                review_record_id="rev-1",
            ),
        ]
    )

    assert (counts.total, counts.open, counts.closed) == (3, 2, 1)
    assert (counts.critical, counts.low, counts.info) == (1, 2, 0)


def test_an_empty_page_counts_zero_rather_than_omitting_the_counters() -> None:
    counts = count_findings([])
    assert (counts.total, counts.open, counts.closed, counts.high) == (0, 0, 0, 0)


# --- the Finding wire shape ---------------------------------------------------------------------


def test_a_finding_must_point_at_a_page_and_a_block() -> None:
    """`finding.json`: an accusation with no provenance cannot be checked or contested."""
    with pytest.raises(FieldInvariantError):
        Finding(
            finding_id="find-1",
            type=FindingType.CONTRADICTION,
            severity=Severity.HIGH,
            status=FindingStatus.OPEN,
            summary_key="audit.finding.contradiction",
            evidence=(),
            confidence=0.5,
            detected_by=DetectedBy.AUDITOR,
            detected_at=NOW,
        )


def test_a_finding_may_not_carry_more_than_thirty_two_evidence_locations() -> None:
    """Bounded, so one finding cannot be made arbitrarily large on an 8 GB host."""
    with pytest.raises(FieldInvariantError):
        Finding.model_validate(
            {
                **make_finding().model_dump(mode="json"),
                "evidence": [provenance() for _ in range(33)],
            }
        )


def test_claim_ids_must_be_unique() -> None:
    with pytest.raises(FieldInvariantError):
        Finding.model_validate(
            {**make_finding().model_dump(mode="json"), "claim_ids": ["c-1", "c-1"]}
        )


@pytest.mark.parametrize(
    "status",
    [FindingStatus.RESOLVED, FindingStatus.DISMISSED, FindingStatus.FALSE_POSITIVE],
)
def test_a_closed_finding_is_closed_and_an_open_one_is_not(status: FindingStatus) -> None:
    assert make_finding(status=status, review_record_id="rev-1").is_closed is True
    assert make_finding(status=FindingStatus.OPEN).is_closed is False


def test_a_findings_log_line_carries_no_summary_and_no_note() -> None:
    """CLAUDE.md section 3: never log document content or excerpts."""
    fields = Finding.model_validate(
        {
            **make_finding().model_dump(mode="json"),
            "summary": "the total on page 3 is 1 234,00 EUR",
            "resolution_note": "spoke to the supplier",
        }
    ).log_fields()

    assert "summary" not in fields
    assert "resolution_note" not in fields
    assert fields["severity"] == "high"


# --- the stores ---------------------------------------------------------------------------------


def seeded() -> InMemoryFindingRepository:
    repository = InMemoryFindingRepository()
    repository.add(
        TENANT_A,
        RUN,
        make_finding(finding_id="f-low", severity=Severity.LOW),
        make_finding(finding_id="f-crit", severity=Severity.CRITICAL),
        make_finding(
            finding_id="f-done",
            severity=Severity.MEDIUM,
            status=FindingStatus.RESOLVED,
            review_record_id="rev-1",
        ),
    )
    return repository


def test_the_findings_page_leads_with_the_worst() -> None:
    page = asyncio.run(seeded().list(filters={"tenant_id": TENANT_A, "run_id": RUN}))

    assert [f.finding_id for f in page["items"]] == ["f-crit", "f-done", "f-low"]
    assert page["next_cursor"] is None


@pytest.mark.parametrize(
    ("severity", "status", "expected"),
    [
        ("critical", None, ["f-crit"]),
        (None, "resolved", ["f-done"]),
        ("low", "resolved", []),
    ],
)
def test_the_page_filters_on_severity_and_status(
    severity: str | None, status: str | None, expected: list[str]
) -> None:
    page = asyncio.run(
        seeded().list(
            filters={"tenant_id": TENANT_A, "run_id": RUN}, severity=severity, status=status
        )
    )
    assert [f.finding_id for f in page["items"]] == expected


def test_the_page_is_bounded_and_hands_back_a_cursor() -> None:
    first = asyncio.run(seeded().list(filters={"tenant_id": TENANT_A, "run_id": RUN}, limit=2))
    assert [f.finding_id for f in first["items"]] == ["f-crit", "f-done"]
    assert first["next_cursor"] == "2"

    second = asyncio.run(
        seeded().list(
            filters={"tenant_id": TENANT_A, "run_id": RUN}, limit=2, cursor=first["next_cursor"]
        )
    )
    assert [f.finding_id for f in second["items"]] == ["f-low"]
    assert second["next_cursor"] is None


def test_a_malformed_cursor_is_refused_rather_than_read_as_page_one() -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        asyncio.run(
            seeded().list(filters={"tenant_id": TENANT_A, "run_id": RUN}, cursor="../../etc")
        )
    assert excinfo.value.details["field"] == "cursor"


def test_another_tenant_sees_no_finding_and_an_unscoped_query_raises() -> None:
    repository = seeded()

    assert (
        asyncio.run(repository.list(filters={"tenant_id": "tenant-b", "run_id": RUN}))["items"]
        == []
    )
    with pytest.raises(TenantIsolationError):
        asyncio.run(repository.list(filters={"tenant_id": "", "run_id": RUN}))


def test_an_absent_analysis_is_none_and_not_an_empty_one() -> None:
    """An empty `Analysis` would report full coverage over zero claims."""
    repository = InMemoryAnalysisRepository()
    assert asyncio.run(repository.get(filters={"tenant_id": TENANT_A, "run_id": RUN})) is None

    analysis = Analysis(
        run_id=RUN,
        claims=(
            Claim(
                claim_id="c-1",
                field_key="invoice.total",
                support=ClaimSupport.EXTRACTED,
                citations=(provenance(),),
                confidence=0.9,
                produced_by=ProducedBy.ANALYZER,
                statement="total 1 234,00 EUR",
            ),
        ),
        coverage=AnalysisCoverage(requested=1, extracted=1),
        generated_at=NOW,
    )
    repository.add(TENANT_A, analysis)

    assert asyncio.run(repository.get(filters={"tenant_id": TENANT_A, "run_id": RUN})) == analysis
    assert asyncio.run(repository.get(filters={"tenant_id": "tenant-b", "run_id": RUN})) is None


def test_a_missing_claim_still_carries_the_locations_that_were_searched() -> None:
    """`claim.json`: that is what makes a negative claim falsifiable."""
    claim = Claim(
        claim_id="c-2",
        field_key="contract.end_date",
        support=ClaimSupport.MISSING,
        citations=(provenance(),),
        confidence=0.1,
        produced_by=ProducedBy.ANALYZER,
        missing_reason=MissingReason.NOT_PRESENT,
    )

    assert claim.citations and claim.value is None


def test_a_claim_with_no_citation_is_refused() -> None:
    with pytest.raises(FieldInvariantError):
        Claim(
            claim_id="c-3",
            field_key="invoice.total",
            support=ClaimSupport.EXTRACTED,
            citations=(),
            confidence=0.9,
            produced_by=ProducedBy.ANALYZER,
            statement="total",
        )


def test_the_run_index_is_tenant_scoped_and_refuses_an_unscoped_query() -> None:
    index = InMemoryRunDocuments()
    index.add(TENANT_A, "doc-1", RUN)
    index.add(TENANT_A, "doc-1", RUN)  # idempotent

    assert asyncio.run(index.runs_for_document(tenant_id=TENANT_A, document_id="doc-1")) == [RUN]
    assert asyncio.run(index.runs_for_document(tenant_id="tenant-b", document_id="doc-1")) == []
    with pytest.raises(TenantIsolationError):
        asyncio.run(index.runs_for_document(tenant_id="  ", document_id="doc-1"))


class _AnalysisConnection:
    """One asyncpg connection's worth of surface: the GUC execute, a transaction, one fetch."""

    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row
        self.queries: list[str] = []

    async def execute(self, _query: str, *_args: Any) -> None:
        return None

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield

    async def fetch(self, query: str, *_args: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        return [self.row]


class _AnalysisPool:
    def __init__(self, connection: _AnalysisConnection) -> None:
        self.connection = connection

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self.connection


@pytest.mark.parametrize(
    "filters",
    [{"run_id": RUN}, {"document_id": "doc-1"}],
    ids=["by_run", "by_document"],
)
def test_a_stored_analysis_row_builds_an_analysis_with_its_timestamp(
    filters: dict[str, str],
) -> None:
    """Regression: neither read selected a timestamp, so `Analysis` (which requires
    `generated_at`) failed validation and both analysis routes answered 500."""
    connection = _AnalysisConnection(
        {
            "tenant_id": TENANT_A,
            "run_id": RUN,
            "claims": "[]",
            "coverage": '{"requested": 0}',
            "language": "fr",
            "generated_at": NOW,
        }
    )
    repository = PostgresAnalysisRepository(_AnalysisPool(connection))

    analysis = asyncio.run(repository.get(filters={"tenant_id": TENANT_A, **filters}))

    assert analysis is not None
    assert analysis.run_id == RUN
    assert analysis.generated_at == NOW
    # `run_analyses` has no `generated_at` column; the row's write time is `created_at`.
    assert "created_at AS generated_at" in connection.queries[0]
