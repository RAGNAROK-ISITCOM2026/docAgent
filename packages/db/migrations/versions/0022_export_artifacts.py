"""`export_artifacts`: the export ledger, the rendered bytes and the requester snapshot, one row.

WHY ONE TABLE
-------------
`POST /exports` queued a render that nothing consumed, and `GET /exports/{id}` read an empty
in-memory store. Three facts were missing and they belong to one export: which run it renders and
who asked (the `jobs` row records neither), whether a worker holds it (the idempotency ledger),
and the bytes plus the manifest that describes them. Splitting them would allow a row with bytes
and no requester, or a claim with no export behind it.

WHY POSTGRESQL AND NOT OBJECT STORAGE
-------------------------------------
No object eraser or purger exists yet (`privacy/erasure_stores.py` wires PostgreSQL specs only),
so an artefact written to VersityGW could not be proven erased. A row can: erasure is a DELETE
with a count, retention a purge spec. Exports are capped at 6 MiB, which a `bytea` holds. Moving
them to object storage is owed once an object eraser exists; until then the table is the honest
store.

Purpose:
  Persist exports so the export worker can claim, render and store them and the API can serve
  them, idempotent on `export_id` (the export job id).

Tables and columns:
  export_artifacts(tenant_id, export_id, run_id, format, locale, correlation_id, requested_by,
  requested_by_user_id, requested_roles, acl_version, corpus_id, state, failure_code, attempt, lease_holder,
  lease_expires_at, media_type, byte_size, content_hash, manifest jsonb, content bytea,
  created_at, finished_at, expires_at).

Personal data:
  YES. `content` and `manifest` are derived from document content (rendered report sections and
  their sources). `requested_by` is the requester's identity, which in some deployments is an
  email; `requested_by_user_id` is the pseudonymous `users.user_id` a subject erasure binds.
  None of them is ever logged. Registered in `app/privacy/stores.py` as
  `postgres.export_artifacts`.

Retention:
  7 days (`expires_at` default), purged by `postgres.export_artifacts` in `purge_stores.py`.

Erasure:
  DELETE. Document scope through the run's job (`export_artifacts -> runs -> jobs.document_id`),
  and also by cascade from the run. Subject scope by `requested_by_user_id`, because this row,
  unlike the other run outputs, holds the requester's identity. A subject erasure is keyed on the
  `users.user_id` uuid, while `requested_by` is the forwarded `external_subject` the render runs
  as; the uuid is resolved once, at insert, because the `users` row is anonymised during the same
  erasure and a retried store could no longer resolve the name.

Tenant isolation:
  `tenant_id` in the primary key, RLS forced (`enable_tenant_rls`), FK to `runs` on
  (tenant_id, run_id). Only the API role is granted: the worker reaches it through
  `/internal/v1/exports`, never directly.

Expand/contract phase:
  Expand only. A new table; no existing table is altered.

Rollback plan:
  `downgrade` drops the table. Every rendered export is lost; they can be rendered again from
  `report_versions` while the run and its approval still exist.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_correlation_ids, enforce_ids
from sqlalchemy.dialects import postgresql
from tenancy_rls import ROLE_API, drop_tenant_rls, enable_tenant_rls, grant

revision = "0022_export_artifacts"
down_revision = "0021_report_version_attribution"
branch_labels = None
depends_on = None

MAX_CONTENT_OCTETS = 6 * 1024 * 1024
EXPORT_STATES = ("queued", "running", "succeeded", "failed")
EXPORT_FORMATS = ("pdf", "docx", "json", "csv")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def upgrade() -> None:
    op.create_table(
        "export_artifacts",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("export_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("locale", sa.Text(), nullable=False),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.Column("requested_by", sa.Text(), nullable=False),
        # The erasure key (see the docstring). NOT NULL, like `idempotency_records.user_id`: a
        # principal with no `users` row cannot request an export it could never erase.
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column(
            "requested_roles",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("acl_version", sa.Text(), nullable=False),
        sa.Column("corpus_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("lease_holder", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("media_type", sa.Text(), nullable=True),
        sa.Column("byte_size", sa.Integer(), nullable=True),
        sa.Column("content_hash", sa.Text(), nullable=True),
        sa.Column("manifest", postgresql.JSONB(), nullable=True),
        sa.Column("content", postgresql.BYTEA(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now() + interval '7 days'"),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "export_id", name="export_artifacts_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="export_artifacts_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in_list("state", EXPORT_STATES), name="export_artifacts_state_known"),
        sa.CheckConstraint(
            _in_list("format", EXPORT_FORMATS), name="export_artifacts_format_known"
        ),
        sa.CheckConstraint("attempt >= 0", name="export_artifacts_attempt_non_negative"),
        sa.CheckConstraint(
            "content_hash IS NULL OR content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="export_artifacts_hash_shape",
        ),
        sa.CheckConstraint(
            f"content IS NULL OR octet_length(content) <= {MAX_CONTENT_OCTETS}",
            name="export_artifacts_content_capped",
        ),
        # Bytes and their audit record arrive together, or not at all: an artefact no manifest
        # describes is exactly what the export path refuses to produce.
        sa.CheckConstraint(
            "(content IS NULL) = (manifest IS NULL)", name="export_artifacts_bytes_have_manifest"
        ),
        # A failure carries its code, and a success carries its bytes.
        sa.CheckConstraint(
            "state <> 'failed' OR failure_code IS NOT NULL",
            name="export_artifacts_failure_has_code",
        ),
        sa.CheckConstraint(
            "state <> 'succeeded' OR content IS NOT NULL",
            name="export_artifacts_success_has_bytes",
        ),
    )
    enforce_ids("export_artifacts", "run_id", "export_id")
    enforce_correlation_ids("export_artifacts", "correlation_id")
    enable_tenant_rls("export_artifacts")
    op.create_index("export_artifacts_run_idx", "export_artifacts", ["tenant_id", "run_id"])
    op.create_index("export_artifacts_expiry_idx", "export_artifacts", ["expires_at"])
    op.create_index(
        "export_artifacts_requester_idx", "export_artifacts", ["tenant_id", "requested_by_user_id"]
    )
    # API only. The worker reaches this table through /internal/v1/exports, so it holds no grant
    # and no object-store credential.
    grant("export_artifacts", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")


def downgrade() -> None:
    drop_tenant_rls("export_artifacts")
    op.drop_index("export_artifacts_requester_idx", table_name="export_artifacts")
    op.drop_index("export_artifacts_expiry_idx", table_name="export_artifacts")
    op.drop_index("export_artifacts_run_idx", table_name="export_artifacts")
    op.drop_table("export_artifacts")
