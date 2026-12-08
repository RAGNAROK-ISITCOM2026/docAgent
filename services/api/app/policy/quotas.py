"""Per-tenant quotas and per-user rate limits. Exhaustion is a `429` with `Retry-After`, never a
degraded result and never a silently truncated job.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from docagent_shared import RequestContext

from ..errors import DurationLimitExceeded, PageLimitExceeded, PayloadTooLarge, QuotaExceeded


class QuotaKind(StrEnum):
    DOCUMENTS_PER_DAY = "documents_per_day"
    PAGES_PER_DAY = "pages_per_day"
    JOBS_PER_HOUR = "jobs_per_hour"
    EXPORTS_PER_DAY = "exports_per_day"
    LLM_TOKENS_PER_DAY = "llm_tokens_per_day"
    LLM_COST_MICROS_PER_DAY = "llm_cost_micros_per_day"
    # Chat turns (ADR 0023). Its own counter, so chatting can never spend the run allowance.
    ASSISTANT_MESSAGES_PER_HOUR = "assistant_messages_per_hour"
    # The same allowance per USER, so one user cannot spend the tenant's chat allowance alone.
    ASSISTANT_MESSAGES_PER_USER_HOUR = "assistant_messages_per_user_hour"


# Kinds counted per user rather than per tenant (`usage.usage_key` hashes the user into the key).
PER_USER_KINDS: frozenset[QuotaKind] = frozenset({QuotaKind.ASSISTANT_MESSAGES_PER_USER_HOUR})


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    limits: dict[QuotaKind, int]
    windows: dict[QuotaKind, int]
    max_file_bytes: int
    max_pages: int
    max_run_duration_seconds: int

    def limit_for(self, kind: QuotaKind) -> int:
        # An unknown quota kind is zero, not unlimited.
        return self.limits.get(kind, 0)

    def window_for(self, kind: QuotaKind) -> int:
        return self.windows.get(kind, 86_400)


DEFAULT_POLICY = QuotaPolicy(
    limits={
        QuotaKind.DOCUMENTS_PER_DAY: 200,
        QuotaKind.PAGES_PER_DAY: 2_000,
        QuotaKind.JOBS_PER_HOUR: 120,
        QuotaKind.EXPORTS_PER_DAY: 100,
        QuotaKind.LLM_TOKENS_PER_DAY: 500_000,
        QuotaKind.LLM_COST_MICROS_PER_DAY: 5_000_000,
        QuotaKind.ASSISTANT_MESSAGES_PER_HOUR: 300,
        QuotaKind.ASSISTANT_MESSAGES_PER_USER_HOUR: 60,
    },
    windows={
        QuotaKind.JOBS_PER_HOUR: 3_600,
        QuotaKind.ASSISTANT_MESSAGES_PER_HOUR: 3_600,
        QuotaKind.ASSISTANT_MESSAGES_PER_USER_HOUR: 3_600,
    },
    max_file_bytes=25 * 1024 * 1024,
    max_pages=300,
    max_run_duration_seconds=900,
)


@dataclass(frozen=True, slots=True)
class QuotaVerdict:
    kind: QuotaKind
    allowed: bool
    limit: int
    used: int
    requested: int
    retry_after_seconds: int

    def raise_if_denied(self) -> None:
        if self.allowed:
            return
        raise QuotaExceeded(
            "tenant quota exhausted for this window",
            quota=self.kind.value,
            limit=self.limit,
            observed=self.used + self.requested,
            retry_after_seconds=self.retry_after_seconds,
        )


def check_quota(
    policy: QuotaPolicy,
    kind: QuotaKind,
    *,
    used: int,
    requested: int = 1,
) -> QuotaVerdict:
    limit = policy.limit_for(kind)
    window = policy.window_for(kind)
    allowed = requested > 0 and used + requested <= limit
    return QuotaVerdict(
        kind=kind,
        allowed=allowed,
        limit=limit,
        used=used,
        requested=requested,
        retry_after_seconds=0 if allowed else window,
    )


def consume_quota(
    policy: QuotaPolicy, kind: QuotaKind, *, used: int, requested: int = 1
) -> QuotaVerdict:
    verdict = check_quota(policy, kind, used=used, requested=requested)
    verdict.raise_if_denied()
    return verdict


def enforce_upload_caps(policy: QuotaPolicy, *, byte_count: int, page_count: int | None) -> None:
    """Hard per-file caps, independent of the per-day quota."""
    if byte_count > policy.max_file_bytes:
        raise PayloadTooLarge(
            "file exceeds the per-file size cap",
            limit=policy.max_file_bytes,
            observed=byte_count,
        )
    if page_count is not None and page_count > policy.max_pages:
        raise PageLimitExceeded(
            "file exceeds the per-file page cap", limit=policy.max_pages, observed=page_count
        )


def enforce_run_duration(policy: QuotaPolicy, *, requested_seconds: int) -> None:
    if requested_seconds > policy.max_run_duration_seconds:
        raise DurationLimitExceeded(
            "requested run duration exceeds the tenant cap",
            limit=policy.max_run_duration_seconds,
            observed=requested_seconds,
        )


def quota_cache_suffix(context: RequestContext, kind: QuotaKind) -> str:
    """Counters live in Redis under the mandatory scoped key; TTL is the quota window."""
    return f"quota:{kind.value}:{context.tenant_id}"


__all__ = [
    "DEFAULT_POLICY",
    "QuotaKind",
    "QuotaPolicy",
    "QuotaVerdict",
    "check_quota",
    "consume_quota",
    "enforce_run_duration",
    "enforce_upload_caps",
    "quota_cache_suffix",
]
