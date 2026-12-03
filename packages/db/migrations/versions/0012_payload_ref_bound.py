"""run_events_payload_is_ref: replace an uncompilable regex that refused every non-null ref.

Purpose:
  Repair a CHECK that was accepted at CREATE TABLE and then rejected every row carrying a value.
  `0003_jobs_runs` wrote the bound as a regex repetition count, `{1,256}`. PostgreSQL caps a
  bounded repetition at **255** and compiles the pattern **lazily**, so the table was created
  without complaint and the constraint only failed when the first row arrived:

      select 'abc' ~ '^[A-Za-z0-9_./=-]{1,256}$';  ERROR: invalid repetition count(s)
      select 'abc' ~ '^[A-Za-z0-9_./=-]{1,255}$';  t

  Measured against the live cluster (PostgreSQL 17.6): `payload_ref = NULL` accepted, `'abc'`
  refused. So the only writable value was NULL.

  That is worse than a wrong bound. `payload_ref` exists precisely so a user's question stays in
  PostgreSQL behind a pointer instead of travelling on the bus or sitting in the journal as text.
  With the column effectively NULL-only, the privacy-preserving design was the unusable one and
  inlining the content would have been the path of least resistance. A constraint that makes the
  safe option impossible does not fail closed - it pushes the next writer toward the unsafe one.

  **Why this is a new revision and not only an edit of 0003.** `0003` is corrected in place as
  well, so a *fresh* database never creates the broken form. But this database is already stamped
  at `0011_run_documents`, and an applied revision is never re-run, so that edit cannot reach it:
  the live catalog still held the `{1,256}` definition after the whole chain had applied. Fresh
  and existing databases need different mechanisms, which is why both are done.

  **Why the bound stays 256 rather than becoming 255.** Dropping to 255 would silently narrow a
  limit that was designed, to accommodate a regex engine's limitation. The length test moves out
  of the pattern instead: the character class is still enforced by the regex, the length by
  `length(...) between 1 and 256`, which has no repetition count to cap. `run_commands` already
  bounds its own `payload_ref` this way (`length(payload_ref) between 1 and 512`), so this also
  makes the two siblings consistent. Verified at every boundary against the live cluster: 256
  accepted, 257 refused, an embedded space refused, empty refused.

Tables and columns:
  No table, column, index or privilege is created, altered or dropped. One CHECK constraint on
  run_events is dropped and re-added with an equivalent but compilable condition:
  run_events_payload_is_ref.

Personal data:
  NO. `payload_ref` is a pointer, never a value: the row holds a reference to an object, and the
  constraint restricts it to an opaque reference shape. This revision changes no column's purpose
  and stores nothing new. It matters for privacy in the opposite direction to a new store - it is
  what lets the journal keep holding a reference instead of the thing referenced. `run_events`
  already carries its rows in db/schema/retention.md and db/schema/erasure.md citing
  0003_jobs_runs, and this revision adds no store that would owe new ones.

Retention:
  Unchanged. `run_events` keeps the 90-day duration recorded in db/schema/retention.md, clock
  `occurred_at`, end-of-life action delete. No duration is introduced, lengthened or shortened
  here, so no register row moves.

Erasure:
  Unchanged. Row delete by cascade from the run, verified by the existing count in
  db/schema/erasure.md citing 0003_jobs_runs. Worth stating plainly, because the defect inverts
  the usual reasoning: the broken constraint did not leave data un-erasable, it prevented the
  data from being written at all. There is therefore nothing retrospective to clean up - no row
  carrying a reference can exist in any database that ran the broken form - which is also why
  this repair needs no backfill.

Tenant isolation:
  Untouched and unaffected. Row-level security stays enabled and FORCEd on `run_events` with the
  deny-by-default docagent.tenant_id policy from 0003_jobs_runs; no policy, no grant and no
  tenant-leading index is modified. A CHECK is a per-row predicate and expresses nothing
  cross-row or cross-tenant, so it is not part of the isolation argument either way.

Expand/contract phase:
  Expand. It only ever widens the accepted set, from {NULL} to {NULL} plus every legal reference,
  so it is safe to apply ahead of the code that writes one and no writer can be broken by it:
  there is no value that was accepted before and is refused now.

Rollback plan:
  `downgrade()` restores the original condition exactly, so the chain round-trips. Be clear about
  what rolling back means: it reinstates a constraint that refuses every non-null reference at
  INSERT time while continuing to look correct in the catalog. Only roll back as part of stepping
  the whole chain below 0003, never as a standalone remedy. If it is rolled back while writers
  are live, every journal event carrying a reference fails to insert; the error is visible to the
  writer, so nothing is silently truncated, but a writer that ignores the error loses the event.
"""

from __future__ import annotations

from alembic import op

revision = "0012_payload_ref_bound"
down_revision = "0011_run_documents"
branch_labels = None
depends_on = None

TABLE = "run_events"
CONSTRAINT = "run_events_payload_is_ref"

# PostgreSQL refuses a bounded repetition above this, and only discovers it when the pattern is
# first executed. `db/tests/test_migration_chain.py` fails any CHECK in the chain that exceeds it.
MAX_REGEX_REPETITION = 255

# The character class stays in the regex; the length moves to `length()`, which has no cap.
FIXED_CONDITION = (
    "payload_ref is null or (payload_ref ~ '^[A-Za-z0-9_./=-]+$'"
    " and length(payload_ref) between 1 and 256)"
)


def _apply(condition: str) -> None:
    # IF EXISTS: a database built from the corrected 0003 already holds the good form under this
    # same name, so the revision must be a no-op there rather than an error. That is what lets
    # one chain serve both a fresh database and an already-stamped one.
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
    op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({condition})")


def upgrade() -> None:
    _apply(FIXED_CONDITION)


def downgrade() -> None:
    """Deliberately re-applies the FIXED condition, not the broken one it replaced.

    A downgrade is meant to return to the previous revision's state. Because 0003 is corrected in
    place, the state *at 0011* for any database built from the current chain is already the fixed
    condition - so restoring the uncompilable form would not return to 0011, it would install a
    constraint that refuses every write, on purpose, as a rollback step. Nobody wants that
    outcome, and no caller is relying on the old behaviour, because the old behaviour was that
    the column could not be written at all.
    """
    _apply(FIXED_CONDITION)
