"""Shared helpers for the migration tests.

They live here rather than in `conftest.py` so test modules can import them directly under
pytest's importlib mode - the same arrangement `services/api/tests/factories.py` uses.
"""

from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    """Walk up to the directory that holds `packages/contracts`, rather than counting parents.

    This was `parents[2]`, and the move of `db/` to `packages/db/` broke it: one extra directory
    level made it resolve to `<repo>/packages`, so every path built from it gained a phantom
    segment and three tests failed on
    `FileNotFoundError: .../packages/packages/contracts/openapi/api-v1.yaml`.

    A fixed parent count encodes this file's depth in the tree, which is a fact about the layout
    and not about the tests. Searching for a sentinel encodes what the root actually *is*, so the
    next move costs nothing. `packages/contracts` is the sentinel because it is the contract
    source of truth these tests read; `.git` would also work but is absent in an exported tree.
    """
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "packages" / "contracts").is_dir():
            return candidate
    raise RuntimeError("repository root not found: no ancestor contains packages/contracts")


REPO_ROOT = _repo_root()
# Derived from this file's own location rather than spelled out relative to the root, so the
# suite cannot disagree with the tree it is sitting in: `tests/` and `migrations/` are siblings
# under `packages/db/` and stay siblings wherever that directory is moved to next.
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
VERSIONS = MIGRATIONS / "versions"
# The retention and erasure registers. Exported so no test spells the path itself: they were
# each written as `REPO_ROOT / "db" / "schema"`, and the move left every one of those pointing at
# a directory that no longer exists.
SCHEMA = Path(__file__).resolve().parents[1] / "schema"


class RecordingOp:
    """Stands in for `alembic.op`, capturing every statement instead of executing it."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: object) -> None:
        self.statements.append(str(sql))

    @property
    def sql(self) -> str:
        return "\n".join(self.statements)

    def normalised(self) -> list[str]:
        return [" ".join(statement.split()) for statement in self.statements]

    def matching(self, *fragments: str) -> list[str]:
        return [
            statement
            for statement in self.normalised()
            if all(fragment.lower() in statement.lower() for fragment in fragments)
        ]


class ColumnRecordingOp(RecordingOp):
    """Records table and column *names* as the migrations declare them, executing nothing.

    `RecordingAlembicOp` in `test_migration_chain.py` keeps table names and discards columns,
    which is all its own assertions need. This one keeps the columns, because the verification
    queries in `../schema/erasure.md` reference them by name and nothing had ever checked that
    those names exist.

    Only real `sa.Column` objects are counted: a `CheckConstraint` passed to the same call also
    carries a `.name`, and admitting those would make an unknown column look known - the failure
    direction that matters, since this inventory is used to *reject* unknown identifiers.
    """

    def __init__(self) -> None:
        super().__init__()
        self.tables: dict[str, set[str]] = {}
        self.check_conditions: list[tuple[str, str]] = []

    @staticmethod
    def _column_name(obj: object) -> str | None:
        if type(obj).__name__ != "Column":
            return None
        name = getattr(obj, "name", None)
        return name if isinstance(name, str) else None

    def create_table(self, name: str, *args: object, **kwargs: object) -> None:
        columns = {n for n in (self._column_name(a) for a in args) if n}
        self.tables.setdefault(name, set()).update(columns)
        # Table-level CheckConstraints arrive in the same *args. They are where almost every
        # CHECK in this chain is written, so a scan that only read `create_check_constraint`
        # would miss them - and missing them is how an uncompilable pattern survived review.
        for arg in args:
            if type(arg).__name__ == "CheckConstraint":
                self.check_conditions.append((name, str(getattr(arg, "sqltext", ""))))

    def create_check_constraint(
        self, name: str, table: str = "", condition: object = "", *a: object, **kw: object
    ) -> None:
        self.check_conditions.append((table, str(condition)))

    def execute(self, sql: object) -> None:
        """Raw SQL is also a path a CHECK can be added by, so it is recorded for scanning too."""
        super().execute(sql)

    def add_column(self, table: str, column: object, *args: object, **kwargs: object) -> None:
        name = self._column_name(column)
        if name:
            self.tables.setdefault(table, set()).add(name)

    def __getattr__(self, _name: str):  # type: ignore[no-untyped-def]
        """Every other DDL entry point is a no-op: this helper only builds an inventory."""
        return lambda *args, **kwargs: None


def schema_inventory() -> dict[str, set[str]]:
    """`table -> column names`, built by executing every `upgrade()` with the DDL recorded.

    This is the closest thing to the real schema that needs no database, and it is what lets the
    register's verification queries be checked for identifiers that do not exist. A live
    round-trip against a cluster remains a separate, additional gate - not replaced by this one.
    """
    return record_chain().tables


def record_chain() -> ColumnRecordingOp:
    """Execute every `upgrade()` against one recorder and return it.

    Exposed separately from `schema_inventory()` because the recorder carries more than the
    column inventory: `check_conditions` is what lets a test scan every CHECK the chain actually
    applies, rather than grepping the source and tripping over a condition quoted in a docstring.
    """
    import importlib.util
    import sys

    migrations = str(MIGRATIONS)
    if migrations not in sys.path:
        sys.path.insert(0, migrations)

    # `idshape` and `tenancy_rls` each bind their own module-level `op`, so patching the
    # migration's alias is not enough: a revision that calls a helper rather than `op` directly
    # (as `0014` does for the append-only guard) would reach the real alembic proxy.
    import idshape
    import tenancy_rls

    recorder = ColumnRecordingOp()
    tenancy_rls.op = recorder  # type: ignore[attr-defined]
    neutralised = (
        "enable_tenant_rls",
        "drop_tenant_rls",
        "create_app_roles",
        "drop_app_roles",
        "append_only",
        "drop_append_only",
        "grant",
    )
    for path in sorted(VERSIONS.glob("[0-9][0-9][0-9][0-9]_*.py")):
        spec = importlib.util.spec_from_file_location(f"inventory_{path.stem}", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.op = recorder  # type: ignore[attr-defined]
        idshape.op = recorder  # type: ignore[attr-defined]
        for name in neutralised:
            if hasattr(module, name):
                setattr(module, name, lambda *a, **kw: None)
        module.upgrade()
    return recorder
