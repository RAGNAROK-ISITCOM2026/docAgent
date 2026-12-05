"""Persist API rights-request scope and align store steps with the API vocabulary.

Purpose:
  Store rights-request intake and pending per-store steps without starting work before identity
  verification exists. Document scope is retained separately from subject_reference; subject and
  corpus requests without a document reference remain tenant-wide and fail closed.

Tables and columns:
  rights_requests(request_scope, target_document_id);
  rights_request_steps(action, state).

Personal data:
  YES. target_document_id is a pseudonymous reference to a document and remains linkable to its
  contents. It is retained with the rights request as legal-obligation evidence.

Retention:
  36 months after request closure, then delete, matching rights_requests. Registered in
  db/schema/retention.md in this revision.

Erasure:
  target_document_id is retained as proof of the document-scoped request until the request's
  evidence retention expires. Registered in db/schema/erasure.md in this revision.

Tenant isolation:
  New reads and writes bind tenant_id and run under the existing FORCEd tenant RLS policy.

Expand/contract phase:
  Expand only. Existing rows keep a NULL request_scope, which the API treats as tenant-wide.

Rollback plan:
  Refuse downgrade while any non-legacy scope or newly representable step action/state exists.
  Removing request scope or a recorded proof would lose privacy evidence; use a forward migration
  if this revision has held live requests.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_rights_request_intake"
down_revision = "0018_run_outputs"
branch_labels = None
depends_on = None

OLD_ACTIONS = ("delete", "anonymise", "pseudonymise", "aggregate", "export", "restrict")
OLD_STATES = ("pending", "running", "done", "failed", "not_applicable")


def upgrade() -> None:
    op.add_column(
        "rights_requests",
        sa.Column("request_scope", sa.Text(), nullable=True),
    )
    op.add_column(
        "rights_requests",
        sa.Column("target_document_id", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "rights_requests_scope_known",
        "rights_requests",
        "request_scope is null or request_scope in ('document', 'subject', 'corpus')",
    )
    op.create_check_constraint(
        "rights_requests_document_scope_consistent",
        "rights_requests",
        "(request_scope = 'document' and target_document_id is not null) "
        "or (request_scope is distinct from 'document' and target_document_id is null)",
    )
    op.create_check_constraint(
        "rights_requests_target_document_id_shape",
        "rights_requests",
        "target_document_id is null or target_document_id ~ '^[A-Za-z0-9_.:-]{1,64}$'",
    )
    op.drop_constraint("rights_requests_subject_identified", "rights_requests", type_="check")
    op.create_check_constraint(
        "rights_requests_subject_identified",
        "rights_requests",
        "subject_user_id is not null or subject_reference is not null "
        "or subject_contact_hmac is not null or target_document_id is not null "
        "or request_scope = 'corpus'",
    )
    op.create_index(
        "rights_requests_document_idx",
        "rights_requests",
        ["tenant_id", "target_document_id"],
        postgresql_where=sa.text("target_document_id is not null"),
    )

    op.drop_constraint("rights_request_steps_action_known", "rights_request_steps", type_="check")
    op.create_check_constraint(
        "rights_request_steps_action_known",
        "rights_request_steps",
        "action in "
        "('delete', 'anonymise', 'pseudonymise', 'aggregate', 'export', 'restrict', "
        "'not_applicable', 'replay_on_restore')",
    )
    op.drop_constraint("rights_request_steps_state_known", "rights_request_steps", type_="check")
    op.create_check_constraint(
        "rights_request_steps_state_known",
        "rights_request_steps",
        "state in ('pending', 'running', 'done', 'failed', 'not_applicable', 'unverifiable')",
    )
    op.drop_constraint(
        "rights_request_steps_done_needs_proof", "rights_request_steps", type_="check"
    )
    op.create_check_constraint(
        "rights_request_steps_done_needs_proof",
        "rights_request_steps",
        "state <> 'done' or action = 'not_applicable' "
        "or (verified and verification_result_count = 0 and finished_at is not null)",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM rights_requests
             WHERE request_scope IS NOT NULL OR target_document_id IS NOT NULL
          ) OR EXISTS (
            SELECT 1 FROM rights_request_steps
             WHERE action IN ('not_applicable', 'replay_on_restore')
                OR state = 'unverifiable'
                OR (state = 'done' AND action = 'not_applicable' AND NOT verified)
          ) THEN
            RAISE EXCEPTION
              '0019_rights_request_intake contains durable privacy state; use a forward migration';
          END IF;
        END $$;
        """
    )
    op.drop_constraint(
        "rights_request_steps_done_needs_proof", "rights_request_steps", type_="check"
    )
    op.create_check_constraint(
        "rights_request_steps_done_needs_proof",
        "rights_request_steps",
        "state <> 'done' or (verified and verification_result_count = 0 "
        "and finished_at is not null)",
    )
    op.drop_constraint("rights_request_steps_state_known", "rights_request_steps", type_="check")
    op.create_check_constraint(
        "rights_request_steps_state_known",
        "rights_request_steps",
        "state in " + str(OLD_STATES),
    )
    op.drop_constraint("rights_request_steps_action_known", "rights_request_steps", type_="check")
    op.create_check_constraint(
        "rights_request_steps_action_known",
        "rights_request_steps",
        "action in " + str(OLD_ACTIONS),
    )
    op.drop_index("rights_requests_document_idx", table_name="rights_requests")
    op.drop_constraint("rights_requests_subject_identified", "rights_requests", type_="check")
    op.create_check_constraint(
        "rights_requests_subject_identified",
        "rights_requests",
        "subject_user_id is not null or subject_reference is not null "
        "or subject_contact_hmac is not null",
    )
    op.drop_constraint("rights_requests_target_document_id_shape", "rights_requests", type_="check")
    op.drop_constraint(
        "rights_requests_document_scope_consistent", "rights_requests", type_="check"
    )
    op.drop_constraint("rights_requests_scope_known", "rights_requests", type_="check")
    op.drop_column("rights_requests", "target_document_id")
    op.drop_column("rights_requests", "request_scope")
