"""Logging formatter for migrations: a correlation id and never a row value.

Alembic's default formatter has no correlation id, and SQLAlchemy's engine logger would echo
statements with bound parameters. Parameters can be document content or an identity, so the
engine logger stays at WARNING (alembic.ini) and this formatter only guarantees that every
line carries the correlation id the operator used to launch the migration.
"""

from __future__ import annotations

import logging
import os
import uuid

_FALLBACK_CORRELATION_ID = "00000000-0000-0000-0000-000000000000"


def resolve_correlation_id() -> str:
    """Correlation id from the environment, or a fresh one. Never derived from identity."""
    raw = os.environ.get("CORRELATION_ID", "").strip()
    if not raw:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        # An unparsable value is not propagated: it could be arbitrary operator text.
        return _FALLBACK_CORRELATION_ID


class CorrelationFormatter(logging.Formatter):
    """Injects correlation_id so the format string in alembic.ini always resolves."""

    _correlation_id = resolve_correlation_id()

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = self._correlation_id
        return super().format(record)
