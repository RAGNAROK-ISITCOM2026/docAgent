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
    RetentionRule("postgres.upload_sessions", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.run_events", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("postgres.audit_journal", 365 * _DAY, StoreAction.PSEUDONYMISE),
    RetentionRule("postgres.idempotency_keys", _DAY, StoreAction.DELETE),
    RetentionRule("objects.versity_gw", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("objects.exports", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("qdrant.chunks", 30 * _DAY, StoreAction.DELETE),
    RetentionRule("redis.cache", 3_600, StoreAction.DELETE),
    RetentionRule("rabbitmq.queues", 7 * _DAY, StoreAction.DELETE),
    RetentionRule("langgraph.checkpoints", 7 * _DAY, StoreAction.DELETE),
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
