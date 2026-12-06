"""`upload_sessions`: tracks temporary uploads before final processing, closing the privacy `relation_absent` gap.
 
WHY THIS TABLE
-------------
Uploads are transient, staged before they become permanent documents/runs. They must be tracked
for time-based expiry and eventual erasure/purging, requiring a dedicated table to decouple
the temporary state from the permanent document/run state, especially for the transient upload
ID lifecycle.
 
Tables and columns:
  upload_sessions(tenant_id, upload_id, run_id, status, expires_at, byte_size,
  object_store_uri, created_at, completed_at).
 
Personal data:
  YES. `object_store_uri` contains a reference to the uploaded content. The upload_id is
  tied to a run, which is tied to a tenant and subject via `run_id`. Must be subject to
  erasure. Registered in `app/privacy/stores.py` as `postgres.upload_sessions`.
 
Retention:
  7 days (`expires_at` default), purged by `postgres.upload_sessions` in `purge_stores.py`.
 
Erasure:
  DELETE. Tied to the run via `run_id`. Subject scope by the associated run's subject.

Tenant isolation:
  `tenant_id` in the primary key, RLS forced.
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

MAX_UPLOAD_BYTES = 50 * 1024 * 1024 # 50 MiB limit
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
        sa.CheckConstraint("byte_size >= 0 AND byte_size <= :MAX_UPLOAD_BYTES", name="upload_sessions_byte_capped"),
        sa.CheckConstraint(
            "status <> 'completed' OR object_store_uri IS NOT NULL", name="upload_sessions_completed_has_uri"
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