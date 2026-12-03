"""Typed export failures. Each carries a stable `code`; details hold identifiers and counts only."""

from __future__ import annotations

from typing import ClassVar

from docagent_shared.errors import DocAgentError


class ExportError(DocAgentError):
    code: ClassVar[str] = "export_failed"


class ExportForbiddenError(ExportError):
    """ACL refused, or the document is frozen (art. 18/21): an export is never partially allowed."""

    code: ClassVar[str] = "export_forbidden"


class CitationResolutionError(ExportError):
    """A claim whose citation cannot resolve to (document, version, hash, page, block).

    This is the product invariant, so it is an error and never a dropped reference: an export
    that silently loses provenance is indistinguishable from an invented claim.
    """

    code: ClassVar[str] = "citation_unresolved"


class ExportBudgetError(ExportError):
    """A bound was exceeded. The export fails whole; a renderer never truncates to fit."""

    code: ClassVar[str] = "export_budget_exceeded"


class RendererUnavailableError(ExportError):
    """The requested format needs a capability this deployment does not have installed."""

    code: ClassVar[str] = "export_renderer_unavailable"


__all__ = [
    "CitationResolutionError",
    "ExportBudgetError",
    "ExportError",
    "ExportForbiddenError",
    "RendererUnavailableError",
]
