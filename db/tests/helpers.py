"""Shared helpers for the migration tests.

They live here rather than in `conftest.py` so test modules can import them directly under
pytest's importlib mode - the same arrangement `services/api/tests/factories.py` uses.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "db" / "migrations"
VERSIONS = MIGRATIONS / "versions"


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
