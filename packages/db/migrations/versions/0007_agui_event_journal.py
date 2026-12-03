"""agui_event_journal: the durable AG-UI event journal the realtime resume contract replays from.

Purpose:
  Give `services/api/app/realtime/service.py`'s `EventJournal` port a relation to write to and
  to replay from. The resume contract is "an event is persisted before it is published, and a
  reconnecting client replays from PostgreSQL, never from Redis" - and until this revision no
  relation in the schema could hold what `realtime/events.py:journal_row()` emits, so the only
  implementation was `composition.py:InMemoryEventJournal` and a restart lost every stream.
  `run_events` (0003_jobs_runs) is NOT that relation and is deliberately left alone: it is the
  worker's operational progress journal, its `seq` is worker-assigned, it is granted
  SELECT-only to the api role, its `run_id` is a uuid rather than the opaque id the api mints,
  and it has no column for the AG-UI `step`, `error_code` or `correlation_id`. Two different
  producers, two different lifetimes, two different grants.

Tables and columns:
  agui_event_journal(tenant_id, sequence bigint identity, run_id, event_type, step_code,
    progress_ratio, error_code, correlation_id, occurred_at, expires_at (generated),
    PK (tenant_id, sequence), UNIQUE (tenant_id, run_id, sequence))
  Trigger agui_event_journal_no_mutation: append-only, via tenancy_rls.append_only().
  Identifiers are TEXT with a shape CHECK from db/migrations/idshape.py, not uuid: per
  docs/adr/0019 a resource id is an opaque prefixed string (`run-<32hex>`), and the api mints
  exactly that. The FK to runs(tenant_id, run_id) only type-checks because 0003's run_id is now
  text as well; while it was uuid this foreign key could not have been created at all.

Personal data:
  YES, as linkable identifiers only. A row says that a named run reached a named step at a
  time, which is activity data linkable through `jobs.created_by_user_id` to the person who
  started the job. There is NO content anywhere in this table by construction: `event_type`,
  `step_code` and `error_code` are constrained to a code shape, `progress_ratio` is a bounded
  number, and there is no free-text, payload, message or excerpt column for a producer to
  smuggle a prompt, a model response or a document fragment into. `correlation_id` and `run_id`
  are opaque references.

Retention:
  Every column: 7 days, clock starts at occurred_at, end-of-life action delete. Materialised
  in the row as the generated column expires_at so the purge cannot drift from the register.
  7 days and not 90 like run_events, because this journal exists to let a client reconnect:
  `realtime/service.py:MAX_RESUME_EVENTS` caps a resume at 500 events and a client further
  behind reloads instead, so a longer duration would store personal data no feature reads.
  Data minimisation, decided here rather than inherited. Rows are in db/schema/retention.md
  citing 0007_agui_event_journal, and the store is `postgres.agui_event_journal` in
  services/api/app/privacy/retention.py.

Erasure:
  Row delete, filtered by tenant_id + run_id, cascading from the run's job and document. The
  rows hold no content, so there is nothing to anonymise in place - deleting them is complete.
  Verification: the count of agui_event_journal rows for the erased document's runs must be 0,
  and the count of rows past expires_at must be 0. Queries are in db/schema/erasure.md citing
  0007_agui_event_journal. The table is append-only, so erasure runs with
  docagent.retention_purge set, the same lawful exit audit_log uses; that keeps a producer from
  deleting its own trail while still letting the purge and an erasure request through.

Tenant isolation:
  tenant_id is NOT NULL and leads both the primary key and the unique stream key, so no index
  on this table offers a cross-tenant scan path. The foreign key to runs is composite
  (tenant_id, run_id) with ON DELETE CASCADE, which makes a cross-tenant parent reference
  structurally impossible rather than checked at runtime. Row-level security is enabled and
  FORCEd with the deny-by-default docagent.tenant_id policy, so a resume query that forgot its
  predicate returns nothing. The application predicate stays primary because replaying a run
  additionally requires run:subscribe on that run, which RLS cannot express.

Expand/contract phase:
  expand - new table only. Nothing reads it until an adapter is wired, so this revision is safe
  to apply ahead of the code that uses it.

Rollback plan:
  Reversible. downgrade() drops the append-only trigger, the RLS policy and the table. The only
  loss is in-flight resume capability: a client reconnecting during the rollback window reloads
  its run instead of replaying it, which is the documented fallback for a client that is more
  than MAX_RESUME_EVENTS behind. No other relation references this table, and no evidence is
  destroyed - this is a transport journal, not the audit journal. Take no backup for the
  rollback: the rows are 7-day operational data and restoring them would reintroduce personal
  data the retention policy had already released.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_correlation_ids, enforce_ids
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    append_only,
    drop_append_only,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0007_agui_event_journal"
down_revision = "0006_audit_log"
branch_labels = None
depends_on = None

# Mirrors app/realtime/events.py:EventType exactly. A value absent here cannot be journalled,
# which is the point: a producer cannot invent an event type that no consumer understands.
# db/tests/test_agui_event_journal_migration.py fails if the two drift.
EVENT_TYPES = (
    "run_accepted",
    "plan_validated",
    "step_started",
    "step_progress",
    "step_finished",
    "step_failed",
    "approval_required",
    "run_completed",
    "run_cancelled",
)

# Codes, not messages. This is what keeps content out of the journal.
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"

RETENTION_DAYS = 7


def upgrade() -> None:
    op.create_table(
        "agui_event_journal",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        # Monotonic per tenant; the resume contract only ever compares sequences within one run.
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("step_code", sa.Text(), nullable=True),
        # AguiEvent.progress is a 0.0-1.0 ratio, so the column is a ratio too: a journal that
        # rescaled its input would make a replayed stream disagree with the live one.
        sa.Column("progress_ratio", sa.Numeric(4, 3), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        # Nullable because AguiEvent.correlation_id is optional; a journalled event without one
        # is still replayable, it is just harder to join to the request that caused it.
        sa.Column("correlation_id", sa.Text(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # The 7-day policy lives in the row, so the purge cannot drift from the register.
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            sa.Computed(
                # Pinned to UTC for the same reason as audit_log.expires_at: a generated column
                # must be IMMUTABLE, and `timestamptz + interval` is only STABLE.
                f"((occurred_at at time zone 'UTC' + interval '{RETENTION_DAYS} days')"
                " at time zone 'UTC')",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("tenant_id", "sequence", name="agui_event_journal_pk"),
        # Composite FK: a cross-tenant parent reference is structurally impossible.
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="agui_event_journal_run_fk",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id", "run_id", "sequence", name="agui_event_journal_stream_key"
        ),
        sa.CheckConstraint(
            "event_type in " + str(EVENT_TYPES), name="agui_event_journal_type_known"
        ),
        sa.CheckConstraint(
            "step_code is null or step_code ~ '" + CODE_SHAPE + "'",
            name="agui_event_journal_step_is_code",
        ),
        sa.CheckConstraint(
            "error_code is null or error_code ~ '" + CODE_SHAPE + "'",
            name="agui_event_journal_error_is_code",
        ),
        sa.CheckConstraint(
            "progress_ratio is null or (progress_ratio >= 0 and progress_ratio <= 1)",
            name="agui_event_journal_progress_bounded",
        ),
        # A failure must say which code failed, or the journal cannot explain the stream's end.
        sa.CheckConstraint(
            "event_type <> 'step_failed' or error_code is not null",
            name="agui_event_journal_failure_has_code",
        ),
    )
    # Access path: the resume query - one run's events after a sequence, in order.
    op.create_index(
        "agui_event_journal_stream_idx",
        "agui_event_journal",
        ["tenant_id", "run_id", "sequence"],
    )
    # Access path: the 7-day purge sweep.
    op.create_index(
        "agui_event_journal_expiry_idx", "agui_event_journal", ["tenant_id", "expires_at"]
    )

    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("agui_event_journal", "run_id")
    enforce_correlation_ids("agui_event_journal", "correlation_id")

    enable_tenant_rls("agui_event_journal")
    # A published event is history: a producer may not rewrite or retract what a client already
    # received. The retention purge and an erasure request are the lawful exits.
    # expires_at exists here, so the purge hatch is additionally bounded by the row's own
    # expiry; run_events has no such column and gets the GUC requirement alone.
    append_only("agui_event_journal", "sequence", expiry_column="expires_at")

    # The api plane is the producer here - unlike run_events, where the worker writes and the
    # api only reads. Least privilege: nobody gets ALL, and the worker gets nothing at all.
    grant("agui_event_journal", ROLE_API, "SELECT, INSERT")
    grant("agui_event_journal", ROLE_AUDITOR, "SELECT")
    # ROLE_WORKER is named only to be refused: a worker reports progress through run_events.
    op.execute(f"REVOKE ALL ON agui_event_journal FROM {ROLE_WORKER}")

    op.execute(
        "COMMENT ON TABLE agui_event_journal IS "
        "'AG-UI event journal: the durable replay source for realtime resume. "
        "Codes and identifiers only - never content, a prompt or a model response. "
        "7-day retention, enforced in-row by expires_at.'"
    )


def downgrade() -> None:
    drop_append_only("agui_event_journal")
    drop_tenant_rls("agui_event_journal")
    op.drop_index("agui_event_journal_expiry_idx", table_name="agui_event_journal")
    op.drop_index("agui_event_journal_stream_idx", table_name="agui_event_journal")
    op.drop_table("agui_event_journal")
