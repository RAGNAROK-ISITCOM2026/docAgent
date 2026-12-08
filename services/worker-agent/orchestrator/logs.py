"""Structured logging with an allowlist, not a redaction pass.

Redaction asks "does this look personal?" and is wrong eventually. An allowlist asks "is this
field known to be safe?" and fails closed: an unexpected key is dropped and only its *name* is
reported. Claim statements, section bodies, chunk excerpts, prompts, responses, filenames and
emails therefore cannot be logged by accident, and the behaviour is not configurable.

Same discipline as `worker-ocr/worker_ocr/logs.py`, with this unit's own field set. Deliberately
duplicated rather than imported: `worker-ocr` is a different deployment unit and is not a
dependency of this one, and a shared allowlist would have to be the union of both, which is the
wrong direction for an allowlist.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from typing import IO, Any, Final

# Identifiers, counts, durations, codes and configuration values. Nothing derived from document
# text; no filename, no email, no `user_id` (it is an email in some deployments).
ALLOWED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        # --- scope and identity
        "acl_version",
        "caller_kind",
        "corpus_id",
        "correlation_id",
        "document_count",
        "job_id",
        "role_count",
        "run_id",
        "tenant_id",
        # --- plan and routing
        "executed_workflow",
        "plan_id",
        "plan_ref",
        "plan_step_count",
        "plan_version",
        "rationale_key",
        "stored_workflow",
        "step_count",
        "steps",
        "workflow",
        # --- run state
        "attempt",
        "duplicate",
        "failure_code",
        "node",
        "node_count",
        "requeue",
        "state_version",
        "status",
        "steps_used",
        "tool_calls_used",
        # --- review
        "needs_review",
        "rag_enabled",
        "review_reason_key",
        "review_required",
        "sensitivity",
        # --- counts produced by the graph
        "agent_step_count",
        "chunk_count",
        "chunk_count_after",
        "chunk_count_before",
        "claim_count",
        "finding_count",
        "query_count",
        "section_count",
        "written_section_count",
        # --- the agent step projection, namespaced by nodes._agent_log
        "abstained",
        "agent_abstained",
        "agent_checks_run",
        "agent_checks_skipped",
        "agent_citation_count",
        "agent_claim_count",
        "agent_contradicted",
        "agent_duration_ms",
        "agent_error_code",
        "agent_extracted",
        "agent_inferred",
        "agent_inferred_claim_count",
        "agent_kind",
        "agent_line_count",
        "agent_missing",
        "agent_needs_review",
        "agent_partial",
        "agent_reason_key",
        "agent_requires_human_review",
        "agent_retries",
        "agent_role",
        "agent_section_id",
        "agent_section_status",
        "agent_status",
        "agent_step",
        "agent_supported",
        "agent_tool_calls",
        "agent_uncited_sentences",
        "agent_unsupported",
        # --- limits and budgets
        "budget_max_cost_micros",
        "budget_max_graph_steps",
        "budget_max_tool_calls",
        "budget_run_timeout_seconds",
        "effective_max_graph_steps",
        "effective_max_tool_calls",
        "effective_run_timeout_s",
        "heartbeat_interval_seconds",
        "heartbeat_path_set",
        "max_attempts",
        "max_branches",
        "max_concurrent_runs",
        "max_graph_steps",
        "max_node_retries",
        "max_tool_calls",
        "prefetch",
        "run_timeout_seconds",
        # --- LLM calls: identifiers, model, tokens, duration, cost, code. Never content.
        "completion_tokens",
        "cost_micros",
        "duration_ms",
        "llm_bound",
        "llm_mode",
        "llm_refusal_code",
        "model",
        "prompt_tokens",
        "provider",
        "total_tokens",
        # --- lexical evidence fetch
        "block_count",
        "truncated",
        # --- diagnostics
        "branches",
        "dropped_fields",
        "engine",
        "env_var",
        "error_class",
        "error_code",
        "forbidden_fields",
        "invalid_fields",
        "location",
        "queue",
        # The export worker (export/entrypoint.py): identifiers and counters only.
        "export_id",
        "service_id",
        "exports_done",
        "exports_failed",
        "reason",
        "redelivered",
        "runs_done",
        "runs_failed",
        "stage",
        "step",
        "will_retry",
        # --- export
        "artifact_count",
        "byte_size",
        "citation_count",
        "content_hash",
        "export_version",
        "format",
        "locale",
        "manifest_id",
        "media_type",
        "page_count",
        "result_ref",
        "review_record_id",
        "rtl",
        "structure_id",
        "template_id",
        "unsupported_count",
        # --- assistant (orchestrator/assistant.py): ids, counts and codes, never a message.
        "action_dropped",
        "action_kept",
        "citations_dropped",
        "message_id",
        "replies_done",
        "replies_failed",
        "state",
    }
)

# A long value is the signature of content having reached a field name that is otherwise fine.
MAX_VALUE_CHARS: Final[int] = 200

_EVENT_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")


def _render(value: Any) -> Any:
    """Scalars pass through; everything else becomes a shape, never its content."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value if len(value) <= MAX_VALUE_CHARS else f"<{len(value)}_chars>"
    if isinstance(value, list | tuple | frozenset | set):
        rendered = [_render(item) for item in value]
        return rendered if len(rendered) <= 32 else f"<{len(rendered)}_items>"
    if isinstance(value, Mapping):
        return {str(key): _render(item) for key, item in sorted(value.items())}
    # An arbitrary object's repr can embed anything. Only its type name is kept.
    return f"<{type(value).__name__}>"


def sanitise(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Keep allowlisted keys, report the names of the rest. A value is never what decides."""
    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in fields.items():
        if key not in ALLOWED_FIELDS:
            dropped.append(key)
            continue
        kept[key] = _render(value)
    if dropped:
        kept["dropped_fields"] = sorted(set(dropped))
    return kept


class StderrJsonLogger:
    """LoggerPort implementation: one JSON object per line, allowlisted fields only."""

    def __init__(self, *, stream: IO[str] | None = None, service: str = "worker-agent") -> None:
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
    """Drops everything. For library use and tests that assert on behaviour, not on logs."""

    def info(self, event: str, **fields: Any) -> None:
        return None

    def warn(self, event: str, **fields: Any) -> None:
        return None

    def error(self, event: str, **fields: Any) -> None:
        return None


__all__ = [
    "ALLOWED_FIELDS",
    "MAX_VALUE_CHARS",
    "NullLogger",
    "StderrJsonLogger",
    "sanitise",
]
