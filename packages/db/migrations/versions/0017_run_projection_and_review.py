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

    # RLS is already enabled on `runs`; adding columns does not change the policy. The grants are
    # restated because the api now WRITES this table -- it only ever read it before.
    grant("runs", ROLE_API, "SELECT, INSERT, UPDATE")
    # The worker reports an outcome over /internal/v1 and the api writes on its behalf, so the
    # worker role needs no new grant here and deliberately does not get one.
    grant("runs", ROLE_WORKER, "SELECT")
    grant("runs", ROLE_AUDITOR, "SELECT")
    # No DELETE for anyone: a run is the audit record of what the platform did. It is removed by
    # retention, never by a caller.


def downgrade() -> None:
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
