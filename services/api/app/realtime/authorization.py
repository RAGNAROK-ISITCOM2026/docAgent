"""Per-run authorization for the stream and for the commands.

Holding a connection grants nothing: the run is authorized on `subscribe`, re-checked on every ACL
version change, and an `approve` is re-authorized at the moment of approval rather than at page
load. A human review that policy imposes cannot be removed by a command.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from docagent_shared import RequestContext

from ..errors import Conflict, ReviewRequired
from ..policy import AclRecord, Action, Role, require_roles
from ..policy.acl import evaluate
from ..policy.decisions import Decision


class Command(StrEnum):
    START = "start"
    APPROVE = "approve"
    REJECT = "reject"
    CANCEL = "cancel"


_COMMAND_ACTION: dict[Command, Action] = {
    Command.START: Action.JOB_CREATE,
    Command.APPROVE: Action.RUN_REVIEW,
    Command.REJECT: Action.RUN_REVIEW,
    Command.CANCEL: Action.JOB_CREATE,
}


@dataclass(frozen=True, slots=True)
class RunAccess:
    run_id: str
    tenant_id: str
    # The run's documents, so a subscription cannot outlive the ACL of what the run reads.
    documents: tuple[AclRecord, ...]
    review_required: bool
    terminal: bool = False


def authorize_subscribe(context: RequestContext, access: RunAccess) -> Decision:
    decision = _decide(context, access, Action.RUN_SUBSCRIBE)
    decision.raise_if_denied()
    return decision


def authorize_command(context: RequestContext, access: RunAccess, command: Command) -> Decision:
    if access.terminal:
        raise Conflict(
            "run is already in a terminal state", run_id=access.run_id, kind=command.value
        )
    if command in {Command.APPROVE, Command.REJECT}:
        # Reviewer role specifically: an editor's write permission is not a review mandate.
        require_roles(context, Role.REVIEWER, Role.TENANT_ADMIN)
    decision = _decide(context, access, _COMMAND_ACTION[command])
    decision.raise_if_denied()
    return decision


def authorize_export(context: RequestContext, access: RunAccess) -> Decision:
    """`export:create` evaluated on every document the run read.

    `FROZEN_DOCUMENT_FORBIDDEN` lists `EXPORT_CREATE`, so a frozen (art. 18/21) document refuses
    the export here, before anything is queued, as well as at render and at download.
    """
    decision = _decide(context, access, Action.EXPORT_CREATE)
    decision.raise_if_denied()
    return decision


def assert_review_satisfied(access: RunAccess, *, human_decision_recorded: bool) -> None:
    """The gate the Decision Maker can never remove."""
    if access.review_required and not human_decision_recorded:
        raise ReviewRequired("this run requires a recorded human review", run_id=access.run_id)


def _decide(context: RequestContext, access: RunAccess, action: Action) -> Decision:
    from ..policy.decisions import Reason, allow, deny

    if access.tenant_id != str(context.tenant_id):
        return deny(context, action, Reason.TENANT_MISMATCH)
    if not access.documents:
        # A run with no readable document behind it is not subscribable: fail closed.
        return deny(context, action, Reason.ACL_DENIED)
    for record in access.documents:
        decision = evaluate(
            context, record, action if action is not Action.RUN_SUBSCRIBE else Action.DOCUMENT_READ
        )
        if not decision.allow:
            return decision
    return allow(context, action)


__all__ = [
    "Command",
    "RunAccess",
    "assert_review_satisfied",
    "authorize_command",
    "authorize_export",
    "authorize_subscribe",
]
