"""The role -> action matrix, as data.

No implicit inheritance: every grant is written out, and a new action is denied by every role until
someone adds it here deliberately. `platform_admin` holds **no** tenant-content action — platform
operations only — so an operator account cannot read a tenant's documents without a break-glass
grant (see `breakglass.py`).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from docagent_shared import Role


class Action(StrEnum):
    DOCUMENT_UPLOAD = "document:upload"
    DOCUMENT_LIST = "document:list"
    DOCUMENT_READ = "document:read"
    DOCUMENT_RECTIFY = "document:rectify"
    DOCUMENT_DELETE = "document:delete"
    VERSION_LIST = "version:list"
    JOB_CREATE = "job:create"
    JOB_READ = "job:read"
    RUN_READ = "run:read"
    RUN_REVIEW = "run:review"
    RUN_SUBSCRIBE = "run:subscribe"
    REPORT_READ = "report:read"
    # Distinct from REPORT_READ on purpose. The report is the deliverable and is gated behind a
    # recorded review; findings and the claim-level analysis are the INPUT to that review, so a
    # role that may decide has to be able to read them before any review exists. Folding them
    # into REPORT_READ would have made the gate on the report also gate the evidence for it.
    FINDING_READ = "finding:read"
    ANALYSIS_READ = "analysis:read"
    # Accepting or rejecting a block. Deliberately implied by neither REPORT_READ (reading is not
    # deciding) nor RUN_REVIEW (a block decision is not the run's review verdict).
    REPORT_PATCH = "report:patch"
    EXPORT_CREATE = "export:create"
    QA_ASK = "qa:ask"
    PRIVACY_REQUEST_OPEN = "privacy:request:open"
    PRIVACY_REQUEST_READ = "privacy:request:read"
    PROVIDER_ADMIN = "provider:admin"
    QUOTA_ADMIN = "quota:admin"
    ACL_ADMIN = "acl:admin"
    AUDIT_READ = "audit:read"
    PLATFORM_OPERATE = "platform:operate"


_READER: Final[frozenset[Action]] = frozenset(
    {
        Action.DOCUMENT_LIST,
        Action.DOCUMENT_READ,
        Action.VERSION_LIST,
        Action.JOB_READ,
        Action.RUN_READ,
        Action.RUN_SUBSCRIBE,
        Action.REPORT_READ,
        Action.FINDING_READ,
        Action.ANALYSIS_READ,
        Action.QA_ASK,
    }
)

_EDITOR: Final[frozenset[Action]] = _READER | frozenset(
    {
        Action.DOCUMENT_UPLOAD,
        Action.DOCUMENT_RECTIFY,
        Action.JOB_CREATE,
        Action.EXPORT_CREATE,
        Action.REPORT_PATCH,
    }
)

# A reviewer decides; it does not get the editor's write surface. `REPORT_PATCH` is the one write
# it does hold, because accepting and rejecting a block IS the deciding — and the vocabulary has
# no field for a body or a citation, so it cannot author content (`jobs/patches.py`).
_REVIEWER: Final[frozenset[Action]] = _READER | frozenset({Action.RUN_REVIEW, Action.REPORT_PATCH})

_TENANT_ADMIN: Final[frozenset[Action]] = (
    _EDITOR
    | _REVIEWER
    | frozenset(
        {
            Action.DOCUMENT_DELETE,
            Action.PRIVACY_REQUEST_OPEN,
            Action.PRIVACY_REQUEST_READ,
            Action.PROVIDER_ADMIN,
            Action.QUOTA_ADMIN,
            Action.ACL_ADMIN,
        }
    )
)

# `auditor` reads the journals, not the content; the read is itself logged.
_AUDITOR: Final[frozenset[Action]] = frozenset(
    {Action.AUDIT_READ, Action.JOB_READ, Action.RUN_READ, Action.PRIVACY_REQUEST_READ}
)

ROLE_ACTIONS: Final[dict[Role, frozenset[Action]]] = {
    Role.PLATFORM_ADMIN: frozenset({Action.PLATFORM_OPERATE}),
    Role.TENANT_ADMIN: _TENANT_ADMIN,
    Role.EDITOR: _EDITOR,
    Role.REVIEWER: _REVIEWER,
    Role.READER: _READER,
    Role.AUDITOR: _AUDITOR,
}

# Actions that touch tenant document content. `platform_admin` must hold none of them.
CONTENT_ACTIONS: Final[frozenset[Action]] = frozenset(
    {
        Action.DOCUMENT_UPLOAD,
        Action.DOCUMENT_LIST,
        Action.DOCUMENT_READ,
        Action.DOCUMENT_RECTIFY,
        Action.DOCUMENT_DELETE,
        Action.VERSION_LIST,
        Action.REPORT_READ,
        Action.REPORT_PATCH,
        Action.FINDING_READ,
        Action.ANALYSIS_READ,
        Action.EXPORT_CREATE,
        Action.QA_ASK,
    }
)

# A frozen document (art. 18/21 restriction) refuses these, whatever the caller's role.
FROZEN_DOCUMENT_FORBIDDEN: Final[frozenset[Action]] = frozenset(
    {
        Action.QA_ASK,
        Action.EXPORT_CREATE,
        Action.JOB_CREATE,
        Action.DOCUMENT_RECTIFY,
        # Art. 18 restricts processing to storage. Reading a finding or an analysis that already
        # exists is storage; recording a NEW decision about the document is processing, so the
        # patch is refused while the restriction stands and the two reads are not.
        Action.REPORT_PATCH,
    }
)


def actions_for(roles: frozenset[Role]) -> frozenset[Action]:
    granted: set[Action] = set()
    for role in roles:
        granted |= ROLE_ACTIONS.get(role, frozenset())
    return frozenset(granted)


def roles_granting(action: Action) -> frozenset[Role]:
    return frozenset(role for role, actions in ROLE_ACTIONS.items() if action in actions)


__all__ = [
    "CONTENT_ACTIONS",
    "FROZEN_DOCUMENT_FORBIDDEN",
    "ROLE_ACTIONS",
    "Action",
    "actions_for",
    "roles_granting",
]
