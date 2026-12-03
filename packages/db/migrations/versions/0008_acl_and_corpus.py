"""document_acl, acl_versions and corpus_document_types: the ACL relation and the corpus config.

Purpose:
  Give three decisions already implemented in the API plane somewhere to read from. (1)
  `policy/acl.py` evaluates `principals`, `roles_allowed`, `acl_version` and `rag_enabled` per
  object, and no relation held any of them, so `PostgresDocumentRepository` could not be
  written at all. (2) `policy/acl_versions.py` keeps a per-tenant monotonic ACL version that
  every cache key embeds; it lived only in memory, so a restart silently widened every cached
  read. (3) `privacy/legal_basis.py` resolves a corpus to the document type whose art. 6 basis
  governs it - server-side, so a client cannot choose the basis that gates its own upload -
  and with no mapping table every upload is refused `corpus_blocked`. That refusal is correct
  and stays correct; this revision supplies the configuration path it was missing.

Tables and columns:
  document_acl(tenant_id, document_id, PK (tenant_id, document_id), corpus_id, acl_version,
    principals text[], roles_allowed text[], rag_enabled, updated_at, updated_by_user_id)
  acl_versions(tenant_id PK, version, bumped_at, bumped_by_user_id, reason_code)
  corpus_document_types(tenant_id, corpus_id, PK (tenant_id, corpus_id), document_type,
    configured_at, configured_by_user_id, active)

Personal data:
  YES, pseudonymously. document_acl.principals holds pseudonymous user ids, which is a record
  of which people may read a document and is therefore personal data about them; the same is
  true of updated_by_user_id, configured_by_user_id and bumped_by_user_id. There is no name,
  no contact point, no filename and no document content in this revision. corpus_document_types
  holds a tenant's own classification vocabulary (`invoice`, `cv`) and a code-shaped
  document_type, never a value taken from a document. acl_versions holds a counter.

Retention:
  document_acl: with the document, deleted by cascade - an ACL for a deleted document is not
  a thing that can exist. acl_versions: life of the tenant; a counter that must never go
  backwards, because a reused version would make a stale cache entry look current.
  corpus_document_types: life of the corpus + 36 months, matching the legal-basis register it
  feeds, because the question "under what basis was this corpus processed" has to remain
  answerable for as long as the documents do. updated_by_user_id / configured_by_user_id /
  bumped_by_user_id: anonymised with the user, like every other author reference. Rows are in
  db/schema/retention.md citing 0008_acl_and_corpus.

Erasure:
  document_acl: row delete by cascade from the document, filtered by tenant_id + document_id -
  there is nothing to anonymise in place because the row has no reason to outlive its document.
  principals additionally has a per-user action: an erased user is removed from every
  principals array in the tenant, so an erased account stops appearing in grants it can no
  longer use. corpus_document_types and acl_versions are configuration and are not erased on a
  subject request; their author references are anonymised with the user. Verification queries
  are in db/schema/erasure.md citing 0008_acl_and_corpus.

Tenant isolation:
  tenant_id is NOT NULL and leads every primary key, so no index offers a cross-tenant scan
  path. document_acl's foreign key to documents is composite (tenant_id, document_id) with ON
  DELETE CASCADE, which makes a cross-tenant parent reference structurally impossible rather
  than checked at runtime. Row-level security is enabled and FORCEd on all three with the
  deny-by-default docagent.tenant_id policy. The application predicate in policy/acl.py stays
  PRIMARY: RLS can express the tenant dimension and cannot express the role and grant
  dimension, which is the part that decides whether a reviewer may read this document.

Expand/contract phase:
  expand - three new tables, no column added or altered on an existing one.

Rollback plan:
  Reversible. downgrade() drops the three tables. Consequences, in order of severity: the ACL
  relation disappears, so every object read falls back to whatever the repository does without
  it - verify that is a denial and not an allow before rolling back; the ACL version counter
  resets, so every cached read keyed on the old version must be invalidated by flushing the
  Redis namespaces in policy/acl_versions.ACL_DEPENDENT_NAMESPACES, or a stale entry will look
  current; and every corpus becomes unconfigured, so every upload returns corpus_blocked again.
  That last one is a safe failure and needs no compensating action.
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

revision = "0008_acl_and_corpus"
down_revision = "0007_agui_event_journal"
branch_labels = None
depends_on = None

# Mirrors docagent_shared.Role. A grant naming anything else is not a grant.
ROLE_NAMES = ("platform_admin", "tenant_admin", "editor", "reviewer", "reader", "auditor")

# A document type is a tenant-configured CODE, never a value lifted out of a document.
DOCUMENT_TYPE_SHAPE = "^[a-z0-9_]{1,64}$"
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"


def upgrade() -> None:
    op.create_table(
        "document_acl",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("corpus_id", sa.Text(), nullable=False),
        # The snapshot the grant was written against. policy/acl.py denies on a stale version
        # rather than gambling that the change was a widening.
        sa.Column("acl_version", sa.Text(), nullable=False),
        # Pseudonymous principal ids. An array rather than a join table: a grant list is read
        # on every object access and is short, so the join would cost more than it saves.
        sa.Column(
            "principals",
            sa.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "roles_allowed",
            sa.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "rag_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "document_id", name="document_acl_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="document_acl_document_fk",
            ondelete="CASCADE",
        ),
        # Every role named in a grant must be a real role, or the grant is unenforceable.
        sa.CheckConstraint(
            "roles_allowed <@ ARRAY" + str(list(ROLE_NAMES)) + "::text[]",
            name="document_acl_roles_known",
        ),
        # A bounded grant list: an unbounded one is a denial-of-service on every read.
        sa.CheckConstraint(
            "array_length(principals, 1) is null or array_length(principals, 1) <= 1000",
            name="document_acl_principals_bounded",
        ),
    )
    enforce_ids("document_acl", "document_id", "corpus_id", "acl_version")
    # Access path: the ACL lookup on every object read, and the corpus-scoped list.
    op.create_index(
        "document_acl_corpus_idx", "document_acl", ["tenant_id", "corpus_id", "document_id"]
    )
    # Access path: find every grant naming an erased user, for the per-user erasure step.
    op.create_index(
        "document_acl_principals_idx",
        "document_acl",
        ["principals"],
        postgresql_using="gin",
    )
    enable_tenant_rls("document_acl")
    grant("document_acl", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("document_acl", ROLE_WORKER, "SELECT")
    grant("document_acl", ROLE_AUDITOR, "SELECT")

    op.create_table(
        "acl_versions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        # Monotonic. Every Redis key embeds it, so going backwards would make a stale cached
        # read look current - which is a cross-user leak, not a cache miss.
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column(
            "bumped_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("bumped_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", name="acl_versions_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.tenant_id"], name="acl_versions_tenant_fk", ondelete="CASCADE"
        ),
        sa.CheckConstraint("version >= 1", name="acl_versions_positive"),
        sa.CheckConstraint(
            "reason_code is null or reason_code ~ '" + CODE_SHAPE + "'",
            name="acl_versions_reason_is_code",
        ),
    )
    enable_tenant_rls("acl_versions")
    grant("acl_versions", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("acl_versions", ROLE_WORKER, "SELECT")
    grant("acl_versions", ROLE_AUDITOR, "SELECT")

    op.create_table(
        "corpus_document_types",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("corpus_id", sa.Text(), nullable=False),
        # The key into legal_basis: which art. 6 basis and purpose govern this corpus. A code
        # from the tenant's own vocabulary, never a string taken from a document.
        sa.Column("document_type", sa.Text(), nullable=False),
        sa.Column(
            "configured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("configured_by_user_id", sa.Uuid(), nullable=True),
        # Deactivating a corpus must block its uploads immediately, which is why the resolver
        # reads this flag rather than just the row's existence.
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.PrimaryKeyConstraint("tenant_id", "corpus_id", name="corpus_document_types_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="corpus_document_types_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "document_type ~ '" + DOCUMENT_TYPE_SHAPE + "'",
            name="corpus_document_types_type_is_code",
        ),
    )
    enforce_ids("corpus_document_types", "corpus_id")
    # Access path: the upload gate's resolution, one row per upload.
    op.create_index(
        "corpus_document_types_active_idx",
        "corpus_document_types",
        ["tenant_id", "corpus_id"],
        postgresql_where=sa.text("active"),
    )
    enable_tenant_rls("corpus_document_types")
    grant("corpus_document_types", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("corpus_document_types", ROLE_WORKER, "SELECT")
    grant("corpus_document_types", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE corpus_document_types IS "
        "'Corpus -> document type, resolved server-side so a client cannot choose the legal "
        "basis that gates its own upload. An unmapped or inactive corpus blocks the upload.'"
    )


def downgrade() -> None:
    for table in ("corpus_document_types", "acl_versions", "document_acl"):
        drop_tenant_rls(table)
    op.drop_index("corpus_document_types_active_idx", table_name="corpus_document_types")
    op.drop_table("corpus_document_types")
    op.drop_table("acl_versions")
    op.drop_index("document_acl_principals_idx", table_name="document_acl")
    op.drop_index("document_acl_corpus_idx", table_name="document_acl")
    op.drop_table("document_acl")
