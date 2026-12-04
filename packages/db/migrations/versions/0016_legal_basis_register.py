"""`legal_basis_per_document_type`: the art. 6 register the upload gate reads.

Purpose:
  `app/privacy/legal_basis.py` has carried the whole gate since it was written - the entry type,
  the Protocol, `resolve_basis` and its six fail-closed branches - and
  `InMemoryLegalBasisRegistry`'s own docstring says "PostgreSQL is the source of truth
  (`legal_basis_per_document_type`, `db/README.md`)". That table has never existed, so the
  registry was registered `provisional=True` against an in-memory dict that nothing writes to
  and that empties on restart.

  The consequence was not a degraded gate, it was a closed door. Every upload reached
  `resolve_basis` with an empty register and came back `corpus_blocked / no_legal_basis`, which
  is the correct answer to "is there a recorded basis" and the wrong state for a platform to be
  permanently stuck in. Observed live on 2026-12-04: depositing a PDF logged
  `document.scan.no_scanner`, then `privacy.corpus.blocked reason_code=no_legal_basis`, and
  returned 409 - with no operator action able to change the outcome.

  This gives the register somewhere to live. It does not weaken the gate: an empty table still
  blocks, every branch of `resolve_basis` still applies, and the only new capability is that a
  tenant can now *record* a basis and have it honoured.

Tables and columns:
  New table `legal_basis_per_document_type`: `tenant_id`, `document_type`, `basis_ref`, `basis`,
  `purposes`, `registered_at`, `registered_by_user_id`, `consent_proof_ref`, `art14_notice_ref`,
  `withdrawn_at`; index `legal_basis_active_idx`. No existing table is altered.

  Keyed `(tenant_id, document_type, basis_ref)`, matching `InMemoryLegalBasisRegistry`'s dict key
  exactly, so the two adapters cannot disagree about identity. `basis_ref` is an opaque handle
  quoted by the uploader; it is meaningless outside its tenant, which is why it is not unique on
  its own.

  `purposes` is a text[] rather than a join table. It is a closed vocabulary of at most a dozen
  codes, always read whole with its entry and never queried across entries, so a second table
  would add a join to every upload and buy nothing. A CHECK keeps it non-empty: an entry with no
  purpose would satisfy `has_basis` while covering nothing, which is the one shape
  `LegalBasisEntry.__post_init__` refuses to construct in Python and so must be unbuildable here
  too.

  The register itself is about no data subject: a document-type code, an opaque reference, an
  art. 6 code, purpose codes, and references to records held elsewhere. `consent_proof_ref`
  points AT a consent record; it is never the consent text and never the subject. The register
  outlives the documents it governed, and must, since an erasure has to remain explainable
  afterwards. The one exception is `registered_by_user_id` - see Personal data below.

Fail-closed properties this preserves:
  - An absent row is a block, not a default-allow: the adapter returns None and `resolve_basis`
    raises. There is no server_default that could manufacture a basis.
  - `withdrawn_at` is honoured by the same `is_active(now=...)` the in-memory adapter uses, so
    art. 7(3) withdrawal takes effect the moment it is recorded. This is why the adapter reads
    the row per upload instead of caching the register: a cached withdrawal is processing with no
    basis.
  - `consent_needs_proof` is a CHECK, not a convention. Consent that cannot be proven is not
    consent (art. 7(1)); the Python dataclass already refuses it, and a database that accepted it
    would make the two disagree about what is storable.

Personal data:
  YES, one column: `registered_by_user_id` is pseudonymous - it names the human who recorded the
  basis. Every other column is tenant configuration or a pointer, as described above.

Retention:
  Register rows: legal_obligation, life of the tenant + 36 months, clock `tenants.closed_at`,
  then delete - by the `ON DELETE CASCADE` from `tenants` when that row is removed. Same rule as
  `provider_activations`: the record of why processing was lawful must outlive the processing.
  `registered_by_user_id`: with the user, clock `users.erased_at`, then anonymise.

Erasure:
  A subject request sets `registered_by_user_id` to NULL; the row itself is not erased, because
  deleting it would make the basis an erased document was processed under unanswerable. Rows in
  `db/schema/retention.md` and `db/schema/erasure.md`, with the verification query.

Tenant isolation:
  `tenant_id` leads the primary key, references `tenants`, and the table is under tenant RLS
  (`enable_tenant_rls`). `basis_ref` is unique only within its tenant, so a reference quoted from
  another tenant resolves to nothing.

Expand/contract phase:
  Expand only. A new table; nothing existing is altered or read differently, and the gate already
  treats an absent row as a refusal.

Rollback plan:
  Reversible. downgrade() drops the table, after which every upload returns `corpus_blocked /
  no_legal_basis` again - the state this revision found, and a safe failure needing no
  compensating action. No data migration either way: nothing reads this table except the gate,
  and the gate treats absence as refusal.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_ids
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0016_legal_basis_register"
down_revision = "0015_state_vocabulary"
branch_labels = None
depends_on = None

# Mirrors `app/privacy/legal_basis.py:Art6Basis`. Written out rather than imported: a migration
# must keep working when the application code it was written against has moved on.
ART6_BASES = (
    "consent",
    "contract",
    "legal_obligation",
    "vital_interests",
    "public_task",
    "legitimate_interests",
)

# The same shape 0008 applies to corpus_document_types.document_type, so the two sides of the
# join cannot drift. A document type is a tenant-configured CODE, never a value lifted from a file.
DOCUMENT_TYPE_SHAPE = "^[a-z0-9_]{1,64}$"
# An opaque handle, not a UUID: ADR 0019 settled that resource ids are opaque, and an uploader
# quotes this one, so it has to be typable and stable.
REF_SHAPE = "^[A-Za-z0-9_-]{1,64}$"

# Mirrors `app/privacy/legal_basis.py:Purpose`. The whole permitted set; anything in
# FORBIDDEN_PURPOSES is absent from this list and therefore unstorable.
PURPOSES = ("analysis", "search", "correction", "export")


def upgrade() -> None:
    op.create_table(
        "legal_basis_per_document_type",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_type", sa.Text(), nullable=False),
        # The handle the uploader quotes. Scoped to the tenant: a reference from another tenant
        # does not resolve here at all, which is the defence `resolve_basis` re-checks anyway.
        sa.Column("basis_ref", sa.Text(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("purposes", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column(
            "registered_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("registered_by_user_id", sa.Uuid(), nullable=True),
        # A POINTER to a consent record, never the consent itself and never the subject.
        sa.Column("consent_proof_ref", sa.Text(), nullable=True),
        # How art. 14 information reaches people named INSIDE the documents - a depositor's
        # consent does not cover them.
        sa.Column("art14_notice_ref", sa.Text(), nullable=True),
        # art. 7(3). Nullable, and never back-dated by the application.
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint(
            "tenant_id", "document_type", "basis_ref", name="legal_basis_per_document_type_pk"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="legal_basis_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "document_type ~ '" + DOCUMENT_TYPE_SHAPE + "'",
            name="legal_basis_document_type_is_code",
        ),
        sa.CheckConstraint("basis_ref ~ '" + REF_SHAPE + "'", name="legal_basis_ref_shape"),
        sa.CheckConstraint(
            "basis = ANY(ARRAY" + str(list(ART6_BASES)) + "::text[])",
            name="legal_basis_known",
        ),
        # An entry with no purpose would answer `has_basis` while covering nothing.
        sa.CheckConstraint(
            "cardinality(purposes) >= 1", name="legal_basis_has_at_least_one_purpose"
        ),
        # The closed vocabulary, by containment. PostgreSQL forbids a subquery in a CHECK, so
        # `NOT EXISTS (SELECT ... unnest(purposes) ...)` is not available - and an allowlist is
        # the better constraint anyway: it pins the four purposes rather than merely asserting
        # the strings look like codes, and it is the same `<@ ARRAY[...]` idiom 0008 uses for
        # `document_acl.roles_allowed`. FORBIDDEN_PURPOSES (training, advertising, profiling,
        # resale, …) are excluded by construction, which is the point of naming them.
        sa.CheckConstraint(
            "purposes <@ ARRAY" + str(list(PURPOSES)) + "::text[]",
            name="legal_basis_purposes_known",
        ),
        # art. 7(1): consent that cannot be proven is not consent.
        sa.CheckConstraint(
            "basis <> 'consent' OR consent_proof_ref IS NOT NULL",
            name="legal_basis_consent_needs_proof",
        ),
    )
    enforce_ids("legal_basis_per_document_type", "basis_ref")
    # Access path: one lookup per upload, by the full key, filtered to active entries.
    op.create_index(
        "legal_basis_active_idx",
        "legal_basis_per_document_type",
        ["tenant_id", "document_type"],
        postgresql_where=sa.text("withdrawn_at IS NULL"),
    )
    enable_tenant_rls("legal_basis_per_document_type")
    # The api resolves and records bases. Workers never need to: a worker acts on a document the
    # gate already released, and re-deciding lawfulness downstream would be a second, weaker gate.
    grant("legal_basis_per_document_type", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("legal_basis_per_document_type", ROLE_WORKER, "SELECT")
    grant("legal_basis_per_document_type", ROLE_AUDITOR, "SELECT")
    # No DELETE for anyone, deliberately. A basis is withdrawn by setting `withdrawn_at`, never
    # by removing the row: after an erasure someone has to be able to answer "under what basis
    # was this processed", and a deleted register cannot answer it.


def downgrade() -> None:
    drop_tenant_rls("legal_basis_per_document_type")
    op.drop_index("legal_basis_active_idx", table_name="legal_basis_per_document_type")
    op.drop_table("legal_basis_per_document_type")
