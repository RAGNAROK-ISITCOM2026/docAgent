"""Authorization audit events: decision, reason code, scope. Never the object, never the content.

A denial is a logged security event, not a silent empty result — that is how an inter-tenant probe
becomes visible instead of looking like an empty library.
"""

from __future__ import annotations

from docagent_shared import RequestContext

from ..core.logging import StructuredLogger
from .decisions import Decision

_log = StructuredLogger()


def record(decision: Decision, context: RequestContext, *, resource_id: str | None = None) -> None:
    fields: dict[str, object] = {
        "decision": "allow" if decision.allow else "deny",
        "reason_code": decision.reason.value,
        "action": decision.action.value,
        "acl_version": decision.acl_version,
    }
    if resource_id is not None:
        fields["document_id"] = resource_id
    if decision.allow:
        _log.info("authz.allowed", **fields)
    else:
        _log.security("authz.denied", **fields)


def record_dropped(context: RequestContext, *, action: str, dropped_count: int) -> None:
    """A post-filter drop means the first check and the result disagreed: always worth a line."""
    if dropped_count:
        _log.security("authz.postfilter.dropped", action=action, dropped_count=dropped_count)


__all__ = ["record", "record_dropped"]
