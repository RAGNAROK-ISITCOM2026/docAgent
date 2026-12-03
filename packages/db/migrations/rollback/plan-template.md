# Rollback plan — `<NNNN_slug>`

> One filled copy per migration, in the pull request. A migration without a filled plan is not
> reviewable, and "we can downgrade" is not a plan if the downgrade drops data.

## 1. What this migration changed

- Tables created / altered / dropped:
- Columns added / altered:
- Constraints, indexes, policies, triggers, grants:
- Expand/contract phase: `expand` | `backfill` | `contract`

## 2. Is it reversible?

- [ ] **Yes, fully** — `downgrade()` restores the previous state with no data loss. State why.
- [ ] **Yes, with loss** — name exactly what is lost and who accepted the loss.
- [ ] **No** — the authoritative recovery path is below. This is the normal answer for anything
      that drops a column, a table, or evidence.

## 3. The authoritative recovery path

Pick one and fill it in. Not "run downgrade" unless box 1 above is ticked.

- **Compensating forward migration** — `NNNN_revert_<slug>`, already written and reviewed?
- **Restore from backup plus erasure replay** — which snapshot, how old, who runs
  `scripts/restore-drill.sh`, and the replay of `db/schema/erasure.md` over the restored copy.
- **Documented acceptance that the change is irreversible** — who accepted it, when, and what
  the residual risk is.

## 4. Pre-flight

- [ ] Applied against a **restored copy of production-shaped data**, not an empty database.
- [ ] Duration measured: ______ s. Rows touched: ______. Lock wait observed: ______ ms.
- [ ] `lock_timeout` and `statement_timeout` set (`db/migrations/env.py` defaults 5 s / 15 min).
- [ ] Backfills are batched and resumable, with a batch size and a cursor.
- [ ] `scripts/migrate-check.sh --json` passes, including the privacy gate.
- [ ] Inter-tenant leak suite extended for any new read path, and failing before the change.

## 5. Operational steps

| Step | Command / action | Who | Expected |
| --- | --- | --- | --- |
| 1 | announce the window, confirm queue depth and in-flight runs | operator | |
| 2 | stop or drain the affected unit, if the plan requires it | operator | |
| 3 | apply | pipeline | |
| 4 | verify (named queries, not "looks fine") | operator | |
| 5 | re-enable | operator | |

## 6. Verification after rollback

Name the queries that prove the system is back in a known state — counts and booleans only,
never content. Include at least one inter-tenant probe and one retention/erasure check.

## 7. Blast radius and decision

- Which units are affected while the plan runs:
- What a user sees during the window:
- Who decides to execute this plan, and who is informed:
