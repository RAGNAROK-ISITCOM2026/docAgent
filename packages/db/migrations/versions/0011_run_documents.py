"""run_documents: every document a run touches, so the authorisation join can deny on all of them.

Purpose:
  Close an **active over-grant**, not a durability gap. `queues/agent.runs.json` permits
  `document_ids` up to 100, but `jobs` carries a single `document_id` column, so the
  `runs -> jobs -> documents` authorisation join can only ever see one document per run. A
  caller who may read document 1 but not document 2 of a two-document run is therefore
  *authorised*, because document 2 is not in the set there is anything to deny on.

  The reason this is urgent rather than untidy is a property that inverts the usual assumption:
  **a partial join fails OPEN, not closed.** The decision function iterates the documents it is
  handed, so an empty set denies - safe - but a *partial* set authorises against the subset. A
  join that returns some of the truth is more dangerous than one that returns none of it,
  because the first silently widens access and the second visibly refuses. Nothing about the
  shape of the old schema made that visible; this table is what makes the set complete.

  Scope, corrected after this table was written: the over-grant above is **already closed**, and
  not by a guard on the join. `create_job` refuses a job naming more than one document
  (`validation_failed`, `document_set_not_recordable`), so every persisted run names at most one
  and the set the join returns is complete **by construction** rather than checked. That is the
  stronger fix - the bad state is unrepresentable instead of detectable - and it replaced an
  earlier plan to compare the join's size against a declared `document_count`, which turned out
  not to be persisted anywhere and would have had to be invented.

  So this revision is what makes multi-document runs **work**, not what makes them **safe**: it
  turns them from refused into possible. The safety property has to move with it - whoever lifts
  the `create_job` restriction must populate this table in the same change, because the moment a
  run may name two documents, an incomplete set here fails open again. The paragraph above is the
  reason why, and it is the reason this table is not optional once that restriction is lifted.

Tables and columns:
  run_documents(tenant_id, run_id, document_id, PK (tenant_id, run_id, document_id), added_at)
  Composite foreign keys to runs(tenant_id, run_id) and documents(tenant_id, document_id),
  both ON DELETE CASCADE.

Personal data:
  NO in itself. A row is a pair of opaque resource ids and a timestamp. There is no content
  column, no column naming an uploaded file, no question, no principal and no free text at all -
  only `tenant_id`, `run_id`, `document_id` and `added_at`. It is treated the same way
  `run_events` is in db/schema/retention.md ("references only, never content"), and for the same
  reason.
  It is nonetheless **load-bearing for erasure** in a way `run_claims` is not: it is the only
  relation that can answer "which runs touched this document?", so an erasure sweep reads it to
  find the runs whose claims, journal entries and exported artefacts must also go. A reference
  table that cannot be searched from the document side is a reference table an erasure silently
  skips, which is why `run_documents_document_idx` exists alongside the primary key rather than
  the primary key being considered sufficient.

  **This list deliberately no longer says "checkpoints", and the omission is the point.** It did,
  and that named a sweep step with nothing to sweep: no migration in this chain creates a
  checkpoint relation, nothing in `worker-agent` writes one, and the erasure proof written for it
  counted `run_checkpoint_refs`, a table that has never existed. The `langgraph.checkpoints`
  policy id was removed outright from `db/schema/retention.md`, `db/schema/erasure.md` and
  `app/privacy/{retention,stores,checklists}.py` on 2026-12-03 for that reason. It is corrected
  here because a migration docstring is the one site a reader implementing the sweep would trust
  and the one nobody greps: left as it was, it would have told that reader the step already had a
  target. **If a resume cursor is ever built it must hold references, never content, and arrive
  with its retention row, a runnable erasure proof and a DPIA screening update in the same
  change** - at which point this clause is the one to extend.

Retention:
  With its parents, by cascade from either side; the effective duration is the shorter of the
  two, which is the run's 12 months (`jobs`/`runs` in db/schema/retention.md), not the
  document's 36. Clock starts at the run's `finished_at`; end-of-life action delete. Nothing
  here outlives either parent, and there is no path by which this row survives alone. The row
  is in db/schema/retention.md citing 0011_run_documents.

Erasure:
  Row delete by cascade from the document AND from the run - either parent removes it, so no
  ordering between the two erasure steps can leave an orphan. Searched from the document side
  first, because the rows found are what tell the erasure which runs to clean. Nothing needs
  anonymising in place: the row has no reason to outlive either parent and holds no value worth
  preserving once they are gone. Verification: the count of run_documents rows for the erased
  document must be 0, and the count whose run no longer exists must be 0 (a cascade that left
  one would mean a foreign key was dropped). The row is in db/schema/erasure.md citing
  0011_run_documents.

Tenant isolation:
  tenant_id is NOT NULL and leads the primary key and both indexes, so neither offers a
  cross-tenant scan path. Both foreign keys are composite and tenant-leading, so a row naming
  **another tenant's document** violates a constraint rather than being caught at runtime -
  which matters more here than almost anywhere else in the schema, because this table defines
  the set a read is authorised against. Adding a foreign document to a run would be a direct
  cross-tenant disclosure, and the database refuses it. Row-level security is enabled and
  FORCEd with the deny-by-default docagent.tenant_id policy. The application predicate stays
  primary: the ACL and role dimensions live in document_acl and the role matrix, which RLS
  cannot express.

Expand/contract phase:
  expand - new table only. The single-document path keeps working unchanged, so this can be
  applied ahead of the code that populates it.

Rollback plan:
  Reversible, and the consequence is a security regression rather than an outage: dropping
  run_documents returns the authorisation join to one document per run, which re-opens the
  over-grant described above. Do NOT roll this back while multi-document runs are enabled.
  If it must be dropped, first confirm the API's document-count guard is still in place - that
  guard turns the over-grant into a refusal, so with it the system fails closed and merely
  rejects multi-document runs instead of mis-authorising them. Erasure is also affected: the
  "which runs touched this document?" query has no other source, so an erasure performed while
  the table is absent cannot find the runs to clean and must be re-run afterwards. Record the
  window if that happens; an erasure that could not enumerate its targets is not a completed
  erasure.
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

revision = "0011_run_documents"
down_revision = "0010_run_claims"
branch_labels = None
depends_on = None

# `queues/agent.runs.json` caps `document_ids` at 100. A row count cannot be expressed as a
# CHECK, so the cap is enforced in the API plane; it is named here so the two stay in step and
# so a reviewer reading the schema knows the bound exists somewhere.
MAX_DOCUMENTS_PER_RUN = 100


def upgrade() -> None:
    op.create_table(
        "run_documents",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column(
            "added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        # The natural key. There is no surrogate id: the triple IS the fact, and a surrogate
        # would permit the same (run, document) pair twice, which would make the join's count
        # disagree with the set it authorises against.
        sa.PrimaryKeyConstraint(
            "tenant_id", "run_id", "document_id", name="run_documents_pk"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="run_documents_run_fk",
            ondelete="CASCADE",
        ),
        # Tenant-leading and composite: a row naming another tenant's document violates this
        # constraint. Since this table defines the set a read is authorised against, that would
        # be a direct cross-tenant disclosure, so the database refuses it outright.
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="run_documents_document_fk",
            ondelete="CASCADE",
        ),
    )
    # ADR 0019: these columns hold opaque prefixed ids, so their shape is a CHECK
    # rather than a uuid type. See db/migrations/idshape.py.
    enforce_ids("run_documents", "run_id", "document_id")

    # Access path: the ERASURE sweep - "which runs touched this document?". The primary key
    # leads with run_id, so it cannot serve this question; without this index the sweep is a
    # scan, and a reference table that is expensive to search from the document side is one an
    # erasure quietly skips.
    op.create_index(
        "run_documents_document_idx", "run_documents", ["tenant_id", "document_id"]
    )

    enable_tenant_rls("run_documents")
    # The API plane owns the authorised set. The worker reads it and may not write it: a worker
    # that could add a document to a run's set could grant itself access to a document the
    # caller was never authorised for, which is the over-grant this table exists to close.
    grant("run_documents", ROLE_API, "SELECT, INSERT, DELETE")
    grant("run_documents", ROLE_WORKER, "SELECT")
    grant("run_documents", ROLE_AUDITOR, "SELECT")

    op.execute(
        "COMMENT ON TABLE run_documents IS "
        "'Every document a run touches. The authorisation join MUST deny on all of them: a "
        "partial set fails OPEN, because the decision iterates the documents it is given and "
        "authorises against the subset. Also the only source for \"which runs touched this "
        "document?\", which an erasure sweep needs.'"
    )


def downgrade() -> None:
    drop_tenant_rls("run_documents")
    op.drop_index("run_documents_document_idx", table_name="run_documents")
    op.drop_table("run_documents")
