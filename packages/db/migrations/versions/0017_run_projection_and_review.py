"""Give `runs` the columns the API's `Run` projection and the review gate actually need.

WHAT WAS WRONG, AND WHY IT WAS INVISIBLE
-----------------------------------------
`runs` has existed since the measurement schema: tenant, run, job, attempt, state, and a row of
counters. What it never had were the four fields `app/jobs/schemas.py:Run` publishes
(`structure_id`, `template_id`, `tool_calls_used`, `review_required`) and anywhere to record a
reviewer's verdict.

So `composition.py` registered `InMemoryRunRepository`, marked **provisional**, with the comment
"`runs` has no column for a review". That comment was right about the review and wrong about the
table, and the consequence was concrete rather than theoretical: no row was ever inserted for an
agent run, so `GET /api/v1/runs/{run_id}` answered **404 for every run the API had just minted a
run id for**. The browser showed "Page introuvable" one request after a 202.

This revision adds the missing columns. It does not invent a workflow and it does not make an
agent execute; it makes a run *readable*, which three surfaces are blocked behind — the run page,
the review queue, and the decision journal.

WHAT IS DELIBERATELY NOT HERE
------------------------------
No `subject` column. The user's question is theirs, it is not a measurement, and this table is
read by the auditor role. It travels to the worker over the internal command surface instead.

`review_note` IS stored, because a reviewer's reason has to survive for an auditor to read, and
`InMemoryRunRepository` said as much when it dropped the note: "it belongs in PostgreSQL, which
this adapter is not." It is free text a reviewer typed, so it is stored and **never logged**.

Purpose:
  Make a run readable and reviewable: the four `Run` projection fields and the reviewer's
  verdict on `runs`, so `PostgresRunRepository` can replace the provisional in-memory stand-in.

Tables and columns:
  runs: + structure_id text NULL, template_id text NULL, tool_calls_used int NOT NULL DEFAULT 0,
  review_required bool NOT NULL DEFAULT false, review_decision text NULL, review_reason_key
  text NULL, review_note text NULL, reviewed_at timestamptz NULL, reviewed_by text NULL; six
  CHECK constraints; partial index runs_awaiting_review_idx. Grant: docagent_api gains INSERT,
  UPDATE on runs. No new table.

Personal data:
  YES. `review_note` is free text a reviewer typed and may quote the document; `reviewed_by`
  is the reviewer's pseudonymous internal user id. Both are stored, rendered, never logged.

Retention:
  Legal basis: contract. The review columns live and die with the run row: the existing `runs`
  rule, 12 months from `job_finished_at`, then delete (db/schema/retention.md, 0003_jobs_runs),
  and earlier by cascade when the document is erased (documents -> jobs -> runs).

Erasure:
  Document scope: the run row is deleted by the existing cascade from the document, which takes
  both columns with it. Subject scope (the reviewer is erased): `review_note` is set to NULL.
  `reviewed_by` cannot simply be NULLed, because `runs_review_is_complete` refuses a decided run
  without a reviewer; it is reassigned to a pseudonymous erased-user marker that satisfies
  `runs_reviewed_by_is_resource_id`. The code for this subject-scope path is a FOLLOW-UP and is
  NOT implemented yet; db/schema/erasure.md says so on its row.

Tenant isolation:
  No new table. `runs` already has tenant_id leading its primary key and RLS ENABLED and FORCED
  (`enable_tenant_rls`, 0003_jobs_runs); adding columns does not change the policy.

Expand/contract phase:
  Expand only. Every new column is NULLable or has a server default, so existing rows and the
  previous release's statements keep working unchanged.

Rollback plan:
  `downgrade()` revokes the INSERT, UPDATE granted here, then drops the index, the six
  constraints and the nine columns. Data lost: every recorded review (decision, reason key,
  note, reviewer, time) and the four projection values on every run. Export those `runs`
  columns first if they must survive.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    grant,
)

revision = "0017_run_projection_and_review"
down_revision = "0016_legal_basis_register"
branch_labels = None
depends_on = None

# Mirrors `app/jobs/schemas.py:ReviewVerdict`. Written out rather than imported: a migration must
# keep working when the application code it was written against has moved on.
REVIEW_VERDICTS = ("approve", "reject", "request_changes")

# The same opaque-resource-id shape `runs_run_id_is_resource_id` already applies, per ADR 0019.
RESOURCE_ID_SHAPE = "^[A-Za-z0-9_-]{1,64}$"
# An i18n key, never free text: a reason that could echo document content into the audit journal
# is exactly what `ReviewDecision.reason_key` exists to prevent.
REASON_KEY_SHAPE = "^[a-z0-9.]{1,64}$"


def upgrade() -> None:
    # --- the projection `Run` publishes -------------------------------------------------------
    op.add_column("runs", sa.Column("structure_id", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("template_id", sa.Text(), nullable=True))
    op.add_column(
        "runs",
        sa.Column("tool_calls_used", sa.Integer(), nullable=False, server_default="0"),
    )
    # NOT NULL with a false default: "nobody decided whether this needs review" must not be
    # representable. A run either requires a human or it does not, and policy decides that at
    # creation. A NULL here would read as "no" at every call site that tests it.
    op.add_column(
        "runs",
        sa.Column("review_required", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    # --- the reviewer's verdict ---------------------------------------------------------------
    op.add_column("runs", sa.Column("review_decision", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("review_reason_key", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("review_note", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    # The reviewer's internal user id. An identifier, never a name or an email.
    op.add_column("runs", sa.Column("reviewed_by", sa.Text(), nullable=True))

    op.create_check_constraint("runs_tool_calls_non_negative", "runs", "tool_calls_used >= 0")
    verdicts = ", ".join(f"'{verdict}'" for verdict in REVIEW_VERDICTS)
    op.create_check_constraint(
        "runs_review_decision_known",
        "runs",
        f"review_decision IS NULL OR review_decision IN ({verdicts})",
    )
    op.create_check_constraint(
        "runs_review_reason_is_key",
        "runs",
        f"review_reason_key IS NULL OR review_reason_key ~ '{REASON_KEY_SHAPE}'",
    )
    op.create_check_constraint(
        "runs_reviewed_by_is_resource_id",
        "runs",
        f"reviewed_by IS NULL OR reviewed_by ~ '{RESOURCE_ID_SHAPE}'",
    )
    # A decision is not a decision without who made it, when, and under which key. Enforced
    # together so a half-written review cannot later be read as a complete one -- that is the
    # record an auditor asks for, and a partial row would answer them wrongly rather than not at
    # all.
    op.create_check_constraint(
        "runs_review_is_complete",
        "runs",
        "review_decision IS NULL OR (review_reason_key IS NOT NULL "
        "AND reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL)",
    )
    # A run still awaiting a human has no verdict yet; one carrying a verdict is no longer
    # awaiting. Left unconstrained, the two columns drift into a state the review queue cannot
    # read.
    op.create_check_constraint(
        "runs_awaiting_review_has_no_verdict",
        "runs",
        "state <> 'awaiting_review' OR review_decision IS NULL",
    )

    # The review queue's one query: this tenant's runs waiting on a human, newest first.
    op.create_index(
        "runs_awaiting_review_idx",
        "runs",
        ["tenant_id", "started_at"],
        postgresql_where=sa.text("state = 'awaiting_review'"),
    )

    # RLS is already enabled on `runs`; adding columns does not change the policy. The api gains
    # INSERT, UPDATE because it now WRITES this table; before this it held SELECT, DELETE
    # (0003_jobs_runs).
    grant("runs", ROLE_API, "SELECT, INSERT, UPDATE")
    # The worker reports an outcome over /internal/v1 and the api writes on its behalf, so the
    # worker needs no new grant here. It already holds SELECT, INSERT, UPDATE from 0003_jobs_runs;
    # GRANT is additive, so the line below neither adds to nor narrows that.
    grant("runs", ROLE_WORKER, "SELECT")
    grant("runs", ROLE_AUDITOR, "SELECT")
    # DELETE is not granted here. The api already holds DELETE on `runs` from 0003_jobs_runs,
    # which the erasure and retention paths use; this revision does not change it.


def downgrade() -> None:
    # Undo exactly what upgrade() granted. SELECT stays: the api held it before this revision.
    op.execute(f"REVOKE INSERT, UPDATE ON runs FROM {ROLE_API}")
    op.drop_index("runs_awaiting_review_idx", table_name="runs")
    for name in (
        "runs_awaiting_review_has_no_verdict",
        "runs_review_is_complete",
        "runs_reviewed_by_is_resource_id",
        "runs_review_reason_is_key",
        "runs_review_decision_known",
        "runs_tool_calls_non_negative",
    ):
        op.drop_constraint(name, "runs", type_="check")
    for column in (
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "review_reason_key",
        "review_decision",
        "review_required",
        "tool_calls_used",
        "template_id",
        "structure_id",
    ):
        op.drop_column("runs", column)
