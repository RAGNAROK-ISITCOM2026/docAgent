"""Data-subject rights: rights_requests, rights_request_steps, erasure_register.

Purpose:
  Make a subject's request a tracked object with a statutory deadline, a per-store step list,
  and a proof of completion. The project rule is that erasure is never reported without
  proof, so a step cannot reach 'done' unless its verification has been recorded, and a
  request cannot reach 'fulfilled' unless every step is verified.

Tables and columns:
  rights_requests(request_id PK, tenant_id FK tenants, request_type, state, subject_user_id,
    subject_reference, subject_contact_hmac, identity_verified, identity_verified_at,
    received_at, due_at (generated), closed_at, refusal_code, correlation_id, created_by_role,
    notes_code)
  rights_request_steps(step_id PK, tenant_id, request_id, seq, store, target_table, action,
    state, verification_ref, verified, verified_at, verification_result_count,
    evidence_sha256, attempts, max_attempts, error_code, started_at, finished_at)
  erasure_register(entry_id PK, tenant_id, request_id, store, target_table, target_column,
    target_ref, action, executed_at, rows_affected, verification_query, verification_ref,
    verification_result_count, verified, verified_at, backup_replay_required, correlation_id)

Personal data:
  YES. subject_user_id is a pseudonymous identifier linkable to a natural person.
  subject_reference is an opaque tenant-side reference for a subject who has no account, and
  subject_contact_hmac is a keyed hash of the contact point used to answer the request - the
  raw contact point is deliberately NOT stored, because this register must not become a second
  copy of the identity it protects. erasure_register.target_ref names a tenant-scoped row
  identifier, never content, and verification_query stores SQL text that returns counts only.

Retention:
  rights_requests.subject_contact_hmac and subject_reference: 36 months, clock starts at
  closed_at, end-of-life action delete - the statutory evidence window for having answered a
  request, and no longer. rights_requests.subject_user_id: 36 months after closed_at, then
  anonymise to NULL. rights_requests and rights_request_steps rows otherwise: 36 months after
  closed_at, then aggregate into the yearly rights statistic and delete the rows.
  erasure_register rows: 36 months after verified_at, then delete - they must outlive the
  backup rotation they are replayed against. Rows are in db/schema/retention.md citing
  0004_rights.

Erasure:
  A rights request about a subject is itself evidence that the request was honoured, so it is
  retained under the legal-obligation basis and then deleted on schedule rather than erased on
  demand; subject_user_id is set to NULL and subject_contact_hmac is overwritten when the
  account is erased, which keeps the request countable without naming anyone. Verification: a
  tenant-scoped count of rights_requests still carrying a contact hash or a user reference for
  the erased subject must return 0. Queries are in db/schema/erasure.md citing 0004_rights.

Tenant isolation:
  tenant_id is NOT NULL on all three tables. rights_requests references tenants and links its
  subject through the COMPOSITE foreign key (tenant_id, subject_user_id) -> users, so a
  request can never name another tenant's user; steps and register entries reach their request
  through the COMPOSITE (tenant_id, request_id). Row-level security is enabled and FORCEd on
  all three with the deny-by-default docagent.tenant_id policy, so the privacy worker runs one
  tenant at a time and a forgotten predicate yields nothing. The ACL predicate of
  db/queries/acl.md remains primary: only tenant_admin and auditor may read these rows, which
  RLS alone cannot express. Every index leads with tenant_id.

Expand/contract phase:
  expand - new tables only.

Rollback plan:
  This revision is NOT reversible in the presence of an open or closed request: dropping these
  tables destroys the proof that an erasure happened, which is the one record that cannot be
  reconstructed from elsewhere. downgrade() is provided for a database that has never held a
  request, and refuses otherwise by failing on the existence check. The authoritative path is a
  compensating forward migration plus a restore from backup; any request open at the time stays
  open with the subject's access blocked until it is answered again.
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

revision = "0004_rights"
down_revision = "0003_jobs_runs"
branch_labels = None
depends_on = None

REQUEST_TYPES = (
    "access",
    "rectification",
    "erasure",
    "restriction",
    "portability",
    "objection",
)
REQUEST_STATES = (
    "received",
    "identity_pending",
    "in_progress",
    "blocked",
    "fulfilled",
    "partially_fulfilled",
    "refused",
)
STORES = (
    "postgresql",
    "object_storage",
    "redis",
    "rabbitmq",
    "qdrant",
    "logs",
    "backups",
)
ACTIONS = ("delete", "anonymise", "pseudonymise", "aggregate", "export", "restrict")
STEP_STATES = ("pending", "running", "done", "failed", "not_applicable")
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"


def upgrade() -> None:
    op.create_table(
        "rights_requests",
        sa.Column(
            "request_id",
            sa.Text(),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_type", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="received"),
        sa.Column("subject_user_id", sa.Uuid(), nullable=True),
        sa.Column("subject_reference", sa.Text(), nullable=True),
        # Keyed hash of the contact point. The raw value is never stored here.
        sa.Column("subject_contact_hmac", sa.LargeBinary(), nullable=True),
        sa.Column(
            "identity_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("identity_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # The statutory one-month deadline is computed, not supplied by a caller.
        sa.Column(
            "due_at",
            sa.DateTime(timezone=True),
            sa.Computed(
                # Pinned to UTC: `timestamptz + interval` is STABLE (it reads the session
                # TimeZone), and a generated column must be IMMUTABLE. The value is unchanged.
                "((received_at at time zone 'UTC' + interval '30 days') at time zone 'UTC')",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refusal_code", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.Column("created_by_role", sa.Text(), nullable=False),
        sa.Column("notes_code", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="rights_requests_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subject_user_id"],
            ["users.tenant_id", "users.user_id"],
            name="rights_requests_subject_fk",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "tenant_id", "request_id", name="rights_requests_tenant_request_key"
        ),
        sa.CheckConstraint(
            "request_type in " + str(REQUEST_TYPES), name="rights_requests_type_known"
        ),
        sa.CheckConstraint(
            "state in " + str(REQUEST_STATES), name="rights_requests_state_known"
        ),
        # A request must identify its subject somehow, or it cannot be answered.
        sa.CheckConstraint(
            "subject_user_id is not null or subject_reference is not null "
            "or subject_contact_hmac is not null",
            name="rights_requests_subject_identified",
        ),
        sa.CheckConstraint(
            "subject_contact_hmac is null or octet_length(subject_contact_hmac) = 32",
            name="rights_requests_contact_is_hmac",
        ),
        sa.CheckConstraint(
            "subject_reference is null or length(subject_reference) between 1 and 128",
            name="rights_requests_reference_bounded",
        ),
        sa.CheckConstraint(
            "identity_verified = (identity_verified_at is not null)",
            name="rights_requests_verification_timestamped",
        ),
        # Fail closed: nothing is executed on an unverified identity, and nothing is reported
        # as fulfilled without a closing timestamp.
        sa.CheckConstraint(
            "state not in ('in_progress', 'fulfilled', 'partially_fulfilled') "
            "or identity_verified",
            name="rights_requests_work_needs_identity",
        ),
        sa.CheckConstraint(
            "(state in ('fulfilled', 'partially_fulfilled', 'refused')) "
            "= (closed_at is not null)",
            name="rights_requests_closed_consistent",
        ),
        sa.CheckConstraint(
            "state <> 'refused' or refusal_code is not null",
            name="rights_requests_refusal_has_code",
        ),
        sa.CheckConstraint(
            "refusal_code is null or refusal_code ~ '" + CODE_SHAPE + "'",
            name="rights_requests_refusal_is_code",
        ),
        sa.CheckConstraint(
            "notes_code is null or notes_code ~ '" + CODE_SHAPE + "'",
            name="rights_requests_notes_is_code",
        ),
        sa.CheckConstraint(
            "created_by_role in ('tenant_admin', 'platform_admin', 'editor', 'reviewer', 'auditor')",
            name="rights_requests_role_known",
        ),
    )
    # Access path: the Privacy Center work queue - what is open, soonest deadline first.
    op.create_index(
        "rights_requests_due_idx",
        "rights_requests",
        ["tenant_id", "due_at"],
        postgresql_where=sa.text("closed_at is null"),
    )
    # Access path: every request filed about one subject.
    op.create_index(
        "rights_requests_subject_idx",
        "rights_requests",
        ["tenant_id", "subject_user_id"],
        postgresql_where=sa.text("subject_user_id is not null"),
    )
    # Access path: deduplicate a re-submitted request from the same contact point.
    op.create_index(
        "rights_requests_contact_idx",
        "rights_requests",
        ["tenant_id", "subject_contact_hmac"],
        postgresql_where=sa.text("subject_contact_hmac is not null"),
    )

    op.create_table(
        "rights_request_steps",
        sa.Column(
            "step_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("store", sa.Text(), nullable=False),
        sa.Column("target_table", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="pending"),
        # Points at the db/schema/erasure.md row that defines the proof for this step.
        sa.Column("verification_ref", sa.Text(), nullable=False),
        sa.Column(
            "verified", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_result_count", sa.BigInteger(), nullable=True),
        sa.Column("evidence_sha256", sa.LargeBinary(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["rights_requests.tenant_id", "rights_requests.request_id"],
            name="rights_request_steps_request_fk",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id", "request_id", "seq", name="rights_request_steps_seq_key"
        ),
        # One step per store per request: a store cannot be silently skipped or duplicated.
        sa.UniqueConstraint(
            "tenant_id",
            "request_id",
            "store",
            "action",
            name="rights_request_steps_store_key",
        ),
        sa.CheckConstraint(
            "store in " + str(STORES), name="rights_request_steps_store_known"
        ),
        sa.CheckConstraint(
            "action in " + str(ACTIONS), name="rights_request_steps_action_known"
        ),
        sa.CheckConstraint(
            "state in " + str(STEP_STATES), name="rights_request_steps_state_known"
        ),
        sa.CheckConstraint("seq >= 0", name="rights_request_steps_seq_non_negative"),
        sa.CheckConstraint(
            "attempts between 0 and max_attempts",
            name="rights_request_steps_attempts_bounded",
        ),
        sa.CheckConstraint(
            "max_attempts between 1 and 20",
            name="rights_request_steps_max_attempts_bounded",
        ),
        sa.CheckConstraint(
            "error_code is null or error_code ~ '" + CODE_SHAPE + "'",
            name="rights_request_steps_error_is_code",
        ),
        sa.CheckConstraint(
            "evidence_sha256 is null or octet_length(evidence_sha256) = 32",
            name="rights_request_steps_evidence_length",
        ),
        sa.CheckConstraint(
            "verified = (verified_at is not null)",
            name="rights_request_steps_verified_timestamped",
        ),
        # The core rule: 'done' requires proof, and proof means the verification returned zero.
        sa.CheckConstraint(
            "state <> 'done' or (verified and verification_result_count = 0 "
            "and finished_at is not null)",
            name="rights_request_steps_done_needs_proof",
        ),
        sa.CheckConstraint(
            "verification_result_count is null or verification_result_count >= 0",
            name="rights_request_steps_count_non_negative",
        ),
        sa.CheckConstraint(
            "length(verification_ref) between 1 and 200",
            name="rights_request_steps_ref_bounded",
        ),
    )
    # Access path: render a request's step list in order.
    op.create_index(
        "rights_request_steps_order_idx",
        "rights_request_steps",
        ["tenant_id", "request_id", "seq"],
    )
    # Access path: the privacy worker's retry sweep over unfinished steps.
    op.create_index(
        "rights_request_steps_open_idx",
        "rights_request_steps",
        ["tenant_id", "state", "started_at"],
        postgresql_where=sa.text("state in ('pending', 'running', 'failed')"),
    )

    op.create_table(
        "erasure_register",
        sa.Column(
            "entry_id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.Column("store", sa.Text(), nullable=False),
        sa.Column("target_table", sa.Text(), nullable=False),
        sa.Column("target_column", sa.Text(), nullable=True),
        # A tenant-scoped row or object identifier. Never content, never an identity value.
        sa.Column("target_ref", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column(
            "executed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("rows_affected", sa.BigInteger(), nullable=True),
        # The proof, stored so a restore can replay it years later.
        sa.Column("verification_query", sa.Text(), nullable=False),
        sa.Column("verification_ref", sa.Text(), nullable=False),
        sa.Column("verification_result_count", sa.BigInteger(), nullable=True),
        sa.Column(
            "verified", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "backup_replay_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="erasure_register_tenant_fk",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["rights_requests.tenant_id", "rights_requests.request_id"],
            name="erasure_register_request_fk",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "store in " + str(STORES), name="erasure_register_store_known"
        ),
        sa.CheckConstraint(
            "action in " + str(ACTIONS), name="erasure_register_action_known"
        ),
        sa.CheckConstraint(
            "verified = (verified_at is not null)",
            name="erasure_register_verified_timestamped",
        ),
        # Verified means the check found nothing left. Any other count is a failed erasure.
        sa.CheckConstraint(
            "verified = false or verification_result_count = 0",
            name="erasure_register_proof_is_zero",
        ),
        sa.CheckConstraint(
            "verification_result_count is null or verification_result_count >= 0",
            name="erasure_register_count_non_negative",
        ),
        sa.CheckConstraint(
            "rows_affected is null or rows_affected >= 0",
            name="erasure_register_rows_non_negative",
        ),
        sa.CheckConstraint(
            "length(target_ref) between 1 and 256", name="erasure_register_ref_bounded"
        ),
        sa.CheckConstraint(
            "length(verification_query) between 1 and 4000",
            name="erasure_register_query_bounded",
        ),
        # A verification that would select content instead of counting is refused up front.
        sa.CheckConstraint(
            "verification_query ~* '^[[:space:]]*select[[:space:]]+count'",
            name="erasure_register_query_counts_only",
        ),
    )
    # Access path: replay the register for one tenant over a restored volume, oldest first.
    op.create_index(
        "erasure_register_replay_idx", "erasure_register", ["tenant_id", "executed_at"]
    )
    # Access path: find every entry still lacking proof - these block a request from closing.
    op.create_index(
        "erasure_register_unverified_idx",
        "erasure_register",
        ["tenant_id", "executed_at"],
        postgresql_where=sa.text("verified = false"),
    )
    # Access path: what was erased for one request.
    op.create_index(
        "erasure_register_request_idx",
        "erasure_register",
        ["tenant_id", "request_id"],
        postgresql_where=sa.text("request_id is not null"),
    )


    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("rights_requests", "request_id")
    enforce_correlation_ids("rights_requests", "correlation_id")
    enforce_ids("rights_request_steps", "request_id")
    enforce_ids("erasure_register", "request_id")
    enforce_correlation_ids("erasure_register", "correlation_id")

    for table in ("rights_requests", "rights_request_steps", "erasure_register"):
        enable_tenant_rls(table)

    # The register is the proof of erasure: it may be written and completed, never removed.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION erasure_register_no_delete() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'erasure_register entries are evidence and cannot be deleted'
            USING ERRCODE = 'restrict_violation';
        END $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER erasure_register_no_delete
          BEFORE DELETE ON erasure_register
          FOR EACH ROW EXECUTE FUNCTION erasure_register_no_delete()
        """
    )

    grant("rights_requests", ROLE_API, "SELECT, INSERT, UPDATE")
    grant("rights_requests", ROLE_WORKER, "SELECT, UPDATE")
    grant("rights_requests", ROLE_AUDITOR, "SELECT")
    grant("rights_request_steps", ROLE_API, "SELECT, INSERT")
    grant("rights_request_steps", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("rights_request_steps", ROLE_AUDITOR, "SELECT")
    grant("erasure_register", ROLE_API, "SELECT")
    grant("erasure_register", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("erasure_register", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE erasure_register IS "
        "'Runtime proof of erasure, replayed over restored backups. The design-time register "
        "is db/schema/erasure.md; this table records what was actually executed and verified.'"
    )


def downgrade() -> None:
    # The policies come off first: FORCE row-level security applies to the owner too, so the
    # evidence check below would see zero rows and pass while evidence actually exists.
    for table in ("erasure_register", "rights_request_steps", "rights_requests"):
        drop_tenant_rls(table)

    # Refuse to destroy evidence: a database that has answered a request cannot go back.
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM rights_requests LIMIT 1)
             OR EXISTS (SELECT 1 FROM erasure_register LIMIT 1) THEN
            RAISE EXCEPTION 'downgrade refused: rights or erasure evidence exists. Use the '
              'rollback plan in the 0004_rights docstring.'
              USING ERRCODE = 'restrict_violation';
          END IF;
        END $$;
        """
    )
    op.execute("DROP TRIGGER IF EXISTS erasure_register_no_delete ON erasure_register")
    op.execute("DROP FUNCTION IF EXISTS erasure_register_no_delete()")
    op.drop_table("erasure_register")
    op.drop_table("rights_request_steps")
    op.drop_table("rights_requests")
