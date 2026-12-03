"""Alembic environment for DocAgent.

Rules this file enforces, not merely documents:

* ``DATABASE_URL`` is resolved **by name at runtime**. It is never written into alembic.ini,
  never logged, and never included in an exception message.
* Migrations are hand-written, so there is no ``target_metadata`` and autogenerate is not
  available. A diff against a live database is not a review.
* Every migration runs with a ``lock_timeout`` and a ``statement_timeout`` so long DDL fails
  fast instead of stalling the API plane, and with a single transaction per migration.
* Exactly one head. Two heads is a merge a human resolves; this file refuses to guess.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from migration_logging import resolve_correlation_id

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Hand-written migrations only: nothing to autogenerate against.
target_metadata = None

CORRELATION_ID = resolve_correlation_id()

# Bounded DDL. A migration that cannot take its lock in 5 s yields to the API rather than
# queueing behind it; 15 min is the ceiling for a single statement.
LOCK_TIMEOUT_MS = int(os.environ.get("MIGRATION_LOCK_TIMEOUT_MS", "5000"))
STATEMENT_TIMEOUT_MS = int(os.environ.get("MIGRATION_STATEMENT_TIMEOUT_MS", "900000"))
CONNECT_TIMEOUT_SECONDS = int(os.environ.get("MIGRATION_CONNECT_TIMEOUT_SECONDS", "10"))


def _database_url() -> str:
    """Return DATABASE_URL, or fail closed naming only the variable."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. The migration refuses to guess a target; set the "
            "variable in the environment (the value is never logged)."
        )
    return url


def _session_setup() -> list[str]:
    return [
        f"SET lock_timeout = '{LOCK_TIMEOUT_MS}ms'",
        f"SET statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'",
        "SET idle_in_transaction_session_timeout = '60s'",
        f"SET application_name = 'docagent-migrate/{CORRELATION_ID}'",
    ]


def run_migrations_offline() -> None:
    """Emit SQL to stdout for review. Used to produce the operator's apply script."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        transaction_per_migration=True,
        compare_type=False,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _database_url()

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        # One connection, no pooling: a migration run is short-lived and must not hold
        # slots that belong to the API inside the 1 GB PostgreSQL budget (db/queries/pool.md).
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )

    with connectable.connect() as connection:
        for statement in _session_setup():
            connection.exec_driver_sql(statement)
        # Commit the session setup before Alembic opens its own transactions. Without this the
        # SETs leave an open transaction that Alembic cannot own, so every migration's DDL is
        # rolled back when the connection closes -- a silent no-op that still logs success.
        # SET (not SET LOCAL) is session-scoped, so the timeouts survive the commit.
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transaction_per_migration=True,
            compare_type=False,
        )
        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
