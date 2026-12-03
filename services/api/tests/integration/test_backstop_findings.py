"""Three things the RLS backstop and the erasure path do NOT do, each asserted as its target.

WHY EVERY FINDING HERE IS A STRICT XFAIL
----------------------------------------
Each one asserts the state the repository says it is in. Each one fails. That is the finding, and
`strict=True` is what stops it becoming folklore: the moment somebody makes one true, the XPASS
is a hard failure and the marker has to be deleted along with the paragraph explaining it. The
alternative — recording the current state as the expectation — produces a test that demands the
defect and goes red when it is fixed, which is how a finding turns into a requirement.

This is the same mechanism `tests/contracts/test_contract_model_drift.py` uses, and it has
already proved itself there: its `AguiEvent` xfail XPASSed on 2026-12-03 and forced its own
deletion in the same pass.

WHAT MAKES THESE DIFFERENT FROM `test_tenant_isolation_sql.py`
--------------------------------------------------------------
That module proves the POLICIES ARE CORRECT: under `SET LOCAL ROLE docagent_api`, with no
`docagent.tenant_id`, a query carrying no tenant predicate returns zero rows, and a write naming
another tenant is refused by WITH CHECK. All of that passes.

This module asks the next question — **is the correct policy in the path of the running
application?** — and the answer is no, for two independent reasons, either of which alone makes
the backstop inert. The application predicate in `policy/acl.py` is still doing the work and is
still the PRIMARY control by design. But `tenancy_rls.py`'s own docstring calls RLS "the
BACKSTOP, because a forgotten ``WHERE tenant_id = :tenant_id`` must not be able to return
another tenant's row", and today a forgotten predicate can.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from db_harness import Database, require_tables, run
from db_seed import Seeded

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPOSITION = REPO_ROOT / "services" / "api" / "app" / "composition.py"

# The helper that arms the policy for one transaction:
#   `_tenant_scope` -> `SELECT set_config('docagent.tenant_id', $1::text, true)`
# Transaction-local, so a pooled connection cannot carry one tenant's scope into the next
# caller's query. An adapter that goes through it is covered by RLS; one that calls
# `self._pool.fetch(...)` directly is not, because the pool hands out a bare connection.
SCOPE_HELPER = "_tenant_scope"


def _adapter_guc_census() -> dict[str, bool]:
    """`{adapter class name: does it arm the tenant policy}`, parsed from `composition.py`.

    DERIVED and not listed. `composition.py` is being actively extended — it grew from 1434 to
    over 2400 lines during this session as real adapters landed — so any literal list of
    adapters written here would be wrong before it was committed. The parse asks the only
    question that matters per class: does its body go through `_tenant_scope`, or does it take a
    bare connection from the pool?
    """
    import ast

    source = COMPOSITION.read_text(encoding="utf-8")
    census: dict[str, bool] = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef) and node.name.startswith("Postgres"):
            body = ast.get_source_segment(source, node) or ""
            census[node.name] = SCOPE_HELPER in body
    return census


def test_the_parse_finds_the_adapters_it_is_supposed_to_find() -> None:
    """The control on the census, which both tests below reason from.

    A census that found nothing would make "no adapter arms the policy" and "every adapter arms
    the policy" equally true. This asserts the parse produced a plausible number of classes and
    that both answers occur — so the census discriminates rather than being constant.
    """
    census = _adapter_guc_census()
    assert len(census) >= 5, f"only {len(census)} Postgres* adapters parsed from {COMPOSITION}"
    assert any(census.values()), "no adapter goes through _tenant_scope; the parse is broken"
    assert SCOPE_HELPER in COMPOSITION.read_text(encoding="utf-8")


def test_the_tenant_policy_is_armed_where_it_can_be() -> None:
    """The mechanism exists and most adapters use it — the positive half of the finding.

    Worth its own test because the finding below is easy to misread as "RLS is not wired at
    all". It is: `_tenant_scope` is called from every store-shaped adapter, and
    `app/privacy/purge_stores.py` and `app/privacy/erasure_stores.py` arm it independently on
    their own connections. The gap is narrow and specific, which is what makes it fixable.
    """
    census = _adapter_guc_census()
    armed = sorted(name for name, yes in census.items() if yes)
    assert len(armed) >= 4, f"only {armed} arm the policy, out of {sorted(census)}"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FINDING W7-2, owner W2/A (app/composition.py). Three adapters read tenant data through "
        "`self._pool.fetch(...)` instead of `_tenant_scope`, so they never set "
        "`docagent.tenant_id` and the RLS policy evaluates to NULL for every statement they "
        "issue. Measured 2026-12-03 by parsing `composition.py`: `PostgresTenantMemberships`, "
        "`PostgresAclVersions` and `PostgresRunAccess` -- every other `Postgres*` adapter goes "
        "through the helper. "
        "CONSEQUENCE: these three work only because the connecting role has BYPASSRLS (see "
        "W7-3). Under the declared production role `docagent_api` all three return ZERO ROWS, "
        "and because the first of them is identity resolution, EVERY request would be refused "
        "`no_tenant_membership`. So the least-privilege role cannot be adopted until this is "
        "fixed, and the two changes have to land together. "
        "`PostgresTenantMemberships` needs a DELIBERATE decision rather than the same fix: its "
        "query answers 'which tenant does this principal belong to', so it cannot be scoped to "
        "one tenant and needs an explicit policy exemption (or a table outside RLS) -- recorded "
        "here rather than silently patched, because a wrong exemption is a cross-tenant read. "
        "strict=True: XPASSes when all three are scoped."
    ),
)
def test_every_postgres_adapter_arms_the_tenant_policy() -> None:
    """The gap, named per class so the fix has a target list that cannot go stale."""
    census = _adapter_guc_census()
    unarmed = sorted(name for name, yes in census.items() if not yes)
    assert not unarmed, (
        f"{unarmed} read tenant data on a bare pool connection, so RLS is NULL for them"
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FINDING W7-3, owner LEAD (infra/compose + infra/env). The role in the DSN this suite "
        "connects with is a SUPERUSER with `rolbypassrls`, so every FORCEd tenant policy is "
        "inert for it. Measured 2026-12-03 against the dev stack's `docagent` role: "
        "`rolsuper=t, rolbypassrls=t`. `tenancy_rls.create_app_roles` creates "
        "`docagent_api`/`docagent_worker`/`docagent_auditor` as NOLOGIN group roles and the "
        "migrations grant least privilege to them -- `test_grant_asymmetry.py` proves those "
        "grants are exactly as declared -- but NOTHING CONNECTS AS THEM. So the grant matrix is "
        "as inert as the policies: the application holds every privilege on every table. "
        "FIX: give the API a login role that is a member of `docagent_api` and nothing more, and "
        "the workers one that is a member of `docagent_worker`. That single change also turns "
        "the whole of `test_grant_asymmetry.py` from a statement about the catalogue into a "
        "statement about what the running service can do. It must land WITH the `set_config` in "
        "the previous test, because either alone breaks something: a non-bypassing role with no "
        "GUC reads nothing at all. "
        "strict=True: XPASSes the moment the DSN stops naming a superuser."
    ),
)
def test_the_connecting_role_is_subject_to_row_level_security(database: Database) -> None:
    """Whether the backstop is in the path of the running application at all.

    `rolbypassrls` is evaluated against the CURRENT role, which is why
    `test_tenant_isolation_sql.py` can prove the policies work by switching role — and why that
    proof says nothing about the role the service actually uses. This is the missing half.
    """

    async def check() -> tuple[str, bool, bool]:
        import asyncpg

        connection = await asyncpg.connect(database.dsn)
        try:
            row = await connection.fetchrow(
                "SELECT current_user AS name, rolsuper, rolbypassrls FROM pg_roles "
                "WHERE rolname = current_user"
            )
        finally:
            await connection.close()
        return str(row["name"]), bool(row["rolsuper"]), bool(row["rolbypassrls"])

    name, is_super, bypasses = run(check())
    assert not is_super, f"the application connects as superuser {name!r}"
    assert not bypasses, f"{name!r} has BYPASSRLS, so every tenant policy is inert for it"


def test_erasure_cascades_through_the_append_only_journal(database: Database) -> None:
    """End-to-end erasure at the one level a store can answer: does the DELETE land?

    HISTORY — this test is why `tenancy_rls.append_only` changed on 2026-12-03. It was a strict
    xfail (W7-4) carrying a measurement: `append_only('run_events', 'event_id')` installed a
    `BEFORE UPDATE OR DELETE ... FOR EACH ROW` trigger that raised for EVERY role including the
    owner, and a row trigger fires on a CASCADE, so one `run_events` row made its whole ancestry
    undeletable:

        DELETE FROM runs      -> run_events is append-only: DELETE is refused
        DELETE FROM documents -> same, via jobs -> runs -> run_events
        DELETE FROM tenants   -> same, via the whole tree

    Since every processed document has at least one run event, CLAUDE.md section 8's "no trace of
    the test document in any active store" was not merely unimplemented — the schema forbade it.

    FIXED: the trigger now has two lawful exits, `docagent.subject_erasure` (art. 17, at any age)
    and `docagent.retention_purge` (end of life, age-bounded where the table has an expiry
    column). Measured here, inside a rolled-back transaction: with the art. 17 hatch set, the
    document goes and takes its journal rows with it. The hatch is transaction-local, so it
    cannot leak to the next borrower of a pooled connection.

    Kept as a test rather than deleted with the finding, because it is the only place in the
    repository where erasure is proved to reach the bottom of the cascade.
    """
    from db_seed import isolation_probe

    async def check() -> None:
        async with isolation_probe(database, count=1) as (connection, tenants):
            tenant = tenants[0]
            assert await _count(connection, "run_events", tenant.tenant_id) > 0, (
                "no journal row was seeded, so this would pass without the cascade being tested"
            )
            # Transaction-local, exactly as the helper's docstring requires.
            await connection.execute("SELECT set_config('docagent.subject_erasure', 'on', true)")
            await connection.execute(
                "DELETE FROM documents WHERE tenant_id = $1::uuid", tenant.tenant_id
            )
            for table in ("documents", "jobs", "runs", "run_events"):
                left = await _count(connection, table, tenant.tenant_id)
                assert left == 0, f"{table}: {left} row(s) survived the erasure"

    run(check())


async def _count(connection: object, table: str, tenant_id: str) -> int:
    value = await connection.fetchval(  # type: ignore[attr-defined]
        f"SELECT count(*) FROM {table} WHERE tenant_id = $1::uuid", tenant_id
    )
    return int(value)


def test_the_article_17_path_uses_the_article_17_hatch() -> None:
    """Which GUC the erasure store sets. A one-word difference with a dated consequence.

    W7-4b, FIXED. This carried a `strict=True` xfail whose stated exit was "XPASSes when the
    subject-erasure path uses the subject-erasure hatch"; it XPASSed, so the marker is gone and
    the assertion stays as the permanent guard. `erasure_stores.py` now arms
    `docagent.subject_erasure` via `PostgresErasureSpec.needs_subject_erasure`, and
    `purge_stores.py` deliberately keeps `docagent.retention_purge` - two obligations, two exits.

    **One correction to the original finding, in the direction that matters.** It reasoned the
    defect was latent - "it works today only by accident of coverage: `run_events` has no expiry
    column". That was true of `run_events` and false of the other journal, so the defect was
    live rather than dated: `agui_event_journal.expires_at` is a **generated** column
    (`occurred_at` + 7 days) and `0007_agui_event_journal` passes it to `append_only` as
    `expiry_column`, so every live row sits inside its retention window by construction.
    Measured on a fresh row against the dev schema:

        DELETE + docagent.retention_purge       -> ERROR: row is still inside its retention window
        DELETE + docagent.subject_erasure       -> 0 rows left
        DELETE FROM documents + retention_purge -> refused through the cascade, same reason

    So any subject whose document had produced an AG-UI event in the previous 7 days could not be
    erased. Fail-closed, hence invisible: it never leaked, it just never succeeded, and it
    presented exactly like the schema defect `0014_lawful_delete_hatches` had already fixed.

    The companion unit test asserts both directions against a fake connection
    (`tests/unit/test_privacy_store_adapters.py`); this one guards the source, because the
    difference between the two GUCs is one word in one call.
    """
    erasure = (REPO_ROOT / "services" / "api" / "app" / "privacy" / "erasure_stores.py").read_text(
        encoding="utf-8"
    )
    assert "docagent.subject_erasure" in erasure, (
        "app/privacy/erasure_stores.py opens the append-only journal with "
        "`docagent.retention_purge`; art. 17 erasure is not a retention purge and must not be "
        "bounded by a retention window"
    )


def test_the_append_only_trigger_is_what_blocks_erasure_and_not_a_permission(
    database: Database,
) -> None:
    """Attributes the failure above, so a fix is aimed at the right thing.

    A `permission denied` and a `restrict_violation` call for completely different remedies — a
    GRANT versus a schema decision — and an operator reading only "DELETE failed" would try the
    GRANT first. This passes today and must keep passing: it is the diagnosis, not the defect.
    """
    import asyncpg
    from db_seed import isolation_probe

    require_tables("run_events")

    async def check() -> None:
        async with isolation_probe(database, count=1) as (connection, tenants):
            tenant = tenants[0]
            # Read BEFORE provoking the error. The failed statement aborts the transaction, and
            # every later query in it answers `InFailedSQLTransactionError` instead of the truth.
            # Measured the hard way: the first version of this test asserted afterwards and
            # reported the abort as the finding.
            may_delete = await connection.fetchval(
                "SELECT has_table_privilege(current_user, 'run_events', 'DELETE')"
            )
            assert may_delete, "this role holds no DELETE on run_events; see test_grant_asymmetry"
            with pytest.raises(asyncpg.RestrictViolationError) as caught:
                await connection.execute(
                    "DELETE FROM runs WHERE tenant_id = $1::uuid", tenant.tenant_id
                )
            message = str(caught.value)
            assert "run_events" in message, message
            # Two trigger generations say it differently, and both are this finding:
            #   before the W7-4 fix: "run_events is append-only: DELETE is refused"
            #   after:               "... removable only by the retention purge or a subject
            #                         erasure"  (no lawful GUC is set here, so it still refuses)
            # Accepting either is not looseness — it is the difference between a diagnosis that
            # survives the fix and one that has to be edited by whoever applies it.
            assert "append-only" in message or "removable only by" in message, message

    run(check())


def test_the_journal_row_is_only_removable_by_rolling_back(
    database: Database, seeded: Seeded
) -> None:
    """The one escape hatch, named because this whole suite depends on it.

    `db_seed.isolation_probe` can seed `run_events` and leave no trace, because ROLLBACK is not a
    DELETE and the trigger never sees it. That is why the committed fixture
    (`db_seed.COMMITTED_TABLES`) deliberately omits `run_events`: a committed test event would be
    permanent, in a shared database, forever. Asserted so the constraint cannot be quietly
    relaxed by someone adding `run_events` back to the committed seed.
    """
    from db_seed import COMMITTED_TABLES, PROBE_TABLES

    assert "run_events" not in COMMITTED_TABLES, (
        "the committed seed writes `run_events`, which cannot be deleted afterwards; it would "
        "leave a permanent row in whatever database this suite runs against"
    )
    assert "run_events" in PROBE_TABLES, (
        "the rolled-back probe no longer seeds `run_events`, so the isolation tests no longer "
        "say anything about the event journal"
    )
    assert seeded.tenants, "the committed fixture seeded nothing"
    assert database.revision, "no revision was reported"


def test_the_two_disarming_findings_must_be_fixed_together() -> None:
    """A note with teeth, because fixing one alone takes the API down.

    A non-bypassing role with no `set_config` reads zero rows from every tenant table, and
    `set_config` alone changes nothing while the role bypasses RLS. The two xfails above are
    therefore one change, and this records the ordering constraint where a reader of either will
    see it rather than in a document nobody opens.
    """
    unarmed = sorted(name for name, yes in _adapter_guc_census().items() if not yes)
    assert unarmed, (
        "every Postgres adapter now arms `docagent.tenant_id`. That is W7-2 fixed, and it means "
        "the deployment can and SHOULD now stop connecting as a superuser (W7-3). Re-read both "
        "xfail reasons: leaving the role as it is keeps the backstop inert for no reason."
    )
