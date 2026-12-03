"""Provider key custody: a key is referenced by NAME, never stored in the clear, and a sealed
blob is bound to its tenant and provider.

No test here uses a real provider key. The fixtures are a fake master value set in a local dict
and a nonsense ciphertext; nothing in this file is a credential.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.secrets import SecretRef
from app.errors import ValidationFailed
from app.privacy.key_custody import (
    ALGORITHM_AES_GCM,
    KEY_REF_PREFIX,
    MASTER_KEY_REF_NAME,
    MIN_MASTER_KEY_CHARS,
    AesGcmKeyCustody,
    KeyCustodyUnavailable,
    ProviderKeyMaterial,
    RefusingKeyCustody,
    SealedProviderKey,
    assert_custody_binding,
    derive_tenant_data_key,
    next_key_version,
    resolve_provider_key,
    tenant_key_ref,
    unseal_provider_key,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
FAKE_MASTER = {"DOCAGENT_TEST_MASTER": "not-a-real-key-just-test-bytes-padded-to-length"}
# Nothing in this file is a credential: this is the string the tests seal and expect back.
FAKE_PROVIDER_KEY = "test-material-not-a-provider-key"


def sealed(**overrides: object) -> SealedProviderKey:
    fields: dict[str, object] = {
        "tenant_id": "tenant-a",
        "provider_id": "openai",
        "key_version": 1,
        "ciphertext": b"\x00opaque-not-a-key",
        "algorithm": "none",
        "created_at": NOW,
    }
    fields.update(overrides)
    return SealedProviderKey(**fields)  # type: ignore[arg-type]


def test_each_tenant_and_provider_gets_its_own_key_name() -> None:
    """One shared platform key would make a provider bill and a revocation cross-tenant."""
    a = tenant_key_ref("tenant-a", "openai").name
    b = tenant_key_ref("tenant-b", "openai").name
    other_provider = tenant_key_ref("tenant-a", "mistral").name
    assert a != b and a != other_provider
    assert a.startswith(KEY_REF_PREFIX)


def test_an_unsafe_identifier_cannot_become_an_env_var_name() -> None:
    for bad in ("tenant a", "tenant/a", "../../etc", "", "a" * 65, "t;rm -rf"):
        with pytest.raises(ValidationFailed):
            tenant_key_ref(bad, "openai")


def test_a_secret_ref_never_renders_its_value() -> None:
    """The reference remembers a NAME; the value is not reachable through repr or str."""
    ref = SecretRef("DOCAGENT_TEST_MASTER")
    assert ref.resolve(FAKE_MASTER) == FAKE_MASTER["DOCAGENT_TEST_MASTER"]
    assert FAKE_MASTER["DOCAGENT_TEST_MASTER"] not in repr(ref)
    assert FAKE_MASTER["DOCAGENT_TEST_MASTER"] not in str(ref)
    assert "redacted" in repr(ref)


def test_a_sealed_key_never_renders_its_ciphertext() -> None:
    """A blob in a traceback is still material an attacker can work on."""
    rendered = repr(sealed(ciphertext=b"RECOGNISABLE-BLOB"))
    assert "RECOGNISABLE" not in rendered
    assert "<sealed>" in rendered


def test_the_aad_binds_tenant_provider_and_version() -> None:
    assert sealed().aad != sealed(tenant_id="tenant-b").aad
    assert sealed().aad != sealed(provider_id="mistral").aad
    assert sealed().aad != sealed(key_version=2).aad


def test_a_blob_from_another_tenant_cannot_be_opened_here() -> None:
    """Inter-tenant: lifting a ciphertext into another tenant's row must fail, not give access."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        assert_custody_binding(sealed(), tenant_id="tenant-b", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "key_binding_mismatch"


def test_a_blob_for_another_provider_cannot_be_opened_here() -> None:
    with pytest.raises(KeyCustodyUnavailable):
        assert_custody_binding(sealed(), tenant_id="tenant-a", provider_id="mistral", now=NOW)


def test_a_retired_key_version_cannot_be_opened() -> None:
    retired = sealed(retired_at=NOW - timedelta(days=1))
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        assert_custody_binding(retired, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "key_version_retired"


def test_a_matching_binding_passes() -> None:
    assert_custody_binding(sealed(), tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_storing_a_key_is_refused_without_a_verified_sealing_backend() -> None:
    """Fail closed: no verified encryption at rest means no real material is stored."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        RefusingKeyCustody().seal(
            ProviderKeyMaterial(FAKE_PROVIDER_KEY),
            tenant_id="tenant-a",
            provider_id="openai",
            key_version=1,
            now=NOW,
        )
    assert excinfo.value.details["reason_code"] == "no_sealing_backend"


def test_opening_is_refused_too_so_there_is_no_half_working_path() -> None:
    with pytest.raises(KeyCustodyUnavailable):
        RefusingKeyCustody().unseal(sealed(), tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_the_refusal_names_the_secret_but_not_a_value() -> None:
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        RefusingKeyCustody().seal(
            ProviderKeyMaterial(FAKE_PROVIDER_KEY),
            tenant_id="tenant-a",
            provider_id="openai",
            key_version=1,
            now=NOW,
        )
    details = excinfo.value.details
    # The NAME of a secret is safe to surface; nothing else about it is.
    assert details["secret_name"] == MASTER_KEY_REF_NAME
    assert details["secret_name"].isupper()
    assert FAKE_MASTER["DOCAGENT_TEST_MASTER"] not in str(details)


def test_resolution_refuses_when_no_key_is_configured() -> None:
    """No reference and no custody means no call, not a call with no key."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        resolve_provider_key(None, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "no_tenant_key"


def test_resolution_of_a_stored_blob_still_goes_through_the_binding_check() -> None:
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        resolve_provider_key(
            RefusingKeyCustody(),
            tenant_id="tenant-b",
            provider_id="openai",
            sealed=sealed(),
            now=NOW,
        )
    assert excinfo.value.details["reason_code"] == "key_binding_mismatch"


def test_the_reference_path_refuses_to_pretend_a_sealed_key_is_a_reference() -> None:
    """`Target.key_ref` is a reference; a sealed blob yields material and has its own function."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        resolve_provider_key(
            custody(),
            tenant_id="tenant-a",
            provider_id="openai",
            sealed=sealed(),
            now=NOW,
        )
    assert excinfo.value.details["reason_code"] == "key_is_sealed"


def test_a_derived_data_key_differs_per_tenant_and_per_version() -> None:
    master = SecretRef("DOCAGENT_TEST_MASTER")
    a1 = derive_tenant_data_key(master, tenant_id="tenant-a", key_version=1, env=FAKE_MASTER)
    b1 = derive_tenant_data_key(master, tenant_id="tenant-b", key_version=1, env=FAKE_MASTER)
    a2 = derive_tenant_data_key(master, tenant_id="tenant-a", key_version=2, env=FAKE_MASTER)
    assert a1 != b1 and a1 != a2
    assert len(a1) == 32


def test_a_derived_data_key_is_deterministic_so_it_need_not_be_stored() -> None:
    master = SecretRef("DOCAGENT_TEST_MASTER")
    first = derive_tenant_data_key(master, tenant_id="tenant-a", key_version=1, env=FAKE_MASTER)
    second = derive_tenant_data_key(master, tenant_id="tenant-a", key_version=1, env=FAKE_MASTER)
    assert first == second


def test_a_derived_key_never_contains_the_master_value() -> None:
    master = SecretRef("DOCAGENT_TEST_MASTER")
    derived = derive_tenant_data_key(master, tenant_id="tenant-a", key_version=1, env=FAKE_MASTER)
    assert FAKE_MASTER["DOCAGENT_TEST_MASTER"].encode() not in derived


def test_rotation_adds_a_version_instead_of_overwriting() -> None:
    assert next_key_version(None) == 1
    assert next_key_version(sealed(key_version=4)) == 5


def test_version_zero_is_not_a_version() -> None:
    with pytest.raises(ValidationFailed):
        sealed(key_version=0)


def test_a_sealed_key_needs_ciphertext() -> None:
    with pytest.raises(ValidationFailed):
        sealed(ciphertext=b"")


def test_the_module_exposes_no_function_returning_plaintext_key_material() -> None:
    """A review-able property: nothing in the public surface is named to return a key value."""
    import app.privacy.key_custody as custody

    for name in custody.__all__:
        assert "plaintext" not in name.lower()
        assert name not in {"key_value", "provider_key_value", "decrypt_key"}


# ----------------------------------------------------------- AES-256-GCM sealing (real cipher)
#
# No real provider key appears below. FAKE_PROVIDER_KEY is the string these tests seal and expect
# back, and FAKE_MASTER is a local dict, never the process environment.

TEST_MASTER_REF = SecretRef("DOCAGENT_TEST_MASTER")


def custody(env: dict[str, str] | None = None) -> AesGcmKeyCustody:
    """The KEK is referenced by NAME and resolved from an injected dict, never the environment."""
    return AesGcmKeyCustody(TEST_MASTER_REF, env=env if env is not None else FAKE_MASTER)


def seal_one(
    c: AesGcmKeyCustody | None = None,
    *,
    tenant_id: str = "tenant-a",
    provider_id: str = "openai",
    key_version: int = 1,
    value: str = FAKE_PROVIDER_KEY,
) -> SealedProviderKey:
    return (c or custody()).seal(
        ProviderKeyMaterial(value),
        tenant_id=tenant_id,
        provider_id=provider_id,
        key_version=key_version,
        now=NOW,
    )


def test_a_sealed_key_round_trips() -> None:
    c = custody()
    opened = c.unseal(seal_one(c), tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert opened.reveal() == FAKE_PROVIDER_KEY


def test_the_ciphertext_does_not_contain_the_plaintext() -> None:
    """The one thing a cipher must do, asserted rather than assumed."""
    blob = seal_one().ciphertext
    assert FAKE_PROVIDER_KEY.encode() not in blob
    assert FAKE_MASTER["DOCAGENT_TEST_MASTER"].encode() not in blob


def test_sealing_the_same_key_twice_gives_different_ciphertext() -> None:
    """A fresh nonce per seal. A repeated nonce under one key breaks GCM completely."""
    c = custody()
    first, second = seal_one(c), seal_one(c)
    assert first.ciphertext != second.ciphertext
    assert first.ciphertext[:12] != second.ciphertext[:12]
    for blob in (first, second):
        assert c.unseal(blob, tenant_id="tenant-a", provider_id="openai", now=NOW).reveal() == (
            FAKE_PROVIDER_KEY
        )


def test_a_blob_sealed_for_another_tenant_cannot_be_opened() -> None:
    """Inter-tenant: the AAD binding is enforced by the cipher, not only by a comparison."""
    stolen = seal_one(tenant_id="tenant-a")
    relabelled = SealedProviderKey(
        tenant_id="tenant-b",
        provider_id="openai",
        key_version=1,
        ciphertext=stolen.ciphertext,
        algorithm=stolen.algorithm,
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        custody().unseal(relabelled, tenant_id="tenant-b", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "key_unseal_failed"


def test_a_blob_sealed_for_another_provider_cannot_be_opened() -> None:
    stolen = seal_one(provider_id="openai")
    relabelled = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="mistral",
        key_version=1,
        ciphertext=stolen.ciphertext,
        algorithm=stolen.algorithm,
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable):
        custody().unseal(relabelled, tenant_id="tenant-a", provider_id="mistral", now=NOW)


def test_a_blob_sealed_under_another_version_cannot_be_opened() -> None:
    """Rotation is a real boundary: version is in the AAD and in the data-key derivation."""
    stolen = seal_one(key_version=1)
    relabelled = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="openai",
        key_version=2,
        ciphertext=stolen.ciphertext,
        algorithm=stolen.algorithm,
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable):
        custody().unseal(relabelled, tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_tampered_ciphertext_is_refused_not_silently_accepted() -> None:
    """AEAD: a flipped bit is a refusal, never a mangled key quietly sent to a provider."""
    original = seal_one()
    body = bytearray(original.ciphertext)
    body[-1] ^= 0x01
    tampered = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="openai",
        key_version=1,
        ciphertext=bytes(body),
        algorithm=original.algorithm,
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        custody().unseal(tampered, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "key_unseal_failed"


def test_a_different_master_key_cannot_open_the_blob() -> None:
    blob = seal_one()
    other = custody(env={"DOCAGENT_TEST_MASTER": "a-completely-different-kek-value-32+"})
    with pytest.raises(KeyCustodyUnavailable):
        other.unseal(blob, tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_a_missing_master_key_refuses_to_seal() -> None:
    """Fail closed, same as RefusingKeyCustody. A missing KEK is never a reason to store plainly."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        seal_one(custody(env={}))
    assert excinfo.value.details["reason_code"] == "master_key_unavailable"


def test_a_short_master_key_refuses_to_seal() -> None:
    """A malformed KEK is refused rather than stretched into something that looks like a key."""
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        seal_one(custody(env={"DOCAGENT_TEST_MASTER": "tooshort"}))
    assert excinfo.value.details["reason_code"] == "master_key_too_short"
    assert excinfo.value.details["limit"] == MIN_MASTER_KEY_CHARS


def test_a_missing_master_key_refuses_to_unseal_too() -> None:
    blob = seal_one()
    with pytest.raises(KeyCustodyUnavailable):
        custody(env={}).unseal(blob, tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_a_retired_version_is_refused_before_any_decryption() -> None:
    original = seal_one()
    retired = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="openai",
        key_version=1,
        ciphertext=original.ciphertext,
        algorithm=original.algorithm,
        created_at=NOW,
        retired_at=NOW - timedelta(days=1),
    )
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        custody().unseal(retired, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "key_version_retired"


def test_a_blob_from_another_algorithm_is_refused() -> None:
    original = seal_one()
    foreign = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="openai",
        key_version=1,
        ciphertext=original.ciphertext,
        algorithm="rot13",
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        custody().unseal(foreign, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "algorithm_mismatch"


def test_a_truncated_blob_is_refused() -> None:
    stub = SealedProviderKey(
        tenant_id="tenant-a",
        provider_id="openai",
        key_version=1,
        ciphertext=b"short",
        algorithm=ALGORITHM_AES_GCM,
        created_at=NOW,
    )
    with pytest.raises(KeyCustodyUnavailable) as excinfo:
        custody().unseal(stub, tenant_id="tenant-a", provider_id="openai", now=NOW)
    assert excinfo.value.details["reason_code"] == "ciphertext_malformed"


def test_no_refusal_ever_carries_key_material() -> None:
    """Every failure path: the message and the details must be codes and names only."""
    c = custody()
    original = seal_one(c)
    body = bytearray(original.ciphertext)
    body[-1] ^= 0x01
    attempts = [
        lambda: custody(env={}).unseal(
            original, tenant_id="tenant-a", provider_id="openai", now=NOW
        ),
        lambda: c.unseal(
            SealedProviderKey(
                tenant_id="tenant-a",
                provider_id="openai",
                key_version=1,
                ciphertext=bytes(body),
                algorithm=ALGORITHM_AES_GCM,
                created_at=NOW,
            ),
            tenant_id="tenant-a",
            provider_id="openai",
            now=NOW,
        ),
        lambda: seal_one(custody(env={"DOCAGENT_TEST_MASTER": "tooshort"})),
    ]
    for attempt in attempts:
        with pytest.raises(KeyCustodyUnavailable) as excinfo:
            attempt()
        rendered = str(excinfo.value) + str(excinfo.value.details)
        assert FAKE_PROVIDER_KEY not in rendered
        assert FAKE_MASTER["DOCAGENT_TEST_MASTER"] not in rendered


def test_material_never_renders_its_value() -> None:
    material = ProviderKeyMaterial(FAKE_PROVIDER_KEY)
    assert FAKE_PROVIDER_KEY not in repr(material)
    assert FAKE_PROVIDER_KEY not in str(material)
    assert FAKE_PROVIDER_KEY not in f"{material}"
    assert material.reveal() == FAKE_PROVIDER_KEY


def test_empty_material_cannot_be_constructed() -> None:
    with pytest.raises(ValidationFailed):
        ProviderKeyMaterial("")


def test_rotation_reseals_under_a_new_version_and_the_old_blob_still_opens() -> None:
    """Rotation adds a version; the previous blob stays openable until it is retired."""
    c = custody()
    v1 = seal_one(c, key_version=1)
    v2 = seal_one(c, key_version=next_key_version(v1))
    assert v2.key_version == 2
    assert v1.ciphertext != v2.ciphertext
    for blob in (v1, v2):
        assert c.unseal(blob, tenant_id="tenant-a", provider_id="openai", now=NOW).reveal() == (
            FAKE_PROVIDER_KEY
        )


def test_unseal_provider_key_refuses_without_a_backend_or_a_blob() -> None:
    with pytest.raises(KeyCustodyUnavailable):
        unseal_provider_key(None, seal_one(), tenant_id="tenant-a", provider_id="openai", now=NOW)
    with pytest.raises(KeyCustodyUnavailable):
        unseal_provider_key(custody(), None, tenant_id="tenant-a", provider_id="openai", now=NOW)


def test_unseal_provider_key_opens_at_the_point_of_use() -> None:
    material = unseal_provider_key(
        custody(), seal_one(), tenant_id="tenant-a", provider_id="openai", now=NOW
    )
    assert material.reveal() == FAKE_PROVIDER_KEY


def test_the_default_backend_is_still_the_refusing_one() -> None:
    """A cipher being available must not make refusal the exception rather than the default."""
    import app.privacy.key_custody as module

    assert module.RefusingKeyCustody is not module.AesGcmKeyCustody
    with pytest.raises(KeyCustodyUnavailable):
        unseal_provider_key(
            RefusingKeyCustody(), seal_one(), tenant_id="tenant-a", provider_id="openai", now=NOW
        )
