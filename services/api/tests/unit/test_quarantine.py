"""The quarantine gate. Every path that is not a clean verdict plus a legal basis stays closed."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from docagent_shared import Role, Sensitivity
from factories import make_context

from app.documents.antivirus import scan_or_unavailable
from app.documents.quarantine import (
    AntivirusVerdict,
    QuarantineReason,
    evaluate_gate,
    may_transition,
)
from app.documents.schemas import DocumentState, UploadDeclaration
from app.documents.service import accept_upload
from app.policy.quotas import DEFAULT_POLICY

PDF = b"%PDF-1.7\n" + b"x" * 64


@pytest.mark.parametrize(
    "verdict",
    [
        None,
        "",
        "unknown-verdict",
        AntivirusVerdict.PENDING,
        AntivirusVerdict.UNAVAILABLE,
        AntivirusVerdict.ERROR,
    ],
)
def test_no_clean_verdict_keeps_the_document_quarantined(
    verdict: AntivirusVerdict | str | None,
) -> None:
    result = evaluate_gate(verdict=verdict, legal_basis_present=True)
    assert result.state is DocumentState.QUARANTINED
    assert not result.released and not result.may_publish_ocr_job


def test_scanner_unavailable_raises_an_operational_alert() -> None:
    result = evaluate_gate(verdict=AntivirusVerdict.UNAVAILABLE, legal_basis_present=True)
    assert result.reason is QuarantineReason.SCANNER_UNAVAILABLE
    assert result.operational_alert


def test_infected_is_rejected_not_quarantined() -> None:
    result = evaluate_gate(verdict=AntivirusVerdict.INFECTED, legal_basis_present=True)
    assert result.state is DocumentState.REJECTED and not result.released


def test_clean_without_legal_basis_stays_quarantined() -> None:
    result = evaluate_gate(verdict=AntivirusVerdict.CLEAN, legal_basis_present=False)
    assert result.state is DocumentState.QUARANTINED
    assert result.reason is QuarantineReason.NO_LEGAL_BASIS


def test_clean_with_legal_basis_is_accepted() -> None:
    result = evaluate_gate(verdict=AntivirusVerdict.CLEAN, legal_basis_present=True)
    assert result.state is DocumentState.ACCEPTED and result.may_publish_ocr_job


@pytest.mark.parametrize("declared", [None, "", "wat", "Personal"])
def test_unknown_sensitivity_is_treated_as_sensitive(declared: object) -> None:
    result = evaluate_gate(
        verdict=AntivirusVerdict.CLEAN, legal_basis_present=True, declared_sensitivity=declared
    )
    assert result.sensitivity is Sensitivity.SENSITIVE


def test_declared_sensitivity_is_honoured_when_known() -> None:
    result = evaluate_gate(
        verdict=AntivirusVerdict.CLEAN, legal_basis_present=True, declared_sensitivity="internal"
    )
    assert result.sensitivity is Sensitivity.INTERNAL


def test_erased_is_terminal() -> None:
    assert not may_transition(DocumentState.ERASED, DocumentState.READY)


def test_quarantine_cannot_jump_straight_to_ready() -> None:
    assert not may_transition(DocumentState.QUARANTINED, DocumentState.READY)


def test_scanner_timeout_becomes_unavailable() -> None:
    class HangingScanner:
        async def scan(self, object_key: str) -> AntivirusVerdict:
            await asyncio.sleep(5)
            return AntivirusVerdict.CLEAN

    verdict = asyncio.run(scan_or_unavailable(HangingScanner(), "key", timeout_seconds=0.01))
    assert verdict is AntivirusVerdict.UNAVAILABLE


def test_scanner_error_becomes_unavailable() -> None:
    class BrokenScanner:
        async def scan(self, object_key: str) -> AntivirusVerdict:
            raise ConnectionError("scanner down")

    assert asyncio.run(scan_or_unavailable(BrokenScanner(), "key")) is AntivirusVerdict.UNAVAILABLE


def test_accept_upload_without_a_verdict_does_not_release(now: datetime) -> None:
    declaration = UploadDeclaration(
        corpus_id="corpus-main",
        declared_media_type="application/pdf",
        declared_byte_count=len(PDF),
    )
    accepted = accept_upload(
        make_context(roles={Role.EDITOR}),
        declaration,
        head=PDF[:16],
        data=PDF,
        quota_policy=DEFAULT_POLICY,
        verdict=None,
        legal_basis_present=True,
        document_id="doc-1",
        version_id="v-1",
        now=now,
    )
    assert accepted.state is DocumentState.QUARANTINED
    assert accepted.sensitivity is Sensitivity.SENSITIVE
    assert not accepted.publish_ocr_job
    assert accepted.content_hash.startswith("sha256:")
