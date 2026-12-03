"""idempotency_records, reports, run_commands, provider_activations.

Purpose:
  The last four relations the API plane's repositories need and the schema did not have.
  `jobs/idempotency.py` computes a key and has nowhere to store the first response, so a
  retried POST creates a second job, a second document and a second export. `reports` is the
  reviewed output of a run. `run_commands` holds the stored `RunInput` the agent worker fetches
  over /internal/v1, which must not travel on the queue because it carries the user's question.
  `provider_activations` is the record that a tenant_admin explicitly activated a provider -
  the thing `llm/modes.py` requires before any external call and which, for Sensitive content,
  is the logged decision that `privacy/service.allowed_provider_scope` depends on.

Tables and columns:
  idempotency_records(tenant_id, idempotency_id PK part, user_id, route, client_key,
    request_hash, response_json, status_code, created_at, expires_at (generated))
  reports(tenant_id, report_id, PK (tenant_id, report_id), run_id, document_id, state,
    section_count, finding_count, storage_key, content_sha256, created_at, approved_at,
    approved_by_user_id)
  run_commands(tenant_id, run_id PK part, job_id, plan_ref, payload_ref, roles, acl_version,
    created_at, consumed_at)
  provider_activations(tenant_id, activation_id PK part, provider_id, mode, region,
    external_sensitive_authorised, retention_statement_ref, displayed_text_ref,
    activated_at, activated_by_user_id, revoked_at, revoked_by_user_id)

Personal data:
  YES, and one column needs care. idempotency_records.response_json is the **stored response
  body** of the first call; for the routes that use it that body is a `Job` or a
  `DocumentAccepted` - identifiers, a state and a timestamp - and a CHECK bounds it to 16 KiB
  so it cannot quietly become a document. It is still treated as personal data because it is
  keyed to a user and describes their action. user_id, approved_by_user_id,
  activated_by_user_id and revoked_by_user_id are pseudonymous identifiers.
  run_commands deliberately holds **payload_ref, not payload**: the user's question lives in
  object storage under that reference, because a question is personal data and this table is
  read by a worker over an internal route. reports stores a storage_key and a hash, never the
  rendered report. provider_activations holds no personal data - codes, a region and two
  reference strings, with displayed_text_ref pointing at the exact wording shown to the admin
  rather than copying it.

Retention:
  idempotency_records: 24 hours, materialised in the row as the generated column expires_at,
  clock starts at created_at, end-of-life delete - the retry window is 24 h and nothing needs
  it afterwards. reports: with the document, 36 months, clock at document created_at, delete.
  run_commands: 7 days after the run ends, matching the checkpoint policy, delete - it is a
  hand-off buffer, not a record. provider_activations: life of the tenant + 36 months, clock
  at revoked_at, delete; it is the evidence that an external transfer was authorised, so it
  must outlive the processing it authorised. Author references are anonymised with the user.
  Rows are in db/schema/retention.md citing 0009_api_plane_tables.

Erasure:
  idempotency_records: row delete, filtered by tenant_id and by user_id, and in any case gone
  within 24 h - response_json is the only body-shaped column in this revision, so it is deleted
  rather than anonymised. reports: row delete by cascade from the document, plus the object
  under storage_key. run_commands: row delete by cascade from the run, plus the object under
  payload_ref - deleting the row and leaving the question in object storage would not be
  erasure. provider_activations: NOT erased on a subject request; it is the tenant's record
  that a transfer was authorised, retained under the legal-obligation basis, and it names no
  data subject. Its author references are anonymised with the user. Verification queries are
  in db/schema/erasure.md citing 0009_api_plane_tables.

Tenant isolation:
  tenant_id is NOT NULL and leads every primary key and every index, so none of them offers a
  cross-tenant scan path. reports and run_commands use composite foreign keys to documents and
  runs, making a cross-tenant parent reference structurally impossible. Row-level security is
  enabled and FORCEd on all four with the deny-by-default docagent.tenant_id policy. The
  idempotency unique key is (tenant_id, user_id, route, client_key): the user is in the key
  deliberately, so one tenant's user cannot replay another user's stored response.

Expand/contract phase:
  expand - four new tables only.

Rollback plan:
  Reversible, with one caveat each. idempotency_records: dropping it makes every in-flight
  retry create a duplicate job or document for the length of the rollback window; drain the
  queues first if that matters. reports: the rows are pointers, so dropping the table orphans
  the objects in storage - run the export/report prefix sweep in docs/runbooks before dropping,
  or those objects outlive their retention with nothing referencing them, which is a retention
  breach rather than a tidiness problem. run_commands: an in-flight agent run loses its input
  and must be re-queued. provider_activations: **every provider deactivates**, which fails
  closed - no external call is possible until the tenant re-activates - and that is the safe
  direction, but it is an outage, so announce it.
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

revision = "0009_api_plane_tables"
down_revision = "0008_acl_and_corpus"
branch_labels = None
depends_on = None

CODE_SHAPE = "^[a-z0-9_.]{1,64}$"
REPORT_STATES = ("draft", "needs_review", "approved", "rejected")
PROVIDER_MODES = ("local", "managed", "external")
IDEMPOTENCY_HOURS = 24
RUN_COMMAND_DAYS = 7

# A stored response is a small JSON envelope. The bound is what keeps it from becoming a store
# for document content by accident.
MAX_RESPONSE_BYTES = 16384


def upgrade() -> None:
    op.create_table(
        "idempotency_records",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "idempotency_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        # In the key on purpose: a same-tenant cross-user replay must not return another
        # user's stored response.
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("client_key", sa.Text(), nullable=False),
        # SHA-256 of the canonical request. A replay with the same key but a different body is
        # a conflict, not a hit.
        sa.Column("request_hash", sa.LargeBinary(), nullable=False),
        sa.Column("response_json", sa.Text(), nullable=False),
        sa.Column("status_code", sa.SmallInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            sa.Computed(
                f"((created_at at time zone 'UTC' + interval '{IDEMPOTENCY_HOURS} hours')"
                " at time zone 'UTC')",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("tenant_id", "idempotency_id", name="idempotency_records_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="idempotency_records_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "octet_length(request_hash) = 32", name="idempotency_records_hash_is_sha256"
        ),
        sa.CheckConstraint(
            f"octet_length(response_json) <= {MAX_RESPONSE_BYTES}",
            name="idempotency_records_response_bounded",
        ),
        sa.CheckConstraint(
            "status_code between 100 and 599", name="idempotency_records_status_valid"
        ),
        sa.CheckConstraint(
            "length(client_key) between 1 and 128", name="idempotency_records_key_bounded"
        ),
        sa.CheckConstraint("length(route) between 1 and 128", name="idempotency_records_route_bounded"),
    )
    # The idempotent lookup, and the uniqueness that makes a retry return rather than create.
    op.create_index(
        "idempotency_records_key",
        "idempotency_records",
        ["tenant_id", "user_id", "route", "client_key"],
        unique=True,
    )
    # Access path: the 24-hour purge sweep.
    op.create_index(
        "idempotency_records_expiry_idx", "idempotency_records", ["tenant_id", "expires_at"]
    )
    enable_tenant_rls("idempotency_records")
    grant("idempotency_records", ROLE_API, "SELECT, INSERT, DELETE")
    grant("idempotency_records", ROLE_AUDITOR, "SELECT")

    op.create_table(
        "reports",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("section_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("finding_count", sa.Integer(), nullable=False, server_default="0"),
        # A pointer and a hash. The rendered report is an object, never a column.
        sa.Column("storage_key", sa.Text(), nullable=True),
        sa.Column("content_sha256", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "report_id", name="reports_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="reports_document_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("state in " + str(REPORT_STATES), name="reports_state_known"),
        sa.CheckConstraint(
            "content_sha256 is null or octet_length(content_sha256) = 32",
            name="reports_hash_is_sha256",
        ),
        # An approval needs a named approver: art. 22 review has to be attributable.
        sa.CheckConstraint(
            "(state <> 'approved') or (approved_at is not null and approved_by_user_id is not null)",
            name="reports_approval_is_attributed",
        ),
        sa.CheckConstraint(
            "section_count >= 0 and finding_count >= 0", name="reports_counts_non_negative"
        ),
    )
    enforce_ids("reports", "report_id", "run_id", "document_id")
    op.create_index("reports_document_idx", "reports", ["tenant_id", "document_id"])
    op.create_index(
        "reports_review_idx",
        "reports",
        ["tenant_id", sa.text("created_at desc")],
        postgresql_where=sa.text("state = 'needs_review'"),
    )
    enable_tenant_rls("reports")
    grant("reports", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("reports", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("reports", ROLE_AUDITOR, "SELECT")

    op.create_table(
        "run_commands",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("plan_ref", sa.Text(), nullable=True),
        # A REFERENCE, never the payload. The user's question is personal data and this row is
        # fetched by a worker over an internal route; the question stays in object storage.
        sa.Column("payload_ref", sa.Text(), nullable=False),
        sa.Column(
            "roles", sa.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'::text[]")
        ),
        sa.Column("acl_version", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "run_id", name="run_commands_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="run_commands_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "length(payload_ref) between 1 and 512", name="run_commands_payload_is_ref"
        ),
        sa.CheckConstraint(
            "plan_ref is null or length(plan_ref) between 1 and 512",
            name="run_commands_plan_is_ref",
        ),
    )
    enforce_ids("run_commands", "run_id", "job_id", "acl_version")
    op.create_index("run_commands_age_idx", "run_commands", ["tenant_id", "created_at"])
    enable_tenant_rls("run_commands")
    grant("run_commands", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("run_commands", ROLE_WORKER, "SELECT, UPDATE")
    grant("run_commands", ROLE_AUDITOR, "SELECT")

    op.create_table(
        "provider_activations",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "activation_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=False),
        # Sensitive content reaches a non-local provider only on an explicit, logged decision.
        sa.Column(
            "external_sensitive_authorised",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        # References, not copies: the provider's stated retention and the exact wording shown
        # to the admin live in docs/compliance, and this row points at the version in force.
        sa.Column("retention_statement_ref", sa.Text(), nullable=True),
        sa.Column("displayed_text_ref", sa.Text(), nullable=True),
        sa.Column(
            "activated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("activated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "activation_id", name="provider_activations_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="provider_activations_tenant_fk",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("mode in " + str(PROVIDER_MODES), name="provider_activations_mode_known"),
        sa.CheckConstraint(
            "provider_id ~ '" + CODE_SHAPE + "'", name="provider_activations_provider_is_code"
        ),
        # An external provider must name its region: a transfer analysis needs one.
        sa.CheckConstraint(
            "mode = 'local' or length(region) > 0", name="provider_activations_region_required"
        ),
        # Authorising Sensitive data to leave requires a named human and a retention statement.
        sa.CheckConstraint(
            "external_sensitive_authorised = false or ("
            "activated_by_user_id is not null and retention_statement_ref is not null)",
            name="provider_activations_sensitive_is_attributed",
        ),
    )
    # Access path: the activation check on every provider call - the current, unrevoked row.
    op.create_index(
        "provider_activations_active_idx",
        "provider_activations",
        ["tenant_id", "provider_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at is null"),
    )
    enable_tenant_rls("provider_activations")
    grant("provider_activations", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("provider_activations", ROLE_WORKER, "SELECT")
    grant("provider_activations", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE run_commands IS "
        "'Agent run input, by REFERENCE. payload_ref points at object storage; the user "
        "question never becomes a column here and never travels on the queue.'"
    )


def downgrade() -> None:
    for table in ("provider_activations", "run_commands", "reports", "idempotency_records"):
        drop_tenant_rls(table)
    op.drop_index("provider_activations_active_idx", table_name="provider_activations")
    op.drop_table("provider_activations")
    op.drop_index("run_commands_age_idx", table_name="run_commands")
    op.drop_table("run_commands")
    op.drop_index("reports_review_idx", table_name="reports")
    op.drop_index("reports_document_idx", table_name="reports")
    op.drop_table("reports")
    op.drop_index("idempotency_records_expiry_idx", table_name="idempotency_records")
    op.drop_index("idempotency_records_key", table_name="idempotency_records")
    op.drop_table("idempotency_records")
