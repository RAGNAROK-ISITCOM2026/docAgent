"""The only log fields that may ever be emitted.

This is an **allowlist**, not a denylist: a field whose name is not listed here is dropped, not
truncated and not renamed. That is what makes "we never log document content" a property of the
code rather than a promise. Redaction (see `redaction.py`) runs afterwards as a second net over the
values of the fields that did pass.

Adding a field here is a reviewed decision: it must be an identifier, a count, a duration, a
stable code or a boolean — never free text, never anything a user or a document supplied.
"""

from __future__ import annotations

from typing import Final

# Identifiers and audit scope.
_SCOPE: Final[frozenset[str]] = frozenset(
    {
        "tenant_id",
        "user_id",  # pseudonymous; `identity.forwarded_identity` refuses an email here
        "service_id",
        "job_id",
        "run_id",
        "request_id",
        "correlation_id",
        "trace_id",
        "span_id",
        "acl_version",
        "corpus_id",
        "document_id",
        "version_id",
        "chunk_id",
        "upload_id",
        "export_id",
        "structure_id",
        "template_id",
        "command_id",
        "sequence",
    }
)

# What happened, as codes and counts.
_OUTCOME: Final[frozenset[str]] = frozenset(
    {
        "event",
        "level",
        "timestamp",
        "logger",
        "module",
        "code",
        "error_code",
        "reason_code",
        "decision",
        "outcome",
        "state",
        "kind",
        "action",
        "route",
        "method",
        "status_code",
        "duration_ms",
        "attempt",
        "retry_after_seconds",
        "retryable",
        "role_count",
        "result_count",
        "dropped_count",
        "connection_count",  # live sockets in the process; a count, never an identifier
        # Agent-run outputs and the LLM binding: counts and a boolean, never content.
        "section_count",
        "claim_count",
        "finding_count",
        "truncated",
        "llm_bound",
        "queue_depth",
        "page_count",
        "byte_count",
        "proof_count",
        "store",
        "scanner_state",
        "sensitivity",
        "progress",
        "step",
        "quota",
        "limit",
        "observed",
        "window_seconds",
        "setting",  # the NAME of a setting, never its value
        "secret_name",  # the NAME of a secret reference, never its value
        # The NAME(s) of an environment variable, never its value -- the same category as
        # `setting` and `secret_name`, and the vocabulary `worker-ocr` already logs in. Added
        # because a storage refusal is only actionable if it says which variable to check:
        # `composition.no_object_storage` and `document.upload.storage_refused` were having that
        # field dropped silently, which left a 403 indistinguishable from a missing object.
        "env_var",
        "field",  # the NAME of an offending field, never the value
        "missing",
        "required_any_of",
    }
)

# LLM observability: identifiers, model, tokens, duration, cost, error code. Nothing else.
_LLM: Final[frozenset[str]] = frozenset(
    {
        "provider",
        "model",
        "model_version",
        "region",
        "task_class",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "cost_micros",
        "breaker_state",
        "endpoint_host",  # host only: a full URL can carry a query string with content
    }
)

LOG_FIELD_ALLOWLIST: Final[frozenset[str]] = _SCOPE | _OUTCOME | _LLM

# Names that must never be accepted even if someone adds them to the sets above by accident.
# `test_log_allowlist.py` asserts the intersection is empty, so a careless edit fails the build.
FORBIDDEN_FIELD_NAMES: Final[frozenset[str]] = frozenset(
    {
        "content",
        "text",
        "body",
        "excerpt",
        "snippet",
        "passage",
        "chunk_text",
        "page_text",
        "prompt",
        "messages",
        "completion",
        "response",
        "answer",
        "question",
        "query",
        "subject",
        "note",
        "reason",
        "filename",
        "file_name",
        "path",
        "object_key",
        "email",
        "name",
        "full_name",
        "address",
        "phone",
        "cookie",
        "authorization",
        "api_key",
        "token",
        "secret",
        "password",
        "dsn",
        "url",
        "headers",
        "payload",
        "args",
        "exception",
        "traceback",
        "stack",
    }
)

MAX_VALUE_LENGTH: Final[int] = 128


def is_allowed(field_name: str) -> bool:
    return field_name in LOG_FIELD_ALLOWLIST and field_name not in FORBIDDEN_FIELD_NAMES


def filter_fields(fields: dict[str, object]) -> tuple[dict[str, object], int]:
    """Keep allowlisted scalar fields; return the survivors and how many were dropped.

    A non-scalar value is dropped even under an allowed name: a dict or an object could nest
    anything, and `repr()` on an ORM row is a content leak waiting to happen.
    """
    kept: dict[str, object] = {}
    dropped = 0
    for name, value in fields.items():
        if not is_allowed(name):
            dropped += 1
            continue
        if value is None or isinstance(value, (bool, int, float)):
            kept[name] = value
        elif isinstance(value, str):
            kept[name] = value[:MAX_VALUE_LENGTH]
        elif isinstance(value, (list, tuple, frozenset, set)) and all(
            isinstance(item, (str, int, float, bool)) for item in value
        ):
            kept[name] = ",".join(sorted(str(item)[:32] for item in value))[:MAX_VALUE_LENGTH]
        else:
            dropped += 1
    return kept, dropped


__all__ = [
    "FORBIDDEN_FIELD_NAMES",
    "LOG_FIELD_ALLOWLIST",
    "MAX_VALUE_LENGTH",
    "filter_fields",
    "is_allowed",
]
