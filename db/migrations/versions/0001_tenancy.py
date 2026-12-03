"""Tenancy and identity: tenants, users, memberships.

Purpose:
  Establish the tenant as the root of every access decision, the user as a tenant-scoped
  identity, and the membership as the only place a role is granted. Nothing else in the schema
  may invent a tenant or a role.

Tables and columns:
  tenants(tenant_id PK, slug, tenant_name, status, data_region, rag_enabled,
    default_sensitivity, max_document_bytes, max_pages_per_document, max_concurrent_jobs,
    created_at, updated_at, closed_at)
  users(user_id PK, tenant_id FK tenants, external_subject, email, full_name, locale, status,
    audit_pseudonym, last_seen_at, created_at, updated_at, erased_at)
  memberships(membership_id PK, tenant_id, user_id, role, granted_by_user_id, granted_at,
    expires_at, revoked_at, reason_code)
  Roles docagent_api / docagent_worker / docagent_auditor are created NOLOGIN, passwordless.

Personal data:
  YES. users.email and users.full_name identify a natural person directly.
  users.external_subject, users.audit_pseudonym, users.last_seen_at and
  memberships.granted_by_user_id are pseudonymous but linkable, so they are treated as
  personal data too. tenants holds organisation data only.

Retention:
  users.email, users.full_name, users.external_subject, users.locale: life of the membership
  plus 90 days, clock starts at users.erased_at (set when the last membership is revoked),
  end-of-life action anonymise - the row must survive so audit_log and document_versions keep
  a non-null author reference. users.last_seen_at: 90 days, clock starts at write, delete.
  users.audit_pseudonym: 12 months after erasure, matching audit_log, then delete.
  memberships rows: 12 months after revoked_at, then delete. Mirrored in
  db/schema/retention.md, every row citing 0001_tenancy.

Erasure:
  users.email -> overwrite with 'erased+<user_id>@invalid.local'; users.full_name -> NULL;
  users.external_subject -> NULL; users.last_seen_at -> NULL; users.status -> 'erased';
  erased_at set. memberships -> row delete. Verification: a tenant-scoped SELECT counting rows
  where the identifying columns are still populated must return 0. Queries are recorded in
  db/schema/erasure.md citing 0001_tenancy, and executed by scripts/erasure-e2e-test.sh.

Tenant isolation:
  tenant_id is NOT NULL on users and memberships, and tenants.tenant_id is itself the tenant
  key, so every table in this revision carries it. Isolation is enforced by BOTH layers and
  both are real DDL here: (a) the application predicate of db/queries/acl.md is the primary
  control because only it can express the role dimension; (b) row-level security is enabled
  and FORCEd on all three tables with a deny-by-default policy on
  docagent.tenant_id, so a query that forgets the predicate returns zero rows instead of
  another tenant's row - including for the table owner. users carries UNIQUE
  (tenant_id, user_id) and memberships references it with a COMPOSITE foreign key, which makes
  a membership pointing at another tenant's user structurally impossible rather than merely
  checked. Every index created here leads with tenant_id.

Expand/contract phase:
  expand - first revision, creates new structures only.

Rollback plan:
  Authoritative path: this is the root revision, so recovery is a drop of the three tables and
  their policies via downgrade() on a database that holds no real document yet. Once real data
  exists this revision is NOT reversible: dropping tenants would destroy every tenant-scoped
  row by cascade. From that point the recovery path is restore from backup plus erasure replay
  (infra/backup/), never a downgrade. The group roles are left in place by downgrade because
  other databases in the cluster may depend on them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    create_app_roles,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0001_tenancy"
down_revision = None
branch_labels = None
depends_on = None

ROLE_NAMES = (
    "platform_admin",
    "tenant_admin",
    "editor",
    "reviewer",
    "reader",
    "auditor",
)
SENSITIVITY = ("public", "internal", "confidential", "sensitive")


def upgrade() -> None:
    create_app_roles()

    op.create_table(
        "tenants",
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("tenant_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("data_region", sa.Text(), nullable=False),
        # Fail closed: RAG is off and sensitivity is the highest level until a tenant decides.
        sa.Column(
            "rag_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "default_sensitivity", sa.Text(), nullable=False, server_default="sensitive"
        ),
        sa.Column(
            "max_document_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default="52428800",
        ),
        sa.Column(
            "max_pages_per_document", sa.Integer(), nullable=False, server_default="200"
        ),
        sa.Column(
            "max_concurrent_jobs", sa.Integer(), nullable=False, server_default="2"
        ),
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
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status in ('active', 'suspended', 'closed')", name="tenants_status_known"
        ),
        sa.CheckConstraint(
            "default_sensitivity in " + str(SENSITIVITY),
            name="tenants_default_sensitivity_known",
        ),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$'", name="tenants_slug_shape"
        ),
        sa.CheckConstraint(
            "max_document_bytes between 1 and 1073741824", name="tenants_size_quota"
        ),
        sa.CheckConstraint(
            "max_pages_per_document between 1 and 5000", name="tenants_page_quota"
        ),
        sa.CheckConstraint(
            "max_concurrent_jobs between 1 and 8", name="tenants_job_quota"
        ),
        sa.CheckConstraint(
            "(status = 'closed') = (closed_at is not null)",
            name="tenants_closed_consistent",
        ),
    )
    # Access path: resolve a tenant from the URL slug on every request.
    op.create_index("tenants_slug_key", "tenants", ["slug"], unique=True)

    op.create_table(
        "users",
        sa.Column(
            "user_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        # Opaque identity-provider subject; edge-auth owns authentication, not this table.
        sa.Column("external_subject", sa.Text(), nullable=True),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=True),
        sa.Column("locale", sa.Text(), nullable=False, server_default="fr-FR"),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        # Stable HMAC written by the API so audit_log never needs an address or a name.
        sa.Column("audit_pseudonym", sa.LargeBinary(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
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
            name="users_tenant_fk",
            ondelete="CASCADE",
        ),
        # Composite target: every child table points at (tenant_id, user_id), never user_id.
        sa.UniqueConstraint("tenant_id", "user_id", name="users_tenant_user_key"),
        sa.CheckConstraint(
            "status in ('active', 'invited', 'disabled', 'erased')",
            name="users_status_known",
        ),
        sa.CheckConstraint(
            "(status = 'erased') = (erased_at is not null)",
            name="users_erased_consistent",
        ),
        sa.CheckConstraint(
            "octet_length(audit_pseudonym) = 32", name="users_pseudonym_is_hmac"
        ),
        sa.CheckConstraint(
            "length(email) between 3 and 320", name="users_email_bounded"
        ),
        sa.CheckConstraint(
            "full_name is null or length(full_name) <= 200", name="users_name_bounded"
        ),
    )
    # Access path: sign-in and invitation lookup, scoped to the tenant. Case-insensitive.
    op.create_index(
        "users_tenant_email_key",
        "users",
        ["tenant_id", sa.text("lower(email)")],
        unique=True,
    )
    # Access path: resolve the actor of an audit_log row back to a user, within a tenant.
    op.create_index(
        "users_tenant_pseudonym_key",
        "users",
        ["tenant_id", "audit_pseudonym"],
        unique=True,
    )
    op.create_index(
        "users_tenant_subject_key",
        "users",
        ["tenant_id", "external_subject"],
        unique=True,
        postgresql_where=sa.text("external_subject is not null"),
    )

    op.create_table(
        "memberships",
        sa.Column(
            "membership_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.user_id"],
            name="memberships_user_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "granted_by_user_id"],
            ["users.tenant_id", "users.user_id"],
            name="memberships_granted_by_fk",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("role in " + str(ROLE_NAMES), name="memberships_role_known"),
        # platform_admin has no tenant content access by default: granting it inside a tenant
        # is the time-boxed, logged exception, so it must expire and carry a reason code.
        sa.CheckConstraint(
            "role <> 'platform_admin' or (expires_at is not null and reason_code is not null)",
            name="memberships_platform_admin_time_boxed",
        ),
        sa.CheckConstraint(
            "expires_at is null or expires_at > granted_at",
            name="memberships_expiry_after_grant",
        ),
        sa.CheckConstraint(
            "reason_code is null or reason_code ~ '^[a-z0-9_.]{1,64}$'",
            name="memberships_reason_is_code",
        ),
    )
    # Access path: "what may this user do in this tenant right now" - the ACL predicate's join.
    op.create_index(
        "memberships_tenant_user_role_key",
        "memberships",
        ["tenant_id", "user_id", "role"],
        unique=True,
        postgresql_where=sa.text("revoked_at is null"),
    )
    # Access path: expiry sweep for time-boxed grants.
    op.create_index(
        "memberships_expiry_idx",
        "memberships",
        ["tenant_id", "expires_at"],
        postgresql_where=sa.text("revoked_at is null and expires_at is not null"),
    )

    for table in ("tenants", "users", "memberships"):
        enable_tenant_rls(table)

    grant("tenants", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("tenants", ROLE_WORKER, "SELECT")
    grant("tenants", ROLE_AUDITOR, "SELECT")
    grant("users", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("users", ROLE_WORKER, "SELECT")
    grant("users", ROLE_AUDITOR, "SELECT")
    grant("memberships", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("memberships", ROLE_WORKER, "SELECT")
    grant("memberships", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE users IS "
        "'Personal data. Erasure anonymises in place so author references survive; "
        "see db/schema/erasure.md rows citing 0001_tenancy.'"
    )


def downgrade() -> None:
    for table in ("memberships", "users", "tenants"):
        drop_tenant_rls(table)
    op.drop_table("memberships")
    op.drop_table("users")
    op.drop_table("tenants")
