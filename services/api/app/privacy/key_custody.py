"""Custody rules for per-tenant provider API keys.

`llm/keys.py` does not exist, so a tenant's provider key was unencrypted *by absence* - there was
no code that stored one, and therefore none that protected one. This module supplies the
constraint (`privacy/README.md` section 1 assigns key *handling* to `../llm`, and the constraint
to here) in two layers, strongest first:

1. **Do not store the key at all.** The primary mechanism is `tenant_key_ref`: a key lives in the
   secret manager and is referenced by environment-variable NAME, resolved at the moment of use by
   `core/secrets.SecretRef`. Nothing is encrypted at rest because nothing is at rest. This is what
   `gateway.Target.key_ref: SecretRef | None` was already shaped for.
2. **If a key must be stored, seal it.** `KeyCustodyPort` is the envelope-encryption contract and
   `AesGcmKeyCustody` implements it: per-tenant data key, AES-256-GCM, with the tenant id, the
   provider id and the key version bound in as associated data, so a ciphertext cannot be replayed
   into another tenant, another provider or another key version.

### The two backends, and why the refusing one is still the default

`AesGcmKeyCustody` is the real backend: AES-256-GCM from `cryptography`, a per-tenant per-version
data key derived from the KEK, a fresh 96-bit nonce per seal, and the tenant, provider and version
bound as associated data so the cipher itself refuses a blob lifted into another tenant.

`RefusingKeyCustody` remains the **default**, and it refuses. That is not a leftover: the property
worth keeping is that an absent or malformed key-encryption key produces a refusal rather than a
fallback. `AesGcmKeyCustody` holds the same line - a missing KEK raises `master_key_unavailable`
and one shorter than `MIN_MASTER_KEY_CHARS` raises `master_key_too_short`, instead of deriving a
256-bit data key from eight characters and calling the result encryption. CLAUDE.md section 4: no
verified encryption at rest means no real material.

Sealing is the *fallback* path in any case. The primary mechanism is still `tenant_key_ref`: a key
that lives in the secret manager and is never at rest here needs no cipher at all.

### Never, anywhere in this file

Sealing a key requires having one, so plaintext does exist here - briefly, and only inside
`ProviderKeyMaterial`, whose `repr` and `str` are redacted and whose value comes out solely
through an explicitly named `reveal()` that a reviewer can grep for. Everything else holds:

* a key value is never a **bare string** parameter or return, never a field on a stored object,
  never a log field, never an exception message or detail, never in a `repr`;
* no test uses a real provider key or a real KEK - the suite seals a fixed fake string and
  resolves its KEK from an injected dict, never from the process environment;
* every refusal path is asserted to carry neither the material nor the KEK
  (`test_no_refusal_ever_carries_key_material`).

`tests/unit/test_provider_key_custody.py` asserts all of it, 43 tests.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol

from ..core.logging import StructuredLogger
from ..core.secrets import SecretRef
from ..errors import ApiError, ValidationFailed

_log = StructuredLogger()

# The environment-variable NAME convention. Upper snake case so it is a legal env var everywhere.
KEY_REF_PREFIX: Final = "DOCAGENT_PROVIDER_KEY"
MASTER_KEY_REF_NAME: Final = "DOCAGENT_PROVIDER_KEY_MASTER"

_SAFE_SEGMENT: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# HKDF-ish info label. Changing it rotates every derived key, which is a migration, not a tweak.
_DERIVE_INFO: Final = b"docagent/provider-key/v1"

DATA_KEY_BYTES: Final = 32


class KeyCustodyUnavailable(ApiError):
    """No verified sealing backend -> no key may be stored. Fail closed, never store in the clear."""

    code = "internal_error"
    http_status = 500


def tenant_key_ref(tenant_id: str, provider_id: str) -> SecretRef:
    """The per-tenant, per-provider secret NAME. One key per tenant per provider, never shared.

    Sharing one platform key across tenants would make a provider's rate limit, its bill and its
    abuse history a cross-tenant channel, and would make revoking one tenant's access impossible
    without revoking everyone's.
    """
    return SecretRef(f"{KEY_REF_PREFIX}__{_segment(tenant_id)}__{_segment(provider_id)}")


def _segment(value: str) -> str:
    if not _SAFE_SEGMENT.match(value or ""):
        # A tenant or provider id that is not a safe identifier must not reach an env var name.
        raise ValidationFailed("identifier is not a safe secret-name segment", field="identifier")
    return value.upper().replace("-", "_")


def aad_for(tenant_id: str, provider_id: str, key_version: int) -> bytes:
    """Associated data: tenant, provider and version — authenticated, never encrypted.

    A free function because sealing needs the AAD *before* a `SealedProviderKey` exists, and the
    two must be computed the same way or a blob would not open with the AAD it was sealed under.
    """
    return f"{tenant_id}|{provider_id}|{key_version}".encode()


class ProviderKeyMaterial:
    """A provider key in the clear, in transit between the custody backend and the HTTP call.

    It exists because sealing a key requires having one. Everything about this class is aimed at
    making it hard to leak by accident: `__repr__` and `__str__` are redacted, it is not iterable,
    not comparable to a string, and the value comes out only through an explicitly named
    `reveal()` that a reviewer can grep for. Hold one for as little time as possible and never put
    one in a field, a log, an exception, a cache or a queue message.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not value:
            raise ValidationFailed("provider key material is empty", field="material")
        self._value = value

    def reveal(self) -> str:
        """The one way out. Call it at the point of use, never earlier."""
        return self._value

    def __repr__(self) -> str:
        return "<provider key material: redacted>"

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class SealedProviderKey:
    """A sealed key at rest. `ciphertext` is opaque; this object never exposes plaintext.

    `aad` is what binds the blob to its owner: a ciphertext lifted from tenant A's row and pasted
    into tenant B's must fail to open, rather than silently giving B tenant A's provider access.
    """

    tenant_id: str
    provider_id: str
    key_version: int
    ciphertext: bytes
    algorithm: str
    created_at: datetime
    retired_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.key_version < 1:
            raise ValidationFailed("key version starts at 1", field="key_version")
        if not self.ciphertext:
            raise ValidationFailed("a sealed key needs ciphertext", field="ciphertext")

    @property
    def aad(self) -> bytes:
        """Associated data: tenant, provider and version, all authenticated, none encrypted."""
        return aad_for(self.tenant_id, self.provider_id, self.key_version)

    def is_active(self, *, now: datetime) -> bool:
        return self.retired_at is None or self.retired_at > now

    def __repr__(self) -> str:
        # No ciphertext either: a blob in a traceback is still material an attacker can work on.
        return (
            f"SealedProviderKey(tenant_id={self.tenant_id!r}, provider_id={self.provider_id!r}, "
            f"key_version={self.key_version}, algorithm={self.algorithm!r}, "
            "ciphertext=<sealed>)"
        )

    __str__ = __repr__


def derive_tenant_data_key(
    master: SecretRef, *, tenant_id: str, key_version: int, env: dict[str, str] | None = None
) -> bytes:
    """Per-tenant data key, derived not stored. HMAC-SHA256 extract/expand over stdlib only.

    The master key is resolved from its reference at the moment of use and goes out of scope with
    this function; it is never returned, logged or held on an object. Deriving rather than storing
    means a tenant's data key cannot be stolen from a table that does not contain it.

    `env` exists so the suite can exercise the derivation without a real key in the process
    environment; production passes None and reads the secret manager.
    """
    if key_version < 1:
        raise ValidationFailed("key version starts at 1", field="key_version")
    material = master.resolve(env).encode()
    salt = f"tenant:{tenant_id}:v{key_version}".encode()
    prk = hmac.new(salt, material, hashlib.sha256).digest()
    return hmac.new(prk, _DERIVE_INFO + bytes([1]), hashlib.sha256).digest()[:DATA_KEY_BYTES]


class KeyCustodyPort(Protocol):
    """Seal and unseal a provider key. Implemented by an adapter holding a reviewed AEAD.

    An implementation MUST: use an authenticated cipher, bind `aad_for(...)`, refuse to unseal a
    blob whose binding does not match the tenant and provider asked for, and never log or raise
    material. `AesGcmKeyCustody` below is the reference implementation of exactly that.
    """

    def seal(
        self,
        material: ProviderKeyMaterial,
        *,
        tenant_id: str,
        provider_id: str,
        key_version: int,
        now: datetime,
    ) -> SealedProviderKey: ...

    def unseal(
        self, sealed: SealedProviderKey, *, tenant_id: str, provider_id: str, now: datetime
    ) -> ProviderKeyMaterial: ...


class RefusingKeyCustody:
    """`KeyCustodyPort`. **The default, and it refuses.**

    There is no reviewed AEAD available in this environment, so storing a provider key would mean
    storing it unprotected. Refusing is the correct behaviour, not a placeholder to be relaxed: the
    way to make this path work is to wire a real sealing backend, not to weaken this class.

    The reference path (`tenant_key_ref`) needs none of this and is the one to use.
    """

    __slots__ = ()

    def seal(
        self,
        material: ProviderKeyMaterial,
        *,
        tenant_id: str,
        provider_id: str,
        key_version: int,
        now: datetime,
    ) -> SealedProviderKey:
        _log.security(
            "privacy.provider_key.seal_refused",
            reason_code="no_sealing_backend",
            tenant_id=tenant_id,
            provider=provider_id,
        )
        raise KeyCustodyUnavailable(
            "no verified sealing backend: a provider key may not be stored",
            reason_code="no_sealing_backend",
            secret_name=MASTER_KEY_REF_NAME,
        )

    def unseal(
        self, sealed: SealedProviderKey, *, tenant_id: str, provider_id: str, now: datetime
    ) -> ProviderKeyMaterial:
        raise KeyCustodyUnavailable(
            "no verified sealing backend: a stored provider key cannot be opened",
            reason_code="no_sealing_backend",
        )


ALGORITHM_AES_GCM: Final = "AES-256-GCM"

# AES-GCM standard nonce size. 96 bits is the size the mode is specified and analysed for.
_NONCE_BYTES: Final = 12

# Minimum accepted key-encryption key. A short KEK is a malformed one: refuse rather than derive
# a 256-bit data key from eight characters and call the result encryption.
MIN_MASTER_KEY_CHARS: Final = 32


class AesGcmKeyCustody:
    """`KeyCustodyPort` over AES-256-GCM, with the tenant, provider and version bound as AAD.

    Envelope encryption: the key-encryption key is referenced by env var NAME and resolved at the
    moment of use; the per-tenant, per-version data key is **derived** from it
    (`derive_tenant_data_key`) rather than stored, so there is no table a data key can be stolen
    from. The nonce is 96 random bits, fresh per seal, and is stored as the first 12 bytes of
    `ciphertext` — it is not secret, but it must never repeat under one key.

    AES-GCM is an AEAD, so the binding is enforced by the cipher and not by a comparison anyone
    can forget: a blob lifted from tenant A's row into tenant B's fails the tag check and raises,
    because `aad_for` differs. `assert_custody_binding` still runs first so the refusal is a clear
    `key_binding_mismatch` rather than an opaque decryption failure, but the cipher is the control.

    This class never logs, returns or raises key material — not the KEK, not the data key, not the
    provider key. `InvalidTag` carries no plaintext and is translated to a code here regardless.
    """

    __slots__ = ("_env", "_master")

    def __init__(self, master: SecretRef | None = None, env: dict[str, str] | None = None) -> None:
        self._master = master or SecretRef(MASTER_KEY_REF_NAME)
        # `env` is for the suite, so the derivation can be exercised with no real key in the
        # process environment. Production passes None and reads the secret manager.
        self._env = env

    def _data_key(self, *, tenant_id: str, key_version: int) -> bytes:
        """Resolve the KEK, derive the data key, and refuse if the KEK is absent or malformed."""
        try:
            master_value = self._master.resolve(self._env)
        except Exception as exc:
            # Fail closed, exactly as RefusingKeyCustody does. A missing KEK is not a reason to
            # store a key some other way.
            _log.security(
                "privacy.provider_key.seal_refused",
                reason_code="master_key_unavailable",
                secret_name=self._master.name,
                tenant_id=tenant_id,
            )
            raise KeyCustodyUnavailable(
                "the key-encryption key is not available",
                reason_code="master_key_unavailable",
                secret_name=self._master.name,
            ) from exc

        if len(master_value) < MIN_MASTER_KEY_CHARS:
            _log.security(
                "privacy.provider_key.seal_refused",
                reason_code="master_key_too_short",
                secret_name=self._master.name,
                limit=MIN_MASTER_KEY_CHARS,
            )
            raise KeyCustodyUnavailable(
                "the key-encryption key is too short to be used",
                reason_code="master_key_too_short",
                secret_name=self._master.name,
                limit=MIN_MASTER_KEY_CHARS,
            )

        return derive_tenant_data_key(
            self._master, tenant_id=tenant_id, key_version=key_version, env=self._env
        )

    def seal(
        self,
        material: ProviderKeyMaterial,
        *,
        tenant_id: str,
        provider_id: str,
        key_version: int,
        now: datetime,
    ) -> SealedProviderKey:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        data_key = self._data_key(tenant_id=tenant_id, key_version=key_version)
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = AESGCM(data_key).encrypt(
            nonce,
            material.reveal().encode(),
            aad_for(tenant_id, provider_id, key_version),
        )
        _log.info(
            "privacy.provider_key.sealed",
            tenant_id=tenant_id,
            provider=provider_id,
            # The version and the algorithm are safe to record; nothing else about the key is.
            attempt=key_version,
            kind=ALGORITHM_AES_GCM,
        )
        return SealedProviderKey(
            tenant_id=tenant_id,
            provider_id=provider_id,
            key_version=key_version,
            ciphertext=nonce + ciphertext,
            algorithm=ALGORITHM_AES_GCM,
            created_at=now,
        )

    def unseal(
        self, sealed: SealedProviderKey, *, tenant_id: str, provider_id: str, now: datetime
    ) -> ProviderKeyMaterial:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # Explicit binding check first, so a cross-tenant attempt is a named refusal in the audit
        # trail rather than an indistinguishable tag failure. The cipher enforces it either way.
        assert_custody_binding(sealed, tenant_id=tenant_id, provider_id=provider_id, now=now)

        if sealed.algorithm != ALGORITHM_AES_GCM:
            raise KeyCustodyUnavailable(
                "sealed key was produced by a different algorithm",
                reason_code="algorithm_mismatch",
            )
        if len(sealed.ciphertext) <= _NONCE_BYTES:
            raise KeyCustodyUnavailable(
                "sealed key is too short to contain a nonce and a tag",
                reason_code="ciphertext_malformed",
            )

        data_key = self._data_key(tenant_id=tenant_id, key_version=sealed.key_version)
        nonce, body = sealed.ciphertext[:_NONCE_BYTES], sealed.ciphertext[_NONCE_BYTES:]
        try:
            plaintext = AESGCM(data_key).decrypt(
                nonce, body, aad_for(tenant_id, provider_id, sealed.key_version)
            )
        except InvalidTag as exc:
            # Tampered ciphertext, wrong KEK, or a blob bound to a different tenant, provider or
            # version. All of them are one refusal: distinguishing them would be an oracle.
            _log.security(
                "privacy.provider_key.unseal_refused",
                reason_code="key_unseal_failed",
                tenant_id=tenant_id,
                provider=provider_id,
            )
            raise KeyCustodyUnavailable(
                "sealed key could not be opened", reason_code="key_unseal_failed"
            ) from exc
        return ProviderKeyMaterial(plaintext.decode())


def assert_custody_binding(
    sealed: SealedProviderKey, *, tenant_id: str, provider_id: str, now: datetime
) -> None:
    """The check every `KeyCustodyPort.unseal` must run before it decrypts anything.

    Checked here rather than left to each adapter, so a new backend cannot forget it. A mismatch
    is a cross-tenant attempt and is logged as a security event with identifiers only.
    """
    if sealed.tenant_id != tenant_id or sealed.provider_id != provider_id:
        _log.security(
            "privacy.provider_key.binding_mismatch",
            reason_code="key_binding_mismatch",
            tenant_id=tenant_id,
            provider=provider_id,
        )
        raise KeyCustodyUnavailable(
            "sealed key does not belong to this tenant and provider",
            reason_code="key_binding_mismatch",
        )
    if not sealed.is_active(now=now):
        raise KeyCustodyUnavailable(
            "sealed key version is retired", reason_code="key_version_retired"
        )


def resolve_provider_key(
    custody: KeyCustodyPort | None,
    *,
    tenant_id: str,
    provider_id: str,
    sealed: SealedProviderKey | None = None,
    now: datetime | None = None,
) -> SecretRef:
    """What `llm.gateway.Target.key_ref` is built from. Returns a **reference**, never a value.

    This is the primary path and the recommended one: the key lives in the secret manager, nothing
    is at rest here, and `Target.key_ref` stays a `SecretRef` exactly as the gateway already
    expects. A stored sealed key is a different shape — it yields material, not a reference — so
    it has its own function, `unseal_provider_key`, rather than being smuggled through this one.

    There is no third branch: no reference and no sealed blob means no call, because the
    alternative is a plaintext key somewhere.
    """
    ref = tenant_key_ref(tenant_id, provider_id)
    if ref.is_present():
        return ref
    if sealed is not None and custody is not None:
        # The blob exists and can be opened, but this function's contract is a reference. Say so
        # precisely instead of returning something that only looks like one.
        assert_custody_binding(
            sealed, tenant_id=tenant_id, provider_id=provider_id, now=now or sealed.created_at
        )
        raise KeyCustodyUnavailable(
            "this tenant's key is sealed at rest; use unseal_provider_key at the point of use",
            reason_code="key_is_sealed",
            secret_name=ref.name,
        )
    _log.security(
        "privacy.provider_key.unavailable",
        reason_code="no_tenant_key",
        tenant_id=tenant_id,
        provider=provider_id,
        secret_name=ref.name,
    )
    raise KeyCustodyUnavailable(
        "no provider key is configured for this tenant",
        reason_code="no_tenant_key",
        secret_name=ref.name,
    )


def unseal_provider_key(
    custody: KeyCustodyPort | None,
    sealed: SealedProviderKey | None,
    *,
    tenant_id: str,
    provider_id: str,
    now: datetime,
) -> ProviderKeyMaterial:
    """Open a stored key **at the point of use**, never earlier.

    Call this immediately before the outbound request and let the result go out of scope with it.
    A missing backend or a missing blob refuses; there is no path here that returns nothing and
    lets the caller proceed without a key.
    """
    if custody is None or sealed is None:
        raise KeyCustodyUnavailable(
            "no sealed key and no custody backend for this tenant",
            reason_code="no_tenant_key",
            secret_name=tenant_key_ref(tenant_id, provider_id).name,
        )
    return custody.unseal(sealed, tenant_id=tenant_id, provider_id=provider_id, now=now)


def next_key_version(current: SealedProviderKey | None) -> int:
    """Rotation is a new version, never an overwrite: the old blob stays openable until retired."""
    return 1 if current is None else current.key_version + 1


__all__ = [
    "ALGORITHM_AES_GCM",
    "DATA_KEY_BYTES",
    "KEY_REF_PREFIX",
    "MASTER_KEY_REF_NAME",
    "MIN_MASTER_KEY_CHARS",
    "AesGcmKeyCustody",
    "KeyCustodyPort",
    "KeyCustodyUnavailable",
    "ProviderKeyMaterial",
    "RefusingKeyCustody",
    "SealedProviderKey",
    "aad_for",
    "assert_custody_binding",
    "derive_tenant_data_key",
    "next_key_version",
    "resolve_provider_key",
    "tenant_key_ref",
    "unseal_provider_key",
]
