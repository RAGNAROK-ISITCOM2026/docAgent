"""run_claims: the run lease, moved out of one process's memory.

Purpose:
  Make "exactly one worker executes this run" true across replicas. `composition.py`'s
  `InMemoryRunLedger` implements the lease carefully - settled refuses every later claim, an
  expired lease is what releases a dead worker's claim, the same holder may re-claim so a
  redelivery does not stall behind its own lease, and check-and-take happens under one lock -
  but all of it is process-local. A second API replica would hold a second dictionary, both
  would grant the same run, and the run would execute twice. Unlike the other provisional
  adapters, which merely lose durability, that one is simply **wrong** under the deployment
  this architecture already assumes, which is why this table exists.

  The lock becomes a row. `claim` is one statement:

      INSERT INTO run_claims (tenant_id, run_id, holder, attempt, lease_expires_at)
           VALUES ($1, $2, $3, $4, now() + interval '900 seconds')
      ON CONFLICT (tenant_id, run_id) DO UPDATE
              SET holder = EXCLUDED.holder,
                  attempt = EXCLUDED.attempt,
                  claimed_at = now(),
                  lease_expires_at = EXCLUDED.lease_expires_at
            WHERE run_claims.settled_at IS NULL
              AND (run_claims.lease_expires_at <= now() OR run_claims.holder = EXCLUDED.holder)
        RETURNING holder, lease_expires_at;

  Zero rows returned means the claim was refused, and a single follow-up SELECT distinguishes
  the two refusals the port must report differently: `settled_at IS NOT NULL` is
  `already_settled` (the consumer acknowledges and drops), anything else is `lease_held` ->
  `held_by_another` -> 423, which the worker requeues. The `ON CONFLICT ... WHERE` is the whole
  mechanism: PostgreSQL evaluates it while holding the row lock, so check-and-take is atomic
  across every replica without an advisory lock.

Tables and columns:
  run_claims(tenant_id, run_id, PK (tenant_id, run_id), holder, attempt, claimed_at,
    lease_expires_at, settled_at, settled_status, failure_code)
  Composite FK to runs(tenant_id, run_id) ON DELETE CASCADE.

Personal data:
  NO, and one CHECK is what keeps it that way. `holder` is a **worker service identity**
  (`worker-agent-3`, `svc-agent`), never a user id: `run_claims_holder_is_service_id` requires
  a `worker-` or `svc-` prefix, so a pseudonymous user id such as `user-1` is structurally
  unrepresentable here rather than merely discouraged. A looser shape would have accepted it,
  and the "no personal data" claim below would have been an intention instead of a guarantee. Everything else is a timestamp, a small integer, a status word and a code-shaped
  failure code. There is no document reference, no question, no payload and no free text.

Retention:
  Operational cleanup, not erasure, because the table holds no personal data. A **settled** row
  is kept 7 days from settled_at and then deleted: it must outlive the longest possible
  redelivery or a late message would re-execute a finished run, and the RabbitMQ DLQ policy in
  db/schema/retention.md is 7 days, so that is the number. An **unsettled** row is released by
  its own lease_expires_at and removed with its run. Clock starts at settled_at; end-of-life
  action delete. The row is in db/schema/retention.md citing 0010_run_claims.

Erasure:
  Row delete by cascade from the run, filtered by tenant_id + run_id. Not erased on a subject
  request independently, because it names no data subject - it names a service. Nothing here
  needs anonymising in place: `holder` is already a service identity by constraint. Deleting
  the row is complete erasure of it. Verification: the count of run_claims rows for the erased
  document's runs must be 0, and the count of settled rows past their 7-day horizon must be 0.
  The row is in db/schema/erasure.md citing 0010_run_claims.

Tenant isolation:
  tenant_id is NOT NULL and leads the primary key, so no index offers a cross-tenant scan path,
  and the lease sweep index is tenant-first for the same reason. The foreign key to runs is
  composite (tenant_id, run_id), which makes claiming another tenant's run structurally
  impossible rather than checked at runtime - a claim for a run that is not this tenant's
  violates the foreign key and is refused by the database. Row-level security is enabled and
  FORCEd with the deny-by-default docagent.tenant_id policy, so a claim statement that forgot
  its predicate takes nothing. The application predicate stays primary: claiming additionally
  requires the caller to be a recognised worker service identity, which RLS cannot express.

Expand/contract phase:
  expand - new table only. The in-memory ledger keeps working until the adapter is switched, so
  this revision can be applied ahead of the code that uses it.

Rollback plan:
  Reversible, with a real consequence: dropping run_claims returns the lease to process memory,
  and with more than one API replica running that silently re-admits double execution of a run.
  Before rolling back, scale the API to a single replica, or stop the agent consumer. Dropping
  the table also discards the settled markers, so any message still in the queue or the DLQ for
  an already-finished run would be treated as a fresh claim and executed again - drain both
  before the drop, or accept that window knowingly. No data is lost that is not reconstructible
  from runs.state; the claims are coordination, not record.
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

revision = "0010_run_claims"
down_revision = "0009_api_plane_tables"
branch_labels = None
depends_on = None

# Mirrors composition.LEASE_SECONDS. Stated here as the column default so a claim written by any
# client gets the same lease, not only one that remembered to compute it.
LEASE_SECONDS = 900

# A settled run is terminal. These mirror the statuses the run callback reports.
SETTLED_STATUSES = ("succeeded", "failed", "cancelled", "timed_out")

# A worker service identity, never a person. The REQUIRED PREFIX is the point: a generic
# `^[a-z][a-z0-9-]+$` would happily accept `user-1`, so it would document an intention rather
# than enforce one. Requiring `worker-` or `svc-` makes a pseudonymous user id structurally
# unrepresentable in this column, which is what lets the retention row say "no personal data"
# and mean it.
SERVICE_ID_SHAPE = "^(worker|svc)-[a-z0-9][a-z0-9-]{0,55}$"
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"

# A settled row outlives the longest redelivery window (RabbitMQ DLQ, 7 days) so a late message
# for a finished run is recognised as a duplicate instead of re-executing it.
SETTLED_RETENTION_DAYS = 7


def upgrade() -> None:
    op.create_table(
        "run_claims",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        # The worker service identity holding the lease. NOT a user: see the CHECK below.
        sa.Column("holder", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "claimed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        # The lease. Expiry is what releases a dead worker's claim; a worker never decides a
        # foreign claim is stale, because only this table sees every claimant.
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text(f"now() + interval '{LEASE_SECONDS} seconds'"),
        ),
        # Settled is terminal and refuses every later claim. That is what makes a redelivery a
        # duplicate the consumer can acknowledge and drop.
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_status", sa.Text(), nullable=True),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "run_id", name="run_claims_pk"),
        # Composite: claiming another tenant's run violates the foreign key, so cross-tenant
        # claiming is structurally impossible rather than checked at runtime.
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="run_claims_run_fk",
            ondelete="CASCADE",
        ),
        # The constraint that keeps this table free of personal data.
        sa.CheckConstraint(
            "holder ~ '" + SERVICE_ID_SHAPE + "'", name="run_claims_holder_is_service_id"
        ),
        sa.CheckConstraint("attempt >= 1", name="run_claims_attempt_positive"),
        sa.CheckConstraint(
            "lease_expires_at > claimed_at", name="run_claims_lease_is_in_the_future"
        ),
        # Settled is all-or-nothing: a timestamp without a status is an unreadable terminal state.
        sa.CheckConstraint(
            "(settled_at is null) = (settled_status is null)", name="run_claims_settled_complete"
        ),
        sa.CheckConstraint(
            "settled_status is null or settled_status in " + str(SETTLED_STATUSES),
            name="run_claims_status_known",
        ),
        sa.CheckConstraint(
            "failure_code is null or failure_code ~ '" + CODE_SHAPE + "'",
            name="run_claims_failure_is_code",
        ),
        # A failure has to say why; a success may not carry a failure code.
        sa.CheckConstraint(
            "(settled_status = 'failed') = (failure_code is not null)",
            name="run_claims_failure_has_code",
        ),
    )
    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("run_claims", "run_id")

    # Access path: the lease sweep - live claims whose lease has run out. Partial, because a
    # settled row is never a candidate and the index should not carry one.
    op.create_index(
        "run_claims_expiry_idx",
        "run_claims",
        ["tenant_id", "lease_expires_at"],
        postgresql_where=sa.text("settled_at is null"),
    )
    # Access path: the 7-day cleanup of settled rows.
    op.create_index(
        "run_claims_settled_idx",
        "run_claims",
        ["tenant_id", "settled_at"],
        postgresql_where=sa.text("settled_at is not null"),
    )

    enable_tenant_rls("run_claims")
    # The API plane owns the lease: it is the only thing that grants and settles a claim. The
    # worker reads its own claim back but may not write one, so a worker cannot award itself a
    # run the ledger did not give it.
    grant("run_claims", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("run_claims", ROLE_WORKER, "SELECT")
    grant("run_claims", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE run_claims IS "
        "'Run lease: exactly one worker executes a run, across replicas. holder is a worker "
        "SERVICE identity, never a person, enforced by run_claims_holder_is_service_id - so "
        "this table holds no personal data. Settled rows are kept 7 days so a late redelivery "
        "is recognised as a duplicate instead of re-executing a finished run.'"
    )


def downgrade() -> None:
    drop_tenant_rls("run_claims")
    op.drop_index("run_claims_settled_idx", table_name="run_claims")
    op.drop_index("run_claims_expiry_idx", table_name="run_claims")
    op.drop_table("run_claims")
