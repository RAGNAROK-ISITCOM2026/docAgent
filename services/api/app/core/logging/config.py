"""Structured JSON logging: one handler, allowlist first, redaction second.

`log_line` is pure — it returns the dict that would be written — so the leak tests can assert on
the exact record without capturing a logger. `StructuredLogger` is the thin adapter that satisfies
`docagent_shared.LoggerPort`.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, Final

from ..context import optional_context
from .allowlist import filter_fields
from .redaction import redact_fields

LOGGER_NAME: Final = "docagent.api"
SECURITY_EVENTS: Final[frozenset[str]] = frozenset(
    {
        "identity.untrusted_peer",
        "identity.refused",  # tenancy unresolvable: no membership, ambiguous, or a refused claim
        "authz.denied",
        "acl.changed",  # an ACL version bump: never sampled away, it explains later denials
        "authz.breakglass.granted",
        "endpoint.refused",
        "tenant.isolation_violation",
        "privacy.access.blocked",
    }
)


def log_line(event: str, level: str = "INFO", /, **fields: object) -> dict[str, Any]:
    """Build the record that may be emitted. Unknown fields are dropped and only counted."""
    context = optional_context()
    merged: dict[str, object] = dict(context.log_fields()) if context is not None else {}
    merged.update(fields)
    kept, dropped = filter_fields(merged)
    kept = redact_fields(kept)

    record: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": level.upper(),
        "event": event,
        **kept,
    }
    if dropped:
        # The count is the signal that something tried to log an unlisted field; the names are
        # not recorded, because a name can itself be derived from content.
        record["dropped_count"] = dropped
    record.setdefault("correlation_id", "unbound")
    return record


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Exactly one handler, writing JSON to stdout. Idempotent."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level.upper())
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


class StructuredLogger:
    """Satisfies `docagent_shared.LoggerPort`; every call goes through the allowlist."""

    __slots__ = ("_logger", "_sampling_rate")

    def __init__(self, logger: logging.Logger | None = None, *, sampling_rate: float = 1.0) -> None:
        self._logger = logger or configure_logging()
        self._sampling_rate = sampling_rate

    def info(self, event: str, **fields: object) -> None:
        self._emit(logging.INFO, "INFO", event, fields)

    def warn(self, event: str, **fields: object) -> None:
        self._emit(logging.WARNING, "WARNING", event, fields)

    def error(self, event: str, **fields: object) -> None:
        self._emit(logging.ERROR, "ERROR", event, fields)

    def security(self, event: str, **fields: object) -> None:
        """Security events are never sampled: a denial must always leave a trace."""
        self._emit(logging.WARNING, "WARNING", event, fields, sampled=False)

    def _emit(
        self,
        numeric_level: int,
        level: str,
        event: str,
        fields: dict[str, object],
        *,
        sampled: bool = True,
    ) -> None:
        if sampled and numeric_level < logging.WARNING and not self._should_sample(event):
            return
        self._logger.log(
            numeric_level, json.dumps(log_line(event, level, **fields), sort_keys=True)
        )

    def _should_sample(self, event: str) -> bool:
        if self._sampling_rate >= 1.0 or event in SECURITY_EVENTS:
            return True
        # Deterministic per event name: a given low-value event is either kept or not, so sampling
        # cannot silently hide an intermittent failure path.
        return (hash(event) % 100) < int(self._sampling_rate * 100)


__all__ = ["LOGGER_NAME", "SECURITY_EVENTS", "StructuredLogger", "configure_logging", "log_line"]
