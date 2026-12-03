"""docagent-shared: the domain types and ports every DocAgent unit agrees on."""

from __future__ import annotations

from .context import CONTENT_ROLES, RequestContext, Role
from .errors import (
    AuthorizationError,
    ChunkingError,
    CorpusBlockedError,
    DocAgentError,
    EmbeddingBudgetError,
    EmbeddingError,
    FieldInvariantError,
    NoEvidenceError,
    RenderError,
    RetrievalBudgetError,
    StructureSelectionError,
    TenantIsolationError,
)
from .evidence import (
    Chunk,
    EvidencePack,
    EvidenceProfile,
    Provenance,
    ScoredChunk,
    SectionAssignment,
    Sensitivity,
)
from .ids import ChunkId, CorrelationId, DocumentId, RunId, TenantId, VersionId
from .ports import (
    ClockPort,
    EmbeddingDescriptor,
    EmbeddingPort,
    LoggerPort,
    VectorStorePort,
)
from .report import (
    RenderedSection,
    Report,
    ReportStructure,
    SectionKind,
    SectionSpec,
    SectionStatus,
    compute_structure_id,
)
from .subject import LOW_CONFIDENCE_THRESHOLD, Subject, SubjectDomain, SubjectIntent

__version__ = "0.1.0"

__all__ = [
    "CONTENT_ROLES",
    "LOW_CONFIDENCE_THRESHOLD",
    "AuthorizationError",
    "Chunk",
    "ChunkId",
    "ChunkingError",
    "ClockPort",
    "CorpusBlockedError",
    "CorrelationId",
    "DocAgentError",
    "DocumentId",
    "EmbeddingBudgetError",
    "EmbeddingDescriptor",
    "EmbeddingError",
    "EmbeddingPort",
    "EvidencePack",
    "EvidenceProfile",
    "FieldInvariantError",
    "LoggerPort",
    "NoEvidenceError",
    "Provenance",
    "RenderError",
    "RenderedSection",
    "Report",
    "ReportStructure",
    "RequestContext",
    "RetrievalBudgetError",
    "Role",
    "RunId",
    "ScoredChunk",
    "SectionAssignment",
    "SectionKind",
    "SectionSpec",
    "SectionStatus",
    "Sensitivity",
    "StructureSelectionError",
    "Subject",
    "SubjectDomain",
    "SubjectIntent",
    "TenantId",
    "TenantIsolationError",
    "VectorStorePort",
    "VersionId",
    "__version__",
    "compute_structure_id",
]
