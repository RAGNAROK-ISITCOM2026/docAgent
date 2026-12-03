"""Protocols for everything outside this package: object storage, the queue, the API callback.

No client is constructed here and none is a dependency. The runtime image injects the real
adapters; the tests inject fakes. That is what lets this unit import and be fully tested with no
broker, no storage and no network.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from docagent_shared.ids import TenantId
from pydantic import BaseModel, ConfigDict, Field


class ObjectHead(BaseModel):
    """Object metadata read before any byte is downloaded, so an oversize upload is refused
    without ever entering the worker's tmpfs.

    There is deliberately no filename field: the API derives `declared_extension` and
    `declared_media_type`, and the original filename never reaches this worker or its logs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    object_ref: str = Field(min_length=1, max_length=512)
    size_bytes: int = Field(ge=0)
    declared_media_type: str | None = None
    declared_extension: str | None = None
    etag: str | None = None
    sensitivity: str | None = None

    def log_fields(self) -> dict[str, object]:
        return {
            "size_bytes": self.size_bytes,
            "media_type": self.declared_media_type,
        }


@runtime_checkable
class ObjectStorePort(Protocol):
    """Reads the quarantine prefix with scoped service credentials; writes IR and artefacts."""

    def head(self, object_ref: str, *, tenant_id: TenantId) -> ObjectHead: ...

    def fetch(self, object_ref: str, *, tenant_id: TenantId, max_bytes: int) -> bytes: ...

    def put_json(
        self, object_ref: str, payload: Mapping[str, object], *, tenant_id: TenantId
    ) -> str: ...


class QueueMessage(BaseModel):
    """One delivery. `body` is the raw JSON of an `ocr.jobs` message: references only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_tag: str
    body: bytes = Field(repr=False)
    redelivered: bool = False


@runtime_checkable
class ConsumerPort(Protocol):
    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None: ...

    def ack(self, delivery_tag: str) -> None: ...

    def nack(self, delivery_tag: str, *, requeue: bool) -> None: ...


@runtime_checkable
class OcrCallbackPort(Protocol):
    """PATCH /internal/v1/documents/{id}/versions/{version_id}/ocr. PostgreSQL stays the source
    of truth; this worker only reports."""

    def report(self, payload: Mapping[str, object]) -> None: ...


__all__ = [
    "ConsumerPort",
    "ObjectHead",
    "ObjectStorePort",
    "OcrCallbackPort",
    "QueueMessage",
]
