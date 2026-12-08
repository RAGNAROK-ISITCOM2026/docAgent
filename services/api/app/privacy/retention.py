"""The retention table as data, and the list of stores an erasure must prove.

No duration may be unlimited, and a new store must appear here before it may hold real data — the
test suite asserts the erasure checklist covers every store in this table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ..errors import ValidationFailed
from .schemas import StoreAction


@dataclass(frozen=True, slots=True)
class RetentionRule:
    store: str
    max_seconds: int
    erasure_action: StoreAction


_DAY: Final = 86_400

RETENTION_TABLE: Final[tuple[RetentionRule, ...]] = (
    RetentionRule("postgres.documents", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.document_versions", 30 * _DAY, StoreAction.DELETE),
    # What a run produced, on the SAME 30 days as the document it describes, and deleted rather
    # than pseudonymised. A report, a finding and a claim each quote the document, so outliving
    # it would leave the quote standing after the source was erased -- the one outcome an
    # erasure must not produce. Three rules rather than one because they are three tables with
    # three sets of grants, and a single rule covering all of them would hide which an erasure
    # actually reached.
    RetentionRule("postgres.report_versions", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.findings", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.run_analyses", 30 * _DAY, StoreAction.DELETE),
    # Rendered exports (0022). The same 7 days as `objects.exports`: an export is a copy handed
    # out, and the report it was rendered from stays re-renderable for its own 30 days.
    RetentionRule("postgres.export_artifacts", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.upload_sessions", 7 * _DAY, StoreAction.DELETE),
    # Assistant chat turns (0024). 7 days: a conversation is a convenience, not a record, and
    # the in-row `expires_at` CHECK makes a longer life impossible (ADR 0023).
    RetentionRule("postgres.assistant_messages", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.run_events", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.audit_journal", 365 * _DAY, StoreAction.PSEUDONYMISE),
    # AG-UI resume journal (0007_agui_event_journal). 7 days because a client more than
    # MAX_RESUME_EVENTS behind reloads rather than replays, so a longer duration would hold
    # personal data no feature reads.
    RetentionRule("postgres.agui_event_journal", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.idempotency_keys", _DAY, StoreAction.DELETE),
    RetentionRule("objects.versity_gw", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("objects.exports", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("qdrant.chunks", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("redis.cache", 3_600, StoreAction.DELETE),
    RetentionRule("rabbitmq.queues", 7 * _DAY, StoreAction.DELETE),
    # `langgraph.checkpoints` was here and is removed deliberately. No migration creates a
    # checkpoint relation, nothing writes one, and the erasure proof counted
    # `run_checkpoint_refs`, a table that does not exist - so the row described a 7-day purge and
    # a delete that could never run. A checklist row for a store that does not exist is not a
    # safeguard: it is a step no sweep can discharge, which left every subject right permanently
    # incompletable, arts. 15 and 16 deadlines included.
    #
    # It comes back only with the store: a retention row, an erasure row with a *runnable* proof,
    # a purger and a DPIA screening update, in the same change - and holding references, never
    # content, because an opaque state blob cannot support provable erasure.
    RetentionRule("worker.tempfs", 3_600, StoreAction.DELETE),
    RetentionRule("logs.technical", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("identity.tinyauth", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("backups.rolling", 30 * _DAY, StoreAction.REPLAY_ON_RESTORE),
    RetentionRule("provider.external", 30 * _DAY, StoreAction.DELETE),
)

ALL_STORES: Final[tuple[str, ...]] = tuple(rule.store for rule in RETENTION_TABLE)


def rule_for(store: str) -> RetentionRule:
    for rule in RETENTION_TABLE:
        if rule.store == store:
            return rule
    # An unknown store has no retention rule, so it may not hold data: fail closed.
    raise ValidationFailed("store is not in the retention table", store=store)


def validate_duration(store: str, seconds: int | None) -> int:
    if seconds is None or seconds <= 0:
        raise ValidationFailed("retention duration must be finite and positive", store=store)
    maximum = rule_for(store).max_seconds
    if seconds > maximum:
        raise ValidationFailed(
            "retention duration exceeds the policy maximum", store=store, limit=maximum
        )
    return seconds


__all__ = ["ALL_STORES", "RETENTION_TABLE", "RetentionRule", "rule_for", "validate_duration"]
