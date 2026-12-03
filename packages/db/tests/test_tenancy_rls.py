"""`tenancy_rls.py` is the DATABASE half of tenant isolation, and it had no tests at all.

The application predicate (`db/queries/acl.md`) is the primary control; row-level security is the
backstop for a forgotten `WHERE tenant_id = :tenant_id`. A backstop nobody verified is not a
backstop, so each test below pins one property the isolation model claims in prose.
"""

from __future__ import annotations

import pytest


def test_rls_is_both_enabled_and_forced(rls) -> None:  # type: ignore[no-untyped-def]
    """FORCE is what subjects the table OWNER to the policy; ENABLE alone exempts it."""
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    assert op.matching("alter table documents", "enable row level security")
    assert op.matching("alter table documents", "force row level security")


def test_the_policy_is_named_per_table(rls) -> None:  # type: ignore[no-untyped-def]
    """One policy per table, so dropping one table's policy cannot disarm another's."""
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    assert op.matching("create policy documents_tenant_isolation on documents")


def test_the_policy_guards_both_read_and_write(rls) -> None:  # type: ignore[no-untyped-def]
    """USING filters reads; WITH CHECK stops an INSERT or UPDATE writing another tenant's row.

    With USING alone, a caller could not *read* across tenants but could still *write* across
    them, which is the worse half of the failure.
    """
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    policy = op.matching("create policy documents_tenant_isolation")[0]
    assert "using (" in policy.lower()
    assert "with check (" in policy.lower()


def test_the_predicate_reads_the_per_transaction_guc(rls) -> None:  # type: ignore[no-untyped-def]
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    policy = op.matching("create policy documents_tenant_isolation")[0]
    assert "current_setting('docagent.tenant_id', true)" in policy


def test_an_empty_or_absent_tenant_setting_denies_rather_than_raising(rls) -> None:  # type: ignore[no-untyped-def]
    """NULLIF guards the empty string: it would raise on the uuid cast instead of denying.

    Fail closed. With the setting absent the predicate is NULL, the row is denied, and the query
    returns nothing - which is why a platform-wide job iterates tenant by tenant.
    """
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    policy = op.matching("create policy documents_tenant_isolation")[0]
    assert "nullif(current_setting('docagent.tenant_id', true), '')" in policy
    # `true` is the missing_ok argument: without it an unset GUC raises instead of denying.
    assert "current_setting('docagent.tenant_id')" not in policy.replace(
        "current_setting('docagent.tenant_id', true)", ""
    )


def test_the_predicate_compares_the_tenant_column_on_both_sides(rls) -> None:  # type: ignore[no-untyped-def]
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("documents")
    policy = op.matching("create policy documents_tenant_isolation")[0]
    assert policy.lower().count("tenant_id =") >= 2


def test_a_non_default_tenant_column_is_honoured(rls) -> None:  # type: ignore[no-untyped-def]
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls("odd_table", tenant_column="owner_tenant_id")
    policy = op.matching("create policy odd_table_tenant_isolation")[0]
    assert "owner_tenant_id =" in policy
    assert "(tenant_id =" not in policy


def test_drop_tenant_rls_is_the_exact_inverse(rls) -> None:  # type: ignore[no-untyped-def]
    """A downgrade must leave no armed policy and no FORCE behind, or a rollback half-applies."""
    tenancy_rls, op = rls
    tenancy_rls.drop_tenant_rls("documents")
    assert op.matching("drop policy if exists documents_tenant_isolation on documents")
    assert op.matching("alter table documents", "no force row level security")
    assert op.matching("alter table documents", "disable row level security")


def test_drop_is_idempotent_on_the_policy(rls) -> None:  # type: ignore[no-untyped-def]
    """`IF EXISTS` so re-running a downgrade is not an error."""
    tenancy_rls, op = rls
    tenancy_rls.drop_tenant_rls("documents")
    assert op.matching("drop policy if exists")


# --------------------------------------------------- append-only AND erasable (art. 17)
#
# REPLACED TEST, STATED EXPLICITLY. `test_append_only_refuses_update_and_delete_for_every_role`
# asserted `REVOKE UPDATE, DELETE, TRUNCATE … FROM <role>` for all three roles, and it passed. It
# was **pinning the defect**: an unconditional refusal of DELETE, combined with
# `documents -> jobs -> runs -> run_events ON DELETE CASCADE`, meant no document that had ever
# been processed could be erased by anyone, the table owner included. Measured before the fix:
#
#     DELETE FROM documents WHERE … -> ERROR: run_events is append-only: DELETE is refused
#
# The replacement is stronger rather than weaker: UPDATE is still refused with no hatch at all,
# DELETE is still refused for an ordinary connection, and the two lawful exits are now asserted
# to exist instead of being asserted away.


def test_append_only_still_refuses_update_with_no_hatch_at_all(rls) -> None:  # type: ignore[no-untyped-def]
    """A journal that can be rewritten is not evidence, and nothing legitimate rewrites one.

    Progress is corrected by appending a new event. This half must stay absolute: the GUCs below
    open DELETE only, and no setting anywhere permits an UPDATE.
    """
    tenancy_rls, op = rls
    tenancy_rls.append_only("run_events", "event_id")
    body = "\n".join(op.normalised()).lower()
    assert "if tg_op <> 'delete' then" in body
    assert "is append-only: % is refused" in body
    for role in tenancy_rls.ALL_ROLES:
        assert op.matching(f"revoke update, truncate on run_events from {role}"), role
    assert not op.matching("grant update on run_events")
    assert not op.matching("grant truncate on run_events")


def test_append_only_permits_delete_under_a_subject_erasure_at_any_age(rls) -> None:  # type: ignore[no-untyped-def]
    """Art. 17 outranks the retention ceiling, so the erasure hatch carries no age test.

    This is the defect's actual fix. An erasure must remove a journal row that is only days old,
    so gating the erasure hatch on an expiry - the way the purge hatch is gated - would reproduce
    the original failure in a subtler form.
    """
    tenancy_rls, op = rls
    tenancy_rls.append_only("run_events", "event_id")
    body = "\n".join(op.normalised()).lower()
    assert "current_setting('docagent.subject_erasure', true)" in body
    branch = body.split("docagent.subject_erasure", 1)[1].split("end if;", 1)[0]
    assert "return old" in branch, "the erasure hatch does not actually permit the delete"
    assert "now()" not in branch, "the erasure hatch must not be bounded by age"


def test_append_only_requires_a_lawful_basis_for_an_ordinary_delete(rls) -> None:  # type: ignore[no-untyped-def]
    """Neither GUC set means refused: the hatch is narrow, not a default.

    Both are read with `current_setting(…, true)` so an unset GUC is NULL rather than an error,
    and `coalesce(…, 'off')` makes absence mean refusal. Callers set them transaction-local,
    because a hatch left ambient on a pooled connection would let the next borrower of that
    connection delete history.
    """
    tenancy_rls, op = rls
    tenancy_rls.append_only("run_events", "event_id")
    body = "\n".join(op.normalised()).lower()
    assert "coalesce(current_setting('docagent.retention_purge', true), 'off') <> 'on'" in body
    assert "removable only by the retention purge or a subject erasure" in body


def test_only_the_purge_role_may_delete_from_a_journal(rls) -> None:  # type: ignore[no-untyped-def]
    """The second lock, granted to the unit that actually issues the DELETE.

    This test previously asserted the grant went to `ROLE_WORKER`, which was the defect rather
    than the contract: the retention purge and the art. 17 erasure both run in the **api** unit,
    so the worker held a privilege it could not use while the only role that needed it had been
    revoked. The grant now follows `ROLE_PURGE_AND_ERASURE`.

    A cascade from `documents` is unaffected either way - PostgreSQL performs a foreign-key
    action as the referencing table's owner, not as the deleting role - which is precisely why
    getting this backwards stayed invisible to the cascade proof: only a *direct* journal DELETE,
    which is what a purge issues, ever exercises it.

    `ROLE_AUDITOR` never receives it: an auditor reads history and may not remove it.
    """
    tenancy_rls, op = rls
    tenancy_rls.append_only("run_events", "event_id")
    purge_role = tenancy_rls.ROLE_PURGE_AND_ERASURE
    assert purge_role == tenancy_rls.ROLE_API, "the purge and the erasure run in the api unit"
    assert op.matching(f"grant delete on run_events to {purge_role}")
    for role in (tenancy_rls.ROLE_WORKER, tenancy_rls.ROLE_AUDITOR):
        assert op.matching(f"revoke delete on run_events from {role}"), role
        assert not op.matching(f"grant delete on run_events to {role}"), role


def test_the_purge_hatch_is_bounded_by_expiry_only_when_a_column_exists(rls) -> None:  # type: ignore[no-untyped-def]
    """`agui_event_journal` has `expires_at`; `run_events` has none and is given no literal.

    Hard-coding `run_events`' 90 days into a trigger would create a second source of truth that
    would drift from `db/schema/retention.md` with nothing to notice. So the age bound is opt-in,
    and its absence is a deliberate asymmetry rather than an oversight.
    """
    tenancy_rls, op = rls
    tenancy_rls.append_only("agui_event_journal", "sequence", expiry_column="expires_at")
    bounded = "\n".join(op.normalised()).lower()
    assert "old.expires_at > now()" in bounded
    assert "still inside its retention window" in bounded

    op.statements.clear()
    tenancy_rls.append_only("run_events", "event_id")
    unbounded = "\n".join(op.normalised()).lower()
    assert "> now()" not in unbounded, "run_events must not carry a hard-coded retention window"


def test_append_only_also_blocks_the_owner_with_a_trigger(rls) -> None:  # type: ignore[no-untyped-def]
    """REVOKE does not bind the table owner; the BEFORE trigger does."""
    tenancy_rls, op = rls
    tenancy_rls.append_only("audit_log", "audit_id")
    assert op.matching("create trigger audit_log_no_mutation")
    assert op.matching("before update or delete on audit_log")
    assert op.matching("create or replace function audit_log_append_only()")
    assert op.matching("raise exception")


def test_the_append_only_trigger_fires_per_row(rls) -> None:  # type: ignore[no-untyped-def]
    """A statement-level trigger would miss a zero-row statement's intent and complicate TG_OP."""
    tenancy_rls, op = rls
    tenancy_rls.append_only("audit_log", "audit_id")
    assert op.matching("for each row execute function audit_log_append_only()")


def test_drop_append_only_removes_both_the_trigger_and_the_function(rls) -> None:  # type: ignore[no-untyped-def]
    tenancy_rls, op = rls
    tenancy_rls.drop_append_only("audit_log")
    assert op.matching("drop trigger if exists audit_log_no_mutation on audit_log")
    assert op.matching("drop function if exists audit_log_append_only()")


def test_grant_never_hands_out_all_privileges(rls) -> None:  # type: ignore[no-untyped-def]
    """Least privilege is stated per table; `GRANT ALL` is the thing this helper exists to avoid."""
    tenancy_rls, op = rls
    tenancy_rls.grant("documents", tenancy_rls.ROLE_API, "SELECT, INSERT, UPDATE")
    statement = op.normalised()[0]
    assert "grant all" not in statement.lower()
    assert "to docagent_api" in statement.lower()


def test_the_app_roles_are_created_without_login_and_without_a_password(rls) -> None:  # type: ignore[no-untyped-def]
    """No password, no secret, ever in DDL - the DDL is committed to the repository."""
    tenancy_rls, op = rls
    tenancy_rls.create_app_roles()
    sql = op.sql.lower()
    assert "nologin" in sql
    assert "password" not in sql
    assert "encrypted" not in sql
    for role in tenancy_rls.ALL_ROLES:
        assert f"create role {role} nologin noinherit" in sql


def test_role_creation_is_idempotent(rls) -> None:  # type: ignore[no-untyped-def]
    """Re-running a migration on a cluster that already has the roles must not fail."""
    tenancy_rls, op = rls
    tenancy_rls.create_app_roles()
    assert op.matching("if not exists (select 1 from pg_roles where rolname =")


def test_the_three_roles_are_distinct_and_noinherit(rls) -> None:  # type: ignore[no-untyped-def]
    """NOINHERIT so a role's privileges have to be assumed deliberately, not acquired silently."""
    tenancy_rls, _ = rls
    assert len(set(tenancy_rls.ALL_ROLES)) == 3
    assert tenancy_rls.ROLE_API != tenancy_rls.ROLE_WORKER != tenancy_rls.ROLE_AUDITOR


def test_no_helper_emits_a_credential_or_a_connection_string(rls) -> None:  # type: ignore[no-untyped-def]
    """The generated DDL is reviewed and committed: it must never carry a secret."""
    tenancy_rls, op = rls
    tenancy_rls.create_app_roles()
    tenancy_rls.enable_tenant_rls("documents")
    tenancy_rls.append_only("audit_log", "audit_id")
    tenancy_rls.grant("documents", tenancy_rls.ROLE_API, "SELECT")
    sql = op.sql.lower()
    for forbidden in ("postgres://", "postgresql://", "password", "secret", "api_key", "token"):
        assert forbidden not in sql, forbidden


@pytest.mark.parametrize("table", ["documents", "jobs", "audit_log", "agui_event_journal"])
def test_the_policy_name_is_derived_from_the_table_so_two_tables_never_collide(rls, table) -> None:  # type: ignore[no-untyped-def]
    tenancy_rls, op = rls
    tenancy_rls.enable_tenant_rls(table)
    assert op.matching(f"create policy {table}_tenant_isolation on {table}")
