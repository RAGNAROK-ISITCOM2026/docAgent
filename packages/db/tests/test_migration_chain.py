"""The migration chain, and the one property that matters most about it: every table a migration
creates is put behind row-level security in the same migration.

`scripts/migrate-check.sh` already gates the chain and the privacy declarations, but it is a bash
script that runs in no Python suite and `db/` was in no CI Python loop at all. These tests run the
same obligations where the rest of the project's tests run, and the RLS-coverage test below goes
further than the shell gate: it **executes** each `upgrade()` against a recording `op`, so a table
created without isolation fails regardless of how the call was written.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

import pytest
from helpers import REPO_ROOT, SCHEMA, VERSIONS, RecordingOp

# Mirrors db/migrations/README.md section 3 and scripts/migrate-check.sh.
REQUIRED_LABELS = (
    "Purpose:",
    "Tables and columns:",
    "Personal data:",
    "Retention:",
    "Erasure:",
    "Tenant isolation:",
    "Expand/contract phase:",
    "Rollback plan:",
)


class RecordingAlembicOp(RecordingOp):
    """Captures the DDL calls a migration makes, executing none of them."""

    def __init__(self) -> None:
        super().__init__()
        self.tables_created: list[str] = []
        self.tables_dropped: list[str] = []
        self.indexes: list[str] = []
        self.checks: list[tuple[str, str, str]] = []

    def create_table(self, name: str, *args: object, **kwargs: object) -> None:
        self.tables_created.append(name)

    def drop_table(self, name: str, *args: object, **kwargs: object) -> None:
        self.tables_dropped.append(name)

    def create_index(self, name: str, table: str = "", *args: object, **kwargs: object) -> None:
        self.indexes.append(name)

    def drop_index(self, name: str, *args: object, **kwargs: object) -> None:
        pass

    def create_check_constraint(
        self, name: str, table: str = "", condition: object = "", *a: object, **kw: object
    ) -> None:
        self.checks.append((table, name, str(condition)))

    def create_foreign_key(self, *args: object, **kwargs: object) -> None:
        pass

    def drop_constraint(self, *args: object, **kwargs: object) -> None:
        pass

    def add_column(self, *args: object, **kwargs: object) -> None:
        pass

    def drop_column(self, *args: object, **kwargs: object) -> None:
        pass

    def alter_column(self, *args: object, **kwargs: object) -> None:
        pass


def load_migration(path: Path):  # type: ignore[no-untyped-def]
    """Import a revision module the way Alembic does: by path, with `migrations/` importable."""
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_upgrade(path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Execute `upgrade()` with every DDL entry point recorded instead of performed."""
    module = load_migration(path)
    recorder = RecordingAlembicOp()
    rls_enabled: list[str] = []
    appended: list[str] = []
    grants: list[tuple[str, str, str]] = []

    monkeypatch.setattr(module, "op", recorder, raising=False)
    # idshape and tenancy_rls each bind their own module-level `op`, so the migration's alias is
    # not enough: a revision that goes through a helper rather than `op` directly - as `0014`
    # does for the append-only guard - would otherwise reach the real alembic proxy.
    import idshape
    import tenancy_rls

    monkeypatch.setattr(idshape, "op", recorder, raising=False)
    monkeypatch.setattr(tenancy_rls, "op", recorder, raising=False)
    monkeypatch.setattr(
        module, "enable_tenant_rls", lambda table, tenant_column="tenant_id": rls_enabled.append(table), raising=False
    )
    monkeypatch.setattr(module, "drop_tenant_rls", lambda table: None, raising=False)
    monkeypatch.setattr(module, "create_app_roles", lambda: None, raising=False)
    monkeypatch.setattr(
        module,
        "append_only",
        # `expiry_column` is optional and keyword-passed by `0007`; accept it rather than
        # constraining the helper's signature to what this recorder happens to expect.
        lambda table, key, expiry_column=None: appended.append(table),
        raising=False,
    )
    monkeypatch.setattr(module, "drop_append_only", lambda table: None, raising=False)
    monkeypatch.setattr(
        module, "grant", lambda table, role, privileges: grants.append((table, role, privileges)), raising=False
    )
    module.upgrade()
    return module, recorder, rls_enabled, appended, grants


# --------------------------------------------------------------------------- chain integrity

def test_there_is_at_least_one_migration(version_files) -> None:  # type: ignore[no-untyped-def]
    """Guards the guard: a glob that silently matched nothing would make every test below pass."""
    assert len(version_files) >= 7


def test_every_revision_declares_its_identity(version_files) -> None:  # type: ignore[no-untyped-def]
    for path in version_files:
        module = load_migration(path)
        assert module.revision == path.stem, path.name
        assert hasattr(module, "down_revision")


def test_the_chain_has_one_root_and_one_head(version_files) -> None:  # type: ignore[no-untyped-def]
    """Two heads is a merge for a human to resolve; nothing here may guess at it."""
    revisions = {}
    for path in version_files:
        module = load_migration(path)
        revisions[module.revision] = module.down_revision
    roots = [rev for rev, down in revisions.items() if down is None]
    parents = {down for down in revisions.values() if down is not None}
    heads = [rev for rev in revisions if rev not in parents]
    assert len(roots) == 1, roots
    assert len(heads) == 1, heads


def test_every_down_revision_resolves(version_files) -> None:  # type: ignore[no-untyped-def]
    known = {load_migration(path).revision for path in version_files}
    for path in version_files:
        down = load_migration(path).down_revision
        assert down is None or down in known, path.name


def test_revision_numbering_is_contiguous_from_0001(version_files) -> None:  # type: ignore[no-untyped-def]
    numbers = sorted(int(path.stem.split("_", 1)[0]) for path in version_files)
    assert numbers == list(range(1, len(numbers) + 1))


def test_every_revision_is_named_in_the_house_shape(version_files) -> None:  # type: ignore[no-untyped-def]
    for path in version_files:
        assert re.fullmatch(r"[0-9]{4}_[a-z0-9_]+", path.stem), path.name


def test_every_revision_has_an_upgrade_and_a_downgrade(version_files) -> None:  # type: ignore[no-untyped-def]
    for path in version_files:
        module = load_migration(path)
        assert callable(module.upgrade), path.name
        assert callable(module.downgrade), path.name


# ------------------------------------------------------------------- isolation is the point

def test_every_table_a_migration_creates_is_put_behind_rls(  # type: ignore[no-untyped-def]
    version_files, monkeypatch
) -> None:
    """The database half of tenant isolation, verified by execution rather than by reading.

    A forgotten `WHERE tenant_id = :tenant_id` must not be able to return another tenant's row,
    and that is only true if every table is actually covered. A new table added without RLS fails
    here.
    """
    for path in version_files:
        _, recorder, rls_enabled, _, _ = run_upgrade(path, monkeypatch)
        missing = set(recorder.tables_created) - set(rls_enabled)
        assert not missing, f"{path.name} creates {sorted(missing)} without row-level security"


def test_no_migration_enables_rls_on_a_table_it_did_not_create(  # type: ignore[no-untyped-def]
    version_files, monkeypatch
) -> None:
    """Arming a policy on someone else's table hides which revision owns the isolation."""
    for path in version_files:
        _, recorder, rls_enabled, _, _ = run_upgrade(path, monkeypatch)
        assert set(rls_enabled) <= set(recorder.tables_created), path.name


def test_the_journals_are_append_only(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A journal that can be rewritten is not evidence.

    Two mechanisms, deliberately: `run_events` and `agui_event_journal` use the generic
    `tenancy_rls.append_only()` helper, which refuses every UPDATE and DELETE outright.
    `audit_log` needs one conditional exit - the retention purge, and only after the row's own
    `expires_at` - so `0006_audit_log` writes its own `audit_log_immutable()` trigger instead.
    Both are checked; neither table is allowed to be merely revoked-from.
    """
    appended_overall: set[str] = set()
    audit_trigger = False
    for path in version_files:
        _, recorder, _, appended, _ = run_upgrade(path, monkeypatch)
        appended_overall |= set(appended)
        if recorder.matching("create trigger audit_log_immutable_guard") or recorder.matching(
            "create or replace function audit_log_immutable()"
        ):
            audit_trigger = True

    assert {"run_events", "agui_event_journal"} <= appended_overall
    assert audit_trigger, "audit_log has no immutability trigger"


def test_the_audit_log_can_only_be_purged_after_its_own_expiry(  # type: ignore[no-untyped-def]
    version_files, monkeypatch
) -> None:
    """The 12-month duration is enforced by the database, not trusted to the sweeper."""
    for path in version_files:
        if path.stem != "0006_audit_log":
            continue
        _, recorder, _, _, _ = run_upgrade(path, monkeypatch)
        sql = recorder.sql.lower()
        # The only lawful removal names the purge setting AND the row's own expiry.
        assert "docagent.retention_purge" in sql
        assert "expires_at" in sql
        assert "update" in sql and "refused" in sql


def test_no_role_is_ever_granted_all(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for path in version_files:
        _, _, _, _, grants = run_upgrade(path, monkeypatch)
        for table, role, privileges in grants:
            assert "all" not in privileges.lower(), f"{path.name}: {table} -> {role}"


def test_every_grant_names_a_known_application_role(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import tenancy_rls

    for path in version_files:
        _, _, _, _, grants = run_upgrade(path, monkeypatch)
        for _, role, _ in grants:
            assert role in tenancy_rls.ALL_ROLES, f"{path.name}: unknown role"


# --------------------------------------------------------------------- privacy declarations

def test_every_revision_carries_all_eight_declarations(version_files) -> None:  # type: ignore[no-untyped-def]
    for path in version_files:
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
        for label in REQUIRED_LABELS:
            assert label in docstring, f"{path.name} is missing '{label}'"


def test_no_declaration_is_left_blank(version_files) -> None:  # type: ignore[no-untyped-def]
    """A label with nothing after it is an undeclared migration wearing a declaration."""
    for path in version_files:
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
        for label in REQUIRED_LABELS:
            after = docstring.split(label, 1)[1].strip()
            assert after and not after.startswith(tuple(REQUIRED_LABELS)), f"{path.name}: {label}"


def test_no_open_todo_survives_in_a_migration(version_files) -> None:  # type: ignore[no-untyped-def]
    """In particular TODO(retention) and TODO(erasure), which the scaffold inserts."""
    for path in version_files:
        text = path.read_text(encoding="utf-8")
        assert "TODO(" not in text, path.name


def test_a_revision_declaring_personal_data_is_cited_in_both_registers(version_files) -> None:  # type: ignore[no-untyped-def]
    """Retention AND erasure, never one. This is the "same change" rule, mechanically."""
    retention = (SCHEMA / "retention.md").read_text(encoding="utf-8")
    erasure = (SCHEMA / "erasure.md").read_text(encoding="utf-8")
    for path in version_files:
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
        declaration = docstring.split("Personal data:", 1)[1].split("Retention:", 1)[0]
        if "YES" not in declaration.upper():
            continue
        assert path.stem in retention, f"{path.name} not cited in db/schema/retention.md"
        assert path.stem in erasure, f"{path.name} not cited in db/schema/erasure.md"


def test_no_retention_declaration_says_indefinitely(version_files) -> None:  # type: ignore[no-untyped-def]
    """"Keep indefinitely" is not an end-of-life action and is not accepted."""
    for path in version_files:
        docstring = (ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or "").lower()
        retention = docstring.split("retention:", 1)[1].split("erasure:", 1)[0]
        for forbidden in ("indefinitely", "unlimited", "forever", "no expiry"):
            assert forbidden not in retention, f"{path.name}: {forbidden}"


def test_no_migration_contains_a_credential(version_files) -> None:  # type: ignore[no-untyped-def]
    """The DDL is committed: a password or a DSN in it would be committed too."""
    for path in version_files:
        text = path.read_text(encoding="utf-8").lower()
        for forbidden in ("postgres://", "postgresql://", "encrypted password", " identified by "):
            assert forbidden not in text, f"{path.name}: {forbidden}"


# ------------------------------------------------------------------------- cross-package drift

def test_the_event_journal_accepts_exactly_the_realtime_event_types() -> None:
    """A journal that cannot store an event the API emits silently drops a client's stream.

    Read from source rather than imported, so `db/` keeps no dependency on `services/api`.
    """
    migration = VERSIONS / "0007_agui_event_journal.py"
    declared = set(load_migration(migration).EVENT_TYPES)

    events_py = REPO_ROOT / "services" / "api" / "app" / "realtime" / "events.py"
    tree = ast.parse(events_py.read_text(encoding="utf-8"))
    enum_values: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "EventType":
            for statement in node.body:
                if isinstance(statement, ast.Assign) and isinstance(
                    statement.value, ast.Constant
                ):
                    enum_values.add(str(statement.value.value))
    assert enum_values, "EventType could not be read"
    assert declared == enum_values, f"drift: {declared ^ enum_values}"


def test_the_event_journal_retention_matches_the_privacy_retention_table() -> None:
    """The migration enforces 7 days in-row; `privacy/retention.py` must agree, or the purge drifts."""
    migration = VERSIONS / "0007_agui_event_journal.py"
    days = load_migration(migration).RETENTION_DAYS

    retention_py = REPO_ROOT / "services" / "api" / "app" / "privacy" / "retention.py"
    text = retention_py.read_text(encoding="utf-8")
    match = re.search(
        r'RetentionRule\("postgres\.agui_event_journal",\s*(\d+)\s*\*\s*_DAY', text
    )
    assert match, "postgres.agui_event_journal is not in RETENTION_TABLE"
    assert int(match.group(1)) == days


def test_the_event_journal_is_in_both_schema_registers() -> None:
    for name in ("retention.md", "erasure.md"):
        text = (SCHEMA / name).read_text(encoding="utf-8")
        assert "agui_event_journal" in text, name


# --------------------------------------------------------- ADR 0019: no uuid columns for ids

# The ids the API mints as opaque prefixed strings (`job-<32hex>`). ADR 0019's Consequences
# section: "nothing may store one in a `uuid` column". `tenant_id` and the `*_user_id` columns
# are NOT here — they are internal surrogate keys, and `tenant_id` carries the RLS predicate's
# `::uuid` cast. See db/migrations/idshape.py for that reasoning.
RESOURCE_ID_COLUMNS = frozenset(
    {
        "document_id",
        "version_id",
        "job_id",
        "run_id",
        "request_id",
        "correlation_id",
        "object_ref",
        "purge_run_id",
    }
)


def uuid_columns(path: Path) -> set[str]:
    src = path.read_text(encoding="utf-8")
    inline = re.findall(r'sa\.Column\(\s*"([a-z_]+)",\s*sa\.Uuid\(\)', src)
    multi = re.findall(r'sa\.Column\(\s*\n\s*"([a-z_]+)",\s*\n\s*sa\.Uuid\(\)', src)
    return set(inline) | set(multi)


def test_no_resource_id_is_stored_in_a_uuid_column(version_files) -> None:  # type: ignore[no-untyped-def]
    """ADR 0019. `job-0a1b...` cannot occupy a uuid column, and trimming the prefix to make it
    fit is exactly what the ADR forbids."""
    for path in version_files:
        offending = uuid_columns(path) & RESOURCE_ID_COLUMNS
        assert not offending, f"{path.name} stores {sorted(offending)} as uuid"


def test_every_resource_id_column_has_a_shape_check(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A text column with no CHECK accepts anything, including a filename."""
    for path in version_files:
        _, recorder, _, _, _ = run_upgrade(path, monkeypatch)
        src = path.read_text(encoding="utf-8")
        declared = {
            name
            for name in re.findall(r'sa\.Column\(\s*\n?\s*"([a-z_]+)",\s*\n?\s*sa\.Text\(\)', src)
            if name in RESOURCE_ID_COLUMNS
        }
        checked = {
            column
            for table, constraint, condition in recorder.checks
            for column in RESOURCE_ID_COLUMNS
            # A correlation id carries its own, wider constraint: it allows a dot and runs to
            # 128 chars, matching identity.py:_REQUEST_ID_PATTERN. Either shape counts as checked.
            if constraint
            in (f"{table}_{column}_is_resource_id", f"{table}_{column}_is_correlation_id")
        }
        assert declared <= checked, f"{path.name}: unchecked {sorted(declared - checked)}"


def test_the_shape_check_matches_the_contract_pattern() -> None:
    """The DB constraint and `components.schemas.ResourceId` must be the same shape."""
    import idshape

    contract = REPO_ROOT / "packages/contracts/openapi/api-v1.yaml"
    text = contract.read_text(encoding="utf-8")
    assert "^[A-Za-z0-9_-]+$" in text, "the contract's ResourceId pattern moved"
    assert idshape.RESOURCE_ID_PATTERN == "^[A-Za-z0-9_-]{1,64}$"


def test_no_resource_id_column_defaults_to_a_generated_uuid(version_files) -> None:  # type: ignore[no-untyped-def]
    """A `gen_random_uuid()` default on a text id column would insert a value its own CHECK
    rejects — and silently, on any insert that omitted the column. The API mints these ids."""
    for path in version_files:
        src = path.read_text(encoding="utf-8")
        for block in re.findall(r"sa\.Column\(\s*\n(?:[^\n]*\n)*?\s*\)", src):
            if "sa.Text()" in block and "gen_random_uuid" in block:
                raise AssertionError(f"{path.name}: {block[:80]}")


# ------------------------------------------------- a CHECK that compiles only when it is used

# PostgreSQL's regex engine refuses a bounded repetition above this, and finds out **lazily** -
# when the pattern is first executed, not when the constraint is created.
MAX_REGEX_REPETITION = 255


def test_no_applied_check_uses_a_regex_repetition_count_over_255() -> None:
    """`{1,256}` creates the table and then refuses every row. Measured, not theorised.

        select 'abc' ~ '^[A-Za-z0-9_./=-]{1,256}$';  ERROR: invalid repetition count(s)
        select 'abc' ~ '^[A-Za-z0-9_./=-]{1,255}$';  t

    `run_events_payload_is_ref` shipped with the first form, so `payload_ref` accepted NULL and
    nothing else. That is worse than a wrong bound: the column exists so a user's question can
    stay behind a pointer instead of being inlined, so a constraint that makes the pointer
    unwritable pushes the next writer toward putting the content in the row instead. A CHECK that
    is valid at DDL time and invalid at INSERT time is precisely the class of defect reading
    cannot find, which is why this asserts over the DDL the chain **applies**.

    Scanned from the recorder rather than from the source text deliberately: a migration may
    quote a rejected condition in its docstring to explain what it replaced, and a grep would
    fail on the explanation instead of the defect.
    """
    from helpers import record_chain

    recorder = record_chain()
    applied = [condition for _table, condition in recorder.check_conditions]
    applied += [str(statement) for statement in recorder.statements]
    assert len(applied) > 200, f"only {len(applied)} captured - the recorder missed conditions"

    offenders: list[str] = []
    for condition in applied:
        for match in re.finditer(r"\{(\d+)(?:,(\d+))?\}", condition):
            upper = int(match.group(2) or match.group(1))
            if upper > MAX_REGEX_REPETITION:
                offenders.append(f"{match.group(0)} in: {condition[:70]}")
    assert not offenders, "repetition count over 255 (fails on first INSERT): " + "; ".join(
        sorted(offenders)
    )


def test_a_ref_pattern_bounds_its_length_with_length_not_a_repetition_count() -> None:
    """The fix keeps 256 as the bound instead of narrowing it to 255 to suit the regex engine.

    Dropping to 255 would silently change a designed limit to accommodate an implementation
    detail. Moving the length out of the pattern keeps both properties: the character class is
    still enforced by the regex, the length by `length()`, which has no cap. `run_commands`
    already bounded its own ref that way, so the two siblings now agree.
    """
    from helpers import record_chain

    recorder = record_chain()
    conditions = [
        condition
        for _table, condition in recorder.check_conditions
        if "payload_ref" in condition
    ] + [str(s) for s in recorder.statements if "payload_ref" in str(s)]
    assert conditions, "no payload_ref condition found at all"

    for condition in conditions:
        if "~" not in condition:
            continue  # a pure length bound, as run_commands uses; nothing to check here
        assert "length(" in condition, f"a ref pattern with no length test: {condition[:80]}"
        assert "256}" not in condition, f"the repetition count came back: {condition[:80]}"


def test_a_filename_cannot_satisfy_the_resource_id_shape() -> None:
    """The shape is what stops a filename or an email becoming an identifier (ADR 0019)."""
    import idshape

    shape = re.compile(idshape.RESOURCE_ID_PATTERN)
    for rejected in ("invoice 2026.pdf", "jane.doe@example.com", "a/b", "x" * 65, ""):
        assert not shape.match(rejected), rejected
    for accepted in ("job-" + "a" * 32, "run-1", "doc-0A9f_-"):
        assert shape.match(accepted), accepted


def test_a_correlation_id_is_not_constrained_as_a_resource_id(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """It allows a dot and runs to 128 characters; the resource-id shape would reject both.

    A constraint stricter than the code it guards is not safety, it is a write failure on a
    request the API already accepted.
    """
    for path in version_files:
        _, recorder, _, _, _ = run_upgrade(path, monkeypatch)
        for table, constraint, _condition in recorder.checks:
            assert constraint != f"{table}_correlation_id_is_resource_id", path.name


def test_the_correlation_id_pattern_agrees_across_all_four_layers() -> None:
    """Edge, API, contract and database must accept exactly the same correlation ids.

    A correlation id crosses four boundaries and each one validates it independently: Caddy at
    the edge, `identity.normalise_correlation_id` in the API, the JSON Schema on the wire, and
    the CHECK in Postgres. If any one is stricter than the one before it, a request that was
    accepted upstream fails downstream — the DB CHECK was that defect once already. If any is
    looser, something upstream has stopped validating. Nothing guarded the agreement, so this
    reads the live value out of all four rather than restating any of them.
    """
    import idshape

    patterns: dict[str, str] = {"db": idshape.CORRELATION_ID_PATTERN}

    api = (REPO_ROOT / "services/api/app/core/identity.py").read_text(encoding="utf-8")
    match = re.search(r'_REQUEST_ID_PATTERN: Final = re\.compile\(r"([^"]+)"\)', api)
    assert match, "the API's request-id pattern moved"
    patterns["api"] = match.group(1)

    for name in ("identity.json", "error.json"):
        schema = json.loads(
            (REPO_ROOT / "packages/contracts/schemas/common" / name).read_text(encoding="utf-8")
        )
        declared = schema["properties"]["correlation_id"]
        patterns[f"contract:{name}"] = declared["pattern"]
        # The bounds must agree with the pattern, or the two disagree inside one declaration.
        assert declared["minLength"] == 8 and declared["maxLength"] == 128, name

    caddy = REPO_ROOT / "apps/edge-auth/caddy/snippets/identity.caddy"
    if caddy.exists():
        edge = re.search(r"header_regexp X-Request-Id (\S+)", caddy.read_text(encoding="utf-8"))
        assert edge, "the edge no longer validates X-Request-Id"
        patterns["edge"] = edge.group(1)

    assert len(set(patterns.values())) == 1, patterns


def test_a_real_correlation_id_satisfies_the_db_constraint() -> None:
    """`cid-<32hex>` is 36 chars; an edge-supplied id may carry dots and reach 128."""
    import idshape

    shape = re.compile(idshape.CORRELATION_ID_PATTERN)
    for accepted in ("cid-" + "a" * 32, "trace.span.0a1b2c3d", "x" * 128, "abcdefgh"):
        assert shape.match(accepted), accepted
    for rejected in ("short", "has space 123", "x" * 129, "semi;colon123"):
        assert not shape.match(rejected), rejected


def test_every_table_a_migration_creates_is_in_both_registers(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """CLAUDE.md section 8, mechanically: "any new store appears in the retention and erasure
    tables" — unconditionally, not only when it declares personal data.

    The weaker citation test above only fires on `Personal data: YES`, which would let a table
    like `run_claims` or `tenants` be added with no row in either register. A store with no
    retention row has no end-of-life action, and a store with no erasure row is a store an
    erasure request silently skips — which is exactly how five store families went unregistered
    until they were found by hand.
    """
    retention = (SCHEMA / "retention.md").read_text(encoding="utf-8")
    erasure = (SCHEMA / "erasure.md").read_text(encoding="utf-8")
    for path in version_files:
        _, recorder, _, _, _ = run_upgrade(path, monkeypatch)
        for table in recorder.tables_created:
            assert f"`{table}`" in retention, f"{path.name}: {table} missing from retention.md"
            assert f"`{table}`" in erasure, f"{path.name}: {table} missing from erasure.md"


def test_the_run_lease_holder_cannot_be_a_person(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """`run_claims.holder` is a worker service identity. The CHECK is what keeps the table
    free of personal data, and therefore what keeps its retention row an operational one."""
    for path in version_files:
        if path.stem != "0010_run_claims":
            continue
        module = load_migration(path)
        shape = re.compile(module.SERVICE_ID_SHAPE)
        for accepted in ("worker-agent-3", "worker-ocr", "svc-agent"):
            assert shape.match(accepted), accepted
        # A pseudonymous user id, an email and a uuid must all be unrepresentable here.
        for rejected in ("user-1", "U7", "jane@example.com", "3f2504e0-4f89-11d3-9a0c-0305e82c3301"):
            assert not shape.match(rejected), rejected
        return
    raise AssertionError("0010_run_claims not found")


def test_a_worker_cannot_write_the_tables_that_decide_access(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """`run_documents` and `run_claims` are read-only for the worker role, deliberately.

    A worker that could insert into `run_documents` could add a document to a run's authorised
    set and so grant itself access to a document the caller was never authorised for — which is
    the exact over-grant that table exists to close. A worker that could write `run_claims`
    could award itself a run the ledger never granted it. `document_acl` is the same argument.
    """
    read_only_for_worker = {"run_documents", "run_claims", "document_acl"}
    seen: set[str] = set()
    for path in version_files:
        _, _, _, _, grants = run_upgrade(path, monkeypatch)
        for table, role, privileges in grants:
            if table not in read_only_for_worker or role != "docagent_worker":
                continue
            seen.add(table)
            granted = {word.strip().upper() for word in privileges.split(",")}
            assert granted == {"SELECT"}, f"{table}: worker holds {sorted(granted)}"
    assert seen == read_only_for_worker, f"never checked: {sorted(read_only_for_worker - seen)}"


def test_the_run_authorisation_set_is_searchable_from_the_document_side(  # type: ignore[no-untyped-def]
    version_files, monkeypatch
) -> None:
    """The erasure sweep asks "which runs touched this document?".

    The primary key leads with `run_id`, so it cannot serve that question. Without a
    document-leading index the sweep is a scan, and a reference table that is expensive to
    search from the document side is one an erasure quietly skips.
    """
    for path in version_files:
        if path.stem != "0011_run_documents":
            continue
        _, recorder, _, _, _ = run_upgrade(path, monkeypatch)
        assert "run_documents_document_idx" in recorder.indexes
        return
    raise AssertionError("0011_run_documents not found")


def test_the_document_lifecycle_column_matches_ResourceState_exactly() -> None:
    """`documents.lifecycle_state` is what `AclRecord.state` reads, so the two must agree.

    This column exists because there was nowhere for a lifecycle state to be read from, which
    left `quarantine_state` as the nearest-looking candidate — and casting that would raise on
    three of its five values and be quietly wrong on the two it survived. A wrong state reaching
    an access or erasure decision is the hazard, so the vocabularies are pinned to each other
    here rather than restated and hoped about.
    """
    migration = load_migration(VERSIONS / "0002_documents.py")
    acl = (REPO_ROOT / "services/api/app/policy/acl.py").read_text(encoding="utf-8")
    block = acl.split("class ResourceState(StrEnum):", 1)[1].split("\n\n", 1)[0]
    enum_values = set(re.findall(r'=\s*"([a-z_]+)"', block))
    assert enum_values, "ResourceState could not be read"
    assert set(migration.LIFECYCLE_STATES) == enum_values, (
        f"drift: {set(migration.LIFECYCLE_STATES) ^ enum_values}"
    )


def test_the_scan_state_and_the_lifecycle_state_are_different_vocabularies() -> None:
    """Three of the scan's five values are not lifecycle states at all. Keeping the two
    vocabularies provably distinct is what stops one being substituted for the other."""
    migration = load_migration(VERSIONS / "0002_documents.py")
    scan = set(migration.QUARANTINE_STATES)
    lifecycle = set(migration.LIFECYCLE_STATES)
    assert scan - lifecycle == {"clean", "infected", "scan_unavailable"}
    # And `clean` — the value that means "the scan passed" — is not a readable lifecycle state,
    # because passing a scan is not the same thing as being readable.
    assert "clean" not in lifecycle


def test_a_readable_document_must_have_passed_its_scan(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The constraint that stops the two states drifting into an authorising combination."""
    for path in version_files:
        if path.stem != "0002_documents":
            continue
        src = path.read_text(encoding="utf-8")
        assert "documents_readable_requires_clean_scan" in src
        assert "documents_erased_is_consistent" in src
        return
    raise AssertionError("0002_documents not found")


def test_0022_rolls_back_everything_it_creates(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollback plan says `downgrade` drops the table; the erasure key's index goes with it."""
    module, recorder, rls_enabled, _, grants = run_upgrade(
        VERSIONS / "0022_export_artifacts.py", monkeypatch
    )
    assert recorder.tables_created == ["export_artifacts"]
    assert rls_enabled == ["export_artifacts"]
    # The subject-erasure key is indexed: a subject erasure deletes by it across the tenant.
    assert "export_artifacts_requester_idx" in recorder.indexes
    # API only: the export worker reaches the table through /internal/v1/exports.
    assert [(table, privileges) for table, _, privileges in grants] == [
        ("export_artifacts", "SELECT, INSERT, UPDATE, DELETE")
    ]

    module.downgrade()

    assert recorder.tables_dropped == ["export_artifacts"]


def test_every_revision_downgrades_after_upgrading(version_files, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Every rollback plan is executable code, not prose: `downgrade()` runs to completion.

    Recorded, not executed, so this proves the downgrade reaches only DDL entry points and helpers
    that exist; the data guards inside it (`RAISE EXCEPTION` blocks) are proven against a real
    database by `scripts/migrate-check.sh`.
    """
    for path in version_files:
        module, *_ = run_upgrade(path, monkeypatch)
        module.downgrade()


def test_every_revision_id_fits_the_alembic_version_column(version_files) -> None:  # type: ignore[no-untyped-def]
    """`alembic_version.version_num` is VARCHAR(32). A longer id passes every offline check and
    fails only on a real database, at the UPDATE that records it: the 2026-12-06 deploy of
    `0020_run_command_payload_and_activations` (40 characters) was rolled back for exactly that.
    """
    for path in version_files:
        module = load_migration(path)
        assert len(module.revision) <= 32, f"{path.name}: revision id longer than 32 characters"
