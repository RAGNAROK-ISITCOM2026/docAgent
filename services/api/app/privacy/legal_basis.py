"""The art. 6 legal-basis and purpose register, and the gate that makes it binding.

The gate that was actually in force was `legal_basis_present=bool(legal_basis_ref)` - a client
supplied an opaque string and the corpus left quarantine. A string is not a legal basis. Here the
reference has to *resolve*: to an entry registered for this tenant, for this document type, still
active, on a named art. 6 basis, for purposes inside the permitted set, with consent proven where
consent is the basis. Anything else and the corpus stays blocked.

**This module registers decisions; it does not make them.** Which basis and which purpose apply to
a document type is the tenant's call, validated by the operator and a DPO or lawyer - see
`../../../../docs/compliance/04-legal-basis-register.md`. Nothing here asserts that any basis is
lawful, only that one was recorded before a document was processed.

Never logged from here: the reference, the document type as free text, or any entry field other
than a code. `kind` carries the document type because the log allowlist accepts it as a code, and
document types are a closed tenant-configured vocabulary, not user text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Protocol

from docagent_shared import CorpusBlockedError

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed

_log = StructuredLogger()


class Art6Basis(StrEnum):
    """Art. 6(1)(a)-(f). There is no "none" and no "other": an unnamed basis is no basis."""

    CONSENT = "consent"
    CONTRACT = "contract"
    LEGAL_OBLIGATION = "legal_obligation"
    VITAL_INTERESTS = "vital_interests"
    PUBLIC_TASK = "public_task"
    LEGITIMATE_INTERESTS = "legitimate_interests"


class Purpose(StrEnum):
    """The only purposes DocAgent processes for (CLAUDE.md section 3, spec 08A)."""

    ANALYSIS = "analysis"
    SEARCH = "search"
    CORRECTION = "correction"
    EXPORT = "export"


# Named so a registration attempt carrying one is refused loudly rather than silently filtered.
# These are not "unsupported": they are out of scope for this platform, permanently.
FORBIDDEN_PURPOSES: Final[frozenset[str]] = frozenset(
    {
        "training",
        "model_training",
        "fine_tuning",
        "advertising",
        "marketing",
        "profiling",
        "cross_tenant_reuse",
        "resale",
        "employee_evaluation",
    }
)

PERMITTED_PURPOSES: Final[frozenset[Purpose]] = frozenset(Purpose)

# Reason codes. Every one of them means "the corpus stays in quarantine".
REASON_NO_BASIS: Final = "no_legal_basis"
REASON_NOT_REGISTERED: Final = "basis_not_registered"
REASON_WITHDRAWN: Final = "basis_withdrawn"
REASON_CONSENT_UNPROVEN: Final = "consent_unproven"
REASON_PURPOSE_FORBIDDEN: Final = "purpose_not_permitted"


@dataclass(frozen=True, slots=True)
class LegalBasisEntry:
    """One registered decision: this tenant, this document type, this basis, these purposes.

    `basis_ref` is the opaque handle an uploader quotes. It is a pointer into this register, never
    the basis itself, and it is meaningless outside the tenant that registered it.
    """

    tenant_id: str
    document_type: str
    basis_ref: str
    basis: Art6Basis
    purposes: frozenset[Purpose]
    registered_at: datetime
    # Consent must be provable and withdrawable as easily as it was given. The proof is a
    # reference to the consent record, never the consent text or the subject's identity.
    consent_proof_ref: str | None = None
    withdrawn_at: datetime | None = None
    # A depositor's consent does not cover the people named inside the document; the tenant
    # records separately how art. 14 information reaches them.
    art14_notice_ref: str | None = None

    def __post_init__(self) -> None:
        if not self.purposes:
            raise ValidationFailed("a legal basis needs at least one purpose", field="purposes")
        outside = {p for p in self.purposes if p not in PERMITTED_PURPOSES}
        if outside:
            raise ValidationFailed(
                "purpose is outside the permitted set", field="purposes", dropped_count=len(outside)
            )
        if self.basis is Art6Basis.CONSENT and not self.consent_proof_ref:
            # Consent that cannot be proven is not consent (art. 7(1)).
            raise ValidationFailed(
                "consent as a basis needs a consent record reference", field="consent_proof_ref"
            )

    def is_active(self, *, now: datetime) -> bool:
        """Withdrawal stops processing from the moment it is recorded (art. 7(3))."""
        return self.withdrawn_at is None or self.withdrawn_at > now

    def covers(self, purpose: Purpose) -> bool:
        return purpose in self.purposes


class LegalBasisRegistry(Protocol):
    """The register as a port. The Postgres-backed adapter lives outside the API plane.

    `has_basis` is the coarse question `assert_basis_present` asks; `entry_for` is the one the
    upload gate asks, because a reference that resolves to another tenant's entry, or to a
    withdrawn one, must not pass.


    Both are async. The register lives in PostgreSQL and must be read PER UPLOAD, not cached:
    `withdrawn_at` has to take effect at the moment it is recorded (art. 7(3)), and a cached
    register would keep honouring a basis the tenant has withdrawn. That is processing without
    a basis, which is the failure this whole module exists to prevent - so the I/O is on the hot
    path on purpose, and it is one indexed lookup by primary key.
    """

    async def has_basis(self, tenant_id: str, document_type: str) -> bool: ...

    async def entry_for(
        self, *, tenant_id: str, document_type: str, basis_ref: str
    ) -> LegalBasisEntry | None: ...


@dataclass(slots=True)
class InMemoryLegalBasisRegistry:
    """`LegalBasisRegistry`. Provisional, like the other in-memory adapters: PostgreSQL is the
    source of truth (`legal_basis_per_document_type`, `db/README.md`). Holds no personal data -
    a document type, an opaque reference, a basis code and purpose codes.
    """

    _entries: dict[tuple[str, str, str], LegalBasisEntry] = field(default_factory=dict)

    def register(self, entry: LegalBasisEntry) -> None:
        self._entries[(entry.tenant_id, entry.document_type, entry.basis_ref)] = entry

    def withdraw(self, *, tenant_id: str, document_type: str, basis_ref: str, at: datetime) -> None:
        key = (tenant_id, document_type, basis_ref)
        existing = self._entries.get(key)
        if existing is None:
            raise ValidationFailed("no such registered basis", field="basis_ref")
        self._entries[key] = LegalBasisEntry(
            tenant_id=existing.tenant_id,
            document_type=existing.document_type,
            basis_ref=existing.basis_ref,
            basis=existing.basis,
            purposes=existing.purposes,
            registered_at=existing.registered_at,
            consent_proof_ref=existing.consent_proof_ref,
            withdrawn_at=at,
            art14_notice_ref=existing.art14_notice_ref,
        )

    async def has_basis(self, tenant_id: str, document_type: str) -> bool:
        return any(
            key[0] == tenant_id and key[1] == document_type
            for key, entry in self._entries.items()
            if entry.withdrawn_at is None
        )

    async def entry_for(
        self, *, tenant_id: str, document_type: str, basis_ref: str
    ) -> LegalBasisEntry | None:
        # Keyed by tenant first: a reference from another tenant does not resolve here at all.
        return self._entries.get((tenant_id, document_type, basis_ref))


_ENTRY_BY_REF: Final = """
    SELECT document_type, basis_ref, basis, purposes, registered_at,
           consent_proof_ref, art14_notice_ref, withdrawn_at
      FROM legal_basis_per_document_type
     WHERE tenant_id = $1
       AND document_type = $2
       AND basis_ref = $3
"""

# `withdrawn_at IS NULL` is in the statement, not applied afterwards: the coarse question is
# "has this tenant registered anything that is still in force", and a withdrawn-only register
# must answer no.
_ANY_ACTIVE: Final = """
    SELECT EXISTS (
        SELECT 1
          FROM legal_basis_per_document_type
         WHERE tenant_id = $1
           AND document_type = $2
           AND withdrawn_at IS NULL
    )
"""


class PostgresLegalBasisRegistry:
    """`LegalBasisRegistry` over `legal_basis_per_document_type` (migration 0016).

    Replaces `InMemoryLegalBasisRegistry` as the wired adapter. The in-memory one stays: it is
    what the tests construct, and it is the honest thing to fall back to in a unit with no pool.

    Read per call, never cached. `withdrawn_at` has to bite the moment it is written (art. 7(3)),
    and the alternative - a register loaded once and refreshed on a timer - fails in exactly the
    direction that matters, by honouring a basis the tenant has withdrawn. One indexed lookup on
    the primary key is the price, and it is paid once per upload.

    Every statement binds `tenant_id` as its first parameter, with RLS underneath. The row is
    turned back into a `LegalBasisEntry`, so `__post_init__` re-validates it: a row that somehow
    violated the table's CHECKs raises here instead of becoming a basis.
    """

    __slots__ = ("_source",)

    def __init__(self, source: Any) -> None:
        self._source = source

    async def has_basis(self, tenant_id: str, document_type: str) -> bool:
        if not tenant_id or not document_type:
            return False
        async with self._source() as connection:
            return bool(await connection.fetchval(_ANY_ACTIVE, tenant_id, document_type))

    async def entry_for(
        self, *, tenant_id: str, document_type: str, basis_ref: str
    ) -> LegalBasisEntry | None:
        if not tenant_id or not document_type or not basis_ref:
            return None
        async with self._source() as connection:
            row = await connection.fetchrow(_ENTRY_BY_REF, tenant_id, document_type, basis_ref)
        if row is None:
            return None
        # Not filtered on withdrawn_at here on purpose: `resolve_basis` distinguishes
        # `basis_withdrawn` from `basis_not_registered`, and collapsing them would tell an
        # uploader the same thing for two situations an operator has to tell apart.
        return LegalBasisEntry(
            tenant_id=tenant_id,
            document_type=str(row["document_type"]),
            basis_ref=str(row["basis_ref"]),
            basis=Art6Basis(str(row["basis"])),
            purposes=frozenset(Purpose(p) for p in (row["purposes"] or ())),
            registered_at=row["registered_at"],
            consent_proof_ref=row["consent_proof_ref"],
            withdrawn_at=row["withdrawn_at"],
            art14_notice_ref=row["art14_notice_ref"],
        )


class CorpusDocumentTypePort(Protocol):
    """Resolves a corpus to the document type whose legal basis governs it.

    The register is keyed by document type; the upload route carries only `corpus_id`. The lead's
    decision for this wave is to resolve the type **server-side from the corpus** rather than add a
    client-supplied form field, so a client cannot influence which basis gates its own upload.
    That is the whole point: the document type selects the legal basis, and a GDPR control must
    not take its input from the party it constrains.

    A tenant configures the mapping; an unmapped corpus resolves to `None`, which blocks.
    """

    async def document_type_for(self, *, tenant_id: str, corpus_id: str) -> str | None: ...


async def resolve_document_type(
    corpus_types: CorpusDocumentTypePort, *, tenant_id: str, corpus_id: str
) -> str:
    """Fail closed: a corpus with no configured document type has no basis and is blocked.

    Treated as `no_legal_basis` rather than a distinct error, because from the uploader's side the
    outcome is identical and naming the difference would leak which corpora are configured.
    """
    document_type = await corpus_types.document_type_for(tenant_id=tenant_id, corpus_id=corpus_id)
    if not document_type or not document_type.strip():
        _log.security(
            "privacy.corpus.blocked",
            reason_code=REASON_NO_BASIS,
            tenant_id=tenant_id,
            corpus_id=corpus_id,
        )
        raise CorpusBlockedError(
            "no document type is configured for this corpus",
            tenant_id=tenant_id,
            reason_code=REASON_NO_BASIS,
        )
    return document_type.strip()


async def resolve_basis(
    registry: LegalBasisRegistry,
    *,
    tenant_id: str,
    document_type: str,
    basis_ref: str | None,
    purpose: Purpose,
    now: datetime,
) -> LegalBasisEntry:
    """The real gate. Returns the registered entry, or blocks the corpus. Never returns None.

    Fail closed at every branch: no reference, an unresolvable reference, another tenant's
    reference, a withdrawn entry, an entry that does not cover the purpose, or consent without a
    proof all raise `corpus_blocked`.
    """
    if not basis_ref or not basis_ref.strip():
        return _blocked(REASON_NO_BASIS, tenant_id=tenant_id, document_type=document_type)

    entry = await registry.entry_for(
        tenant_id=tenant_id, document_type=document_type, basis_ref=basis_ref.strip()
    )
    if entry is None:
        # A client-supplied string that resolves to nothing is exactly the hole this closes.
        return _blocked(REASON_NOT_REGISTERED, tenant_id=tenant_id, document_type=document_type)
    if entry.tenant_id != tenant_id:
        # Defence in depth: an adapter that ignored the tenant key must not widen the gate.
        return _blocked(REASON_NOT_REGISTERED, tenant_id=tenant_id, document_type=document_type)
    if not entry.is_active(now=now):
        return _blocked(REASON_WITHDRAWN, tenant_id=tenant_id, document_type=document_type)
    if entry.basis is Art6Basis.CONSENT and not entry.consent_proof_ref:
        return _blocked(REASON_CONSENT_UNPROVEN, tenant_id=tenant_id, document_type=document_type)
    if not entry.covers(purpose):
        return _blocked(REASON_PURPOSE_FORBIDDEN, tenant_id=tenant_id, document_type=document_type)
    return entry


async def legal_basis_satisfied(
    registry: LegalBasisRegistry,
    *,
    tenant_id: str,
    document_type: str,
    basis_ref: str | None,
    purpose: Purpose = Purpose.ANALYSIS,
    now: datetime,
) -> bool:
    """The boolean `documents.quarantine.evaluate_gate` needs, with the register behind it.

    Call this instead of `bool(legal_basis_ref)`. It swallows the block into a `False` on purpose:
    the quarantine gate's own job is to turn that into `NO_LEGAL_BASIS` and keep the document in
    quarantine, which is a clearer answer to an uploader than a raised error on a happy path.
    """
    try:
        await resolve_basis(
            registry,
            tenant_id=tenant_id,
            document_type=document_type,
            basis_ref=basis_ref,
            purpose=purpose,
            now=now,
        )
    except CorpusBlockedError:
        return False
    return True


def _blocked(reason_code: str, *, tenant_id: str, document_type: str) -> LegalBasisEntry:
    _log.security(
        "privacy.corpus.blocked",
        reason_code=reason_code,
        kind=document_type[:64],
        tenant_id=tenant_id,
    )
    raise CorpusBlockedError(
        "no registered legal basis and purpose for this document type",
        tenant_id=tenant_id,
        reason_code=reason_code,
    )


__all__ = [
    "FORBIDDEN_PURPOSES",
    "PERMITTED_PURPOSES",
    "REASON_CONSENT_UNPROVEN",
    "REASON_NOT_REGISTERED",
    "REASON_NO_BASIS",
    "REASON_PURPOSE_FORBIDDEN",
    "REASON_WITHDRAWN",
    "Art6Basis",
    "CorpusDocumentTypePort",
    "InMemoryLegalBasisRegistry",
    "PostgresLegalBasisRegistry",
    "LegalBasisEntry",
    "LegalBasisRegistry",
    "Purpose",
    "legal_basis_satisfied",
    "resolve_basis",
    "resolve_document_type",
]
