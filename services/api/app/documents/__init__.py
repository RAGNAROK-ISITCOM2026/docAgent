"""documents — lifecycle, versions, provenance and the quarantine gate."""

from .quarantine import AntivirusVerdict, QuarantineReason, evaluate_gate
from .schemas import Document, DocumentAccepted, DocumentPage, DocumentState, UploadDeclaration
from .service import (
    AcceptedUpload,
    DocumentRepository,
    DocumentRow,
    accept_upload,
    list_documents,
    list_versions,
    read_document,
)
from .versions import VersionRecord, build_provenance, content_hash, object_key

__all__ = [
    "AcceptedUpload",
    "AntivirusVerdict",
    "Document",
    "DocumentAccepted",
    "DocumentPage",
    "DocumentRepository",
    "DocumentRow",
    "DocumentState",
    "QuarantineReason",
    "UploadDeclaration",
    "VersionRecord",
    "accept_upload",
    "build_provenance",
    "content_hash",
    "evaluate_gate",
    "list_documents",
    "list_versions",
    "object_key",
    "read_document",
]
