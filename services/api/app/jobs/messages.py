"""Builds the contract-shaped message for each queue. References only, assembled in one place.

`create_job` used to hand-build one flat dict for every job kind — `tenant_id`, `job_id`, `run_id`
and `correlation_id` at the top level with the caller's references merged in. The four queue
contracts do not have that shape: each declares its own required fields, and all four nest the
audit identifiers under `identity` (`$ref common/identity.json`). The lead's decision is that the
nested `identity` stays, because `required` on a nested object says "all of these travel together"
in a way a flat set cannot — a producer can silently omit one field of a flat set, and the audit
identifiers are exactly the set that must never be partially present.

So the shape lives here, per kind, and `core.broker.guard_payload` validates the result against
the generated model for the routing key. Everything below is a reference or a bound: no filename,
no text, no subject question. What the worker needs that is not here, it fetches under ACL.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from docagent_shared import RequestContext

from ..core.broker import identity_block
from ..errors import InternalError
from ..policy import QuotaPolicy
from .routing import JobKind

# Defaults for the fields a contract requires and the request does not carry. Each is a bound,
# not a preference, and each sits at the conservative end of its range.
#
# `native-first` extracts the text layer when a PDF has one and rasterises only when it does not:
# on a 4 vCPU host with no GPU, OCR concurrency 1 and a per-file cap, running Tesseract over a
# born-digital PDF is the most expensive way to get a worse answer.
DEFAULT_OCR_PROFILE: Final[str] = "native-first"
# Bounds the graph so one run cannot consume a tenant's whole budget. The run timeout comes from
# the tenant's own policy; these two have no policy field yet and are deliberately low.
DEFAULT_MAX_TOOL_CALLS: Final[int] = 8
DEFAULT_MAX_GRAPH_STEPS: Final[int] = 24

Builder = Callable[[dict[str, Any], int, QuotaPolicy, Mapping[str, Any]], dict[str, Any]]


def build_message(
    context: RequestContext,
    *,
    kind: JobKind,
    job_id: str,
    run_id: str | None,
    attempt: int,
    policy: QuotaPolicy,
    references: Mapping[str, Any],
) -> dict[str, Any]:
    """One queue message, shaped by its contract. An unknown kind raises rather than guessing."""
    builder = _BUILDERS.get(kind)
    if builder is None:
        raise InternalError(
            "no queue message shape for this job kind",
            reason_code="unknown_job_kind",
            kind=kind.value,
        )
    identity = identity_block(context, job_id=job_id, run_id=run_id)
    return builder(identity, attempt, policy, references)


def _ocr(
    identity: dict[str, Any],
    attempt: int,
    policy: QuotaPolicy,
    references: Mapping[str, Any],
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "identity": identity,
        "document_id": _required(references, "document_id"),
        "version_id": _required(references, "version_id"),
        # The storage key, never a presigned URL: a URL on the bus is a credential on the bus.
        "object_ref": _required(references, "object_ref"),
        "ocr_profile": references.get("ocr_profile") or DEFAULT_OCR_PROFILE,
        # The worker refuses an over-cap file up front instead of discovering it mid-page.
        "max_pages": policy.max_pages,
        "attempt": attempt,
    }
    page_count = references.get("page_count")
    if isinstance(page_count, int) and page_count > 0:
        message["max_pages"] = min(policy.max_pages, page_count)
    return message


def _agent(
    identity: dict[str, Any],
    attempt: int,
    policy: QuotaPolicy,
    references: Mapping[str, Any],
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "identity": identity,
        # A reference to the stored plan. The plan, and the user's question inside it, are read
        # over `GET /internal/v1/runs/{run_id}/command` — never inlined on the bus.
        "plan_ref": _required(references, "plan_ref"),
        "corpus_id": _required(references, "corpus_id"),
        "budgets": {
            "max_tool_calls": DEFAULT_MAX_TOOL_CALLS,
            "max_graph_steps": DEFAULT_MAX_GRAPH_STEPS,
            "run_timeout_seconds": policy.max_run_duration_seconds,
        },
        "attempt": attempt,
    }
    document_ids = references.get("document_ids")
    if document_ids:
        message["document_ids"] = list(document_ids)[:100]
    return message


def _export(
    identity: dict[str, Any],
    attempt: int,
    policy: QuotaPolicy,
    references: Mapping[str, Any],
) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if references.get("locale"):
        settings["locale"] = references["locale"]
    if "include_citations" in references:
        settings["include_citations"] = bool(references["include_citations"])
    if references.get("theme"):
        settings["theme"] = str(references["theme"])
    message: dict[str, Any] = {
        "identity": identity,
        # A reference to the validated, reviewed result. An unreviewed result is not exportable,
        # and `assert_review_satisfied` is what proves that before this is ever built.
        "result_ref": _required(references, "result_ref"),
        "format": _required(references, "format"),
        "attempt": attempt,
    }
    if settings:
        message["settings"] = settings
    if references.get("review_record_id"):
        message["review_record_id"] = references["review_record_id"]
    return message


def _privacy(
    identity: dict[str, Any],
    attempt: int,
    policy: QuotaPolicy,
    references: Mapping[str, Any],
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "identity": identity,
        "request_id": _required(references, "request_id"),
        "scope": _required(references, "scope"),
        "attempt": attempt,
    }
    if references.get("document_id"):
        message["document_id"] = references["document_id"]
    # Pseudonymous reference only. `common/identity.json` and the log allowlist both refuse an
    # email, and an erasure message is the last place one should turn up.
    if references.get("subject_ref"):
        message["subject_ref"] = references["subject_ref"]
    return message


_BUILDERS: Final[dict[JobKind, Builder]] = {
    JobKind.OCR: _ocr,
    JobKind.AGENT: _agent,
    JobKind.EXPORT: _export,
    JobKind.PRIVACY: _privacy,
}


def _required(references: Mapping[str, Any], name: str) -> Any:
    """A missing required reference is a bug in the caller, raised here with the field NAME.

    Letting it through would produce a message the contract rejects a moment later with a less
    useful error, and `guard_payload` would be reporting a shape problem for what is really a
    caller problem.
    """
    value = references.get(name)
    if value is None or value == "":
        raise InternalError(
            "queue message is missing a required reference",
            reason_code="missing_reference",
            field=name,
        )
    return value


__all__ = [
    "DEFAULT_MAX_GRAPH_STEPS",
    "DEFAULT_MAX_TOOL_CALLS",
    "DEFAULT_OCR_PROFILE",
    "build_message",
]
