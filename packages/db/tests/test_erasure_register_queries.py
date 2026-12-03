"""The erasure register's verification queries name tables and columns that actually exist.

`db/schema/erasure.md` is the authority for how each store's erasure is *proven*, and the project
rule it serves is "never report 'erased' without proof". A query in that file that cannot run is
therefore not a cosmetic defect: it is a store whose erasure can never be evidenced.

**Nothing executed these queries.** `scripts/erasure-e2e-test.sh` parses the register, but only
its `Store` column, to enumerate store families - it has no code path that runs the SQL in the
verification column, and it has never been run against a cluster either. So the queries were
prose: reviewed by reading, executed by nothing. That is how a count over `run_checkpoint_refs`
survived in the LangGraph row while no migration ever created that table.

These tests close that gap without a database. The inventory comes from executing every
`upgrade()` against a recording `op` (`helpers.schema_inventory`), so it reflects what the
migrations actually declare rather than what a reader believes they declare. A live round-trip
stays a separate, additional gate; this one is what makes the register's identifiers checkable on
every commit.
"""

from __future__ import annotations

import re

import pytest
from helpers import REPO_ROOT, SCHEMA, VERSIONS, schema_inventory

ERASURE_MD = SCHEMA / "erasure.md"
RETENTION_MD = SCHEMA / "retention.md"

# Words that appear where a table or column name would, and are not one.
SQL_WORDS = frozenset(
    {
        "select", "count", "from", "join", "on", "and", "or", "not", "where", "exists",
        "interval", "now", "null", "is", "like", "any", "in", "as", "left", "right", "inner",
        "outer", "full", "cross", "group", "by", "order", "limit", "offset", "case", "when",
        "then", "else", "end", "distinct", "all", "true", "false", "lateral", "union",
    }
)


@pytest.fixture(scope="module")
def inventory() -> dict[str, set[str]]:
    return schema_inventory()


def register_queries() -> list[str]:
    """Every backticked span in the register that is a SELECT.

    Backticks are the register's own convention for "this is the executable proof", so anything
    quoted that way is held to the same standard. A retired query must therefore be *reworded*,
    not left in SELECT shape with a note beside it - otherwise a dead query stays
    indistinguishable from a live one, which is the exact confusion this file exists to end.
    """
    spans = re.findall(r"`([^`]*)`", ERASURE_MD.read_text(encoding="utf-8"))
    return [
        span
        for span in spans
        # A `FROM` is required, not just a leading SELECT: the register also quotes the bare
        # prefix `select count` when explaining the `erasure_register` CHECK, and that is prose
        # about queries rather than a query. Requiring a table keeps the two apart without
        # letting a real query escape - a verification query that reads nothing proves nothing.
        if re.match(r"\s*select\s", span, re.I) and re.search(r"\bfrom\b", span, re.I)
    ]


def tables_in(query: str) -> dict[str, str]:
    """`alias -> table` for every table the query reads, including the unaliased ones."""
    bound: dict[str, str] = {}
    for keyword in ("FROM", "JOIN"):
        pattern = rf"\b{keyword}\s+([a-z_][a-z0-9_]*)(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?"
        for match in re.finditer(pattern, query, re.I):
            table, alias = match.group(1), match.group(2)
            if table.lower() in SQL_WORDS:
                continue
            bound[table] = table
            if alias and alias.lower() not in SQL_WORDS:
                bound[alias] = table
    return bound


def test_the_register_actually_contains_queries() -> None:
    """Guards the guard: an extraction that silently matched nothing would pass everything."""
    queries = register_queries()
    assert len(queries) >= 30, f"only {len(queries)} queries extracted - the format moved?"


def test_every_query_reads_at_least_one_table() -> None:
    """A proof that reads no table proves nothing, and would pass the checks below vacuously."""
    for query in register_queries():
        assert tables_in(query), f"no table parsed out of: {query[:90]}"


def test_every_table_named_in_a_verification_query_exists(inventory) -> None:  # type: ignore[no-untyped-def]
    """The `run_checkpoint_refs` defect, mechanically.

    The register cited a count over that table as the LangGraph proof, attributed to
    `0003_jobs_runs`. No migration creates it - it is still an open P1 item in `db/README.md` -
    so the query could only ever raise `relation "run_checkpoint_refs" does not exist`. A
    verification query that raises is a *failed* erasure by this register's own rule, so the
    subject's request stays open; but nobody would have discovered that until an erasure was
    attempted on real data.
    """
    missing: list[str] = []
    for query in register_queries():
        for table in set(tables_in(query).values()):
            if table not in inventory:
                missing.append(f"{table} (in: {query[:70]})")
    assert not missing, "verification queries name tables no migration creates: " + "; ".join(
        sorted(missing)
    )


def test_every_qualified_column_in_a_verification_query_exists(inventory) -> None:  # type: ignore[no-untyped-def]
    """`a.expires_at` must be a column of whatever `a` is bound to in that query."""
    missing: list[str] = []
    for query in register_queries():
        bound = tables_in(query)
        for match in re.finditer(r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)", query, re.I):
            qualifier, column = match.group(1), match.group(2)
            table = bound.get(qualifier)
            if table is None or table not in inventory:
                continue
            if column not in inventory[table]:
                missing.append(f"{table}.{column} (in: {query[:70]})")
    assert not missing, "verification queries name columns that do not exist: " + "; ".join(
        sorted(missing)
    )


def test_every_unqualified_column_in_a_single_table_query_exists(inventory) -> None:  # type: ignore[no-untyped-def]
    """Single-table queries drop the alias, so their bare names need checking too.

    Only single-table queries, because a bare name in a join is genuinely ambiguous and guessing
    which side owns it would invent failures. `:tenant_id` and friends are bind parameters, not
    columns, so a match preceded by `:` is excluded - that lookbehind is the difference between
    this test and a false positive on `:user_id = ANY(principals)`.
    """
    comparison = r"(?<![:.\w])([a-z_][a-z0-9_]*)\s*(?:=|<>|<=|>=|<|>|\bIS\b|\bLIKE\b|\bNOT\b)"
    missing: list[str] = []
    for query in register_queries():
        tables = set(tables_in(query).values())
        if len(tables) != 1:
            continue
        table = tables.pop()
        if table not in inventory:
            continue
        clauses = re.split(r"\bWHERE\b", query, flags=re.I)
        if len(clauses) < 2:
            continue
        for match in re.finditer(comparison, clauses[1], re.I):
            column = match.group(1)
            if column.lower() in SQL_WORDS:
                continue
            if column not in inventory[table]:
                missing.append(f"{table}.{column} (in: {query[:70]})")
    assert not missing, "verification queries compare columns that do not exist: " + "; ".join(
        sorted(missing)
    )


def test_every_verification_query_returns_a_count_or_an_id_list() -> None:
    """"A verification query returns counts or booleans, never content."

    `erasure_register` enforces the same thing in the database: its
    `erasure_register_query_counts_only` CHECK refuses to store a query that does not begin with
    `select count`. The register may also hold a bare id lookup that *feeds* a proof - the run id
    list an object-prefix sweep needs - and those are allowed, because an opaque resource id is
    not content. Anything else would mean the register quotes the data it checked.
    """
    for query in register_queries():
        head = " ".join(query.split())[:60].lower()
        counts = head.startswith("select count(")
        id_list = re.match(r"select (?:[a-z_]+_id)(?:,\s*[a-z_]+_id)*\s+from\b", head)
        assert counts or id_list, f"neither a count nor an id list: {query[:90]}"


# ------------------------------------------------------------------ the export artefact sink

def test_the_export_artefact_sink_is_in_both_registers() -> None:
    """The sink the export consumer is blocked on: artefact *and* manifest sidecar, both files.

    Asserted per file and per row because the failure mode this guards is a partial landing -
    the artefact registered and the sidecar forgotten, or erasure written and retention skipped.
    Wiring the sink first and the row later is precisely the order that produces an untracked
    store.
    """
    for path in (ERASURE_MD, RETENTION_MD):
        register = path.read_text(encoding="utf-8")
        assert "export artefact objects" in register, f"{path.name}: no export artefact row"
        assert "export manifest sidecar" in register, f"{path.name}: no manifest sidecar row"


def test_export_erasure_is_driven_by_a_prefix_list_not_a_stored_key() -> None:
    """`export_version` is 1-based and never overwritten, and no table records the keys.

    `exports` and `export_links` do not exist, and `reports.storage_key` points at a different
    object, so there is no pointer column to iterate. An erasure that deletes "the export key"
    deletes one version and leaves every earlier one readable. The register must therefore say
    LIST-by-prefix, and the run ids it lists under can only come from `run_documents`.
    """
    erasure = ERASURE_MD.read_text(encoding="utf-8")
    row = next(line for line in erasure.splitlines() if "export artefact objects" in line)
    assert "every version" in row, "the row does not require deleting every export version"
    assert "LIST" in row, "the row does not state the prefix listing"
    assert "run_documents" in row, "the row does not say where the run ids come from"


def test_the_manifest_sidecar_shares_the_artefact_prefix() -> None:
    """Why the sidecar sits at `v{n}/` and not at a second key shape: one LIST finds both.

    A sidecar at its own key shape is one an erasure sweep can miss while reporting success on
    the artefact, and the manifest is the more disclosive of the two - it names the requester,
    the reviewer and every source document and hash.
    """
    erasure = ERASURE_MD.read_text(encoding="utf-8")
    row = next(line for line in erasure.splitlines() if "export manifest sidecar" in line)
    assert "v{export_version}/" in row, "the sidecar's prefix is not stated"
    assert "requested_by_id" in row, "the row does not say what the sidecar discloses"


def test_the_export_retention_clock_is_seven_days_in_every_register() -> None:
    """Three registers hold this duration and `09-retention.md` section 1 says they must agree.

    `services/api/app/privacy/retention.py` and `docs/compliance/09-retention.md` both say
    7 days; `db/schema/retention.md` said 30, which is the same class of disagreement that
    document records for `postgres.documents` and had not been noticed for exports. Read from
    source rather than restated, so the agreement is checked and not merely asserted once here.
    """
    retention_py = (
        REPO_ROOT / "services" / "api" / "app" / "privacy" / "retention.py"
    ).read_text(encoding="utf-8")
    match = re.search(r'RetentionRule\("objects\.exports",\s*(\d+)\s*\*\s*_DAY', retention_py)
    assert match, "objects.exports is not in RETENTION_TABLE"
    assert int(match.group(1)) == 7

    policy = (REPO_ROOT / "docs" / "compliance" / "09-retention.md").read_text(encoding="utf-8")
    assert re.search(r"\|\s*Exports — file\s*\|\s*7 days\s*\|", policy), "policy row moved"

    register = RETENTION_MD.read_text(encoding="utf-8")
    for line in register.splitlines():
        if "export artefact objects" in line or "export manifest sidecar" in line:
            assert "**7 days**" in line, f"register disagrees with the policy: {line[:80]}"


def test_the_erasure_register_retention_floor_matches_the_register() -> None:
    """`0014` hard-codes 36 months into a trigger. That duplication needs a guard.

    It is the one place in the chain where a duration is written into DDL, and it is deliberate:
    `erasure_register` has a retention **floor** under the legal-obligation basis, not a ceiling,
    and a floor is worth enforcing where the purge job cannot bypass it. The cost of that choice
    is a second source of truth, so the two are pinned to each other here rather than hoped about.
    """
    import importlib.util

    path = VERSIONS / "0014_lawful_delete_hatches.py"
    spec = importlib.util.spec_from_file_location("m0014", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.RETENTION_DAYS == 1095, "36 months is 1095 days"

    register = RETENTION_MD.read_text(encoding="utf-8")
    row = next(line for line in register.splitlines() if "`erasure_register`" in line)
    assert "36 months" in row, f"the register no longer says 36 months: {row[:90]}"


def test_a_subject_cannot_erase_the_proof_of_their_own_erasure() -> None:
    """The one store that deliberately ignores the subject-erasure hatch, and why.

    `erasure_register` is the evidence that the subject's request was carried out. Honouring
    `docagent.subject_erasure` there would let an erasure destroy the record that it happened,
    which is the opposite of accountability (art. 5(2), art. 24). Decided in `0014`, not inherited
    from the neighbouring trigger - which is what the register has to say, since the same mechanism
    produces the opposite default for `run_events`.
    """
    # Read the EMITTED sql, not the source: the source carries f-string placeholders, so a text
    # grep would pass on `{GUC_RETENTION_PURGE}` without ever checking what it expands to.
    from helpers import record_chain

    # The LAST definition wins: `0004_rights` creates the original and `0014` replaces it, and
    # `CREATE OR REPLACE` means the final one in chain order is what a database ends up with.
    bodies = [
        statement
        for statement in (str(s) for s in record_chain().statements)
        if "CREATE OR REPLACE FUNCTION erasure_register_no_delete()" in statement
    ]
    assert len(bodies) == 2, f"expected 0004's original and 0014's replacement, got {len(bodies)}"
    body = bodies[-1]
    assert "docagent.retention_purge" in body, "the purge cannot honour the 36-month row"
    assert "docagent.subject_erasure" not in body, "a subject must not be able to erase the proof"
    assert "verified_at IS NULL" in body, "an unverified entry is an open obligation"

    # Whitespace-normalised: the register is hard-wrapped prose, so a phrase that reads as one
    # sentence can be split across a line break.
    erasure = " ".join(ERASURE_MD.read_text(encoding="utf-8").split())
    assert "never `subject_erasure`" in erasure, "the register does not record the decision"
    assert "cannot erase the record that their own erasure was performed" in erasure


def test_the_two_lawful_delete_hatches_are_documented_in_the_register() -> None:
    """Art. 17 was impossible until `0014`; the register claimed otherwise and must now be right.

    The `agui_event_journal` row asserted the delete "runs with `docagent.retention_purge` set,
    the same lawful exit `audit_log` uses" while the trigger was an unconditional refusal - a
    claim written from a migration docstring rather than from the DDL. An erasure adapter reads
    this file, so the GUC contract has to be stated here or the fix is inert.
    """
    erasure = ERASURE_MD.read_text(encoding="utf-8")
    assert "docagent.subject_erasure" in erasure, "the erasure hatch is undocumented"
    assert "transaction-local" in erasure, "the hatch must not be left ambient"
    assert "refused, not silently skipped" in erasure, "the failure mode is not stated"


def test_the_export_manifest_expiry_has_a_named_populator() -> None:
    """`ExportManifest.expires_at` was nullable with nothing writing it.

    A nullable expiry that nothing populates is an object with no end of life, which art. 5(1)(e)
    does not allow. The register must therefore name what populates it, or the gap simply moves
    from the code to the documentation.
    """
    register = RETENTION_MD.read_text(encoding="utf-8")
    assert "ExportManifest.expires_at" in register, "the expiry field is not registered"
    section = register.split("ExportManifest.expires_at", 1)[1][:1200]
    assert "build_manifest" in section, "nothing is named as the populator"
    assert "7 days" in section, "the clock is not stated"
