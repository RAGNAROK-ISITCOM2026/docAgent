"""Fakes for every port, plus personal-data sentinels the logs must never contain."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared.context import RequestContext, Role
from docagent_shared.errors import StructureSelectionError
from docagent_shared.evidence import (
    Chunk,
    EvidencePack,
    EvidenceProfile,
    Provenance,
    ScoredChunk,
    SectionAssignment,
    Sensitivity,
)
from docagent_shared.ids import (
    ChunkId,
    CorrelationId,
    DocumentId,
    RunId,
    TenantId,
    VersionId,
)
from docagent_shared.report import (
    RenderedSection,
    Report,
    ReportStructure,
    SectionKind,
    SectionSpec,
    SectionStatus,
)
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

from agents.base.contract import (
    AgentOutcome,
    AgentUsage,
    Claim,
    ClaimSupport,
    DetectedBy,
    Finding,
    FindingStatus,
    FindingType,
    OutcomeStatus,
    ProducedBy,
    Severity,
)
from orchestrator.decision import PolicySnapshot, WorkflowName, WorkflowPlan
from orchestrator.nodes import (
    AuditedClaims,
    ExtractedClaims,
    Ports,
    RetrievedEvidence,
    SectionDraft,
    SectionVerdict,
    StepContext,
)
from orchestrator.state import (
    ReportRequest,
    RunLimits,
    SectionVerification,
    SupervisorState,
    WrittenSection,
)

# If any of these strings reaches a log field, the privacy rule is broken.
SUBJECT_SENTINEL = "SUBJECT-TEXT-SENTINEL-must-never-be-logged"
CHUNK_SENTINEL = "CHUNK-TEXT-SENTINEL-must-never-be-logged"
BODY_SENTINEL = "SECTION-BODY-SENTINEL-must-never-be-logged"
FILENAME_SENTINEL = "contrat-salarie-2024.pdf"
EMAIL_SENTINEL = "personne@example.test"
# A claim statement and a finding message are document-derived prose, so they belong in the same
# sweep as a chunk excerpt. Added with the agent plane: those two fields are the new way content
# could reach a log line.
CLAIM_SENTINEL = "CLAIM-STATEMENT-SENTINEL-must-never-be-logged"
FINDING_SENTINEL = "FINDING-MESSAGE-SENTINEL-must-never-be-logged"

PERSONAL_DATA_SENTINELS = (
    SUBJECT_SENTINEL,
    CHUNK_SENTINEL,
    BODY_SENTINEL,
    FILENAME_SENTINEL,
    EMAIL_SENTINEL,
    CLAIM_SENTINEL,
    FINDING_SENTINEL,
)


class RecordingLogger:
    """LoggerPort fake that keeps every call so a test can audit the fields."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.calls.append(("info", event, dict(fields)))

    def warn(self, event: str, **fields: object) -> None:
        self.calls.append(("warn", event, dict(fields)))

    def error(self, event: str, **fields: object) -> None:
        self.calls.append(("error", event, dict(fields)))

    def rendered(self) -> str:
        return " | ".join(f"{e}:{f!r}" for _, e, f in self.calls)


class FixedClock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


class FakeMonotonic:
    """Controllable wall-clock source so a deadline test needs no sleep."""

    def __init__(self, start: float = 0.0, step: float = 0.0) -> None:
        self.value = start
        self.step = step

    def __call__(self) -> float:
        current = self.value
        self.value += self.step
        return current

    def tick(self, seconds: float) -> None:
        self.value += seconds


@pytest.fixture
def logger() -> RecordingLogger:
    return RecordingLogger()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 12, 2, 10, 0, tzinfo=UTC))


@pytest.fixture
def ctx() -> RequestContext:
    return RequestContext(
        tenant_id=TenantId("tenant-a"),
        user_id="user-1",
        roles=frozenset({Role.READER}),
        acl_version="acl-7",
        corpus_id="corpus-1",
        run_id=RunId("run-1"),
        correlation_id=CorrelationId("corr-1"),
    )


@pytest.fixture
def policy() -> PolicySnapshot:
    return PolicySnapshot(review_required=False, rag_enabled=True, sensitivity=Sensitivity.INTERNAL)


@pytest.fixture
def subject() -> Subject:
    return Subject(
        text=SUBJECT_SENTINEL,
        language="fr",
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        entities=("clause", "duree"),
        confidence=0.82,
    )


@pytest.fixture
def pack(subject: Subject, clock: FixedClock) -> EvidencePack:
    provenance = Provenance(
        document_id=DocumentId("doc-1"),
        version_id=VersionId("ver-1"),
        content_hash="sha256:" + "a" * 64,
        page=3,
        block_id="b-9",
    )
    chunk = Chunk(
        chunk_id=ChunkId("chunk-1"),
        tenant_id=TenantId("tenant-a"),
        text=f"{CHUNK_SENTINEL} {FILENAME_SENTINEL} {EMAIL_SENTINEL}",
        provenance=provenance,
        token_count=120,
        sensitivity=Sensitivity.INTERNAL,
    )
    return EvidencePack(
        subject=subject,
        chunks=(ScoredChunk(chunk=chunk, score=0.71),),
        retrieved_at=clock.now(),
        corpus_id="corpus-1",
        truncated=False,
    )


@pytest.fixture
def profile() -> EvidenceProfile:
    return EvidenceProfile(
        chunk_count=1,
        distinct_documents=1,
        chunks_with_dates=0,
        numeric_dense_chunks=0,
        max_score=0.71,
        languages=frozenset({"fr"}),
    )


@pytest.fixture
def section_spec() -> SectionSpec:
    return SectionSpec(
        section_id="s-findings",
        kind=SectionKind.FINDINGS,
        title_key="report.section.findings",
        required=True,
        min_evidence=1,
        max_tokens=800,
    )


@pytest.fixture
def structure(section_spec: SectionSpec) -> ReportStructure:
    return ReportStructure(
        structure_id="struct-1",
        template_id="tpl.summarize.general",
        sections=(section_spec,),
        intent=SubjectIntent.SUMMARIZE,
        domain=SubjectDomain.GENERAL,
        rationale_key="plan.rationale.subject_report",
        adapted=(),
    )


@pytest.fixture
def report(structure: ReportStructure, pack: EvidencePack, clock: FixedClock) -> Report:
    section = RenderedSection(
        spec=structure.sections[0],
        body=BODY_SENTINEL,
        citations=(pack.chunks[0].chunk.provenance,),
        status=SectionStatus.SUPPORTED,
    )
    return Report(
        structure=structure,
        sections=(section,),
        generated_at=clock.now(),
        run_id=RunId("run-1"),
    )


@pytest.fixture
def limits() -> RunLimits:
    return RunLimits(
        max_concurrent_runs=2,
        run_timeout_s=600.0,
        max_tool_calls=25,
        max_graph_steps=12,
        max_node_retries=2,
    )


@pytest.fixture
def plan() -> WorkflowPlan:
    from orchestrator.decision import CANONICAL_STEPS

    return WorkflowPlan(
        workflow=WorkflowName.SUBJECT_REPORT,
        steps=CANONICAL_STEPS,
        review_required=False,
        rationale_key="plan.rationale.subject_report",
    )


@pytest.fixture
def monotonic() -> FakeMonotonic:
    return FakeMonotonic()


# Mirrors agents.structurer.lexicons.resolve_query_terms: a key plus a language, or it raises.
FAKE_QUERY_TERMS: dict[str, dict[str, tuple[str, ...]]] = {
    "dates_and_events": {
        "fr": ("dates", "echeances", "evenements"),
        "en": ("dates", "deadlines", "events"),
    },
    "findings": {"fr": ("constats", "conclusions"), "en": ("findings", "conclusions")},
}


def fake_resolve_query_terms(key: str, *, language: str) -> tuple[str, ...]:
    name = key.removeprefix("structurer.query.")
    by_language = FAKE_QUERY_TERMS.get(name)
    if by_language is None:
        raise StructureSelectionError("unknown evidence_query key")
    terms = by_language.get(language)
    if terms is None:
        raise StructureSelectionError("no lexicon for language")
    return terms


# --------------------------------------------------------------------------- agent-port fakes
#
# Each fake stands in for one `run_agent` invocation. They return the orchestrator-level result
# types, exactly as the real adapters in `default_ports()` do, so a node test exercises the node's
# own logic — the review floor, the fan-in merge, the demotion rule — and not an agent's.


def ok_outcome(*, needs_review: bool = False, tool_calls: int = 0) -> AgentOutcome:
    return AgentOutcome(
        status=OutcomeStatus.OK,
        usage=AgentUsage(duration_ms=3, tool_calls=tool_calls, retries=0),
        needs_review=needs_review,
    )


def refused_outcome(reason_key: str, *, needs_review: bool = True) -> AgentOutcome:
    return AgentOutcome(
        status=OutcomeStatus.REFUSED,
        usage=AgentUsage(duration_ms=1),
        reason_key=reason_key,
        needs_review=needs_review,
    )


@pytest.fixture
def claim(pack: EvidencePack, section_spec: SectionSpec) -> Claim:
    """One extracted claim, allocated to the fixture structure's only section by its field key."""
    return Claim(
        claim_id="claim-1",
        field_key=f"section.{section_spec.kind.value}",
        support=ClaimSupport.EXTRACTED,
        citations=(pack.chunks[0].chunk.provenance,),
        confidence=0.88,
        produced_by=ProducedBy.ANALYZER,
        statement=CLAIM_SENTINEL,
    )


@pytest.fixture
def finding(clock: FixedClock, pack: EvidencePack) -> Finding:
    return Finding(
        finding_id="finding-1",
        type=FindingType.UNSUPPORTED_STATEMENT,
        severity=Severity.HIGH,
        status=FindingStatus.OPEN,
        summary_key="auditor.finding.unsupported_statement",
        detected_by=DetectedBy.RULE,
        evidence=(pack.chunks[0].chunk.provenance,),
        confidence=0.9,
        claim_ids=("claim-1",),
        requires_human_review=True,
        # `summary` is the document-derived prose field; the sentinel proves it stays out of logs.
        summary=FINDING_SENTINEL,
        detected_at=clock.now(),
    )


@pytest.fixture
def agent_ports(
    pack: EvidencePack,
    claim: Claim,
    finding: Finding,
) -> dict[str, object]:
    """The five agent ports as fakes, keyed by their `Ports` field name."""

    def retrieve_evidence(
        subject: Any,
        *,
        step: StepContext,
        top_k: Any,
        section_ids: Any = (),
        per_section: Any = None,
    ) -> RetrievedEvidence:
        return RetrievedEvidence(pack=pack, outcome=ok_outcome(tool_calls=0))

    def extract_claims(
        *, step: StepContext, subject: Any, pack: Any, field_keys: Any
    ) -> ExtractedClaims:
        return ExtractedClaims(claims=(claim,), outcome=ok_outcome(), extracted=1)

    def audit_claims(
        *, step: StepContext, claims: Any, pack: Any, mandatory_field_keys: Any = ()
    ) -> AuditedClaims:
        return AuditedClaims(
            findings=(finding,),
            outcome=ok_outcome(needs_review=True),
            requires_human_review=True,
            checks_run=5,
        )

    def write_section(
        *, step: StepContext, section: Any, structure_id: Any, claims: Any, pack: Any
    ) -> SectionDraft:
        return SectionDraft(
            written=WrittenSection(
                section=RenderedSection(
                    spec=section,
                    body=f"{BODY_SENTINEL} [1]",
                    citations=(pack.chunks[0].chunk.provenance,),
                    status=SectionStatus.SUPPORTED,
                ),
                claim_ids=tuple(c.claim_id for c in claims),
            ),
            outcome=ok_outcome(),
        )

    def verify_section(
        *,
        step: StepContext,
        section_id: Any,
        body: Any,
        claims: Any,
        citations: Any,
        pack: Any,
    ) -> SectionVerdict:
        return SectionVerdict(
            verification=SectionVerification(
                section_id=section_id,
                status="supported",
                supported=len(claims),
                claims=tuple(claims),
            ),
            outcome=ok_outcome(),
        )

    return {
        "retrieve_evidence": retrieve_evidence,
        "extract_claims": extract_claims,
        "audit_claims": audit_claims,
        "write_section": write_section,
        "verify_section": verify_section,
    }


@pytest.fixture
def ports(
    subject: Subject,
    pack: EvidencePack,
    profile: EvidenceProfile,
    structure: ReportStructure,
    report: Report,
    logger: RecordingLogger,
    clock: FixedClock,
    monotonic: FakeMonotonic,
    agent_ports: dict[str, object],
) -> Ports:
    return Ports(
        **agent_ports,  # type: ignore[arg-type]
        analyse_subject=lambda text, *, language=None: subject,
        retrieve=lambda subj, *, ctx, top_k: pack,
        profile_evidence=lambda evidence_pack: profile,
        with_section_assignments=lambda evidence_pack, section_ids, *, per_section=None: (
            evidence_pack.model_copy(
                update={
                    "assignments": tuple(
                        SectionAssignment(
                            section_id=section_id,
                            chunk_ids=tuple(
                                scored.chunk.chunk_id
                                for scored in evidence_pack.chunks[:per_section]
                            ),
                        )
                        for section_id in section_ids
                    )
                }
            )
        ),
        select_structure=lambda subj, *, available, logger: structure,
        resolve_query_terms=fake_resolve_query_terms,
        refine_evidence=lambda evidence_pack, *, subject, query_terms, ctx, top_k: evidence_pack,
        render_report=lambda struct, *, pack, ctx: report,
        logger=logger,
        clock=clock,
        monotonic=monotonic,
    )


@pytest.fixture
def state(
    ctx: RequestContext, policy: PolicySnapshot, plan: WorkflowPlan, limits: RunLimits
) -> SupervisorState:
    return SupervisorState(
        ctx=ctx,
        policy=policy,
        plan=plan,
        limits=limits,
        request=ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr", top_k=5),
    )
