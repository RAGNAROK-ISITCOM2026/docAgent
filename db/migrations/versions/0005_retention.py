"""Retention control plane: retention_policies and retention_purge_runs.

Purpose:
  Turn the written register in db/schema/retention.md into enforceable rows, and record every
  purge sweep with its proof. A policy without a legal basis and a purpose cannot be stored at
  all, and "keep indefinitely" is not representable: duration_days is NOT NULL and bounded.
  This revision also attaches documents.retention_policy_id to its target, which 0002 created
  nullable and unconstrained because this table did not exist yet.

Tables and columns:
  retention_policies(policy_id PK, tenant_id FK tenants, policy_key, target_store,
    target_table, target_column, legal_basis, purpose, duration_days, clock_starts_at,
    end_of_life_action, introduced_by_revision, active, created_at, superseded_by,
    superseded_at)
  retention_purge_runs(purge_run_id PK, tenant_id, policy_id, window_start, state, started_at,
    finished_at, rows_scanned, rows_purged, batch_size, resume_cursor, verified, verified_at,
    verification_result_count, error_code, correlation_id)
  documents: adds the composite foreign key documents_retention_policy_fk on
    (tenant_id, retention_policy_id); no column is added or altered.

Personal data:
  NO. These two tables describe policy and record sweep statistics. They store the identifier
  of a target table and the identifier of a target column as metadata strings, counts of rows
  scanned and purged, and a resume cursor that holds an opaque tenant-scoped row identifier -
  never a value copied out of the column a policy governs. A purge that needed to quote the
  data it deleted would be a leak, so the proof is a count.

Retention:
  Not applicable to a personal-data column, because this revision creates none. The policy
  rows themselves are configuration and are kept while they are active, then kept 36 months
  after superseded_at as the evidence of which rule applied when; purge-run rows are kept 36
  months after finished_at as the evidence that the rule ran. Both are declared in
  db/schema/retention.md as configuration rows citing 0005_retention.

Erasure:
  Not applicable to a personal-data column, because this revision creates none. A subject's
  erasure never removes a policy or a purge record: doing so would delete the proof that their
  data was purged on schedule. db/schema/erasure.md records that outcome explicitly, with a
  verification query asserting these tables hold no tenant-scoped reference to the subject,
  citing 0005_retention.

Tenant isolation:
  tenant_id is NOT NULL on both tables. retention_policies references tenants, and
  retention_purge_runs reaches its policy through the COMPOSITE foreign key
  (tenant_id, policy_id), so a sweep recorded against another tenant's policy cannot be
  inserted. The new foreign key on documents is COMPOSITE on (tenant_id,
  retention_policy_id), which makes it impossible to govern one tenant's document by another
  tenant's policy - the reason the constraint was deferred to this revision rather than
  written as a single-column reference in 0002. Row-level security is enabled and FORCEd on
  both tables with the deny-by-default docagent.tenant_id policy, so the purge worker binds
  one tenant per transaction and a platform-wide sweep loops over tenants; a forgotten
  predicate purges nothing instead of purging the wrong tenant. The ACL predicate of
  db/queries/acl.md stays primary because only tenant_admin and auditor may read policy rows.
  Both indexes lead with tenant_id.

Expand/contract phase:
  contract for documents.retention_policy_id - the column was expanded in 0002_documents and
  its constraint is enforced here; expand for the two new tables.

Rollback plan:
  downgrade() drops the new foreign key and both tables. It is safe for the schema but it
  disables the only machine-readable retention control: while these tables are absent, the
  purge worker must be stopped, because a worker that cannot read a policy must not guess one.
  The authoritative path is therefore: stop the privacy worker, downgrade, and treat the
  written register in db/schema/retention.md as the operative policy until a compensating
  forward migration re-creates the tables and the policy rows are re-seeded from it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_correlation_ids, enforce_ids
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0005_retention"
down_revision = "0004_rights"
branch_labels = None
depends_on = None

STORES = (
    "postgresql",
    "object_storage",
    "redis",
    "rabbitmq",
    "qdrant",
    "logs",
    "backups",
)
END_OF_LIFE_ACTIONS = ("delete", "anonymise", "pseudonymise", "aggregate")
CLOCKS = (
    "created_at",
    "updated_at",
    "last_access_at",
    "version_superseded_at",
    "job_finished_at",
    "request_closed_at",
    "membership_revoked_at",
)
PURGE_STATES = ("scheduled", "running", "succeeded", "failed", "partial")
LEGAL_BASES = (
    "consent",
    "contract",
    "legal_obligation",
    "vital_interests",
    "public_task",
    "legitimate_interests",
)
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"


def upgrade() -> None:
    op.create_table(
        "retention_policies",
        sa.Column(
            "policy_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("policy_key", sa.Text(), nullable=False),
        sa.Column("target_store", sa.Text(), nullable=False),
        sa.Column("target_table", sa.Text(), nullable=False),
        sa.Column("target_column", sa.Text(), nullable=True),
        # Fail closed: a duration without a basis and a purpose is not storable.
        sa.Column("legal_basis", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("duration_days", sa.Integer(), nullable=False),
        sa.Column("clock_starts_at", sa.Text(), nullable=False),
        sa.Column("end_of_life_action", sa.Text(), nullable=False),
        # Ties the row back to the migration that introduced the governed column, which is
        # what makes the "same change" rule checkable by scripts/migrate-check.sh.
        sa.Column("introduced_by_revision", sa.Text(), nullable=False),
        sa.Column(
            "active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("superseded_by", sa.Uuid(), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="retention_policies_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id", "policy_id", name="retention_policies_tenant_policy_key"
        ),
        sa.UniqueConstraint(
            "tenant_id", "policy_key", name="retention_policies_key_unique"
        ),
        sa.CheckConstraint(
            "target_store in " + str(STORES), name="retention_policies_store_known"
        ),
        sa.CheckConstraint(
            "end_of_life_action in " + str(END_OF_LIFE_ACTIONS),
            name="retention_policies_action_known",
        ),
        sa.CheckConstraint(
            "clock_starts_at in " + str(CLOCKS), name="retention_policies_clock_known"
        ),
        sa.CheckConstraint(
            "legal_basis in " + str(LEGAL_BASES), name="retention_policies_basis_known"
        ),
        # Bounded on both sides: zero days would purge on write, ten years is the ceiling.
        sa.CheckConstraint(
            "duration_days between 1 and 3650",
            name="retention_policies_duration_bounded",
        ),
        sa.CheckConstraint(
            "length(purpose) between 8 and 500",
            name="retention_policies_purpose_stated",
        ),
        sa.CheckConstraint(
            "policy_key ~ '^[a-z0-9_.]{3,80}$'", name="retention_policies_key_shape"
        ),
        sa.CheckConstraint(
            "introduced_by_revision ~ '^[0-9]{4}_[a-z][a-z0-9_]*$'",
            name="retention_policies_revision_shape",
        ),
        sa.CheckConstraint(
            "target_table ~ '^[a-z][a-z0-9_]{0,62}$'",
            name="retention_policies_table_shape",
        ),
        sa.CheckConstraint(
            "target_column is null or target_column ~ '^[a-z][a-z0-9_]{0,62}$'",
            name="retention_policies_column_shape",
        ),
        sa.CheckConstraint(
            "active = (superseded_at is null)",
            name="retention_policies_active_consistent",
        ),
        sa.CheckConstraint(
            "(superseded_by is null) = (superseded_at is null)",
            name="retention_policies_supersession_consistent",
        ),
    )
    # Self-reference added after creation so the table can point at its own successor.
    op.create_foreign_key(
        "retention_policies_superseded_by_fk",
        "retention_policies",
        "retention_policies",
        ["tenant_id", "superseded_by"],
        ["tenant_id", "policy_id"],
        ondelete="SET NULL",
    )
    # Access path: the policies the purge scheduler must evaluate for one tenant.
    op.create_index(
        "retention_policies_active_idx",
        "retention_policies",
        ["tenant_id", "target_store", "target_table"],
        postgresql_where=sa.text("active"),
    )

    op.create_table(
        "retention_purge_runs",
        sa.Column(
            "purge_run_id",
            sa.Text(),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        # The scheduling window makes a sweep idempotent: one run per policy per window.
        sa.Column("window_start", sa.Date(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="scheduled"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rows_scanned", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("rows_purged", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("batch_size", sa.Integer(), nullable=False, server_default="500"),
        # Opaque resumable cursor (a row identifier), so a sweep never runs as one long
        # transaction on the production volume.
        sa.Column("resume_cursor", sa.Text(), nullable=True),
        sa.Column(
            "verified", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_result_count", sa.BigInteger(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["retention_policies.tenant_id", "retention_policies.policy_id"],
            name="retention_purge_runs_policy_fk",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "policy_id",
            "window_start",
            name="retention_purge_runs_window_key",
        ),
        sa.CheckConstraint(
            "state in " + str(PURGE_STATES), name="retention_purge_runs_state_known"
        ),
        sa.CheckConstraint(
            "rows_scanned >= 0 and rows_purged >= 0",
            name="retention_purge_runs_counts_non_negative",
        ),
        sa.CheckConstraint(
            "rows_purged <= rows_scanned",
            name="retention_purge_runs_purged_within_scanned",
        ),
        # Batch size is bounded so a sweep cannot take a long lock on a 4 vCPU host.
        sa.CheckConstraint(
            "batch_size between 1 and 5000", name="retention_purge_runs_batch_bounded"
        ),
        sa.CheckConstraint(
            "verified = (verified_at is not null)",
            name="retention_purge_runs_verified_timestamped",
        ),
        # Success requires proof that nothing past its duration survived.
        sa.CheckConstraint(
            "state <> 'succeeded' or (verified and verification_result_count = 0 "
            "and finished_at is not null)",
            name="retention_purge_runs_success_needs_proof",
        ),
        sa.CheckConstraint(
            "state <> 'failed' or error_code is not null",
            name="retention_purge_runs_failure_has_code",
        ),
        sa.CheckConstraint(
            "error_code is null or error_code ~ '" + CODE_SHAPE + "'",
            name="retention_purge_runs_error_is_code",
        ),
        sa.CheckConstraint(
            "resume_cursor is null or length(resume_cursor) <= 128",
            name="retention_purge_runs_cursor_bounded",
        ),
        sa.CheckConstraint(
            "verification_result_count is null or verification_result_count >= 0",
            name="retention_purge_runs_count_non_negative",
        ),
    )
    # Access path: the sweep history of one policy, newest window first.
    op.create_index(
        "retention_purge_runs_policy_idx",
        "retention_purge_runs",
        ["tenant_id", "policy_id", sa.text("window_start desc")],
    )
    # Access path: unfinished or unproven sweeps - these are the operator's alert queue.
    op.create_index(
        "retention_purge_runs_open_idx",
        "retention_purge_runs",
        ["tenant_id", "state", "started_at"],
        postgresql_where=sa.text(
            "state in ('scheduled', 'running', 'failed', 'partial')"
        ),
    )


    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("retention_purge_runs", "purge_run_id")
    enforce_correlation_ids("retention_purge_runs", "correlation_id")

    for table in ("retention_policies", "retention_purge_runs"):
        enable_tenant_rls(table)

    grant("retention_policies", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("retention_policies", ROLE_WORKER, "SELECT")
    grant("retention_policies", ROLE_AUDITOR, "SELECT")
    grant("retention_purge_runs", ROLE_API, "SELECT")
    grant("retention_purge_runs", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("retention_purge_runs", ROLE_AUDITOR, "SELECT")

    # Contract step for 0002_documents: the governing policy must belong to the same tenant.
    op.create_foreign_key(
        "documents_retention_policy_fk",
        "documents",
        "retention_policies",
        ["tenant_id", "retention_policy_id"],
        ["tenant_id", "policy_id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("documents_retention_policy_fk", "documents", type_="foreignkey")
    for table in ("retention_purge_runs", "retention_policies"):
        drop_tenant_rls(table)
    op.drop_table("retention_purge_runs")
    op.drop_table("retention_policies")
