"""Typed identifiers shared by every DocAgent module; opaque strings, never parsed for meaning."""

from __future__ import annotations

from typing import NewType

TenantId = NewType("TenantId", str)
DocumentId = NewType("DocumentId", str)
VersionId = NewType("VersionId", str)
ChunkId = NewType("ChunkId", str)
RunId = NewType("RunId", str)
CorrelationId = NewType("CorrelationId", str)

__all__ = [
    "ChunkId",
    "CorrelationId",
    "DocumentId",
    "RunId",
    "TenantId",
    "VersionId",
]
