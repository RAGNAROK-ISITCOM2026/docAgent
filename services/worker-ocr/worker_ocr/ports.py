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


class StoredObject(BaseModel):
    """What a write returns: the logical ref, and the digest of the bytes that were written.

    The digest exists because `document_versions_ready_needs_ir` requires `ir_sha256` alongside
    `ir_storage_key`, and nothing downstream of the writer can honestly produce it. Only the
    party that serialised the payload knows the exact bytes; re-serialising the IR later in order
    to hash it would attest to a *reconstruction*, and a digest that does not cover the stored
    body proves nothing about the stored object.

    `sha256` is lower-case hex over the stored body, prefixed `sha256:` to match the wire type the
    internal callback already declares for `source_hash`. There is no default and the field is
    required: a zero hash would turn a missing input into a false claim of integrity.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    object_ref: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    @property
    def digest_hex(self) -> str:
        """The 64 hex characters without the algorithm prefix, for a caller storing raw bytes."""
        return self.sha256.split(":", 1)[1]

    def log_fields(self) -> dict[str, object]:
        # The ref is a derived key (`ir/{document_id}/{version_id}.json`), never a filename.
        return {"object_ref": self.object_ref}


@runtime_checkable
class ObjectStorePort(Protocol):
    """Reads the quarantine prefix with scoped service credentials; writes IR and artefacts."""

    def head(self, object_ref: str, *, tenant_id: TenantId) -> ObjectHead: ...

    def fetch(self, object_ref: str, *, tenant_id: TenantId, max_bytes: int) -> bytes: ...

    def put_json(
        self, object_ref: str, payload: Mapping[str, object], *, tenant_id: TenantId
    ) -> StoredObject: ...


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
    "StoredObject",
]
