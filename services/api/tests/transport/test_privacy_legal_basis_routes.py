from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from transport_harness import TENANT_A, build_app, edge_headers, make_client

from app.privacy.legal_basis import Purpose, legal_basis_satisfied

PATH = "/api/v1/privacy/legal-basis/invoice/lb-2026"
REGISTRATION = {
    "basis": "contract",
    "purposes": ["analysis", "search"],
}


def _client() -> TestClient:
    return make_client(build_app())


def test_tenant_admin_can_register_and_read_an_immutable_entry() -> None:
    client = _client()

    created = client.put(PATH, json=REGISTRATION, headers=edge_headers())
    repeated = client.put(PATH, json=REGISTRATION, headers=edge_headers())
    read = client.get(PATH, headers=edge_headers())

    assert created.status_code == 200
    assert created.json()["document_type"] == "invoice"
    assert created.json()["basis_ref"] == "lb-2026"
    assert repeated.json() == created.json()
    assert read.json() == created.json()


def test_registration_cannot_overwrite_a_basis_reference() -> None:
    client = _client()
    client.put(PATH, json=REGISTRATION, headers=edge_headers())

    response = client.put(
        PATH,
        json={"basis": "legal_obligation", "purposes": ["analysis"]},
        headers=edge_headers(),
    )

    assert response.status_code == 409


def test_only_tenant_admin_can_change_or_read_the_register() -> None:
    client = _client()

    write = client.put(PATH, json=REGISTRATION, headers=edge_headers(groups="editor"))
    read = client.get(PATH, headers=edge_headers(groups="reader"))

    assert write.status_code == 403
    assert read.status_code == 403


def test_consent_requires_proof_and_rejects_unknown_fields() -> None:
    client = _client()

    missing_proof = client.put(
        PATH,
        json={"basis": "consent", "purposes": ["analysis"]},
        headers=edge_headers(),
    )
    extra_field = client.put(
        PATH,
        json={**REGISTRATION, "tenant_id": TENANT_A},
        headers=edge_headers(),
    )

    assert missing_proof.status_code == 422
    assert extra_field.status_code == 422


def test_withdrawal_is_monotonic_and_blocks_future_upload_gate_checks() -> None:
    app = build_app()
    client = make_client(app)
    client.put(PATH, json=REGISTRATION, headers=edge_headers())

    withdrawn = client.delete(PATH, headers=edge_headers())
    repeated = client.delete(PATH, headers=edge_headers())
    allowed = asyncio.run(
        legal_basis_satisfied(
            app.state.legal_basis_registry,
            tenant_id=TENANT_A,
            document_type="invoice",
            basis_ref="lb-2026",
            purpose=Purpose.ANALYSIS,
            now=datetime.now(UTC),
        )
    )

    assert withdrawn.status_code == 200
    assert withdrawn.json()["withdrawn_at"] is not None
    assert repeated.json() == withdrawn.json()
    assert not allowed


def test_another_tenant_cannot_read_the_entry() -> None:
    client = _client()
    client.put(PATH, json=REGISTRATION, headers=edge_headers())

    response = client.get(PATH, headers=edge_headers(user="user-b"))

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"
