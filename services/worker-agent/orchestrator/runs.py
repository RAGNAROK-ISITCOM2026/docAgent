"""The `docagent.agent.runs` message, parsed defensively.

The queue carries references only (`packages/contracts/queues/agent.runs.json` plus the
`noContentFields` guard in `_queue-envelope.json`). This module re-enforces that at the consumer
side: a message carrying a content field is refused *before* pydantic ever sees it, because a
pydantic ValidationError echoes the rejected input and would copy a user question or a document
excerpt into a log line. Same reason `worker-ocr` hand-writes `worker_ocr/jobs.py` instead of
importing the generated model: the generated one cannot fail without quoting what it rejected.

Nothing here reads a forbidden value. Only field *names* are reported.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Self

from docagent_shared.ids import CorrelationId, DocumentId, RunId, TenantId
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import RunContractError
from .state import RunLimits

# Mirrors `_queue-envelope.json#/$defs/noContentFields`. A producer that adds one of these is
# broken; the delivery goes to the DLQ and the value is never read.
FORBIDDEN_FIELDS = frozenset(
    {
        "text",
        "content",
        "body",
        "excerpt",
        "passage",
        "passages",
        "prompt",
        "response",
        "completion",
        "question",
        "filename",
        "file_name",
        "email",
        "subject_text",
        "ocr_text",
    }
)

_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# agent.runs.json: `document_ids` has maxItems 100.
MAX_DOCUMENT_IDS = 100


def _reject_content_fields(payload: Mapping[str, Any], *, where: str) -> None:
    present = sorted(FORBIDDEN_FIELDS.intersection(payload))
    if present:
        # Field names only. The values are deliberately not read, not logged, not echoed.
        raise RunContractError(
            "queue message carries forbidden content fields",
            location=where,
            forbidden_fields=present,
        )


class RunIdentity(BaseModel):
    """`schemas/common/identity.json`: for security and audit only, never to score a person."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    correlation_id: CorrelationId
    run_id: RunId
    user_id: str | None = None
    service_id: str | None = None
    job_id: str | None = None
    acl_version: str | None = None

    @field_validator("tenant_id")
    @classmethod
    def _tenant_pattern(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("tenant_id must match ^[A-Za-z0-9_-]+$")
        return value

    @field_validator("correlation_id")
    @classmethod
    def _correlation_length(cls, value: str) -> str:
        if not 8 <= len(value) <= 64:
            raise ValueError("correlation_id must be 8..64 characters")
        return value

    @field_validator("run_id", "job_id")
    @classmethod
    def _opaque_id_shape(cls, value: str | None) -> str | None:
        """ADR 0019's opaque-id shape, enforced — not merely a length check.

        `run_id` is the idempotency key of the whole delivery: a run message without one cannot
        be deduplicated, so it is refused here even though identity.json leaves it optional for
        the calls that carry no run at all.

        The **pattern** matters as much as the length, and this validator did not check it until
        ADR 0019 declared one. `adapters/internal_api.py` interpolates `run_id` into a request
        path (`/runs/{run_id}/command`, `/runs/{run_id}/claim`), so a value carrying `/`, `..` or
        whitespace would be a path-traversal and request-splitting surface on an authenticated
        internal call. Parse nothing *out* of an id, but do insist on its shape.
        """
        if value is None:  # job_id is optional; run_id is required by the field declaration
            return value
        if not value.strip() or len(value) > 64 or not _ID_RE.match(value):
            raise ValueError("must match ^[A-Za-z0-9_-]+$ and be 1..64 characters")
        return value

    @field_validator("user_id", "service_id")
    @classmethod
    def _no_email(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.strip():
            raise ValueError("must be a non-empty identifier")
        if "@" in value:
            # identity.json: a pseudonymous reference, never an email address.
            raise ValueError("must be a pseudonymous reference, not an email address")
        return value

    @model_validator(mode="after")
    def _exactly_one_caller(self) -> Self:
        if (self.user_id is None) == (self.service_id is None):
            raise ValueError("exactly one of user_id or service_id must be set")
        return self

    def log_fields(self) -> dict[str, object]:
        """Identifier-only fields. `user_id` is omitted: in some deployments it is an email."""
        return {
            "tenant_id": self.tenant_id,
            "correlation_id": self.correlation_id,
            "run_id": self.run_id,
            "job_id": self.job_id,
            "caller_kind": "service" if self.service_id else "user",
        }


class RunBudgets(BaseModel):
    """Per-run budgets as the API captured them when the run command was created.

    They may only *narrow* the environment limits — see `narrow()`. A message cannot buy itself
    more wall-clock, more graph steps or more tool calls than the VPS envelope allows.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_tool_calls: int = Field(ge=1)
    max_graph_steps: int = Field(ge=1)
    run_timeout_seconds: int = Field(ge=1)
    max_node_retries: int | None = Field(default=None, ge=0)
    # Cost is metered where the spend happens — the provider gateway in `api/app/llm/`. It is
    # carried here for the audit record and deliberately not enforced by this worker, which has
    # no meter: pretending to enforce it would be worse than naming where it is enforced.
    max_cost_micros: int | None = Field(default=None, ge=0)

    def narrow(self, limits: RunLimits) -> RunLimits:
        """Intersect with the environment limits: the tighter of the two wins, every field."""
        return RunLimits(
            max_concurrent_runs=limits.max_concurrent_runs,
            run_timeout_s=min(limits.run_timeout_s, float(self.run_timeout_seconds)),
            max_tool_calls=min(limits.max_tool_calls, self.max_tool_calls),
            max_graph_steps=min(limits.max_graph_steps, self.max_graph_steps),
            max_node_retries=(
                limits.max_node_retries
                if self.max_node_retries is None
                else min(limits.max_node_retries, self.max_node_retries)
            ),
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "budget_max_tool_calls": self.max_tool_calls,
            "budget_max_graph_steps": self.max_graph_steps,
            "budget_run_timeout_seconds": self.run_timeout_seconds,
            "budget_max_cost_micros": self.max_cost_micros,
        }


class AgentRunJob(BaseModel):
    """One `agent.runs` delivery. References only: no subject text, no passage, no plan body."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: RunIdentity
    plan_ref: str = Field(min_length=1, max_length=128)
    corpus_id: str = Field(min_length=1, max_length=64)
    budgets: RunBudgets
    attempt: int = Field(ge=1)
    document_ids: tuple[DocumentId, ...] = ()

    @field_validator("plan_ref")
    @classmethod
    def _plan_ref_is_a_reference(cls, value: str) -> str:
        # A URL here is a credential or an SSRF target on the bus. Stored references only.
        if "://" in value or value.lower().startswith(("http", "s3:", "//")):
            raise ValueError("plan_ref must be a stored-plan reference, not a URL")
        return value

    @field_validator("corpus_id")
    @classmethod
    def _corpus_shape(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("corpus_id must match ^[A-Za-z0-9_-]+$")
        return value

    @field_validator("document_ids")
    @classmethod
    def _document_ids_bounded(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_DOCUMENT_IDS:
            raise ValueError(f"at most {MAX_DOCUMENT_IDS} document references")
        for item in value:
            if not item.strip() or len(item) > 64:
                raise ValueError("each document reference is 1..64 characters")
        return value

    @property
    def run_id(self) -> RunId:
        """The idempotency key for the whole delivery."""
        return self.identity.run_id

    @property
    def tenant_id(self) -> TenantId:
        return self.identity.tenant_id

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Self:
        """Parse a decoded message. Raises RunContractError, which never echoes input values."""
        if not isinstance(payload, Mapping):
            raise RunContractError("queue message must be a JSON object")
        _reject_content_fields(payload, where="root")
        for nested in ("identity", "budgets"):
            section = payload.get(nested)
            if isinstance(section, Mapping):
                _reject_content_fields(section, where=nested)
        try:
            return cls.model_validate(dict(payload))
        except RunContractError:
            raise
        except Exception as exc:  # noqa: BLE001 - any validator error must become
            # RunContractError; pydantic's own message echoes the rejected input.
            raise RunContractError(
                "queue message failed the agent.runs contract",
                invalid_fields=error_locations(exc),
            ) from None  # `from None`: the original message quotes the rejected input.

    @classmethod
    def from_bytes(cls, raw: bytes) -> Self:
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RunContractError("queue message is not valid UTF-8 JSON") from None
        if not isinstance(decoded, Mapping):
            raise RunContractError("queue message must be a JSON object")
        return cls.from_payload(decoded)

    def log_fields(self) -> dict[str, object]:
        return self.identity.log_fields() | {
            "corpus_id": self.corpus_id,
            "plan_ref": self.plan_ref,
            "attempt": self.attempt,
            "document_count": len(self.document_ids),
        }


def error_locations(exc: Exception) -> list[str]:
    """Field paths and error types from a validation failure — never messages, never inputs."""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return []
    out: list[str] = []
    try:
        for error in errors():
            location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
            out.append(f"{location}:{error.get('type', 'invalid')}")
    except Exception:  # noqa: BLE001 - log fields are best-effort; a malformed errors()
        # payload must not escape as an exception carrying input values.
        return []
    return sorted(set(out))


__all__ = [
    "FORBIDDEN_FIELDS",
    "MAX_DOCUMENT_IDS",
    "AgentRunJob",
    "RunBudgets",
    "RunIdentity",
    "error_locations",
]
