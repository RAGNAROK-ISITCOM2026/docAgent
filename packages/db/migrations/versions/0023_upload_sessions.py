"""`upload_sessions`: transient upload state with an explicit retention clock.

Purpose:
  Track staged uploads before final document processing, separately from the permanent document
  and run state, so incomplete uploads can expire and document-scoped erasure can reach them.

Tables and columns:
  upload_sessions(tenant_id, upload_id, run_id, status, expires_at, byte_size,
  object_store_uri, created_at, completed_at).

Personal data:
  YES. `object_store_uri` points at uploaded content and the resource ids are linkable activity
  data. Registered as `postgres.upload_sessions` in `app/privacy/stores.py`.

Retention:
  7 days from creation, enforced by the in-row `expires_at` clock.

Erasure:
  DELETE for document scope through `upload_sessions -> runs -> jobs.document_id`, and by cascade
  from the run. Subject scope is not supported: this table stores no subject identifier.

Tenant isolation:
  `tenant_id` in the primary key, RLS forced, and a composite foreign key to `runs`.

Expand/contract phase:
  Expand only. A new table; no existing table is altered.

Rollback plan:
  `downgrade` drops the table and its transient upload records. Permanent documents and runs are
  unaffected; incomplete upload sessions must be allowed to expire or be cancelled before rollback.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_correlation_ids, enforce_ids
from sqlalchemy.dialects import postgresql
from tenancy_rls import ROLE_API, drop_tenant_rls, enable_tenant_rls, grant

revision = "0023_upload_sessions"
down_revision = "0022_export_artifacts"
branch_labels = None
depends_on = None

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB limit
UPLOAD_STATUS = ("pending", "processing", "completed", "failed")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def upgrade() -> None:
    op.create_table(
        "upload_sessions",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("upload_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now() + interval '7 days'"),
        ),
        sa.Column("byte_size", sa.Integer(), nullable=True),
        sa.Column("object_store_uri", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "upload_id", name="upload_sessions_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="upload_sessions_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in_list("status", UPLOAD_STATUS), name="upload_sessions_status_known"),
        sa.CheckConstraint(
            f"byte_size >= 0 AND byte_size <= {MAX_UPLOAD_BYTES}",
            name="upload_sessions_byte_capped",
        ),
        sa.CheckConstraint(
            "status <> 'completed' OR object_store_uri IS NOT NULL",
            name="upload_sessions_completed_has_uri",
        ),
    )
    enforce_ids("upload_sessions", "run_id", "upload_id")
    enforce_correlation_ids("upload_sessions", "upload_id")
    enable_tenant_rls("upload_sessions")
    op.create_index("upload_sessions_run_idx", "upload_sessions", ["tenant_id", "run_id"])
    op.create_index("upload_sessions_expiry_idx", "upload_sessions", ["expires_at"])
    grant("upload_sessions", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")


def downgrade() -> None:
    drop_tenant_rls("upload_sessions")
    op.drop_index("upload_sessions_expiry_idx", table_name="upload_sessions")
    op.drop_index("upload_sessions_run_idx", table_name="upload_sessions")
    op.drop_table("upload_sessions")