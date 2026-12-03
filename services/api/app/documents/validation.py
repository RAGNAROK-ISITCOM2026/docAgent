"""Upload validation: media type, size and page caps, and the declared-vs-sniffed check.

Every refusal is a stable code from the contract, and no message echoes the submitted bytes or the
filename — a filename is personal data in this project.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ..errors import PayloadTooLarge, UnsupportedMediaType, ValidationFailed

ALLOWED_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/tiff",
        "image/webp",
        "text/plain",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)

# Magic bytes, so a renamed executable cannot arrive as `application/pdf`.
_SIGNATURES: Final[tuple[tuple[bytes, str], ...]] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
    (b"RIFF", "image/webp"),
    (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
)

SNIFF_LENGTH: Final[int] = 16


@dataclass(frozen=True, slots=True)
class UploadCaps:
    max_bytes: int
    max_pages: int
    allowed_media_types: frozenset[str] = ALLOWED_MEDIA_TYPES


def sniff_media_type(head: bytes) -> str | None:
    for signature, media_type in _SIGNATURES:
        if head.startswith(signature):
            return media_type
    return None


def validate_media_type(declared: str, head: bytes) -> str:
    """Return the media type to store: the sniffed one, which is the one that is true."""
    normalised = declared.split(";")[0].strip().lower()
    if normalised not in ALLOWED_MEDIA_TYPES:
        raise UnsupportedMediaType(
            "declared media type is not accepted", field="declared_media_type"
        )
    sniffed = sniff_media_type(head)
    if sniffed is None:
        # `text/plain` has no signature; anything else unrecognised is refused.
        if normalised == "text/plain":
            return normalised
        raise UnsupportedMediaType("file content does not match any accepted type", field="file")
    if sniffed != normalised:
        raise UnsupportedMediaType(
            "declared media type does not match file content", field="declared_media_type"
        )
    return sniffed


def validate_size(byte_count: int, caps: UploadCaps) -> None:
    if byte_count <= 0:
        raise ValidationFailed("empty upload", field="file")
    if byte_count > caps.max_bytes:
        raise PayloadTooLarge(
            "file exceeds the configured size cap", limit=caps.max_bytes, observed=byte_count
        )


def validate_declared_size(declared: int, actual: int, caps: UploadCaps) -> None:
    """A declaration smaller than the body is how a cap gets bypassed; both are checked."""
    validate_size(declared, caps)
    validate_size(actual, caps)
    if declared != actual:
        raise ValidationFailed("declared size does not match the body", field="declared_byte_count")


__all__ = [
    "ALLOWED_MEDIA_TYPES",
    "SNIFF_LENGTH",
    "UploadCaps",
    "sniff_media_type",
    "validate_declared_size",
    "validate_media_type",
    "validate_size",
]
