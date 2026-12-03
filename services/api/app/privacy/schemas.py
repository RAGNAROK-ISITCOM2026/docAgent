"""Rights-request and erasure-proof models, mirroring `openapi/api-v1.yaml`.

Nothing here holds an identity in the clear: a data subject is addressed by `subject_ref`, a
pseudonymous reference, never by email or name.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]


class RightsKind(StrEnum):
    ACCESS = "access"
    RECTIFICATION = "rectification"
    ERASURE = "erasure"
    RESTRICTION = "restriction"
    PORTABILITY = "portability"
    OBJECTION = "objection"


class RightsScope(StrEnum):
    DOCUMENT = "document"
    SUBJECT = "subject"
    CORPUS = "corpus"


class RequestState(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class StoreAction(StrEnum):
    DELETE = "delete"
    ANONYMISE = "anonymise"
    PSEUDONYMISE = "pseudonymise"
    REPLAY_ON_RESTORE = "replay-on-restore"
    NOT_APPLICABLE = "not-applicable"


class StoreState(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    UNVERIFIABLE = "unverifiable"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RightsRequest(_Model):
    kind: RightsKind
    scope: RightsScope
    document_id: Identifier | None = None
    # Pseudonymous reference, never an email or a name.
    subject_ref: Identifier | None = None


class StoreErasureState(_Model):
    store: Identifier
    action: StoreAction
    state: StoreState = StoreState.PENDING
    verified_at: datetime | None = None
    # Residual matches after erasure. Anything but 0 is a failure.
    proof_count: int | None = Field(default=None, ge=0)

    @property
    def proven(self) -> bool:
        """Done is not enough: a store must also show zero residual matches, with a timestamp."""
        if self.action is StoreAction.NOT_APPLICABLE:
            return self.state is StoreState.DONE
        return (
            self.state is StoreState.DONE and self.verified_at is not None and self.proof_count == 0
        )


class RightsRequestState(_Model):
    request_id: Identifier
    kind: RightsKind
    state: RequestState
    access_blocked: bool
    stores: tuple[StoreErasureState, ...]
    opened_at: datetime
    deadline_at: datetime | None = None


__all__ = [
    "RequestState",
    "RightsKind",
    "RightsRequest",
    "RightsRequestState",
    "RightsScope",
    "StoreAction",
    "StoreErasureState",
    "StoreState",
]
