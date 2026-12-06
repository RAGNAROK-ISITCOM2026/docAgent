"""The stored run command: what `POST /jobs` records and `GET /internal/v1/runs/{id}/command` serves.

The worker validates the served envelope with its own `orchestrator.ports.RunInput`
(`extra="forbid"`), so the shapes built here MIRROR `worker-agent`'s `ReportRequest`,
`PolicySnapshot` and `WorkflowPlan` rather than import them: that unit is a different deployment
unit and is not importable from this one (CLAUDE.md, architecture section 6.1). The mirror is
pinned by `tests/test_run_command.py`, which re-validates a built command against a copy of the
worker's field sets and its review rule.

What the stored plan says, and why:

* **`subject_report`, review required, reason `review.reason.policy_imposed`.** The worker's
  Decision Maker re-derives the workflow from the question and the policy and may only TIGHTEN
  the stored plan (`decision.reconcile_plan`): `subject_report` is the floor every derived
  workflow can supersede, and a stored review requirement can never be lowered. A run therefore
  always settles `awaiting_review`, which is the approval gate the product keeps.
* **The question is the user's, or a fixed server prompt.** Never logged; stored inline in
  `run_commands.payload` (bounded, API-only), never on the queue.

The LLM target is NOT stored. It is resolved when the worker reads the command
(`resolve_llm_target`), so a provider deactivated after the run was queued is refused at once.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from docagent_shared import RequestContext, Sensitivity

from ..core.settings import Settings
from ..errors import ApiError
from ..llm.gateway import CallBudget, resolve_target
from ..llm.modes import Activation, ProviderMode
from ..llm.registry import Capability, ModelRegistry, TaskClass

# Mirrors `orchestrator.decision.PLAN_VERSION` and `CANONICAL_STEPS`.
PLAN_VERSION: Final = 1
BASELINE_WORKFLOW: Final = "subject_report"
BASELINE_STEPS: Final[tuple[str, ...]] = (
    "analyse_subject",
    "retrieve",
    "profile_evidence",
    "select_structure",
    "render_report",
)
REVIEW_REASON: Final = "review.reason.policy_imposed"
RATIONALE: Final = "plan.rationale.api_baseline"

# A run started without a question still answers something useful about the document.
DEFAULT_SUBJECT: Final = (
    "Summarise the key facts, parties, dates, obligations and risks in this document."
)

PROVIDER_ID: Final = "anthropic"
MAX_PAYLOAD_OCTETS: Final = 16_384


def build_run_command(
    context: RequestContext,
    *,
    subject: str | None,
    document_ids: Sequence[str],
    corpus_id: str,
    sensitivity: Sensitivity,
    rag_enabled: bool,
    legal_basis: str | None,
    purpose: str | None,
) -> dict[str, Any]:
    """The full stored payload. `document_ids` and `user_id` stay server-side; see `envelope_of`."""
    text = (subject or "").strip() or DEFAULT_SUBJECT
    return {
        "request": {"subject_text": text, "language": None},
        "policy": {
            # The approval gate: every run is reviewed before anything leaves the platform.
            "review_required": True,
            "rag_enabled": rag_enabled,
            "sensitivity": sensitivity.value,
            "corpus_id": corpus_id,
            # None keeps the worker's corpus refusal: no basis and purpose, no retrieval.
            "legal_basis": legal_basis,
            "purpose": purpose,
        },
        "plan": {
            "plan_version": PLAN_VERSION,
            "workflow": BASELINE_WORKFLOW,
            "steps": list(BASELINE_STEPS),
            "review_required": True,
            "review_reason_key": REVIEW_REASON,
            "rationale_key": RATIONALE,
        },
        "roles": sorted(role.value for role in context.roles),
        "acl_version": context.acl_version,
        # Server-side only: the evidence and outputs routes check against these.
        "document_ids": list(document_ids),
        "user_id": context.user_id,
        "corpus_id": corpus_id,
    }


def envelope_of(stored: Mapping[str, Any]) -> dict[str, Any]:
    """The five fields the worker's `RunInput` admits. Nothing else leaves the API."""
    return {key: stored[key] for key in ("request", "policy", "plan", "roles", "acl_version")}


def resolve_llm_target(
    context: RequestContext,
    *,
    settings: Settings,
    registry: ModelRegistry,
    activation: Activation | None,
    sensitivity: object,
    frozen: bool,
    resolver: Callable[[str], Sequence[str]],
) -> tuple[dict[str, Any] | None, str | None]:
    """`(target, None)` or `(None, refusal_code)`. Never a substitute provider or model.

    Only the platform-key mode is implemented end to end; a tenant's own key (mode B) and a
    local model (mode A) answer a refusal code rather than a half-wired call.
    """
    if frozen:
        # Art. 18/21 restriction: no LLM on a restricted document.
        return None, "document_restricted"
    if not settings.llm_platform_key_enabled:
        return None, "platform_key_disabled"
    if activation is None or not activation.active:
        return None, "provider_not_activated"
    if activation.mode is not ProviderMode.PLATFORM_KEY:
        return None, "provider_mode_unsupported"
    try:
        target = resolve_target(
            context,
            task_class=TaskClass(settings.llm_analyzer_task_class),
            registry=registry,
            activation=activation,
            sensitivity=sensitivity,
            external_sensitive_authorised=activation.external_sensitive_authorised,
            required_capabilities=frozenset({Capability.CHAT, Capability.JSON_SCHEMA}),
            budget=CallBudget(
                max_output_tokens=settings.llm_max_output_tokens,
                timeout_seconds=settings.llm_default_timeout_seconds,
                max_retries=settings.llm_max_retries,
                remaining_tokens=settings.llm_run_max_tokens,
                remaining_cost_micros=settings.llm_run_max_cost_micros,
            ),
            resolver=resolver,
            allow_private_endpoints=settings.llm_allow_private_endpoints,
        )
    except ApiError as exc:
        # Refusal direction: CLOSED. The run proceeds with deterministic agents only and the
        # code says why; no other provider or model is tried.
        reason = exc.details.get("reason_code") if isinstance(exc.details, dict) else None
        return None, str(reason or exc.code)[:64]
    return {
        "provider_id": target.provider_id,
        "mode": target.mode.value,
        "model_id": target.model.model_id,
        "base_url": activation.endpoint_url,
        "key_ref_name": settings.llm_platform_key_ref,
        "max_output_tokens": target.budget.max_output_tokens,
        "timeout_seconds": target.budget.timeout_seconds,
        "max_retries": target.budget.max_retries,
        "max_run_tokens": target.budget.remaining_tokens,
        "max_run_cost_micros": target.budget.remaining_cost_micros,
    }, None


__all__ = [
    "BASELINE_STEPS",
    "DEFAULT_SUBJECT",
    "MAX_PAYLOAD_OCTETS",
    "PLAN_VERSION",
    "PROVIDER_ID",
    "build_run_command",
    "envelope_of",
    "resolve_llm_target",
]
