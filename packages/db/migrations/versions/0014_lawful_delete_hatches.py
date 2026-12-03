"""Make the append-only journals erasable, so art. 17 becomes possible at all.

Purpose:
  The right to erasure was **structurally impossible** in this schema, and this revision is what
  makes it possible. Reproduced against the live cluster before fixing, in a rolled-back
  transaction: insert a tenant, a user, a document, a job, a run and one run_event - a document
  that has been processed, which is every document that has ever been used - then erase it:

      DELETE FROM documents WHERE tenant_id = … AND document_id = 'doc-probe17';
      ERROR:  run_events is append-only: DELETE is refused

  `documents -> jobs -> runs -> run_events` is ON DELETE CASCADE throughout, so the cascade
  reaches `run_events`, and `run_events_append_only()` was a single unconditional `RAISE
  EXCEPTION` with no branch and no hatch. A BEFORE trigger binds **every role, including the
  table owner and a superuser**. So no document that had ever been processed could be erased by
  anyone, by any means, with any privilege.

  This is the answer to a question the project has carried for its whole life - *why has nothing
  ever been erased?* Not because the store adapters were missing. Because the schema forbade it.

  **The design was already right; the DDL never matched it.** `0007_agui_event_journal`'s own
  docstring says "the table is append-only, so erasure runs with docagent.retention_purge set,
  the same lawful exit audit_log uses", and `0003_jobs_runs` says "the retention purge and an
  erasure request are the lawful exits". Both describe a hatch that was never implemented.
  `db/schema/erasure.md` repeated the claim, because this author wrote it from the docstring
  rather than from the trigger body. Nothing caught it because nothing had ever executed a
  delete - which is also why `audit_log` is correct: `0006` hand-wrote its trigger with three
  guards instead of using the shared helper, and the helper was the broken one.

  **Two hatches, because they are two different obligations.** `tenancy_rls.append_only()` now
  emits both, and this revision re-applies the identical body:

  - `docagent.subject_erasure` permits a DELETE **at any age**. Art. 17 outranks a retention
    ceiling: a document erased today must take its journal with it even though those rows are
    days old. Bounding this hatch by age would reproduce the defect in a subtler form.
  - `docagent.retention_purge` permits a DELETE of a row that has reached end of life, and where
    the table has an in-row expiry that bound is enforced too, so a defect in the purge cannot
    wipe a live journal.

  Both are read with `current_setting(…, true)`, so an unset GUC is NULL rather than an error, and
  `coalesce(…, 'off')` makes absence mean refusal. **Callers must set them transaction-local**
  (`set_config(…, true)`): a hatch left ambient on a pooled connection would let the next borrower
  of that connection delete event history. UPDATE keeps no hatch at all - a journal that can be
  rewritten is not evidence, and progress is corrected by appending an event, never by editing one.

  **`erasure_register`: decided, not copied.** Its trigger refused DELETE unconditionally, which
  contradicted both registers - `db/schema/retention.md` and `db/schema/erasure.md` each say the
  entry is "deleted 36 months after `verified_at`" - so that retention row was unenforceable and
  the table would grow without bound. The decision taken here:

  - **A data subject can never erase it.** The `subject_erasure` hatch is deliberately NOT
    honoured. The register is the proof that the subject's own erasure was carried out, retained
    under the legal-obligation basis (accountability, art. 5(2) and art. 24). Erasing the evidence
    of an erasure on request would destroy the only thing that can answer "was it done?".
  - **The retention purge can, but only past the 36-month floor**, and only for a row that was
    actually verified: an unverified entry is an open obligation and must not age out of
    existence. This is the one place a duration is duplicated into DDL rather than left to the
    purge job, and that is deliberate - it is a legal *floor*, not a ceiling, and a floor is worth
    enforcing where the job cannot bypass it. `RETENTION_DAYS` below is pinned to the register by
    a test.

  That asymmetry is the point. `run_events` gets no floor and a subject hatch, because its 90 days
  is a minimisation ceiling. `erasure_register` gets a 36-month floor and no subject hatch,
  because its duration is an obligation to retain. Same mechanism, opposite defaults, each argued
  from what the data is for rather than from what the neighbouring trigger happened to say.

Tables and columns:
  None. No table, column, index or constraint is created, altered or dropped. Three trigger
  function bodies are replaced in place with CREATE OR REPLACE - run_events_append_only(),
  agui_event_journal_append_only(), erasure_register_no_delete() - and the DELETE grant on those
  three tables is narrowed to the role that runs the purge and the erasure. No trigger is dropped
  or recreated: each keeps pointing at the same function name.

Personal data:
  NO new personal data, and no column changes. The revision's subject matter is personal data in
  rows it does not own: it is what allows `run_events` and `agui_event_journal` rows - which carry
  identifiers and codes derived from a document's processing - to be deleted when that document is
  erased. No store is added, so no retention or erasure row is owed. Three existing rows in
  db/schema/erasure.md are corrected rather than added: the `run_events`, `agui_event_journal` and
  `erasure_register` rows each claimed a lawful exit that did not exist.

Retention:
  No duration is introduced, lengthened or shortened. `run_events` keeps 90 days from
  `occurred_at`, `agui_event_journal` keeps 7 days enforced in-row by `expires_at`, and
  `erasure_register` keeps 36 months from `verified_at` - exactly as db/schema/retention.md
  records them. What changes is that two of those three become **enforceable at all**: before this
  revision the purge could not delete a journal row either, so every stated duration on an
  append-only table was aspirational. The 36-month floor for `erasure_register` is now also
  enforced in the trigger, which narrows what the purge may do rather than changing the duration.

Erasure:
  This revision IS the erasure fix. Before it, `DELETE FROM documents` raised and a subject's
  request could not be completed by any means; after it the same delete succeeds when the erasure
  path sets `docagent.subject_erasure`, and the cascade removes the dependent journal rows.
  Verification is unchanged and already recorded in db/schema/erasure.md citing 0003_jobs_runs and
  0007_agui_event_journal: the count of run_events reachable from the erased document must be 0,
  and the count of agui_event_journal rows for its runs must be 0. Neither query could ever have
  returned 0 before, because the delete it verifies could not run. **The erasure path must set the
  GUC**: an adapter that does not is still refused, and that refusal is correct - it fails closed
  rather than silently skipping the journal and reporting success.

Tenant isolation:
  Unchanged, and deliberately not weakened. Row-level security stays enabled and FORCEd on all
  three tables with the deny-by-default docagent.tenant_id policy; no policy is altered. The GUCs
  added here authorise a *kind of statement*, never a tenant: a delete must still satisfy the
  tenant policy, so setting `docagent.subject_erasure` does not let one tenant reach another
  tenant's journal. The DELETE grant is narrowed rather than widened for two of the three roles,
  and `ROLE_API` - the role that deletes a document - still cannot delete event history directly.

Expand/contract phase:
  Expand. It only widens what is permitted, from "no delete by anyone" to "delete under a stated
  lawful basis", so nothing that worked before stops working and no writer can be broken by it.
  Safe to apply ahead of the erasure and purge adapters: until they set the GUCs they are refused,
  which is exactly the pre-existing behaviour.

Rollback plan:
  `downgrade()` restores the unconditional refusals as 0003, 0004 and 0007 created them, so the
  chain round-trips. **Be explicit about what rolling back means: it makes the right to erasure
  impossible again.** Any open subject request touching a processed document becomes
  unfulfillable, and under this project's own rule such a request stays open with access blocked
  rather than being reported complete. Do not roll this back to resolve an unrelated incident. If
  it must be rolled back, record the window and re-run every erasure request open during it,
  because those requests did not fail loudly - they could not even be attempted.
"""

from __future__ import annotations

from alembic import op
from tenancy_rls import (
    ALL_ROLES,
    GUC_RETENTION_PURGE,
    ROLE_WORKER,
    refresh_append_only_guard,
)

revision = "0014_lawful_delete_hatches"
down_revision = "0013_app_role_login"
branch_labels = None
depends_on = None

# Mirrors the `erasure_register` row in db/schema/retention.md ("36 months - must outlive the
# backup rotation it is replayed against"). Duplicated into DDL on purpose: this is a retention
# FLOOR under the legal-obligation basis, and a floor is worth enforcing where the purge job
# cannot bypass it. Pinned to the register by a test so the two cannot drift silently.
RETENTION_DAYS = 1095

# `(table, expiry_column)`. `agui_event_journal` has an in-row expiry, so its purge hatch is
# additionally bounded by it. `run_events` has none and is given no hard-coded duration, because
# its 90 days is a ceiling owned by db/schema/retention.md, not a floor to enforce here.
JOURNALS: tuple[tuple[str, str | None], ...] = (
    ("run_events", None),
    ("agui_event_journal", "expires_at"),
)


def _unconditional_refusal(table: str) -> None:
    """The original body: one raise, no branch. Restored only by `downgrade()`."""
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {table}_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '{table} is append-only: % is refused', TG_OP
            USING ERRCODE = 'restrict_violation';
        END $$;
        """
    )
    for role in ALL_ROLES:
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM {role}")


def upgrade() -> None:
    # Both journals, from the single shared definition in `tenancy_rls`, so a fresh database and
    # this repaired one get byte-identical bodies. CREATE OR REPLACE swaps the body in place and
    # the existing `*_no_mutation` triggers keep pointing at the same function names.
    for table, expiry_column in JOURNALS:
        refresh_append_only_guard(table, expiry_column=expiry_column)

    # `erasure_register`: the purge may remove a verified entry past the 36-month floor. A subject
    # erasure may not remove one at any age - that is the decision, and the reason is in the
    # docstring: this row is the proof that the subject's own erasure was performed.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION erasure_register_no_delete() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF coalesce(current_setting('{GUC_RETENTION_PURGE}', true), 'off') <> 'on' THEN
            RAISE EXCEPTION
              'erasure_register entries are evidence: removable only by the retention purge'
              USING ERRCODE = 'restrict_violation';
          END IF;
          IF OLD.verified_at IS NULL THEN
            RAISE EXCEPTION
              'erasure_register entry is unverified: an open obligation cannot be purged'
              USING ERRCODE = 'restrict_violation';
          END IF;
          IF OLD.verified_at > now() - interval '{RETENTION_DAYS} days' THEN
            RAISE EXCEPTION
              'erasure_register entry is inside its {RETENTION_DAYS}-day retention floor'
              USING ERRCODE = 'restrict_violation';
          END IF;
          RETURN OLD;
        END $$;
        """
    )
    # The purge needs the privilege to act on what the trigger now permits. Nothing else does.
    op.execute(f"GRANT DELETE ON erasure_register TO {ROLE_WORKER}")
    op.execute(
        "COMMENT ON FUNCTION erasure_register_no_delete() IS "
        "'Evidence of erasure. The retention purge may remove a VERIFIED entry past its "
        "36-month floor; a subject erasure may never remove one, because this row is the proof "
        "that the subject''s own erasure was carried out.'"
    )


def downgrade() -> None:
    # Restores the pre-0014 behaviour exactly: art. 17 becomes impossible again. Read the
    # docstring's rollback plan before doing this.
    for table, _expiry in JOURNALS:
        _unconditional_refusal(table)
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
    op.execute(f"REVOKE DELETE ON erasure_register FROM {ROLE_WORKER}")
