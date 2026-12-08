"""What the assistant may spend: message quotas, the daily LLM ceiling, and stale turns.

* **Before a message is queued** the tenant's per-hour and the user's per-hour message quotas are
  reserved, and the tenant's daily LLM spend (`llm_cost_micros_per_day`, `llm_tokens_per_day`) is
  read and must be under its limit. A counter that cannot answer refuses the message (closed): an
  uncounted ceiling is no ceiling.
* **After a reply** the worker reports the call's tokens and cost (counts only) and they are added
  to the daily counters. A counter outage at that point is logged and the reply is still stored
  (open): the money is already spent, refusing to store the answer would waste it, and the next
  pre-check fails closed while the counter is down.
* **A turn nobody answered** (queued or running for longer than `STALE_AFTER`) is settled
  `failed` with `reply_timed_out` the next time anyone looks at it, so the UI stops waiting.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Final

from docagent_shared import RequestContext

from ..core.logging import StructuredLogger
from ..errors import QuotaExceeded
from ..policy import QuotaKind, QuotaPolicy, consume_usage_quota
from ..policy.usage import UsageUnavailable, read_usage, usage_key, window_start_for
from .repository import AssistantTurn

_log = StructuredLogger()

# Long enough to sit behind one agent run in the shared worker loop, short enough that the UI is
# not left polling a message that will never be answered.
STALE_AFTER: Final = timedelta(minutes=10)
_SPEND: Final = (QuotaKind.LLM_COST_MICROS_PER_DAY, QuotaKind.LLM_TOKENS_PER_DAY)
_MESSAGES: Final = (
    QuotaKind.ASSISTANT_MESSAGES_PER_HOUR,
    QuotaKind.ASSISTANT_MESSAGES_PER_USER_HOUR,
)


async def reserve_message(context: RequestContext, *, policy: QuotaPolicy, counter: Any) -> None:
    """Reserve one message on the tenant and user quotas; refuse if the daily LLM spend is used."""
    now = int(time.time())
    for kind in _SPEND:
        try:
            used = await read_usage(
                context, kind, policy=policy, counter=counter, now_epoch_seconds=now
            )
        except UsageUnavailable:
            raise QuotaExceeded(
                "the LLM spend counter is unavailable",
                quota=kind.value,
                reason_code="usage_unavailable",
            ) from None
        if used >= policy.limit_for(kind):
            raise QuotaExceeded(
                "the tenant's daily LLM allowance is used",
                quota=kind.value,
                limit=policy.limit_for(kind),
                retry_after_seconds=policy.window_for(kind),
            )
    for kind in _MESSAGES:
        await consume_usage_quota(
            context, kind, policy=policy, counter=counter, now_epoch_seconds=now
        )


async def record_spend(
    context: RequestContext, *, tokens: int, cost_micros: int, policy: QuotaPolicy, counter: Any
) -> None:
    """Add one call's tokens and cost to the tenant's daily counters. Fails open; see module."""
    now = int(time.time())
    for kind, amount in zip(_SPEND, (cost_micros, tokens), strict=True):
        if amount <= 0:
            continue
        window = policy.window_for(kind)
        key = usage_key(
            context,
            kind,
            window_start=window_start_for(now_epoch_seconds=now, window_seconds=window),
        )
        try:
            await counter.increment(key=key, amount=amount, window_seconds=window)
        except UsageUnavailable:
            _log.error(
                "assistant.spend_unrecorded", quota=kind.value, reason_code="usage_unavailable"
            )


async def settle_if_stale(repository: Any, turn: AssistantTurn, *, now: datetime) -> AssistantTurn:
    """A queued/running turn older than `STALE_AFTER` becomes `failed: reply_timed_out`."""
    if turn.state not in {"queued", "running"} or now - turn.created_at < STALE_AFTER:
        return turn
    settled = await repository.mark(
        tenant_id=turn.tenant_id,
        message_id=turn.message_id,
        state="failed",
        error_code="reply_timed_out",
    )
    if settled:
        _log.warn("assistant.reply_timed_out", run_id=turn.message_id, state="failed")
    fresh: AssistantTurn | None = await repository.get(
        tenant_id=turn.tenant_id, message_id=turn.message_id
    )
    return fresh or turn


__all__ = ["STALE_AFTER", "record_spend", "reserve_message", "settle_if_stale"]
