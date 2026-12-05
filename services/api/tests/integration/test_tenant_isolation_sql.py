"""Inter-tenant isolation, executed by PostgreSQL rather than asserted about a string.

WHAT WAS AND WAS NOT ALREADY TESTED
-----------------------------------
* `tests/security/test_inter_tenant.py` proves the APPLICATION predicate, against fakes. That is
  the primary control and it is genuinely tested.
* `db/tests/test_tenancy_rls.py` proves the SQL `tenancy_rls.py` *generates*, by substring. It
  asserts `"nullif(current_setting('docagent.tenant_id', true), '')" in policy` — on a Python
  string. No database is involved, so it cannot distinguish a policy that is correct from a
  policy that is correct and never applied.
* Nothing, anywhere, had executed a policy. This module does.

HOW A POLICY IS MADE OBSERVABLE
-------------------------------
`SET LOCAL ROLE`, to the most production-like non-bypassing role the cluster has — see
`_policy_role`. The connecting role owns the tables, and `enable_tenant_rls` FORCEs RLS so even
an owner is subject to it; but a role with `BYPASSRLS` is not, and `rolbypassrls` is checked
against the *current* role, so switching role inside the transaction is what puts the policy in
the path. Every test here therefore measures the policy as the API's grantee role experiences it.
`test_backstop_findings.py` measures the separate question of whether the DEPLOYED connection is
that role. It currently fails, and until it passes these proofs are about the policy rather than
about the running service.

Everything runs inside one transaction that is rolled back. Nothing is committed, so these tests
are safe against a shared dev database even when they fail half-way.

WHAT IS DERIVED RATHER THAN LISTED
----------------------------------
The set of RLS-protected tables comes from `pg_policy`, not from a literal in this file. A
literal list would silently stop covering table 16 the day migration 0012 adds it, and "the test
did not know about the table" is indistinguishable from "the table is protected". The test then
asserts the derived set is non-empty and that the tables the seed populates are inside it, so a
database with RLS switched off cannot pass by making the loop empty.
"""

from __future__ import annotations

from typing import Any

import pytest
from db_harness import Database, require_database, run
from db_seed import PROBE_TABLES, isolation_probe, seeded_tenants
from docagent_shared import CorrelationId, RequestContext, Role, RunId, TenantId

ROLE_API = "docagent_api"
# Preferred when the cluster has it: `docagent_api_login` (migration 0013) is `LOGIN INHERIT
# NOSUPERUSER NOBYPASSRLS` and a member of `docagent_api`, so switching to it exercises the
# policy AND the grant-through-inheritance path that production will actually use. Resolved at
# run time rather than assumed, because a database stamped below 0013 does not have it.
ROLE_API_LOGIN = "docagent_api_login"


async def _policy_role(connection: Any) -> str:
    """The most production-like non-bypassing role this cluster offers.

    W4's caveat, recorded rather than argued with: `SET ROLE` from a superuser session is a
    SOFTER boundary than a real connection, because the session can `RESET ROLE`. What it does
    give is the only thing these tests claim — that the POLICY is evaluated and denies. Whether
    the running service is subject to it is a separate question, measured in
    `test_backstop_findings.py` (W7-3), which currently fails.
    """
    found = await connection.fetchval(
        "SELECT rolname FROM pg_roles WHERE rolname = $1 AND NOT rolbypassrls AND NOT rolsuper",
        ROLE_API_LOGIN,
    )
    return str(found) if found else ROLE_API


# The tables the probe writes to, and therefore the tables about which this module can make a
# NON-VACUOUS statement. A table with no seeded row trivially returns zero and proves nothing.
# Imported from the fixture rather than restated: a restated list keeps asserting about a table
# the fixture stopped populating, and a vacuous assertion reads exactly like a passing one.
SEEDED_TABLES: tuple[str, ...] = PROBE_TABLES

# The four the brief names explicitly, kept as an assertion about the seed rather than as the
# loop's input: if a future change stops seeding one of them, this fails instead of quietly
# narrowing the proof.
MUST_BE_PROVEN: frozenset[str] = frozenset({"documents", "jobs", "runs", "run_events"})


async def _rls_tables(connection: Any) -> set[str]:
    """Every table in `public` carrying a FORCEd isolation policy. Derived, see module docstring."""
    rows = await connection.fetch(
        """
        SELECT DISTINCT c.relname
          FROM pg_policy p
          JOIN pg_class c ON c.oid = p.polrelid
         WHERE c.relnamespace = 'public'::regnamespace
           AND c.relrowsecurity
           AND c.relforcerowsecurity
        """
    )
    return {row[0] for row in rows}


async def _count(connection: Any, table: str, tenant_ids: list[str]) -> int:
    return int(
        await connection.fetchval(
            f"SELECT count(*) FROM {table} WHERE tenant_id = ANY($1::uuid[])", tenant_ids
        )
    )


def _context(tenant_id: str, user_id: str) -> RequestContext:
    """A context for a seeded tenant. Not `factories.make_context`: that one hardcodes
    `tenant-a`, which is not a UUID and so cannot address a row in this schema."""
    return RequestContext(
        tenant_id=TenantId(tenant_id),
        user_id=user_id,
        roles=frozenset({Role.EDITOR, Role.REVIEWER}),
        acl_version="0",
        corpus_id="corpus-main",
        run_id=RunId("run-probe"),
        correlation_id=CorrelationId("cid-0123456789abcdef"),
    )


def test_the_seed_is_visible_to_the_owner_so_a_zero_below_means_something(
    database: Database,
) -> None:
    """The control case. Without it, every assertion in this module is satisfied by an empty table.

    This is the test that makes the others non-vacuous, which is why it is first and why it
    asserts a positive count per table rather than one total.
    """

    async def check() -> None:
        async with isolation_probe(database) as (connection, tenants):
            ids = [tenant.tenant_id for tenant in tenants]
            counts = {table: await _count(connection, table, ids) for table in SEEDED_TABLES}
            assert all(value > 0 for value in counts.values()), counts
            assert MUST_BE_PROVEN <= {table for table, value in counts.items() if value > 0}

    run(check())


def test_a_query_without_a_tenant_predicate_returns_nothing(database: Database) -> None:
    """Fail-closed by construction, now measured.

    `_TENANT_GUC` is `nullif(current_setting('docagent.tenant_id', true), '')::uuid`. With the
    setting absent, `current_setting(..., true)` is NULL, the comparison is NULL, and NULL is not
    TRUE — so the row is denied. The first query below carries NO `tenant_id` predicate at all,
    which is exactly the forgotten-WHERE-clause the backstop exists for.
    """

    async def check() -> None:
        async with isolation_probe(database) as (connection, tenants):
            ids = [tenant.tenant_id for tenant in tenants]
            protected = await _rls_tables(connection)
            assert protected, (
                "no table in `public` has a FORCEd tenant-isolation policy: either the "
                "migrations were never applied or RLS was turned off. Nothing below could fail."
            )
            assert MUST_BE_PROVEN <= protected, sorted(MUST_BE_PROVEN - protected)

            role = await _policy_role(connection)
            await connection.execute(f"SET LOCAL ROLE {role}")
            assert await connection.fetchval("SELECT current_user") == role

            visible = {}
            for table in SEEDED_TABLES:
                if table not in protected:
                    continue
                # No `tenant_id = $1`. No GUC. The only thing between this and every tenant's
                # rows is the policy.
                visible[table] = int(await connection.fetchval(f"SELECT count(*) FROM {table}"))
            assert visible, "the seeded tables are not RLS-protected; see the assertion above"
            assert all(value == 0 for value in visible.values()), visible
            # And the same with a predicate present that names the tenants directly: the policy
            # denies regardless of what the statement asks for. A loop and not a genexp: `await`
            # inside a generator expression builds an async generator, which `all()` accepts as a
            # truthy object without ever evaluating a single element -- a silently passing test.
            for table in visible:
                assert await _count(connection, table, ids) == 0, table

    run(check())


def test_an_empty_setting_denies_instead_of_raising(database: Database) -> None:
    """The NULLIF is load-bearing: `''::uuid` raises, and a raise is not a denial.

    Without `nullif`, a connection that set the GUC to the empty string — a pooled connection
    reset badly, say — would get `invalid input syntax for type uuid`, which surfaces as a 500.
    A 500 is a refusal only by accident, and an accident can be fixed into an allow. With the
    `nullif`, the empty string behaves exactly like an absent setting.
    """

    async def check() -> None:
        async with isolation_probe(database) as (connection, tenants):
            ids = [tenant.tenant_id for tenant in tenants]
            role = await _policy_role(connection)
            await connection.execute(f"SET LOCAL ROLE {role}")
            await connection.execute("SELECT set_config('docagent.tenant_id', '', true)")
            # No exception, and no rows.
            assert await _count(connection, "documents", ids) == 0
            assert int(await connection.fetchval("SELECT count(*) FROM documents")) == 0

    run(check())


def test_tenant_a_cannot_read_tenant_b_in_any_seeded_table(database: Database) -> None:
    """With the GUC set to A, B's rows do not exist — whatever the statement asks for.

    Three questions per table, because they fail differently:
      1. `tenant_id = A`               -> A's own rows come back, so the policy is not a blanket deny
      2. `tenant_id = B` explicitly    -> zero rows, and no error
      3. `tenant_id IN (A, B)`         -> only A's rows, so a widened predicate cannot widen
    """

    async def check() -> None:
        async with isolation_probe(database) as (connection, tenants):
            a, b = tenants[0], tenants[1]
            protected = await _rls_tables(connection)
            role = await _policy_role(connection)
            await connection.execute(f"SET LOCAL ROLE {role}")
            await connection.execute(
                "SELECT set_config('docagent.tenant_id', $1, true)", a.tenant_id
            )
            for table in SEEDED_TABLES:
                if table not in protected:
                    continue
                own = await _count(connection, table, [a.tenant_id])
                other = await _count(connection, table, [b.tenant_id])
                both = await _count(connection, table, [a.tenant_id, b.tenant_id])
                assert own > 0, f"{table}: tenant A cannot see its own rows"
                assert other == 0, f"{table}: tenant A saw {other} of tenant B's rows"
                assert both == own, f"{table}: a widened predicate widened the result"

    run(check())


def test_a_write_naming_another_tenant_is_refused_by_with_check(database: Database) -> None:
    """`enable_tenant_rls` sets WITH CHECK as well as USING, so isolation covers writes.

    USING alone would let tenant A INSERT a row stamped with tenant B's id — invisible to A
    afterwards, and perfectly visible to B. That is a write-side leak and it needs its own
    assertion, because a read-only test cannot see it.
    """
    import asyncpg

    async def check() -> None:
        async with isolation_probe(database) as (connection, tenants):
            a, b = tenants[0], tenants[1]
            role = await _policy_role(connection)
            await connection.execute(f"SET LOCAL ROLE {role}")
            await connection.execute(
                "SELECT set_config('docagent.tenant_id', $1, true)", a.tenant_id
            )
            with pytest.raises(asyncpg.InsufficientPrivilegeError) as caught:
                await connection.execute(
                    """
                    INSERT INTO documents (document_id, tenant_id, owner_user_id, corpus_id,
                                           mime_type, byte_size, content_sha256,
                                           storage_bucket, storage_key)
                    VALUES ('doc-with-check-probe', $1::uuid, $2::uuid, 'corpus-main',
                            'application/pdf', 1, $3, 'docagent-it', 'probe')
                    """,
                    b.tenant_id,
                    b.user_id,
                    bytes(32),
                )
            assert "row-level security" in str(caught.value).lower()

    run(check())


def test_a_run_belonging_to_another_tenant_is_not_found_by_the_real_repository(
    database: Database,
) -> None:
    """`PostgresRunAccess` is a production repository method, and this is a real cross-tenant ask.

    It runs through a pool rather than the probe connection, so it measures the adapter as
    production uses it: `tenant_id` is bound into `_RUN_ACCESS` as `$1`, and the answer for
    another tenant's run must be `None` — which the realtime layer turns into 404, never 403. A
    403 would confirm the run exists, and across a tenant boundary the confirmation *is* the leak.
    """
    import asyncpg

    from app.composition import InMemoryRightsRepository, PostgresRunAccess

    with seeded_tenants(database, count=2) as fixture:
        a, b = fixture.a, fixture.b

        async def check() -> None:
            pool = await asyncpg.create_pool(database.dsn, min_size=1, max_size=2)
            try:
                provider = PostgresRunAccess(pool, rights_repository=InMemoryRightsRepository())
                context_a = _context(a.tenant_id, a.user_id)
                own = await provider(context_a, a.run_ids[0])
                assert own is not None, "tenant A cannot reach its own run"
                assert own.run_id == a.run_ids[0]
                stolen = await provider(context_a, b.run_ids[0])
                assert stolen is None, (
                    "PostgresRunAccess returned tenant B's run to tenant A: the join's "
                    "tenant_id bind is not holding"
                )
            finally:
                await pool.close()

        run(check())


def test_a_principal_resolves_only_its_own_tenancy(database: Database) -> None:
    """`PostgresTenantMemberships` is the server-side answer to "which tenant?".

    It is the one query in the API that deliberately carries no `tenant_id` predicate, because
    its job is to find out which tenant applies. That makes it the single most dangerous
    statement in the codebase if it ever returned more than the principal's own rows — so it gets
    its own test, against real SQL, with a second tenant present to be leaked.
    """
    import asyncpg

    from app.composition import PostgresTenantMemberships

    with seeded_tenants(database, count=2) as fixture:
        a, b = fixture.a, fixture.b

        async def check() -> None:
            pool = await asyncpg.create_pool(database.dsn, min_size=1, max_size=2)
            try:
                memberships = PostgresTenantMemberships(pool)
                assert list(await memberships.tenants_for(a.subject)) == [a.tenant_id]
                assert list(await memberships.tenants_for(b.subject)) == [b.tenant_id]
                # An unknown principal gets an empty sequence, which `resolve_identity` refuses.
                # The absence of a row is never read as permission.
                assert list(await memberships.tenants_for("subject-does-not-exist")) == []
            finally:
                await pool.close()

        run(check())


def test_a_revoked_membership_stops_resolving(database: Database) -> None:
    """`_TENANTS_FOR_PRINCIPAL` filters `revoked_at IS NULL`. A departing user is disabled and
    their access ends — `security-acl` states it, and only real SQL can show the clause works."""
    import asyncpg

    from app.composition import PostgresTenantMemberships

    with seeded_tenants(database, count=1) as fixture:
        a = fixture.a

        async def check() -> None:
            pool = await asyncpg.create_pool(database.dsn, min_size=1, max_size=2)
            try:
                memberships = PostgresTenantMemberships(pool)
                assert list(await memberships.tenants_for(a.subject)) == [a.tenant_id]
                await pool.execute(
                    "UPDATE memberships SET revoked_at = now() WHERE tenant_id = $1::uuid",
                    a.tenant_id,
                )
                assert list(await memberships.tenants_for(a.subject)) == []
            finally:
                await pool.close()

        run(check())


def test_the_isolation_probe_commits_nothing(database: Database) -> None:
    """The fixture's own guarantee, measured — because every test above depends on it.

    If `isolation_probe` ever commits, this suite starts leaving synthetic tenants in a shared
    database, and the next run's "tenant A cannot see B" passes for the wrong reason.
    """
    import asyncpg

    captured: list[str] = []

    async def check() -> None:
        async with isolation_probe(database) as (_connection, tenants):
            captured.extend(tenant.tenant_id for tenant in tenants)

    run(check())
    assert captured

    async def verify() -> None:
        connection = await asyncpg.connect(database.dsn)
        try:
            for table in SEEDED_TABLES:
                left = await _count(connection, table, captured)
                assert left == 0, f"{table}: {left} row(s) survived the rollback"
        finally:
            await connection.close()

    run(verify())


def test_this_module_measured_a_database_and_not_a_fake() -> None:
    """A guard against the one way this file could lie.

    Every test above skips when no DSN resolves, which is correct. This one makes the fact
    legible in the report: it names the variable and the revision that were actually used, so a
    run that skipped everything cannot be mistaken for a run that proved everything.
    """
    database = require_database()
    assert database.revision, "a database answered but reported no Alembic revision"
    assert database.dsn_variable in {"DOCAGENT_IT_DB_DSN", "API_DB_DSN_TEST", "API_DB_DSN"}
