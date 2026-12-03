"""Execution plane: jobs, runs and the durable run_events journal.

Purpose:
  Make long work durable and idempotent. The api creates a job row, RabbitMQ carries only its
  reference, a worker opens a run per attempt, and run_events is the authoritative progress
  journal that WebSocket and Redis merely accelerate. Budgets, timeouts and retry caps live in
  the row so no caller can exceed them.

Tables and columns:
  jobs(job_id PK, tenant_id FK tenants, job_type, state, document_id, version_no,
    idempotency_key, created_by_user_id, correlation_id, priority, attempts, max_attempts,
    timeout_seconds, budget_micros, not_before, queued_at, started_at, finished_at,
    error_code, dead_lettered_at)
  runs(run_id, tenant_id, job_id, attempt, PK (tenant_id, run_id), state, worker_kind,
    worker_instance, provider, model, started_at, finished_at, duration_ms, peak_rss_bytes,
    cpu_ms, pages_processed, tokens_in, tokens_out, cost_micros, error_code)
  run_events(event_id identity, tenant_id, run_id, seq, event_type, detail_code, progress_pct,
    payload_ref, occurred_at)

Personal data:
  YES. jobs.created_by_user_id is a pseudonymous identifier linkable to a natural person, and
  jobs.idempotency_key is client-supplied text that can embed a file name, so both are treated
  as personal data. Everything else is counters, codes and references by design: run_events
  carries a detail_code constrained to a code shape and a payload_ref pointer, never a message
  body, a prompt, a model response or a document excerpt.

Retention:
  jobs.created_by_user_id: anonymise to NULL with the user, 12 months after the job reaches a
  terminal state, clock starts at jobs.finished_at. jobs.idempotency_key: 30 days, clock
  starts at jobs.finished_at, end-of-life action delete (the retry window is 24 h, so the key
  has no purpose after it). jobs and runs rows: 12 months after finished_at, then delete.
  run_events rows: 90 days, clock starts at occurred_at, then delete - the long-lived record of
  what happened is audit_log, not the progress journal. Rows are in db/schema/retention.md
  citing 0003_jobs_runs.

Erasure:
  Erasing a document cascades its jobs, runs and events through the composite foreign key, and
  erasing a user sets jobs.created_by_user_id to NULL and overwrites idempotency_key with
  'erased'. Verification: a tenant-scoped count of jobs still naming the subject, and of
  run_events reachable from them, must return 0; RabbitMQ queue and dead-letter depth for the
  job reference must be 0. Queries are in db/schema/erasure.md citing 0003_jobs_runs.

Tenant isolation:
  tenant_id is NOT NULL on all three tables. jobs references tenants directly and its optional
  document link is a COMPOSITE foreign key (tenant_id, document_id) -> documents, so a job can
  never be attached to another tenant's document; runs reference (tenant_id, job_id) and
  run_events reference (tenant_id, run_id), both composite, so the whole chain is
  tenant-closed by structure. runs and run_events have tenant-leading primary keys. Row-level
  security is enabled and FORCEd on all three with the deny-by-default docagent.tenant_id
  policy; a worker therefore sets the tenant per transaction and a platform-wide drain
  iterates tenant by tenant instead of scanning across tenants. The predicate of
  db/queries/acl.md stays the primary control because a job is also role-gated. Every index
  leads with tenant_id.

Expand/contract phase:
  expand - new tables only.

Rollback plan:
  downgrade() drops the three tables. Doing so loses in-flight work: the authoritative path is
  to drain the RabbitMQ queues to empty and let every run reach a terminal state first
  (scripts/queue-drain.sh), confirm zero rows in state 'running', then downgrade. If the drop
  happens with work in flight, the queued references become unresolvable; operators must purge
  the queues and the dead-letter queues, and re-upload affected documents, because a run
  cannot be reconstructed from the queue alone.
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

revision = "0003_jobs_runs"
down_revision = "0002_documents"
branch_labels = None
depends_on = None

JOB_TYPES = (
    "ocr",
    "av_scan",
    "agent",
    "export",
    "rights_request",
    "retention_purge",
    "rag_index",
)
JOB_STATES = ("queued", "running", "succeeded", "failed", "cancelled", "dead_letter")
RUN_STATES = ("running", "succeeded", "failed", "cancelled", "timed_out")
EVENT_TYPES = (
    "accepted",
    "started",
    "progress",
    "checkpoint",
    "retry_scheduled",
    "succeeded",
    "failed",
    "cancelled",
    "timed_out",
)
CODE_SHAPE = "^[a-z0-9_.]{1,64}$"


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column(
            "job_id",
            sa.Text(),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("job_type", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("document_id", sa.Text(), nullable=True),
        sa.Column("version_no", sa.Integer(), nullable=True),
        # Idempotency: a retried POST with the same key returns the first job, never a second.
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.Column("priority", sa.SmallInteger(), nullable=False, server_default="5"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column(
            "timeout_seconds", sa.Integer(), nullable=False, server_default="600"
        ),
        sa.Column("budget_micros", sa.BigInteger(), nullable=True),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "queued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("dead_lettered_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.tenant_id"],
            name="jobs_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="jobs_document_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.user_id"],
            name="jobs_creator_fk",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("tenant_id", "job_id", name="jobs_tenant_job_key"),
        sa.CheckConstraint("job_type in " + str(JOB_TYPES), name="jobs_type_known"),
        sa.CheckConstraint("state in " + str(JOB_STATES), name="jobs_state_known"),
        sa.CheckConstraint("priority between 0 and 9", name="jobs_priority_bounded"),
        sa.CheckConstraint(
            "max_attempts between 1 and 10", name="jobs_max_attempts_bounded"
        ),
        sa.CheckConstraint(
            "attempts between 0 and max_attempts", name="jobs_attempts_bounded"
        ),
        # Bounded by policy, not by hope: no job may be declared longer than one hour.
        sa.CheckConstraint(
            "timeout_seconds between 1 and 3600", name="jobs_timeout_bounded"
        ),
        sa.CheckConstraint(
            "budget_micros is null or budget_micros between 0 and 100000000",
            name="jobs_budget_bounded",
        ),
        sa.CheckConstraint(
            "length(idempotency_key) between 8 and 200", name="jobs_idempotency_bounded"
        ),
        sa.CheckConstraint(
            "error_code is null or error_code ~ '" + CODE_SHAPE + "'",
            name="jobs_error_is_code",
        ),
        sa.CheckConstraint(
            "state not in ('succeeded', 'failed', 'cancelled', 'dead_letter') "
            "or finished_at is not null",
            name="jobs_terminal_has_finished_at",
        ),
        sa.CheckConstraint(
            "state not in ('failed', 'dead_letter') or error_code is not null",
            name="jobs_failure_has_code",
        ),
        sa.CheckConstraint(
            "(state = 'dead_letter') = (dead_lettered_at is not null)",
            name="jobs_dead_letter_consistent",
        ),
        sa.CheckConstraint(
            "version_no is null or document_id is not null",
            name="jobs_version_needs_document",
        ),
    )
    # Access path: the idempotent create. A retry of the same request finds this row.
    op.create_index(
        "jobs_idempotency_key",
        "jobs",
        ["tenant_id", "job_type", "idempotency_key"],
        unique=True,
    )
    # Access path: the worker's claim query - oldest runnable job of a type, in one tenant.
    op.create_index(
        "jobs_runnable_idx",
        "jobs",
        ["tenant_id", "job_type", sa.text("priority desc"), "queued_at"],
        postgresql_where=sa.text("state = 'queued'"),
    )
    # Access path: per-tenant concurrency and back-pressure accounting.
    op.create_index(
        "jobs_inflight_idx",
        "jobs",
        ["tenant_id", "state"],
        postgresql_where=sa.text("state in ('queued', 'running')"),
    )
    # Access path: the job history of one document.
    op.create_index(
        "jobs_document_idx",
        "jobs",
        ["tenant_id", "document_id", sa.text("queued_at desc")],
        postgresql_where=sa.text("document_id is not null"),
    )

    op.create_table(
        "runs",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "run_id",
            sa.Text(),
            nullable=False,
        ),
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="running"),
        sa.Column("worker_kind", sa.Text(), nullable=False),
        sa.Column("worker_instance", sa.Text(), nullable=True),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("peak_rss_bytes", sa.BigInteger(), nullable=True),
        sa.Column("cpu_ms", sa.BigInteger(), nullable=True),
        sa.Column("pages_processed", sa.Integer(), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "run_id", name="runs_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "job_id"],
            ["jobs.tenant_id", "jobs.job_id"],
            name="runs_job_fk",
            ondelete="CASCADE",
        ),
        # One run per attempt: a duplicated delivery cannot open a second run.
        sa.UniqueConstraint("tenant_id", "job_id", "attempt", name="runs_attempt_key"),
        sa.CheckConstraint("state in " + str(RUN_STATES), name="runs_state_known"),
        sa.CheckConstraint("attempt >= 1", name="runs_attempt_positive"),
        sa.CheckConstraint(
            "worker_kind in ('worker_ocr', 'worker_agent', 'worker_privacy', 'api')",
            name="runs_worker_kind_known",
        ),
        sa.CheckConstraint(
            "error_code is null or error_code ~ '" + CODE_SHAPE + "'",
            name="runs_error_is_code",
        ),
        sa.CheckConstraint(
            "state = 'running' or finished_at is not null",
            name="runs_terminal_has_finished_at",
        ),
        # Observability fields are measurements; negative values mean a broken probe.
        sa.CheckConstraint(
            "coalesce(duration_ms, 0) >= 0 and coalesce(peak_rss_bytes, 0) >= 0 "
            "and coalesce(cpu_ms, 0) >= 0",
            name="runs_measurements_non_negative",
        ),
        sa.CheckConstraint(
            "coalesce(tokens_in, 0) >= 0 and coalesce(tokens_out, 0) >= 0 "
            "and coalesce(cost_micros, 0) >= 0 and coalesce(pages_processed, 0) >= 0",
            name="runs_counters_non_negative",
        ),
    )
    # Access path: the run list of a job, newest attempt first.
    op.create_index(
        "runs_job_idx", "runs", ["tenant_id", "job_id", sa.text("attempt desc")]
    )
    # Access path: stuck-run sweep - runs still open past the job's timeout.
    op.create_index(
        "runs_open_idx",
        "runs",
        ["tenant_id", "started_at"],
        postgresql_where=sa.text("state = 'running'"),
    )

    op.create_table(
        "run_events",
        sa.Column(
            "event_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        # A code, never a message: a free-text detail would eventually carry content.
        sa.Column("detail_code", sa.Text(), nullable=True),
        sa.Column("progress_pct", sa.SmallInteger(), nullable=True),
        # A reference into object storage, resolved under ACL. Never an inline payload.
        sa.Column("payload_ref", sa.Text(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "event_id", name="run_events_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="run_events_run_fk",
            ondelete="CASCADE",
        ),
        # Monotonic per run: a duplicated delivery is rejected instead of double-counted.
        sa.UniqueConstraint("tenant_id", "run_id", "seq", name="run_events_seq_key"),
        sa.CheckConstraint(
            "event_type in " + str(EVENT_TYPES), name="run_events_type_known"
        ),
        sa.CheckConstraint("seq >= 0", name="run_events_seq_non_negative"),
        sa.CheckConstraint(
            "progress_pct is null or progress_pct between 0 and 100",
            name="run_events_progress_bounded",
        ),
        sa.CheckConstraint(
            "detail_code is null or detail_code ~ '" + CODE_SHAPE + "'",
            name="run_events_detail_is_code",
        ),
        sa.CheckConstraint(
            # The length bound is a `length()` test, NOT a regex repetition count. Postgres caps
            # a bounded repetition at 255 and compiles the pattern lazily, so `{1,256}` created
            # this table successfully and then refused every non-null value at INSERT time -
            # which made `payload_ref` writable only as NULL, and so made the safe design (the
            # question stays out of the journal, behind a pointer) the unusable one. Keeping 256
            # rather than dropping to 255 preserves the bound that was designed; `run_commands`
            # bounds its own ref the same way, with `length(...) between`.
            "payload_ref is null or (payload_ref ~ '^[A-Za-z0-9_./=-]+$'"
            " and length(payload_ref) between 1 and 256)",
            name="run_events_payload_is_ref",
        ),
    )
    # Access path: replay a run's journal in order for the progress stream.
    op.create_index(
        "run_events_stream_idx", "run_events", ["tenant_id", "run_id", "seq"]
    )
    # Access path: the 90-day purge sweep.
    op.create_index("run_events_age_idx", "run_events", ["tenant_id", "occurred_at"])


    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("jobs", "job_id", "document_id")
    enforce_correlation_ids("jobs", "correlation_id")
    enforce_ids("runs", "run_id", "job_id")
    enforce_ids("run_events", "run_id")

    for table in ("jobs", "runs", "run_events"):
        enable_tenant_rls(table)

    # The journal is append-only: progress is corrected by a new event, never by an edit.
    append_only("run_events", "event_id")

    grant("jobs", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("jobs", ROLE_WORKER, "SELECT, UPDATE")
    grant("jobs", ROLE_AUDITOR, "SELECT")
    grant("runs", ROLE_API, "SELECT, DELETE")
    grant("runs", ROLE_WORKER, "SELECT, INSERT, UPDATE")
    grant("runs", ROLE_AUDITOR, "SELECT")
    grant("run_events", ROLE_API, "SELECT")
    grant("run_events", ROLE_WORKER, "SELECT, INSERT")
    grant("run_events", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE run_events IS "
        "'Durable progress journal. Codes, counters and references only - no message body, no "
        "prompt, no model output, no document text.'"
    )


def downgrade() -> None:
    drop_append_only("run_events")
    for table in ("run_events", "runs", "jobs"):
        drop_tenant_rls(table)
    op.drop_table("run_events")
    op.drop_table("runs")
    op.drop_table("jobs")
