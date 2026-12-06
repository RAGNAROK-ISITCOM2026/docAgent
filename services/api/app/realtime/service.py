"""`realtime`'s public interface: authorize, append to the journal, then fan out.

The journal is the contract: an event is persisted before it is published, and a reconnecting
client replays from PostgreSQL, never from Redis.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from docagent_shared import RequestContext

from ..core.logging import StructuredLogger
from .authorization import Command, RunAccess, authorize_command, authorize_subscribe
from .events import AguiEvent, fanout_channel, journal_row

_log = StructuredLogger()

# Bounded resume window: a client that is further behind reloads instead of growing API memory.
MAX_RESUME_EVENTS = 500


class EventJournal(Protocol):
    async def append(self, row: dict[str, object]) -> int: ...

    async def since(
        self, *, tenant_id: str, run_id: str, after: int, limit: int
    ) -> Sequence[dict[str, object]]: ...


class Fanout(Protocol):
    async def publish(self, channel: str, payload: str) -> None: ...


async def emit(
    context: RequestContext,
    event: AguiEvent,
    *,
    journal: EventJournal,
    fanout: Fanout | None,
    hub: object | None = None,
) -> int:
    """Append to the journal, then notify live subscribers.

    The journal write is the contract and happens first. The two delivery paths are deliberately
    independent: `fanout` is the cross-replica Redis publish, and `hub` is this process's registry.
    The same event may therefore arrive twice (once locally, once through Redis), which is why the
    client-side pump deduplicates by `sequence`; losing it is the outcome worth avoiding, not an
    extra frame.
    """
    sequence = await journal.append(journal_row(event, tenant_id=str(context.tenant_id)))
    stamped = event.model_copy(update={"sequence": sequence})
    payload = stamped.model_dump_json(exclude_none=True)
    channel = fanout_channel(str(context.tenant_id), event.run_id)
    if fanout is not None:
        # Fan-out failure is not an error: the journal already holds the truth.
        try:
            await fanout.publish(channel, payload)
        except Exception:  # noqa: BLE001
            _log.warn("realtime.fanout.degraded", run_id=event.run_id, sequence=sequence)
    if hub is not None:
        publish = getattr(hub, "publish", None)
        if callable(publish):
            publish(channel, payload)
    _log.info(
        "realtime.event.appended",
        run_id=event.run_id,
        correlation_id=event.correlation_id,
        sequence=sequence,
        # The LOG field stays `step` while the WIRE field is now `step_id`: the log vocabulary is
        # the reviewed allowlist in `core/logging/allowlist.py`, which admits `step` and would
        # drop an unlisted `step_id` silently. Two namespaces, one value.
        step=event.step_id,
    )
    return sequence


async def resume(
    context: RequestContext,
    access: RunAccess,
    *,
    last_sequence: int,
    journal: EventJournal,
) -> tuple[dict[str, object], ...]:
    authorize_subscribe(context, access)
    rows = await journal.since(
        tenant_id=str(context.tenant_id),
        run_id=access.run_id,
        after=last_sequence,
        limit=MAX_RESUME_EVENTS,
    )
    return tuple(rows)


def accept_command(context: RequestContext, access: RunAccess, command: Command) -> None:
    authorize_command(context, access, command)
    _log.info("realtime.command.accepted", run_id=access.run_id, kind=command.value)


__all__ = [
    "MAX_RESUME_EVENTS",
    "EventJournal",
    "Fanout",
    "accept_command",
    "emit",
    "resume",
]
