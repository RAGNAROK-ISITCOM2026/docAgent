"""rag — chunking, embeddings, filtered retrieval, reranking, budgeting and Evidence Packs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .budget import apply_budget
from .evidence import (
    build_evidence_pack,
    profile_evidence,
    section_chunks,
    with_section_assignments,
)
from .reranking import rerank

if TYPE_CHECKING:  # the siblings below are imported lazily, see __getattr__
    from .chunking import chunk_document
    from .embeddings import embed_chunks
    from .filters import build_filters
    from .retrieval import assert_tenant_isolation, retrieve

_LAZY: dict[str, str] = {
    "chunk_document": "chunking",
    "embed_chunks": "embeddings",
    "retrieve": "retrieval",
    "assert_tenant_isolation": "retrieval",
    "build_filters": "filters",
}

__all__ = [
    "apply_budget",
    "assert_tenant_isolation",
    "build_evidence_pack",
    "build_filters",
    "chunk_document",
    "embed_chunks",
    "profile_evidence",
    "rerank",
    "retrieve",
    "section_chunks",
    "with_section_assignments",
]


def __getattr__(name: str) -> Any:
    """Resolve the indexing and retrieval entry points on first use, so importing one part of
    the package never drags in the others' optional dependencies."""
    module_name = _LAZY.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    return getattr(import_module(f".{module_name}", __name__), name)


def __dir__() -> list[str]:
    return sorted(__all__)
