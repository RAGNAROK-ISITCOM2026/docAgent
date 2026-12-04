"""Content hashes, versions and the provenance contract.

A version is immutable: a new one never mutates an earlier one, and only an explicit, traced GDPR
erasure or rectification may change an original. The hash is what lets a citation prove which bytes
it came from, so a later version cannot silently reinterpret a claim.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from ..errors import ValidationFailed
from .schemas import Provenance

HASH_PREFIX: Final = "sha256:"
_HASH_PATTERN: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
# S3 key layout: the tenant is always the first segment, so a key no tenant scope could produce
# is refused rather than fetched.
_KEY_SEGMENT: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def content_hash(data: bytes) -> str:
    return HASH_PREFIX + hashlib.sha256(data).hexdigest()


def hash_stream(chunks: Iterable[object]) -> str:
    """Hash without holding the whole file: the API plane streams, it does not buffer."""
    digest = hashlib.sha256()
    for chunk in chunks:
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValidationFailed("stream must yield bytes", field="file")
        digest.update(chunk)
    return HASH_PREFIX + digest.hexdigest()


def is_content_hash(value: str) -> bool:
    return bool(_HASH_PATTERN.match(value))


@dataclass(frozen=True, slots=True)
class VersionRecord:
    document_id: str
    version_id: str
    content_hash: str
    created_at: datetime
    supersedes: str | None = None
    # Where this version's Document IR lives, and the digest of the bytes stored there. Both are
    # written by `record_ocr` when the worker reports, and both are needed to *read* the text
    # back: the ref addresses the object, and the digest is what lets the reader prove it got
    # the bytes the worker hashed rather than whatever happens to sit at that key now.
    ir_object_ref: str | None = None
    ir_sha256: str | None = None


def new_version(
    *,
    document_id: str,
    version_id: str,
    data_hash: str,
    created_at: datetime,
    previous: VersionRecord | None = None,
) -> VersionRecord:
    if not is_content_hash(data_hash):
        raise ValidationFailed("content hash is malformed", field="content_hash")
    if previous is not None and previous.document_id != document_id:
        raise ValidationFailed("version chain crosses documents", field="supersedes")
    return VersionRecord(
        document_id=document_id,
        version_id=version_id,
        content_hash=data_hash,
        created_at=created_at,
        supersedes=previous.version_id if previous is not None else None,
    )


def newest_first(versions: list[VersionRecord]) -> list[VersionRecord]:
    return sorted(versions, key=lambda version: version.created_at, reverse=True)


def build_provenance(
    *, document_id: str, version: VersionRecord, page_number: int, block_id: str
) -> Provenance:
    """A citation that cannot be resolved to (version, hash, page, block) is a hard error."""
    if version.document_id != document_id:
        raise ValidationFailed("provenance version belongs to another document", field="version_id")
    if page_number < 1:
        raise ValidationFailed("provenance needs a 1-based page number", field="page_number")
    return Provenance(
        document_id=document_id,
        version_id=version.version_id,
        source_hash=version.content_hash,
        page_number=page_number,
        block_id=block_id,
    )


def object_key(tenant_id: str, *segments: str) -> str:
    """`{tenant_id}/...` with every segment validated: no traversal, no absolute path."""
    parts = (tenant_id, *segments)
    for part in parts:
        if not _KEY_SEGMENT.match(part):
            raise ValidationFailed("object key segment is not allowed", field="object_key")
    return "/".join(parts)


__all__ = [
    "HASH_PREFIX",
    "VersionRecord",
    "build_provenance",
    "content_hash",
    "hash_stream",
    "is_content_hash",
    "new_version",
    "newest_first",
    "object_key",
]
