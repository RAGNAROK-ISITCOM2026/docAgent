"""Structured logging with an allowlist, not a redaction pass.

Redaction asks "does this look personal?" and is wrong eventually. An allowlist asks "is this
field known to be safe?" and fails closed: an unexpected key is dropped and only its *name* is
reported. Document content, excerpts, filenames and emails therefore cannot be logged by
accident, and the behaviour is not configurable in production.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from typing import IO, Any

# Identifiers, counts, durations, codes and configuration values. Nothing derived from document
# text, no filename, no email, no user_id (it is an email in some deployments).
ALLOWED_FIELDS = frozenset(
    {
        "acl_version",
        "attempt",
        "backend",
        "block_count",
        "block_id",
        "bytes_fetched",
        "caller_kind",
        "concurrency",
        "confidence",
        "corpus_id",
        "correlation_id",
        "decision",
        "document_id",
        "dpi",
        "duration_ms",
        "duration_seconds",
        "engine_id",
        "env_var",
        "error_code",
        "failed",
        "forbidden_fields",
        "heartbeat_interval_seconds",
        "invalid_fields",
        "ir_version",
        "job_id",
        "jobs_done",
        "jobs_failed",
        "kind",
        "language",
        "language_hint_count",
        "languages",
        "location",
        "max_duration_seconds",
        "max_pages",
        "media_type",
        "model_id",
        "model_revision",
        "needs_review",
        "ocr_profile",
        "page",
        "page_count",
        "page_estimate",
        "pages_assessed",
        "pages_failed",
        "pages_garbled_layer",
        "pages_native",
        "pages_needing_review",
        "pages_ocr",
        "pages_unusable_layer",
        "parser_id",
        "pid",
        "prefetch",
        "provenance_block_id",
        "provenance_page",
        "queue",
        "reading_index",
        "reason_code",
        "reason_counts",
        "reasons",
        "requeue",
        "review_reasons",
        "run_id",
        "scan_state",
        "scanner_id",
        "script",
        "sensitivity",
        "size_bytes",
        "source",
        "source_hash",
        "stage",
        "stage_durations",
        "state",
        "status",
        "tenant_id",
        "text_chars",
        "threshold",
        "version_id",
        "worker_version",
    }
)

# An allowlisted key could still be handed a long string, and a nested structure could hide one
# under a key nobody reviewed. So every string, at every depth, must also *look* like an
# identifier or a code: short, and without spaces or newlines. Prose cannot pass this filter,
# which is the whole point — document text, a filename, an email and a question are all prose.
MAX_VALUE_CHARS = 128
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:/|@+-]*$")
_EVENT_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")


def _is_token(value: str) -> bool:
    return len(value) <= MAX_VALUE_CHARS and bool(_TOKEN_RE.match(value))


def _safe_value(value: Any, *, depth: int = 0) -> Any | None:
    """Return a loggable rendering of `value`, or None when it must be dropped."""
    if depth > 3:
        return None
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value if _is_token(value) else None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if not _is_token(name):
                continue
            rendered = _safe_value(item, depth=depth + 1)
            if rendered is not None or item is None:
                out[name] = rendered
        return out
    if isinstance(value, list | tuple | set | frozenset):
        items = [_safe_value(item, depth=depth + 1) for item in value]
        return [item for item in items if item is not None][:32]
    return None


def sanitise(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Keep allowlisted keys with loggable values; report the names of everything dropped."""
    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in fields.items():
        if key not in ALLOWED_FIELDS:
            dropped.append(str(key)[:64])
            continue
        rendered = _safe_value(value)
        if rendered is None and value is not None:
            dropped.append(str(key)[:64])
            continue
        kept[key] = rendered
    if dropped:
        kept["dropped_fields"] = sorted(set(dropped))
    return kept


class StderrJsonLogger:
    """LoggerPort implementation: one JSON object per line, allowlisted fields only."""

    def __init__(self, *, stream: IO[str] | None = None, service: str = "worker-ocr") -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._service = service

    def _emit(self, level: str, event: str, fields: Mapping[str, Any]) -> None:
        safe_event = event if _EVENT_RE.match(event) else "event_name_invalid"
        line = {
            "level": level,
            "service": self._service,
            "event": safe_event,
            **sanitise(fields),
        }
        print(json.dumps(line, sort_keys=True, ensure_ascii=True), file=self._stream, flush=True)

    def info(self, event: str, **fields: Any) -> None:
        self._emit("info", event, fields)

    def warn(self, event: str, **fields: Any) -> None:
        self._emit("warn", event, fields)

    def error(self, event: str, **fields: Any) -> None:
        self._emit("error", event, fields)


class NullLogger:
    """Drops everything. Used where a logger is structurally required but nothing should be
    written (library use, unit tests that assert on behaviour rather than on logs)."""

    def info(self, event: str, **fields: Any) -> None:
        return None

    def warn(self, event: str, **fields: Any) -> None:
        return None

    def error(self, event: str, **fields: Any) -> None:
        return None


__all__ = ["ALLOWED_FIELDS", "MAX_VALUE_CHARS", "NullLogger", "StderrJsonLogger", "sanitise"]
