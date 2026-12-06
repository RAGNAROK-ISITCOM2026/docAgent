"""Protocols for everything outside this library. No implementation, no client construction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .context import RequestContext
from .evidence import ScoredChunk


class EmbeddingDescriptor(BaseModel):
    # `protected_namespaces=()`: `model_id` is the right domain word and pydantic reserves `model_`.
    model_config = ConfigDict(frozen=True, extra="forbid", protected_namespaces=())

    model_id: str
    dimension: int = Field(ge=1)
    provider: str
    version: str

    @field_validator("model_id", "provider", "version")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        return value


@runtime_checkable
class EmbeddingPort(Protocol):
    # Every stored vector records the model that produced it, so a reindex can detect staleness.
    def describe(self) -> EmbeddingDescriptor: ...

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]: ...


@runtime_checkable
class VectorStorePort(Protocol):
    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]: ...


@runtime_checkable
class PassageSearchPort(Protocol):
    """Text search over passages, for a backend that ranks without vectors (e.g. BM25).

    The same contract as `VectorStorePort.search`: `filters` is the full filter set from
    `rag.filters.build_filters` and must be applied INSIDE the search, every key understood or
    the call refused. Scores are in [0, 1] so `min_score` means the same thing for both backends.
    """

    def describe(self) -> str: ...

    def search_text(
        self,
        query: str,
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]: ...


@runtime_checkable
class LoggerPort(Protocol):
    # Implementations receive identifiers, counts and durations only; never content.
    def info(self, event: str, **fields: object) -> None: ...

    def warn(self, event: str, **fields: object) -> None: ...

    def error(self, event: str, **fields: object) -> None: ...


@runtime_checkable
class ClockPort(Protocol):
    def now(self) -> datetime: ...


__all__ = [
    "ClockPort",
    "EmbeddingDescriptor",
    "EmbeddingPort",
    "LoggerPort",
    "PassageSearchPort",
    "VectorStorePort",
]
