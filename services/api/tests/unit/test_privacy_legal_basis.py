"""No registered legal basis and purpose -> the corpus stays blocked.

The gate in force used to be `bool(legal_basis_ref)`: an uploader typed any string and the corpus
left quarantine. These tests pin the replacement - the reference has to resolve to an active entry
registered by *this* tenant for *this* document type, covering the purpose.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from docagent_shared import CorpusBlockedError

from app.errors import ValidationFailed
from app.privacy.legal_basis import (
    FORBIDDEN_PURPOSES,
    PERMITTED_PURPOSES,
    Art6Basis,
    InMemoryLegalBasisRegistry,
    LegalBasisEntry,
    Purpose,
    legal_basis_satisfied,
    resolve_basis,
)
from app.privacy.service import assert_upload_allowed, legal_basis_present

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TENANT = "tenant-a"


def entry(**overrides: object) -> LegalBasisEntry:
    fields: dict[str, object] = {
        "tenant_id": TENANT,
        "document_type": "invoice",
        "basis_ref": "lb-1",
        "basis": Art6Basis.CONTRACT,
        "purposes": frozenset({Purpose.ANALYSIS, Purpose.SEARCH}),
        "registered_at": NOW,
    }
    fields.update(overrides)
    return LegalBasisEntry(**fields)  # type: ignore[arg-type]


def registry(*entries: LegalBasisEntry) -> InMemoryLegalBasisRegistry:
    reg = InMemoryLegalBasisRegistry()
    for item in entries:
        reg.register(item)
    return reg


def satisfied(reg: InMemoryLegalBasisRegistry, ref: object, **kwargs: object) -> bool:
    options: dict[str, object] = {
        "tenant_id": TENANT,
        "document_type": "invoice",
        "basis_ref": ref,
        "now": NOW,
    }
    options.update(kwargs)
    # Async since 0016: the register is read per upload so a withdrawal bites at once.
    return asyncio.run(legal_basis_satisfied(reg, **options))  # type: ignore[arg-type]


def test_a_registered_reference_passes_the_gate() -> None:
    assert satisfied(registry(entry()), "lb-1")


def test_an_arbitrary_client_string_no_longer_passes() -> None:
    """The defect: any non-empty string used to satisfy the gate."""
    assert not satisfied(registry(entry()), "whatever-the-client-typed")


def test_an_absent_reference_blocks_the_corpus() -> None:
    assert not satisfied(registry(entry()), None)
    assert not satisfied(registry(entry()), "")
    assert not satisfied(registry(entry()), "   ")


def test_an_empty_register_blocks_every_upload() -> None:
    """Fail closed: a tenant that registered nothing processes nothing."""
    assert not satisfied(registry(), "lb-1")


def test_another_tenants_reference_does_not_resolve() -> None:
    """Inter-tenant: a basis registered by tenant A is meaningless for tenant B."""
    reg = registry(entry())
    assert not satisfied(reg, "lb-1", tenant_id="tenant-b")


def test_a_reference_registered_for_another_document_type_does_not_resolve() -> None:
    assert not satisfied(registry(entry()), "lb-1", document_type="medical_record")


def test_a_withdrawn_basis_stops_processing() -> None:
    """Art. 7(3): withdrawal stops processing from the moment it is recorded."""
    reg = registry(entry(basis=Art6Basis.CONSENT, consent_proof_ref="consent-1"))
    assert satisfied(reg, "lb-1")
    reg.withdraw(tenant_id=TENANT, document_type="invoice", basis_ref="lb-1", at=NOW)
    assert not satisfied(reg, "lb-1", now=NOW + timedelta(seconds=1))


def test_a_withdrawal_scheduled_in_the_future_still_allows_processing_now() -> None:
    reg = registry(entry(basis=Art6Basis.CONSENT, consent_proof_ref="consent-1"))
    reg.withdraw(
        tenant_id=TENANT, document_type="invoice", basis_ref="lb-1", at=NOW + timedelta(days=5)
    )
    assert satisfied(reg, "lb-1")


def test_consent_without_a_proof_reference_cannot_be_registered() -> None:
    """Art. 7(1): consent that cannot be demonstrated is not consent."""
    with pytest.raises(ValidationFailed):
        entry(basis=Art6Basis.CONSENT, consent_proof_ref=None)


def test_a_purpose_outside_the_permitted_set_cannot_be_registered() -> None:
    """Analysis, search, correction, export. No training, no advertising, no cross-tenant reuse."""
    with pytest.raises(ValidationFailed):
        entry(purposes=frozenset({"training"}))  # type: ignore[arg-type]


def test_a_basis_with_no_purpose_cannot_be_registered() -> None:
    """A legal basis without a purpose is half a decision, and half is blocked."""
    with pytest.raises(ValidationFailed):
        entry(purposes=frozenset())


def test_a_purpose_the_entry_does_not_cover_blocks_the_corpus() -> None:
    reg = registry(entry(purposes=frozenset({Purpose.ANALYSIS})))
    assert satisfied(reg, "lb-1", purpose=Purpose.ANALYSIS)
    assert not satisfied(reg, "lb-1", purpose=Purpose.EXPORT)


def test_the_forbidden_purposes_are_disjoint_from_the_permitted_ones() -> None:
    """A careless edit that permits training must fail the build."""
    assert not {p.value for p in PERMITTED_PURPOSES} & FORBIDDEN_PURPOSES


def test_resolve_basis_raises_corpus_blocked_with_a_reason_code() -> None:
    with pytest.raises(CorpusBlockedError) as excinfo:
        asyncio.run(
            resolve_basis(
                registry(),
                tenant_id=TENANT,
                document_type="invoice",
                basis_ref="lb-1",
                purpose=Purpose.ANALYSIS,
                now=NOW,
            )
        )
    assert excinfo.value.details["reason_code"] == "basis_not_registered"


def test_the_block_never_quotes_the_reference_or_the_document_type_as_free_text() -> None:
    """The error reaches a client and a log line: codes and identifiers only."""
    secret_ref = "lb-contains-a-filename-invoice-2026-jane-doe.pdf"
    with pytest.raises(CorpusBlockedError) as excinfo:
        asyncio.run(
            resolve_basis(
                registry(),
                tenant_id=TENANT,
                document_type="invoice",
                basis_ref=secret_ref,
                purpose=Purpose.ANALYSIS,
                now=NOW,
            )
        )
    rendered = str(excinfo.value) + str(excinfo.value.details)
    assert "jane-doe" not in rendered and secret_ref not in rendered


def test_the_upload_gate_has_a_caller_and_refuses_an_unregistered_tenant() -> None:
    """`assert_upload_allowed` is the call site `assert_basis_present` never had."""
    with pytest.raises(CorpusBlockedError) as excinfo:
        asyncio.run(
            assert_upload_allowed(
                registry(),
                tenant_id=TENANT,
                document_type="invoice",
                basis_ref="lb-1",
                now=NOW,
            )
        )
    assert excinfo.value.details["reason_code"] == "no_legal_basis"


def test_the_upload_gate_returns_the_registered_entry_on_success() -> None:
    resolved = asyncio.run(
        assert_upload_allowed(
            registry(entry()),
            tenant_id=TENANT,
            document_type="invoice",
            basis_ref="lb-1",
            now=NOW,
        )
    )
    assert resolved.basis is Art6Basis.CONTRACT
    assert resolved.covers(Purpose.ANALYSIS)


def test_legal_basis_present_is_the_boolean_the_quarantine_gate_needs() -> None:
    """Drop-in for `legal_basis_present=bool(legal_basis_ref)` in documents/router.py."""
    assert asyncio.run(
        legal_basis_present(
            registry(entry()), tenant_id=TENANT, document_type="invoice", basis_ref="lb-1", now=NOW
        )
    )
    assert not asyncio.run(
        legal_basis_present(
            registry(entry()), tenant_id=TENANT, document_type="invoice", basis_ref="lb-9", now=NOW
        )
    )


def test_an_unregistered_basis_keeps_the_document_in_quarantine() -> None:
    """End to end with the real gate: no basis -> QUARANTINED / NO_LEGAL_BASIS."""
    from app.documents.quarantine import AntivirusVerdict, QuarantineReason, evaluate_gate
    from app.documents.schemas import DocumentState

    present = asyncio.run(
        legal_basis_present(
            registry(), tenant_id=TENANT, document_type="invoice", basis_ref="lb-1", now=NOW
        )
    )
    result = evaluate_gate(
        verdict=AntivirusVerdict.CLEAN,
        legal_basis_present=present,
        declared_sensitivity="internal",
    )
    assert result.state is DocumentState.QUARANTINED
    assert result.reason is QuarantineReason.NO_LEGAL_BASIS


# ---------------------------------------------------------- the corpus gate (lead's B-2 ruling)


class FakeCorpusTypes:
    """`CorpusDocumentTypePort`. The tenant's corpus -> document-type configuration."""

    def __init__(self, mapping: dict[tuple[str, str], str]) -> None:
        self.mapping = mapping

    async def document_type_for(self, *, tenant_id: str, corpus_id: str) -> str | None:
        return self.mapping.get((tenant_id, corpus_id))


CORPUS_TYPES = FakeCorpusTypes({(TENANT, "corpus-main"): "invoice"})


def corpus_allowed(reg: InMemoryLegalBasisRegistry, **kwargs: object) -> bool:
    from app.privacy.service import corpus_legal_basis_present

    options: dict[str, object] = {
        "tenant_id": TENANT,
        "corpus_id": "corpus-main",
        "basis_ref": "lb-1",
        "now": NOW,
    }
    options.update(kwargs)
    return asyncio.run(corpus_legal_basis_present(reg, CORPUS_TYPES, **options))  # type: ignore[arg-type]


def test_the_corpus_gate_resolves_the_document_type_server_side() -> None:
    """The client supplies `corpus_id`; it never selects the basis that gates its own upload."""
    assert corpus_allowed(registry(entry()))


def test_an_unconfigured_corpus_blocks_the_upload() -> None:
    """Fail closed: a corpus with no document type has no registered basis."""
    assert not corpus_allowed(registry(entry()), corpus_id="corpus-unknown")


def test_a_corpus_from_another_tenant_does_not_resolve() -> None:
    assert not corpus_allowed(registry(entry()), tenant_id="tenant-b")


def test_the_corpus_gate_still_requires_a_resolvable_basis_reference() -> None:
    """Resolving the document type is the first half; the reference must still resolve."""
    assert not corpus_allowed(registry(entry()), basis_ref="whatever-the-client-typed")
    assert not corpus_allowed(registry(entry()), basis_ref=None)
    assert not corpus_allowed(registry(), basis_ref="lb-1")


def test_the_corpus_gate_raises_corpus_blocked_in_its_strict_form() -> None:
    import asyncio

    from app.privacy.service import corpus_upload_allowed

    with pytest.raises(CorpusBlockedError) as excinfo:
        asyncio.run(
            corpus_upload_allowed(
                registry(entry()),
                CORPUS_TYPES,
                tenant_id=TENANT,
                corpus_id="corpus-unknown",
                basis_ref="lb-1",
                now=NOW,
            )
        )
    assert excinfo.value.details["reason_code"] == "no_legal_basis"


def test_the_corpus_gate_returns_the_registered_entry_on_success() -> None:
    import asyncio

    from app.privacy.service import corpus_upload_allowed

    resolved = asyncio.run(
        corpus_upload_allowed(
            registry(entry()),
            CORPUS_TYPES,
            tenant_id=TENANT,
            corpus_id="corpus-main",
            basis_ref="lb-1",
            now=NOW,
        )
    )
    assert resolved.document_type == "invoice"
