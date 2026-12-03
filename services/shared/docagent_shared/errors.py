"""Typed errors. Every one carries a stable `code` used verbatim in the API error envelope."""

from __future__ import annotations

from typing import Any, ClassVar


class DocAgentError(Exception):
    code: ClassVar[str] = "docagent_error"

    def __init__(self, message: str | None = None, /, **details: Any) -> None:
        # `message` and `details` reach logs and HTTP responses: identifiers, counts and codes only.
        self.message: str = message or self.code
        self.details: dict[str, Any] = dict(details)
        super().__init__(self.message)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"

    def as_envelope(self, correlation_id: str) -> dict[str, Any]:
        """The `{code, message, correlation_id, details?}` envelope the API plane returns."""
        envelope: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "correlation_id": correlation_id,
        }
        if self.details:
            envelope["details"] = dict(self.details)
        return envelope


class AuthorizationError(DocAgentError):
    code: ClassVar[str] = "authorization_denied"


class TenantIsolationError(DocAgentError):
    code: ClassVar[str] = "tenant_isolation_violation"


class CorpusBlockedError(DocAgentError):
    code: ClassVar[str] = "corpus_blocked"


class RetrievalBudgetError(DocAgentError):
    code: ClassVar[str] = "retrieval_budget_exceeded"


class NoEvidenceError(DocAgentError):
    code: ClassVar[str] = "no_evidence"


class ChunkingError(DocAgentError):
    code: ClassVar[str] = "chunking_failed"


class EmbeddingError(DocAgentError):
    code: ClassVar[str] = "embedding_failed"


class EmbeddingBudgetError(DocAgentError):
    code: ClassVar[str] = "embedding_budget_exceeded"


class StructureSelectionError(DocAgentError):
    code: ClassVar[str] = "structure_selection_failed"


class RenderError(DocAgentError):
    code: ClassVar[str] = "render_failed"


class FieldInvariantError(DocAgentError):
    # Raised instead of ValueError on fields holding personal data: a pydantic ValidationError
    # echoes the rejected input, which would put document text or a user question in a traceback.
    code: ClassVar[str] = "field_invariant_violated"


__all__ = [
    "AuthorizationError",
    "ChunkingError",
    "CorpusBlockedError",
    "DocAgentError",
    "EmbeddingBudgetError",
    "EmbeddingError",
    "FieldInvariantError",
    "NoEvidenceError",
    "RenderError",
    "RetrievalBudgetError",
    "StructureSelectionError",
    "TenantIsolationError",
]
