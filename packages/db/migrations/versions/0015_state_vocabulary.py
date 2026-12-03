"""jobs.state and runs.state move to the contract's vocabulary: `held`, `dead_lettered`, `completed`.

Purpose:
  `packages/contracts` is the single source of truth (CLAUDE.md §7), and on two columns the
  database disagreed with it. The application enum was generated from the contract, so the
  divergence did not read as a mismatch - it read as a 500 or a refused INSERT. Reproduced
  against the live cluster at `0014_lawful_delete_hatches`, each in a rolled-back transaction:

      INSERT … jobs(state)  = 'held'            ERROR: violates check constraint "jobs_state_known"
      INSERT … jobs(state)  = 'dead_lettered'   ERROR: violates check constraint "jobs_dead_letter_consistent"
      INSERT … runs(state)  = 'completed'       ERROR: violates check constraint "runs_state_known"
      INSERT … runs(state)  = 'awaiting_review' ERROR: violates check constraint "runs_state_known"
      INSERT … runs(state)  = 'succeeded'       accepted   <- the control, so none of the above is vacuous

  Three separate facts, not one typo:

  1. **`held` did not exist, and it is the one state whose entire purpose is an audit trail.**
     `app/jobs/routing.py:JobState.HELD` is the state a job takes when the quarantine gate
     withheld the publish (`create_job(publish=False)`). The row exists precisely so a withheld
     command is *auditable* rather than absent. `PostgresJobRepository` refuses to write it as
     `queued` - and is right to, because that would assert the broker had seen a command it has
     not - so the honest option was the impossible one and a withheld job could not be recorded
     at all. Fail-closed, but it means the gate's evidence was unstorable.

  2. **`dead_letter` vs `dead_lettered` is one fact under two spellings.** `composition.py`
     carries an explicit translation table for it (`_JOB_STATE_TO_DB`), whose own comment says
     "only the spellings below are the same fact under two names". A translation layer that
     exists only to bridge a spelling is a cost paid on every read and every write, forever, for
     nothing. The database moves, per CLAUDE.md §7, and that map entry can go.

  3. **`runs.state` was missing the two commonest outcomes of a run.** The contract's `Run.state`
     is `accepted·planning·running·awaiting_review·completed·failed·cancelled`; the table allowed
     `running·succeeded·failed·cancelled·timed_out`. So `completed` - how a run normally ends -
     and `awaiting_review` - how every run that needs a human ends - were both unwritable, while
     `accepted` and `planning` had nowhere to live. Nothing had noticed because **nothing writes
     `runs` yet**: `grep -nE "INSERT INTO runs|UPDATE runs" services/api/app/composition.py`
     returns no match, the write path today being `run_claims` via `RunLedgerPort`. That is why
     this revision is cheap now and would be a data migration against live rows later.

  **`timed_out` is not lost, it is relocated.** Dropping a state the contract does not have must
  not discard the information it carried, so a timed-out run becomes `state = 'failed'` with
  `error_code = 'timed_out'`, and a new CHECK (`runs_failure_has_code`) makes naming the cause
  mandatory rather than optional. `jobs` and `run_claims` already enforce exactly this pairing
  (`jobs_failure_has_code`, `run_claims_failure_has_code`), so `runs` stops being the one
  settlement table where a failure could be recorded with no reason. The application already
  reads the outcome this way: `internal_v1.py:_RUN_STATE` maps `"timed_out" -> RunState.FAILED`.
  A timeout is a *kind* of failure, and `error_code` is where this schema keeps kinds of failure.

  **What is deliberately NOT changed, and why - `jobs.job_type`.** The brief proposed collapsing
  it onto the contract's four-value `JobKind` (`ocr·agent·export·privacy`). That is refused here,
  because the finer column is the correct one and the contract value is a *projection* of it:

  - The table carries seven values; the contract's four cannot express **four** of them, not two:
    `av_scan`, `rag_index`, `rights_request`, `retention_purge`. `av_scan` is the quarantine
    gate's own job and `rag_index` is the P2 indexing job - both real pipeline stages with their
    own queue, concurrency cap and failure semantics, and neither has any contract spelling at
    all. Collapsing to four would make the antivirus gate's job type unstorable, which is the
    `held` defect above repeated on a fail-closed control.
  - `rights_request` vs `retention_purge` is the art. 15-21 obligation against the art. 5(1)(e)
    one. They have different lawful bases, different deadlines and different evidence: a rights
    request answers to a person, a purge answers to a duration and writes `retention_purge_runs`.
    Flattening both to `privacy` in the **source of truth** would destroy, in PostgreSQL, a
    distinction no downstream store could reconstruct.
  - `composition.py:_JOB_KIND_TO_DB` already states the same conclusion from the other side:
    `JobKind.PRIVACY` is deliberately unmapped because "any translation would be a guess that
    discards the distinction the schema was designed around".

  So the gap is a missing projection in the application, not a wrong CHECK in the database, and
  it is logged for the owner of `app/` rather than papered over with a widened constraint here.
  Adding `privacy` to `jobs_type_known` would let an ambiguous row in; refusing it keeps the
  ambiguity at the boundary where it can still be resolved. `run_claims.settled_status` is left
  alone for the mirror-image reason: it still accepts `succeeded`/`timed_out`, `internal_v1.py`
  still sends them, and narrowing the column before that caller changes would turn a working
  settlement into a constraint violation. Both are recorded in `scratchpad/handoff.md` (I2-2).

Tables and columns:
  No table, column, index privilege, policy or trigger is created or dropped. On `jobs`: the
  CHECK constraints `jobs_state_known`, `jobs_dead_letter_consistent`, `jobs_failure_has_code`
  and `jobs_terminal_has_finished_at` are dropped and re-added over the new value set, and any
  stored `state = 'dead_letter'` row is rewritten to `'dead_lettered'`. On `runs`: the CHECK
  constraints `runs_state_known` and `runs_terminal_has_finished_at` are dropped and re-added,
  `runs_failure_has_code` is added, and stored `succeeded`/`timed_out` rows are rewritten. The
  partial index `runs_open_idx` is rebuilt over the widened non-terminal set - with three new
  non-terminal states a predicate of `state = 'running'` would no longer match "an open run" and
  the listing it exists for would fall back to a sequential scan.

Personal data:
  NO. `state` is a bounded lifecycle code from a closed set and `error_code` is constrained to
  `^[a-z0-9_.]{1,64}$`, a code vocabulary that cannot hold a sentence, a value or an identifier
  of a person. No column is added, widened or repurposed and nothing new is stored: this revision
  only changes which members of a closed code set are accepted. `jobs` and `runs` already carry
  their rows in `db/schema/retention.md` and `db/schema/erasure.md` citing `0003_jobs_runs`, and
  no store is introduced that would owe new ones.

Retention:
  Unchanged. `jobs` and `runs` keep the durations recorded in `db/schema/retention.md` citing
  `0003_jobs_runs`, with their existing clocks and the existing end-of-life action. No duration
  is introduced, lengthened or shortened, so no register row moves. One clarification worth
  stating because the new value could be misread: `held` is **not terminal**, so it does not
  start any retention clock - a held job's clock is still `queued_at`, and releasing the document
  moves the row to `queued` rather than resetting anything.

Erasure:
  Unchanged, and this revision neither helps nor hinders it. Both tables are erased by row delete
  cascading from the document (`jobs_document_fk`, then `runs_job_fk`), verified by the existing
  counts in `db/schema/erasure.md` citing `0003_jobs_runs`. A CHECK constraint is a per-row
  predicate evaluated on INSERT and UPDATE; `DELETE` does not evaluate it, so no accepted value
  set can make a row un-erasable. The thing that *could* - the append-only trigger on
  `run_events` - was repaired in `0014_lawful_delete_hatches`, and this revision does not touch
  it. No backfill owes an erasure: every row rewritten here is rewritten in place, so no row is
  created and none is orphaned.

Tenant isolation:
  Untouched and unaffected. Row-level security stays enabled and FORCEd on both `jobs` and `runs`
  with the deny-by-default `docagent.tenant_id` policy from `0003_jobs_runs`; no policy, grant or
  tenant-leading index is modified, and `runs_open_idx` keeps `tenant_id` as its leading column.
  A CHECK is a per-row predicate and expresses nothing cross-row or cross-tenant, so it is not
  part of the isolation argument in either direction. The two `UPDATE` statements are
  deliberately unqualified by tenant: they are a schema repair applied by the migrator role to
  every row of the chain, not a tenant-scoped read, and scoping them would leave rows behind that
  the new CHECK would then refuse to let anyone correct.

Expand/contract phase:
  **Both, and the contract half is why the order inside `upgrade()` matters.** `jobs.state`
  expands (`held` is new, nothing is removed once `dead_letter` is rewritten) but `runs.state`
  contracts: `succeeded` and `timed_out` stop being accepted. So each column's old CHECK is
  dropped *before* its rows are rewritten - the new spelling is not yet legal under the old
  constraint, and the old spelling is not legal under the new one, so there is no ordering in
  which a single transaction can hold both. Alembic runs a revision in one transaction, so the
  intermediate state where neither constraint applies is never visible to another session.

  **Consequence for deployment, stated rather than assumed:** because `runs.state` contracts,
  this revision must be applied *before* any build that still writes `succeeded` or `timed_out`
  to `runs`, and `jobs.state`'s `dead_lettered` must be applied *before* a build that writes it.
  Nothing writes `runs` today and `composition.py` still writes `dead_letter`, so the safe order
  is: apply this revision, then land the `_JOB_STATE_TO_DB` change that drops the spelling map.
  Between the two, a job reaching the dead-letter queue would be refused - which is why the map
  entry removal is requested in the same handoff note rather than left to be discovered.

Rollback plan:
  `downgrade()` reverses both columns exactly, including the data: `dead_lettered` goes back to
  `dead_letter`, `completed` back to `succeeded`, and `runs_failure_has_code` is dropped. It is
  **lossy in one direction and that is unavoidable**: a run stored as `failed` with
  `error_code = 'timed_out'` is restored to `state = 'timed_out'`, which recovers the original
  fact, but a run that was *genuinely* failed with that code - impossible today, since nothing
  writes `runs`, but possible after this is deployed - would be downgraded to `timed_out` too.
  The downgrade therefore also cannot restore the absence of a code on a failed run, because the
  pre-0015 schema permitted it and the post-0015 one does not; `error_code` is simply left in
  place, which is a superset of what the old schema required and breaks nothing.
  `accepted`, `planning` and `awaiting_review` have no pre-0015 spelling at all, so a row holding
  one cannot be downgraded: `downgrade()` **refuses** rather than guessing, and names the rows to
  settle first. Re-running `upgrade()` afterwards is safe - every statement is idempotent in
  effect, the `UPDATE`s match nothing on a second pass, and the constraint drops use IF EXISTS.
"""

from __future__ import annotations

from alembic import op

revision = "0015_state_vocabulary"
down_revision = "0014_lawful_delete_hatches"
branch_labels = None
depends_on = None


# The contract's two enums, quoted from packages/contracts/openapi/api-v1.yaml so a reviewer can
# diff them by eye against the source of truth rather than trusting this comment:
#   Job.state: [queued, held, running, succeeded, failed, cancelled, dead_lettered]
#   Run.state: [accepted, planning, running, awaiting_review, completed, failed, cancelled]
JOB_STATES = ("queued", "held", "running", "succeeded", "failed", "cancelled", "dead_lettered")
RUN_STATES = (
    "accepted",
    "planning",
    "running",
    "awaiting_review",
    "completed",
    "failed",
    "cancelled",
)

# A job in one of these has finished and `finished_at` must be set. `held` is absent on purpose:
# a withheld job has not started, let alone finished.
JOB_TERMINAL = ("succeeded", "failed", "cancelled", "dead_lettered")
# A job in one of these failed and must name a code.
JOB_FAILED = ("failed", "dead_lettered")

# A run in one of these is still open. Pre-0015 this set was just `running`, which is why
# `runs_terminal_has_finished_at` and `runs_open_idx` both have to move with the vocabulary.
RUN_OPEN = ("accepted", "planning", "running", "awaiting_review")

# Reused, not invented: `app/internal_v1.py:_UNCLASSIFIED_FAILURE` is the code the API already
# substitutes when a worker reports a failure without naming one.
UNCLASSIFIED_FAILURE = "unhandled_worker_error"

_JOBS_CONSTRAINTS = (
    "jobs_state_known",
    "jobs_dead_letter_consistent",
    "jobs_failure_has_code",
    "jobs_terminal_has_finished_at",
)
_RUNS_CONSTRAINTS = (
    "runs_state_known",
    "runs_terminal_has_finished_at",
    "runs_failure_has_code",
)


def _drop(table: str, names: tuple[str, ...]) -> None:
    for name in names:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")


def upgrade() -> None:
    # ---- jobs -------------------------------------------------------------------------------
    # Dropped first: 'dead_lettered' is illegal under the old jobs_state_known, so the rewrite
    # below cannot run while it stands.
    _drop("jobs", _JOBS_CONSTRAINTS)
    op.execute("UPDATE jobs SET state = 'dead_lettered' WHERE state = 'dead_letter'")
    op.create_check_constraint("jobs_state_known", "jobs", f"state in {JOB_STATES}")
    op.create_check_constraint(
        "jobs_dead_letter_consistent",
        "jobs",
        "(state = 'dead_lettered') = (dead_lettered_at is not null)",
    )
    op.create_check_constraint(
        "jobs_failure_has_code", "jobs", f"state not in {JOB_FAILED} or error_code is not null"
    )
    op.create_check_constraint(
        "jobs_terminal_has_finished_at",
        "jobs",
        f"state not in {JOB_TERMINAL} or finished_at is not null",
    )

    # ---- runs -------------------------------------------------------------------------------
    _drop("runs", _RUNS_CONSTRAINTS)
    # A timeout keeps its meaning by becoming the code on a failure, never by being forgotten.
    # coalesce, not an overwrite: a row that already named a cause keeps the one it named.
    op.execute(
        """
        UPDATE runs
           SET state = 'failed', error_code = coalesce(error_code, 'timed_out')
         WHERE state = 'timed_out'
        """
    )
    op.execute("UPDATE runs SET state = 'completed' WHERE state = 'succeeded'")
    # Backfill before the constraint, or an existing uncoded failure would refuse the ALTER.
    op.execute(
        f"""
        UPDATE runs
           SET error_code = '{UNCLASSIFIED_FAILURE}'
         WHERE state = 'failed' AND error_code is null
        """
    )
    op.create_check_constraint("runs_state_known", "runs", f"state in {RUN_STATES}")
    op.create_check_constraint(
        "runs_terminal_has_finished_at",
        "runs",
        f"state in {RUN_OPEN} or finished_at is not null",
    )
    # New: the pairing `jobs` and `run_claims` already enforce. This is what keeps `timed_out`
    # expressible after it stops being a state - a failure with no code would lose the reason.
    op.create_check_constraint(
        "runs_failure_has_code", "runs", "state <> 'failed' or error_code is not null"
    )

    # "Open" grew from one state to four; the predicate has to follow or the listing it serves
    # degrades to a sequential scan. Leading column stays `tenant_id` (db/schema/indexes.md).
    op.execute("DROP INDEX IF EXISTS runs_open_idx")
    op.execute(
        f"""
        CREATE INDEX runs_open_idx ON runs (tenant_id, started_at)
         WHERE state in {RUN_OPEN}
        """
    )


def downgrade() -> None:
    # Refuse rather than guess. `accepted`, `planning` and `awaiting_review` have no pre-0015
    # spelling, so there is no honest value to put in their place; settle or delete those runs
    # first. Raising here leaves the schema exactly as it was, because Alembic runs the revision
    # in one transaction.
    op.execute(
        """
        DO $$
        DECLARE stranded bigint;
        BEGIN
          SELECT count(*) INTO stranded FROM runs
           WHERE state in ('accepted', 'planning', 'awaiting_review');
          IF stranded > 0 THEN
            RAISE EXCEPTION
              'cannot downgrade: % run(s) are in a state 0014 has no spelling for '
              '(accepted/planning/awaiting_review); settle them first',
              stranded
              USING ERRCODE = 'restrict_violation';
          END IF;
        END $$;
        """
    )

    _drop("runs", _RUNS_CONSTRAINTS)
    op.execute("UPDATE runs SET state = 'succeeded' WHERE state = 'completed'")
    # Lossy by necessity, and the docstring's rollback plan says so: this restores a timeout that
    # was relocated into error_code, and cannot distinguish it from a failure that genuinely
    # carried that code.
    op.execute(
        "UPDATE runs SET state = 'timed_out' WHERE state = 'failed' AND error_code = 'timed_out'"
    )
    op.create_check_constraint(
        "runs_state_known",
        "runs",
        "state in ('running', 'succeeded', 'failed', 'cancelled', 'timed_out')",
    )
    op.create_check_constraint(
        "runs_terminal_has_finished_at", "runs", "state = 'running' or finished_at is not null"
    )
    op.execute("DROP INDEX IF EXISTS runs_open_idx")
    op.execute("CREATE INDEX runs_open_idx ON runs (tenant_id, started_at) WHERE state = 'running'")

    _drop("jobs", _JOBS_CONSTRAINTS)
    op.execute("UPDATE jobs SET state = 'dead_letter' WHERE state = 'dead_lettered'")
    # A held job has no pre-0015 spelling either, but unlike a run it has a lossless home: the
    # command was never published, so `queued` would be a lie and the row is removed instead.
    # It carries no content - a withheld job is a reference and a correlation id - and the
    # document it names is untouched, so this destroys evidence of the withholding and nothing
    # else. Stated plainly because it is the one destructive step in this downgrade.
    op.execute("DELETE FROM jobs WHERE state = 'held'")
    op.execute(
        "ALTER TABLE jobs ADD CONSTRAINT jobs_state_known CHECK "
        "(state in ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'dead_letter'))"
    )
    op.create_check_constraint(
        "jobs_dead_letter_consistent",
        "jobs",
        "(state = 'dead_letter') = (dead_lettered_at is not null)",
    )
    op.create_check_constraint(
        "jobs_failure_has_code",
        "jobs",
        "state not in ('failed', 'dead_letter') or error_code is not null",
    )
    op.create_check_constraint(
        "jobs_terminal_has_finished_at",
        "jobs",
        "state not in ('succeeded', 'failed', 'cancelled', 'dead_letter') "
        "or finished_at is not null",
    )
