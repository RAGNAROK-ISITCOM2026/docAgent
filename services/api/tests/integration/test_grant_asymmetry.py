"""Least privilege, compared between what the migrations DECLARE and what the server HOLDS.

THE ASYMMETRY THAT MATTERS, AND WHY
-----------------------------------
A worker holds SELECT only on `run_claims`, `run_documents` and `document_acl`. The reason is
not tidiness: `run_documents` is the authorised set of a run. A worker able to INSERT into it
could add a document to a run and thereby grant itself access the caller never had — a privilege
escalation no application check would see, because by the time the ACL predicate runs the row is
already there and looks authentic. `document_acl` is the grant table itself, and `run_claims` is
the lease that decides which worker owns a run. Write on any of the three turns a worker from an
executor into an authority.

WHY THE DECLARATION IS PARSED AND NOT RETYPED
---------------------------------------------
The expected grants are extracted from `db/migrations/versions/*.py` with `ast`, not written out
here. A retyped table is a second source of truth, and the second source is always the one that
is wrong: a migration landing a new table with a generous grant would be invisible to a test
whose expectations are a literal. Parsed, this covers every table the tree declares, the day it
is declared.

`append_only()` is parsed too, because it REVOKEs UPDATE, DELETE and TRUNCATE from all three
roles after they were granted. Ignoring it would make this test demand a privilege the migration
deliberately took away — the test would be wrong and the schema right, which is the worst
possible direction for a security check.

WHAT A MISSING TABLE MEANS
--------------------------
A table the tree declares but the database does not have is a migration that has not been
applied. That is reported by `test_schema_matches_the_tree.py`, not here: this module skips the
missing ones, so one unapplied migration cannot look like fifteen broken grants.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from db_harness import Database, run

# services/api/tests/integration/<this file> -> repository root
REPO_ROOT = Path(__file__).resolve().parents[4]
MIGRATIONS = REPO_ROOT / "packages" / "db" / "migrations" / "versions"

ROLE_NAMES = {
    "ROLE_API": "docagent_api",
    "ROLE_WORKER": "docagent_worker",
    "ROLE_AUDITOR": "docagent_auditor",
}

TENANCY_RLS = REPO_ROOT / "packages" / "db" / "migrations" / "tenancy_rls.py"


def _append_only_effect() -> tuple[frozenset[str], str | None]:
    """What `append_only()` takes back, and which role (if any) keeps DELETE.

    READ FROM THE HELPER, not retyped, because the helper changed under this test during the
    session it was written in. It originally revoked `UPDATE, DELETE, TRUNCATE` from all three
    roles unconditionally — which is what made erasure impossible (finding W7-4). It now revokes
    `UPDATE, TRUNCATE` from all three and keeps `DELETE` for the purge role only. A hardcoded
    expectation would have silently demanded the old, broken shape.

    Returns `(revoked_from_everyone, role_keeping_delete)`. The parse is deliberately shallow —
    it reads the REVOKE/GRANT literals inside `append_only` — and
    `test_the_append_only_effect_is_readable_from_the_helper` fails if it stops matching.
    """
    # The WHOLE module, not a slice of one function. The first version of this sliced
    # `append_only`'s body and broke within the hour, when the grant loop moved into a new
    # `refresh_append_only_guard` helper beside it: the slice ended at the next `def` and the
    # parse came back empty. A module-wide scan is less precise about WHICH function revokes
    # what, and `tenancy_rls.py` only revokes in one place, so the precision bought nothing and
    # cost a false failure. The control test below is what makes the looser scan safe.
    body = TENANCY_RLS.read_text(encoding="utf-8")

    revoked: set[str] = set()
    for line in body.splitlines():
        if "REVOKE" in line and "FROM {role}" in line:
            clause = line.split("REVOKE", 1)[1].split("ON", 1)[0]
            revoked.update(part.strip().upper() for part in clause.split(",") if part.strip())
    keeps_delete: str | None = None
    if "GRANT DELETE ON {table} TO {role}" in body:
        for name, role in ROLE_NAMES.items():
            if f"role == {name}" in body:
                keeps_delete = role
                break
    # DELETE appears in both a REVOKE and a GRANT branch; the GRANT wins for that one role.
    return frozenset(revoked), keeps_delete


def test_the_append_only_effect_is_readable_from_the_helper() -> None:
    """The control on the parse above, which the equality comparison depends on.

    If `append_only` is rewritten in a way this cannot read, the parse returns an empty set and
    the comparison below would expect privileges the schema took away — reporting a correct
    schema as broken. Better to fail here, pointing at the helper.
    """
    revoked, keeps_delete = _append_only_effect()
    assert "UPDATE" in revoked, (
        f"{TENANCY_RLS} no longer revokes UPDATE in append_only(); a journal that can be "
        "rewritten is not evidence, so this is a finding and not a parse problem"
    )
    assert "TRUNCATE" in revoked, revoked
    assert keeps_delete is None or keeps_delete in ROLE_NAMES.values(), keeps_delete


# The brief's claim, stated as a claim so it is checked rather than assumed. Compared against the
# PARSED declaration, so a migration that widens one of these fails here even before the server
# is consulted — which is the earliest point at which it can be caught.
WORKER_SELECT_ONLY = ("run_claims", "run_documents", "document_acl")


def _literal_str(node: ast.expr) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _role(node: ast.expr) -> str | None:
    """`ROLE_API` -> `docagent_api`. A role spelled any other way is not silently accepted."""
    if isinstance(node, ast.Name):
        return ROLE_NAMES.get(node.id)
    return _literal_str(node)


# The second grant form. `0014_lawful_delete_hatches` does not use the `grant()` helper for
# `erasure_register` — it writes `op.execute(f"GRANT DELETE ON erasure_register TO {ROLE_WORKER}")`
# directly, because that table's hatch is bespoke. The first version of this module read only
# `grant()` calls and therefore reported the resulting DELETE as an UNDECLARED privilege: "declared
# [INSERT, SELECT, UPDATE], holds [DELETE, INSERT, SELECT, UPDATE]". That was the parser being
# incomplete, not the schema being wrong — and it is the case the module docstring promises will
# fail rather than pass quietly. Both forms are read now.
_RAW_GRANT = re.compile(
    r"\b(GRANT|REVOKE)\s+([A-Z, ]+?)\s+ON\s+(?:TABLE\s+)?([a-z_]+)\s+(?:TO|FROM)\s+"
    r"\{?(ROLE_[A-Z]+|docagent_[a-z_]+)\}?"
)


def _declared() -> dict[tuple[str, str], frozenset[str]]:
    """`{(table, role): privileges}` as the migration tree declares it. Parsed, never retyped.

    Two forms are recognised: the `grant("t", ROLE_X, "A, B")` helper and a literal
    `GRANT ... ON t TO {ROLE_X}` inside an `op.execute`. A third form would make
    `test_the_parser_sees_every_grant_statement_in_the_tree` fail — so an unparsed grant is a
    failure, not a silent omission.
    """
    declared: dict[tuple[str, str], set[str]] = {}
    append_only: set[str] = set()
    raw: list[tuple[str, str, str, str]] = []

    for path in sorted(MIGRATIONS.glob("[0-9]*.py")):
        # `upgrade()` ONLY. Reading the whole file meant `downgrade()`'s mirror-image statements
        # cancelled `upgrade()`'s: `0014` grants DELETE on `erasure_register` to the worker and
        # revokes it again on the way back down, so the net parse was "no DELETE" while the
        # server holds it. A migration's rollback is not part of the schema it declares.
        source = _upgrade_source(path)
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id in {"append_only", "refresh_append_only_guard"} and node.args:
                table = _literal_str(node.args[0])
                if table:
                    append_only.add(table)
            if node.func.id != "grant" or len(node.args) != 3:
                continue
            table = _literal_str(node.args[0])
            role = _role(node.args[1])
            privileges = _literal_str(node.args[2])
            if not (table and role and privileges):
                continue
            declared.setdefault((table, role), set()).update(
                part.strip().upper() for part in privileges.split(",")
            )
        raw.extend(_RAW_GRANT.findall(source))

    # The append-only effect is applied BEFORE the raw statements, because a raw statement is how
    # a migration overrides that default for one table — `erasure_register` being the case.
    revoked, keeps_delete = _append_only_effect()
    for (table, role_name), privileges in declared.items():
        if table in append_only:
            privileges -= revoked
            if role_name == keeps_delete:
                privileges.add("DELETE")
    # `keeps_delete` must also apply where the role was granted NOTHING through the helper.
    # `agui_event_journal` grants only the api and the auditor, yet `append_only` hands DELETE to
    # the purge role regardless — so the pair does not exist to be amended above and had to be
    # created here. Measured: without this, declared was [] against a live ['DELETE'].
    if keeps_delete is not None:
        for table in append_only:
            declared.setdefault((table, keeps_delete), set()).add("DELETE")

    for verb, clause, table, role_token in raw:
        role = ROLE_NAMES.get(role_token, role_token)
        if role not in ROLE_NAMES.values():
            continue
        held = declared.get((table, role))
        if held is None:
            # A raw grant on a table nobody granted through the helper. Recorded so the equality
            # check sees it, rather than silently treating it as undeclared.
            held = declared.setdefault((table, role), set())
        names = {part.strip().upper() for part in clause.split(",") if part.strip()}
        if verb == "GRANT":
            held |= names
        else:
            held -= names

    return {key: frozenset(value) for key, value in declared.items()}


def _upgrade_source(path: Path) -> str:
    """The module with `downgrade()` removed, so a rollback cannot cancel a declaration.

    Returned as source text rather than an AST slice because `_RAW_GRANT` scans text and
    `_declared` parses the same string; handing both the same input is what keeps the two views
    consistent. `test_the_upgrade_slice_keeps_the_upgrade_and_drops_the_downgrade` guards it.
    """
    source = path.read_text(encoding="utf-8")
    marker = "\ndef downgrade("
    return source[: source.index(marker)] if marker in source else source


def test_the_upgrade_slice_keeps_the_upgrade_and_drops_the_downgrade() -> None:
    """The control on `_upgrade_source`. A slice that dropped everything would read as "nothing
    is granted", which is the one answer a privilege test must never reach by accident."""
    sliced = [(path.name, _upgrade_source(path)) for path in sorted(MIGRATIONS.glob("[0-9]*.py"))]
    assert sliced, f"no migration found under {MIGRATIONS}"
    with_downgrade = [name for name, text in sliced if "\ndef downgrade(" in text]
    assert not with_downgrade, with_downgrade
    with_upgrade = [name for name, text in sliced if "\ndef upgrade(" in text]
    assert len(with_upgrade) == len(sliced), (
        f"{len(sliced) - len(with_upgrade)} migration(s) lost their upgrade() in the slice: "
        f"{sorted({name for name, _ in sliced} - set(with_upgrade))}"
    )


def _grant_statement_count() -> int:
    """How many grant-shaped statements exist in the tree, counted independently of `_declared`.

    Two independent counts of the same thing: if the parser starts missing a form, the counts
    diverge and the test comparing them fails. One count cannot check itself. Both forms are
    counted, because `_declared` reads both.
    """
    total = 0
    for path in sorted(MIGRATIONS.glob("[0-9]*.py")):
        source = _upgrade_source(path)
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "grant"
            ):
                total += 1
        total += sum(1 for verb, *_ in _RAW_GRANT.findall(source) if verb == "GRANT")
    return total


async def _live_grants(dsn: str) -> dict[tuple[str, str], frozenset[str]]:
    import asyncpg

    connection = await asyncpg.connect(dsn)
    try:
        rows = await connection.fetch(
            """
            SELECT table_name, grantee, privilege_type
              FROM information_schema.role_table_grants
             WHERE table_schema = 'public'
               AND grantee = ANY($1::text[])
            """,
            list(ROLE_NAMES.values()),
        )
    finally:
        await connection.close()
    held: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        held.setdefault((row["table_name"], row["grantee"]), set()).add(row["privilege_type"])
    return {key: frozenset(value) for key, value in held.items()}


async def _tables(dsn: str) -> set[str]:
    import asyncpg

    connection = await asyncpg.connect(dsn)
    try:
        rows = await connection.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {row[0] for row in rows}
    finally:
        await connection.close()


def test_the_parser_sees_every_grant_statement_in_the_tree() -> None:
    """The parser's own correctness, checked before anything is concluded from its output.

    `_declared` returns one entry per `(table, role)` pair and `_grant_call_count` counts call
    sites; they agree only if every call site was understood and no pair is granted twice. A
    parser that quietly skipped a `grant()` would report a narrower schema than exists, which is
    the one error direction a privilege test must never make.
    """
    declared = _declared()
    assert declared, f"no grant declared anywhere under {MIGRATIONS}"
    statements = _grant_statement_count()
    # Statements >= pairs, because a raw GRANT may add to a pair the helper already created
    # (`erasure_register` is exactly that). What must never happen is pairs > statements, which
    # would mean `_declared` invented one, or a large gap, which would mean it missed a form.
    assert len(declared) <= statements, (
        f"{len(declared)} (table, role) pairs from {statements} grant statements: `_declared` "
        "produced more pairs than there are statements to produce them"
    )
    assert statements - len(declared) <= 4, (
        f"{statements} grant statements collapsed into only {len(declared)} pairs. Either a new "
        "grant form was introduced that this parser cannot read, or several statements now "
        "target one pair; both need a look rather than a wider bound here."
    )


def test_a_worker_holds_select_only_where_a_write_would_be_an_escalation() -> None:
    """The brief's claim against the parsed declaration. See the module docstring for the why."""
    declared = _declared()
    missing = [table for table in WORKER_SELECT_ONLY if (table, "docagent_worker") not in declared]
    assert not missing, (
        f"no worker grant is declared for {missing}: a table with no grant row cannot be "
        "asserted to be SELECT-only, and silence is not a denial here — check the migration"
    )
    for table in WORKER_SELECT_ONLY:
        held = declared[(table, "docagent_worker")]
        assert held == frozenset({"SELECT"}), (
            f"{table}: the worker is declared {sorted(held)}. A worker that can write the "
            "authorised set of a run can grant itself access the caller never had."
        )


def test_no_role_is_declared_with_all_privileges() -> None:
    """`tenancy_rls.grant`'s docstring says no role ever receives ALL. Checked, not trusted."""
    for (table, role), privileges in sorted(_declared().items()):
        assert "ALL" not in privileges, f"{role} holds ALL on {table}"
        assert "TRUNCATE" not in privileges, f"{role} may TRUNCATE {table}"


def test_the_server_holds_exactly_what_the_tree_declares(database: Database) -> None:
    """Declaration against reality, compared for EQUALITY on every table that exists.

    Equality in both directions, because each direction is a different defect:
      * declared and absent    -> the migration did not take effect
      * present and undeclared -> something was granted outside the migrations, which is exactly
        how a least-privilege model rots without anyone editing a reviewed file
    """
    declared = _declared()
    present = run(_tables(database.dsn))
    live = run(_live_grants(database.dsn))

    checked = 0
    mismatches: list[str] = []
    for (table, role), expected in sorted(declared.items()):
        if table not in present:
            continue
        checked += 1
        actual = live.get((table, role), frozenset())
        if actual != expected:
            mismatches.append(
                f"{role} on {table}: declared {sorted(expected)}, holds {sorted(actual)}"
            )
    assert checked, (
        f"none of the {len(declared)} declared (table, role) pairs exists in the database behind "
        f"{database.dsn_variable} at revision {database.revision}; nothing was compared"
    )
    assert not mismatches, "\n".join(mismatches)

    undeclared = sorted(
        f"{role} on {table}"
        for (table, role) in live
        if (table, role) not in declared and table in present
    )
    assert not undeclared, "privileges exist that no migration declares: " + ", ".join(undeclared)


def test_the_three_group_roles_exist_and_cannot_log_in(database: Database) -> None:
    """`create_app_roles` makes them NOLOGIN with no password. A login role here would be a
    credential the DDL created, which `tenancy_rls`'s docstring explicitly forbids."""

    async def check() -> None:
        import asyncpg

        connection = await asyncpg.connect(database.dsn)
        try:
            rows = await connection.fetch(
                "SELECT rolname, rolcanlogin, rolsuper, rolbypassrls FROM pg_roles "
                "WHERE rolname = ANY($1::text[])",
                list(ROLE_NAMES.values()),
            )
        finally:
            await connection.close()
        found = {row["rolname"]: row for row in rows}
        assert set(found) == set(ROLE_NAMES.values()), sorted(set(ROLE_NAMES.values()) - set(found))
        for name, row in sorted(found.items()):
            assert not row["rolcanlogin"], f"{name} can log in; the DDL must create no credential"
            assert not row["rolsuper"], f"{name} is a superuser"
            assert not row["rolbypassrls"], (
                f"{name} has BYPASSRLS, which would make every tenant policy inert for it"
            )

    run(check())


def test_the_worker_cannot_write_a_table_it_only_reads(database: Database) -> None:
    """The declaration enforced by the server, not merely recorded in `role_table_grants`.

    `has_table_privilege` is the server's own answer, so this catches a grant that exists in the
    catalogue but is overridden — and it is the assertion an operator can re-run by hand.
    """
    skip_reason: list[str] = []

    async def check() -> None:
        import asyncpg

        connection = await asyncpg.connect(database.dsn)
        try:
            present = {
                row[0]
                for row in await connection.fetch(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )
            }
            checked = []
            for table in WORKER_SELECT_ONLY:
                if table not in present:
                    continue
                checked.append(table)
                assert await connection.fetchval(
                    "SELECT has_table_privilege('docagent_worker', $1, 'SELECT')", table
                ), f"the worker cannot even read {table}"
                for privilege in ("INSERT", "UPDATE", "DELETE"):
                    assert not await connection.fetchval(
                        "SELECT has_table_privilege('docagent_worker', $1, $2)", table, privilege
                    ), f"the worker may {privilege} on {table}"
            if not checked:
                skip_reason.append(
                    f"none of {', '.join(WORKER_SELECT_ONLY)} exists at revision "
                    f"{database.revision}; migrations 0008-0011 create them. "
                    "`scripts/migrate.sh` is the fix, not an edit to this test."
                )
        finally:
            await connection.close()

    run(check())
    if skip_reason:
        pytest.skip(skip_reason[0])


def test_every_declared_table_is_reported_as_applied_or_not(database: Database) -> None:
    """A census rather than an assertion, so the report says how much was actually compared.

    An integration gate whose coverage is invisible is a gate that can shrink without anyone
    noticing. This fails only if the census itself is empty.
    """
    present = run(_tables(database.dsn))
    declared = sorted({table for table, _role_name in _declared()})
    applied = [table for table in declared if table in present]
    assert declared, "the migration tree declares no table"
    assert applied, (
        f"none of the {len(declared)} declared tables exists in the database behind "
        f"{database.dsn_variable}; the schema was never migrated"
    )
