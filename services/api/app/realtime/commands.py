"""Client commands over the socket: validated, authorized, then executed exactly once.

The wire shape is `packages/contracts/schemas/agui-event.json#/$defs/clientCommand` — that schema
is the single source of truth, and `ClientCommand` below mirrors it field for field with
`extra="forbid"`, so a frame the contract forbids cannot be constructed here.

Order is deliberate and is the whole point of this module:

  validate -> authorize -> idempotency replay check -> execute once -> remember

Authorization runs **before** the replay check and therefore on every frame, including a replay. A
reviewer whose permission was revoked between the first `approve` and its retry is refused on the
retry; the stored acknowledgement is never a way to bypass a check. Only *execution* is skipped on
a replay, which is what stops one human decision from being applied twice.

The idempotency machinery is `../jobs/idempotency.py`, reused rather than reimplemented: the key is
`(tenant_id, route, client_key)` and only a hash of the frame is stored, never the frame.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Final, Literal

from docagent_shared import RequestContext
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from ..core.logging import StructuredLogger
from ..errors import ValidationFailed
from ..jobs.idempotency import IdempotencyStore, remember, replay_or_reserve
from .authorization import Command, RunAccess, authorize_command
from .events import Identifier

_log = StructuredLogger()

# One constant route for every command frame, so a single client key maps to a single execution.
# Were the route per-command, the same key sent as `approve` and then as `cancel` would derive two
# different keys and both would run; with one route the second frame is a `conflict` instead.
COMMAND_ROUTE: Final = "WS /api/v1/ws"

ReasonKey = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z0-9._]+$")]
IdempotencyKey = Annotated[str, StringConstraints(min_length=1, max_length=128)]
CorrelationId = Annotated[str, StringConstraints(min_length=8, max_length=64)]

# `reject` must carry a reason: a refusal nobody can audit is not a decision.
_NEEDS_REASON: Final[frozenset[Command]] = frozenset({Command.REJECT})


class ClientCommand(BaseModel):
    """Mirrors `clientCommand` in the contract. The socket is not a generic RPC channel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: Command
    run_id: Identifier
    correlation_id: CorrelationId
    # Required for every command, not just approve/reject: `start` duplicates a run just as
    # expensively as `approve` duplicates a decision.
    idempotency_key: IdempotencyKey
    reason_key: ReasonKey | None = None
    sent_at: datetime | None = None

    @model_validator(mode="after")
    def _reject_needs_a_reason(self) -> ClientCommand:
        if self.command in _NEEDS_REASON and not self.reason_key:
            raise ValueError("reason_key is required for this command")
        return self

    def idempotent_payload(self) -> dict[str, Any]:
        """What the key is allowed to stand for. `sent_at` is excluded on purpose: a retry carries
        a new timestamp, and hashing it would turn every retry into a conflict."""
        return {
            "command": self.command.value,
            "run_id": self.run_id,
            "reason_key": self.reason_key,
        }


class CommandAck(BaseModel):
    """Transport-level acknowledgement, deliberately *not* an `AguiEvent`.

    A command ack is not something that happened in the run, so it does not belong in the AG-UI
    event enum; it has its own `commandAck` definition in the contract. Identifiers only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["command_ack"] = "command_ack"
    command: Command
    run_id: Identifier
    correlation_id: CorrelationId


Executor = Callable[[RequestContext, RunAccess, ClientCommand], Awaitable[None]]


def parse_command(frame: object) -> ClientCommand:
    """Pydantic, not `str(message.get(...))`: an unknown field is refused rather than ignored."""
    if not isinstance(frame, dict):
        raise ValidationFailed("command frame must be an object", field="body")
    try:
        return ClientCommand.model_validate(frame)
    except ValueError as exc:
        # Field NAMES only. A pydantic message echoes the rejected value, and a `reason_key` or a
        # stray extra field could carry content.
        raise ValidationFailed(
            "command frame failed validation", field=_offending_fields(exc)
        ) from exc


def _offending_fields(exc: ValueError) -> str:
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return "body"
    names: set[str] = set()
    for error in errors():
        location = error.get("loc") or ()
        # A model-level validator (reject-needs-a-reason) reports an empty `loc`; it is about the
        # frame as a whole, so name the frame rather than index into nothing.
        names.add(str(location[-1]) if location else "body")
    return ",".join(sorted(names))[:128] or "body"


async def dispatch(
    context: RequestContext,
    access: RunAccess,
    frame: ClientCommand,
    *,
    store: IdempotencyStore,
    now: datetime,
    execute: Executor | None = None,
) -> tuple[CommandAck, bool]:
    """Returns the acknowledgement and whether this frame was a replay.

    The acknowledgement a replay gets back is byte-identical to the first one: the caller cannot
    tell the difference, which is exactly what makes a retry safe.
    """
    # Authorization first, and on every frame — a replay is re-checked, never trusted.
    authorize_command(context, access, frame.command)

    payload = frame.idempotent_payload()
    stored = await replay_or_reserve(
        context,
        route=COMMAND_ROUTE,
        client_key=frame.idempotency_key,
        payload=payload,
        store=store,
    )
    if stored is not None:
        _log.info(
            "realtime.command.replayed",
            run_id=access.run_id,
            kind=frame.command.value,
            correlation_id=frame.correlation_id,
        )
        return CommandAck.model_validate_json(stored.response_json), True

    if execute is not None:
        await execute(context, access, frame)

    ack = CommandAck(
        command=frame.command, run_id=frame.run_id, correlation_id=frame.correlation_id
    )
    await remember(
        context,
        route=COMMAND_ROUTE,
        client_key=frame.idempotency_key,
        payload=payload,
        response_json=ack.model_dump_json(),
        status_code=202,
        now=now,
        store=store,
    )
    _log.info(
        "realtime.command.accepted",
        run_id=access.run_id,
        kind=frame.command.value,
        correlation_id=frame.correlation_id,
    )
    return ack, False


__all__ = [
    "COMMAND_ROUTE",
    "ClientCommand",
    "CommandAck",
    "Executor",
    "dispatch",
    "parse_command",
]
