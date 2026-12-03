"""Upload caps and media-type validation. No message may echo the file or its name."""

from __future__ import annotations

from datetime import datetime

import pytest
from docagent_shared import Role
from factories import make_context

from app.documents.quarantine import AntivirusVerdict
from app.documents.schemas import UploadDeclaration
from app.documents.service import accept_upload
from app.documents.validation import (
    UploadCaps,
    sniff_media_type,
    validate_declared_size,
    validate_media_type,
    validate_size,
)
from app.errors import PageLimitExceeded, PayloadTooLarge, UnsupportedMediaType, ValidationFailed
from app.policy.quotas import DEFAULT_POLICY, QuotaPolicy, enforce_upload_caps

CAPS = UploadCaps(max_bytes=1024, max_pages=10)
PDF = b"%PDF-1.7\n" + b"x" * 64


def test_size_within_cap_passes() -> None:
    validate_size(512, CAPS)


def test_size_over_cap_is_payload_too_large() -> None:
    with pytest.raises(PayloadTooLarge) as excinfo:
        validate_size(2048, CAPS)
    assert excinfo.value.code == "payload_too_large"
    assert excinfo.value.details == {"limit": 1024, "observed": 2048}


def test_empty_upload_is_refused() -> None:
    with pytest.raises(ValidationFailed):
        validate_size(0, CAPS)


def test_declared_size_must_match_the_body() -> None:
    # Under-declaring the size is how a cap gets bypassed.
    with pytest.raises(ValidationFailed):
        validate_declared_size(10, 512, CAPS)


def test_page_cap_is_enforced() -> None:
    with pytest.raises(PageLimitExceeded):
        enforce_upload_caps(DEFAULT_POLICY, byte_count=10, page_count=DEFAULT_POLICY.max_pages + 1)


def test_media_type_must_be_on_the_allowlist() -> None:
    with pytest.raises(UnsupportedMediaType):
        validate_media_type("application/x-msdownload", PDF)


def test_declared_type_must_match_the_bytes() -> None:
    # A renamed executable declared as a PDF is refused on content, not on its name.
    with pytest.raises(UnsupportedMediaType):
        validate_media_type("application/pdf", b"MZ\x90\x00payload")


def test_sniffing_recognises_a_pdf() -> None:
    assert sniff_media_type(PDF) == "application/pdf"


def test_upload_error_details_never_contain_the_filename_or_bytes() -> None:
    with pytest.raises(UnsupportedMediaType) as excinfo:
        validate_media_type("application/pdf", b"MZ\x90\x00secret-salary.xlsx")
    rendered = str(excinfo.value.details)
    assert "secret-salary" not in rendered and "xlsx" not in rendered


def test_accept_upload_enforces_caps_before_any_gate(now: datetime) -> None:
    context = make_context(roles={Role.EDITOR})
    tiny_policy = QuotaPolicy(
        limits={}, windows={}, max_file_bytes=16, max_pages=2, max_run_duration_seconds=60
    )
    declaration = UploadDeclaration(
        corpus_id="corpus-main",
        declared_media_type="application/pdf",
        declared_byte_count=len(PDF),
    )
    with pytest.raises(PayloadTooLarge):
        accept_upload(
            context,
            declaration,
            head=PDF[:16],
            data=PDF,
            quota_policy=tiny_policy,
            verdict=AntivirusVerdict.CLEAN,
            legal_basis_present=True,
            document_id="doc-1",
            version_id="v-1",
            now=now,
        )


def test_upload_requires_the_editor_role(now: datetime) -> None:
    from docagent_shared import AuthorizationError

    declaration = UploadDeclaration(
        corpus_id="corpus-main",
        declared_media_type="application/pdf",
        declared_byte_count=len(PDF),
    )
    with pytest.raises(AuthorizationError):
        accept_upload(
            make_context(roles={Role.READER}),
            declaration,
            head=PDF[:16],
            data=PDF,
            quota_policy=DEFAULT_POLICY,
            verdict=AntivirusVerdict.CLEAN,
            legal_basis_present=True,
            document_id="doc-1",
            version_id="v-1",
            now=now,
        )
