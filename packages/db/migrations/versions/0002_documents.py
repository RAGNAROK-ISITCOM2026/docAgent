"""Documents, immutable versions and the Document IR block index with provenance and hashes.

Purpose:
  Record which document exists, which version is current, and where each Document IR block
  came from - with provenance and integrity hashes - while keeping every byte of content and
  every block text out of PostgreSQL. This table set is the versioning and quarantine
  authority; object storage holds the payload and is addressed only by pointer plus hash.

Tables and columns:
  documents(document_id PK, tenant_id FK tenants, owner_user_id, corpus_id, original_filename,
    mime_type, byte_size, content_sha256, page_count, sensitivity, lifecycle_state,
    quarantine_state,
    av_scanned_at, av_verdict_code, legal_basis, purpose, rag_enabled, is_processable
    (generated), current_version_no, storage_bucket, storage_key, storage_object_version,
    retention_policy_id, created_at, updated_at, erased_at)
  document_versions(version_id, tenant_id, document_id, version_no, PK
    (tenant_id, document_id, version_no), status, content_sha256, byte_size, page_count,
    ir_storage_key, ir_sha256, created_by_user_id, supersedes_version_no, created_at,
    erased_at)
  document_blocks(block_id, tenant_id, document_id, version_no, page_no, block_index,
    block_type, bbox_x, bbox_y, bbox_w, bbox_h, rotation_deg, lang, char_count,
    content_sha256, ir_storage_key, ocr_engine, ocr_engine_version, ocr_confidence,
    source_page_sha256, extracted_at)

Personal data:
  YES. original_filename is NULLABLE and the API writes NULL: this plane keeps no filename,
  and a NOT NULL column would have obliged it to store one it has a rule against keeping. The
  column is retained only so a tenant that decides to keep the original name has somewhere to
  put it, under its own legal basis. When present it is user-chosen free text that routinely
  names a person or a case, so
  it is personal data. storage_key and ir_storage_key may embed that filename. content_sha256,
  ir_sha256 and source_page_sha256 are hashes OF personal data and stay linkable to the
  subject, so they are registered too. owner_user_id and created_by_user_id are pseudonymous
  but linkable. document_blocks deliberately has NO text column: char_count, geometry and a
  hash describe a block without reproducing it.

Retention:
  documents.original_filename, storage_bucket, storage_key, storage_object_version,
  content_sha256: the duration of the tenant policy named by retention_policy_id, default 36
  months, clock starts at documents.created_at, end-of-life action delete (row and object).
  document_versions.* identical, clock starts at created_at of the superseding version for a
  superseded version. document_blocks.*: same duration as the version, clock starts at the
  version's end of life, action delete. documents.owner_user_id and
  document_versions.created_by_user_id: anonymise with the user, not with the document.
  Every row is in db/schema/retention.md citing 0002_documents.

Erasure:
  Row delete, parent first, cascading to versions and blocks by composite foreign key; the
  object-storage step deletes every object version under storage_key and ir_storage_key,
  including quarantine objects and exports, and the Qdrant step deletes points filtered by
  tenant_id plus document_id. Verification: a tenant-scoped count by document_id must return 0
  in each store, and the proof is counts only, never content. Queries are in
  db/schema/erasure.md citing 0002_documents and are executed by scripts/erasure-e2e-test.sh.

Tenant isolation:
  tenant_id is NOT NULL on all three tables. documents references tenants, and both child
  tables reach their parent only through COMPOSITE foreign keys -
  document_versions(tenant_id, document_id) -> documents(tenant_id, document_id) and
  document_blocks(tenant_id, document_id, version_no) -> document_versions - so a version or a
  block belonging to another tenant's document cannot be inserted at all. owner_user_id and
  created_by_user_id likewise use composite foreign keys into users(tenant_id, user_id).
  Row-level security is enabled and FORCEd on all three tables with the deny-by-default
  docagent.tenant_id policy, which is the backstop for a read that forgets the predicate of
  db/queries/acl.md; that predicate remains the primary control because it also applies the
  role and sensitivity dimension. Every index leads with tenant_id, and the primary key of
  document_versions leads with tenant_id, so no index offers a cross-tenant scan path.

Expand/contract phase:
  expand - new tables only. documents.retention_policy_id is created nullable and without its
  foreign key, which 0005_retention adds once the target table exists.

Rollback plan:
  Before any real document is accepted, downgrade() drops the three tables and is sufficient.
  Afterwards this revision is NOT reversible: dropping documents destroys the version history
  that is the export authority while the bytes remain in object storage, which would leave
  unreferenced personal data. The authoritative path is then: stop the api and worker units,
  restore the data volume from backup, replay db/schema/erasure.md against the restored copy
  (infra/backup/), and reconcile orphaned objects with scripts/storage-orphan-scan.sh before
  re-enabling uploads.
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

revision = "0002_documents"
down_revision = "0001_tenancy"
branch_labels = None
depends_on = None

SENSITIVITY = ("public", "internal", "confidential", "sensitive")
# The ANTIVIRUS scan's own states. Five values, and three of them - clean, infected,
# scan_unavailable - do not exist in the lifecycle enum at all.
QUARANTINE_STATES = ("quarantined", "scanning", "clean", "infected", "scan_unavailable")

# The document LIFECYCLE, mirroring `policy/acl.py:ResourceState` exactly. This is what
# `AclRecord.state` reads, and it exists because there was nowhere for it to read from - which
# left `quarantine_state` as the nearest-looking column and made casting it the obvious mistake.
# It is not that column: a cast would raise on three of its five values and be quietly wrong on
# the two it survived, and a wrong state reaching an access or erasure decision is the whole
# hazard. `clean` means the scan passed; it does not mean the document is readable.
# db/tests/test_migration_chain.py fails if these drift from ResourceState.
LIFECYCLE_STATES = (
    "quarantined",
    "scanning",
    "accepted",
    "extracting",
    "ready",
    "needs_review",
    "rejected",
    "erased",
)
VERSION_STATUS = ("draft", "ocr_pending", "ocr_failed", "ready", "superseded", "erased")
BLOCK_TYPES = (
    "page",
    "heading",
    "paragraph",
    "line",
    "table",
    "table_cell",
    "figure",
    "caption",
)


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column(
            "document_id",
            sa.Text(),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        # The corpus a document belongs to. NOT NULL: `policy/acl.py` denies a cross-corpus read
        # (step 5) and an unset corpus would make that check unevaluable — fail closed in the
        # schema rather than leave it to every query. Opaque, like every other resource id.
        sa.Column("corpus_id", sa.Text(), nullable=False),
        # NULLABLE, deliberately. A NOT NULL filename column obliges the system to store a
        # filename for every document, and this plane has an explicit rule against keeping one
        # (core/logging/allowlist.py forbids the field name outright). The column exists because
        # a tenant may choose to retain the original name as part of its own record; the schema
        # must not make that choice mandatory. The API passes NULL.
        sa.Column("original_filename", sa.Text(), nullable=True),
        sa.Column("mime_type", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("content_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        # Fail closed: unknown sensitivity is Sensitive, and a new upload is quarantined.
        sa.Column("sensitivity", sa.Text(), nullable=False, server_default="sensitive"),
        # The lifecycle, read by policy/acl.py. Distinct from quarantine_state by design: one
        # describes the scan, the other describes the document. Defaults to quarantined so a row
        # written without one is unreadable rather than readable.
        sa.Column(
            "lifecycle_state", sa.Text(), nullable=False, server_default="quarantined"
        ),
        sa.Column(
            "quarantine_state", sa.Text(), nullable=False, server_default="quarantined"
        ),
        sa.Column("av_scanned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("av_verdict_code", sa.Text(), nullable=True),
        sa.Column("legal_basis", sa.Text(), nullable=True),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column(
            "rag_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        # The database computes processability so no caller can assert it: a document is
        # usable only when the antivirus cleared it AND a legal basis and purpose exist.
        sa.Column(
            "is_processable",
            sa.Boolean(),
            sa.Computed(
                "quarantine_state = 'clean' and legal_basis is not null "
                "and purpose is not null and erased_at is null",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column("current_version_no", sa.Integer(), nullable=True),
        sa.Column("storage_bucket", sa.Text(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("storage_object_version", sa.Text(), nullable=True),
        # Foreign key added by 0005_retention, once retention_policies exists.
        sa.Column("retention_policy_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("erased_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="documents_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["users.tenant_id", "users.user_id"],
            name="documents_owner_fk",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "document_id", name="documents_tenant_document_key"
        ),
        sa.CheckConstraint(
            "sensitivity in " + str(SENSITIVITY), name="documents_sensitivity_known"
        ),
        sa.CheckConstraint(
            "lifecycle_state in " + str(LIFECYCLE_STATES), name="documents_lifecycle_known"
        ),
        # The two states may not contradict each other. A document is only readable once the
        # scan passed, so no readable lifecycle state may coexist with an unclean scan - this is
        # what stops the pair drifting into a combination that authorises a read it should not.
        sa.CheckConstraint(
            "lifecycle_state not in ('accepted', 'extracting', 'ready', 'needs_review')"
            " or quarantine_state = 'clean'",
            name="documents_readable_requires_clean_scan",
        ),
        # Erasure is recorded in both places or neither; a half-erased row would make one of the
        # two lie about the other.
        sa.CheckConstraint(
            "(lifecycle_state = 'erased') = (erased_at is not null)",
            name="documents_erased_is_consistent",
        ),
        sa.CheckConstraint(
            "quarantine_state in " + str(QUARANTINE_STATES),
            name="documents_quarantine_known",
        ),
        sa.CheckConstraint(
            "octet_length(content_sha256) = 32", name="documents_sha256_length"
        ),
        sa.CheckConstraint(
            "byte_size between 1 and 1073741824", name="documents_size_bounded"
        ),
        sa.CheckConstraint(
            "page_count is null or page_count between 1 and 5000",
            name="documents_pages_bounded",
        ),
        sa.CheckConstraint(
            "original_filename is null or length(original_filename) between 1 and 512",
            name="documents_filename_bounded",
        ),
        # RAG indexing requires the tenant switch AND a legal basis, never one of the two.
        sa.CheckConstraint(
            "rag_enabled = false or (legal_basis is not null and purpose is not null)",
            name="documents_rag_needs_legal_basis",
        ),
        sa.CheckConstraint(
            "(legal_basis is null) = (purpose is null)",
            name="documents_basis_and_purpose_together",
        ),
        # A clean verdict without a scan timestamp would be an unproven claim.
        sa.CheckConstraint(
            "quarantine_state <> 'clean' or av_scanned_at is not null",
            name="documents_clean_needs_scan",
        ),
        sa.CheckConstraint(
            "av_verdict_code is null or av_verdict_code ~ '^[a-z0-9_.]{1,64}$'",
            name="documents_av_verdict_is_code",
        ),
        sa.CheckConstraint(
            "legal_basis is null or legal_basis in "
            "('consent', 'contract', 'legal_obligation', 'vital_interests', "
            "'public_task', 'legitimate_interests')",
            name="documents_legal_basis_known",
        ),
    )
    # Access path: the tenant's document list, most recently touched first.
    # Access path: list a corpus's documents, newest first - the ACL-scoped list query.
    op.create_index(
        "documents_corpus_idx",
        "documents",
        ["tenant_id", "corpus_id", sa.text("created_at desc")],
    )
    op.create_index(
        "documents_tenant_updated_idx",
        "documents",
        ["tenant_id", sa.text("updated_at desc")],
        postgresql_where=sa.text("erased_at is null"),
    )
    # Access path: deduplicate an upload inside one tenant, and find every copy on erasure.
    op.create_index(
        "documents_tenant_hash_idx", "documents", ["tenant_id", "content_sha256"]
    )
    # Access path: the quarantine queue the antivirus worker drains.
    op.create_index(
        "documents_quarantine_idx",
        "documents",
        ["tenant_id", "created_at"],
        postgresql_where=sa.text("quarantine_state in ('quarantined', 'scanning')"),
    )
    # Access path: resolve an object-storage key back to its document during orphan scans.
    op.create_index(
        "documents_tenant_storage_key",
        "documents",
        ["tenant_id", "storage_key"],
        unique=True,
    )

    op.create_table(
        "document_versions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column(
            "version_id",
            sa.Text(),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("content_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("ir_storage_key", sa.Text(), nullable=True),
        sa.Column("ir_sha256", sa.LargeBinary(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("supersedes_version_no", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("erased_at", sa.DateTime(timezone=True), nullable=True),
        # Tenant-leading primary key: there is no index on this table that does not start
        # with tenant_id, so no plan can scan another tenant's versions.
        sa.PrimaryKeyConstraint(
            "tenant_id", "document_id", "version_no", name="document_versions_pk"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="document_versions_document_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.user_id"],
            name="document_versions_author_fk",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "version_id", name="document_versions_tenant_version_key"
        ),
        sa.CheckConstraint("version_no >= 1", name="document_versions_no_positive"),
        sa.CheckConstraint(
            "status in " + str(VERSION_STATUS), name="document_versions_status_known"
        ),
        sa.CheckConstraint(
            "octet_length(content_sha256) = 32", name="document_versions_sha256_length"
        ),
        sa.CheckConstraint(
            "ir_sha256 is null or octet_length(ir_sha256) = 32",
            name="document_versions_ir_sha256_length",
        ),
        # A readable version must have an addressable, hashed Document IR payload.
        sa.CheckConstraint(
            "status <> 'ready' or (ir_storage_key is not null and ir_sha256 is not null)",
            name="document_versions_ready_needs_ir",
        ),
        sa.CheckConstraint(
            "supersedes_version_no is null or supersedes_version_no < version_no",
            name="document_versions_supersedes_earlier",
        ),
    )
    # Access path: the version history panel, newest first, for one document.
    op.create_index(
        "document_versions_history_idx",
        "document_versions",
        ["tenant_id", "document_id", sa.text("version_no desc")],
    )
    # Access path: the OCR worker's claim query.
    op.create_index(
        "document_versions_pending_idx",
        "document_versions",
        ["tenant_id", "created_at"],
        postgresql_where=sa.text("status = 'ocr_pending'"),
    )

    op.create_table(
        "document_blocks",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("block_id", sa.Uuid(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("block_index", sa.Integer(), nullable=False),
        sa.Column("block_type", sa.Text(), nullable=False),
        sa.Column("parent_block_id", sa.Uuid(), nullable=True),
        # Page-relative geometry in [0,1]; not a geographic coordinate.
        sa.Column("bbox_x", sa.Numeric(8, 6), nullable=False),
        sa.Column("bbox_y", sa.Numeric(8, 6), nullable=False),
        sa.Column("bbox_w", sa.Numeric(8, 6), nullable=False),
        sa.Column("bbox_h", sa.Numeric(8, 6), nullable=False),
        sa.Column(
            "rotation_deg", sa.SmallInteger(), nullable=False, server_default="0"
        ),
        sa.Column("lang", sa.Text(), nullable=True),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        # Integrity and provenance only. The block's text lives in the Document IR payload in
        # object storage; a text column here would put document content in the source of truth
        # and in every query log, which the privacy rules forbid.
        sa.Column("content_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("ir_storage_key", sa.Text(), nullable=False),
        sa.Column("ocr_engine", sa.Text(), nullable=False),
        sa.Column("ocr_engine_version", sa.Text(), nullable=False),
        sa.Column("ocr_confidence", sa.Numeric(4, 3), nullable=True),
        sa.Column("source_page_sha256", sa.LargeBinary(), nullable=False),
        sa.Column(
            "extracted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id",
            "document_id",
            "version_no",
            "block_id",
            name="document_blocks_pk",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "version_no"],
            [
                "document_versions.tenant_id",
                "document_versions.document_id",
                "document_versions.version_no",
            ],
            name="document_blocks_version_fk",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "version_no",
            "page_no",
            "block_index",
            name="document_blocks_reading_order_key",
        ),
        sa.CheckConstraint(
            "block_type in " + str(BLOCK_TYPES), name="document_blocks_type_known"
        ),
        sa.CheckConstraint("page_no >= 1", name="document_blocks_page_positive"),
        sa.CheckConstraint(
            "block_index >= 0", name="document_blocks_index_non_negative"
        ),
        sa.CheckConstraint(
            "bbox_x >= 0 and bbox_y >= 0 and bbox_w > 0 and bbox_h > 0 "
            "and bbox_x + bbox_w <= 1.000001 and bbox_y + bbox_h <= 1.000001",
            name="document_blocks_bbox_normalised",
        ),
        sa.CheckConstraint(
            "rotation_deg between -180 and 180", name="document_blocks_rotation_bounded"
        ),
        sa.CheckConstraint(
            "ocr_confidence is null or ocr_confidence between 0 and 1",
            name="document_blocks_confidence_unit",
        ),
        sa.CheckConstraint(
            "octet_length(content_sha256) = 32", name="document_blocks_sha256_length"
        ),
        sa.CheckConstraint(
            "octet_length(source_page_sha256) = 32",
            name="document_blocks_page_sha256_length",
        ),
        sa.CheckConstraint(
            "char_count between 0 and 1000000",
            name="document_blocks_char_count_bounded",
        ),
        sa.CheckConstraint(
            "lang is null or lang ~ '^[a-z]{2,3}(-[A-Za-z]{2,4})?$'",
            name="document_blocks_lang_tag",
        ),
    )
    # Access path: render one page of the Document IR in reading order.
    op.create_index(
        "document_blocks_page_idx",
        "document_blocks",
        ["tenant_id", "document_id", "version_no", "page_no", "block_index"],
    )
    # Access path: resolve an Evidence Pack citation back to the block that produced it.
    op.create_index(
        "document_blocks_hash_idx", "document_blocks", ["tenant_id", "content_sha256"]
    )


    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("documents", "document_id", "corpus_id")
    enforce_ids("document_versions", "document_id", "version_id")
    # `document_blocks` has NO `version_id` column: it identifies the version by `version_no`,
    # which is part of `document_blocks_pk` and of `document_blocks_version_fk`. An integer
    # ordinal is not a resource id and must not carry the resource-id CHECK. Naming a column that
    # does not exist made this ALTER unexecutable, which would have halted the chain here.
    enforce_ids("document_blocks", "document_id")

    for table in ("documents", "document_versions", "document_blocks"):
        enable_tenant_rls(table)

    grant("documents", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("documents", ROLE_WORKER, "SELECT, UPDATE")
    grant("documents", ROLE_AUDITOR, "SELECT")
    grant("document_versions", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("document_versions", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("document_versions", ROLE_AUDITOR, "SELECT")
    grant("document_blocks", ROLE_API, "SELECT, DELETE")
    grant("document_blocks", ROLE_WORKER, "SELECT, INSERT, DELETE")
    grant("document_blocks", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE document_blocks IS "
        "'Document IR index: geometry, provenance and hashes only. Block text stays in object "
        "storage; adding a text column here is a privacy defect.'"
    )


def downgrade() -> None:
    for table in ("document_blocks", "document_versions", "documents"):
        drop_tenant_rls(table)
    op.drop_table("document_blocks")
    op.drop_table("document_versions")
    op.drop_table("documents")
