"""Quotas and back-pressure: a limit refuses, it never degrades, and an unknown limit is zero."""

from __future__ import annotations

import pytest

from app.errors import BackPressureActive, DurationLimitExceeded, QuotaExceeded
from app.policy.backpressure import (
    MAX_RETRY_AFTER_SECONDS,
    MIN_RETRY_AFTER_SECONDS,
    admit,
    check_backpressure,
)
from app.policy.quotas import (
    DEFAULT_POLICY,
    QuotaKind,
    QuotaPolicy,
    check_quota,
    consume_quota,
    enforce_run_duration,
)

TIGHT = QuotaPolicy(
    limits={QuotaKind.DOCUMENTS_PER_DAY: 2},
    windows={},
    max_file_bytes=1024,
    max_pages=5,
    max_run_duration_seconds=60,
)


def test_quota_within_limit_is_allowed() -> None:
    assert check_quota(TIGHT, QuotaKind.DOCUMENTS_PER_DAY, used=1).allowed


def test_quota_at_the_limit_refuses() -> None:
    with pytest.raises(QuotaExceeded) as excinfo:
        consume_quota(TIGHT, QuotaKind.DOCUMENTS_PER_DAY, used=2)
    assert excinfo.value.details["limit"] == 2
    assert excinfo.value.details["retry_after_seconds"] > 0


def test_an_unconfigured_quota_is_zero_not_unlimited() -> None:
    with pytest.raises(QuotaExceeded):
        consume_quota(TIGHT, QuotaKind.LLM_TOKENS_PER_DAY, used=0)


def test_run_duration_cap_is_enforced() -> None:
    with pytest.raises(DurationLimitExceeded):
        enforce_run_duration(TIGHT, requested_seconds=61)
    enforce_run_duration(TIGHT, requested_seconds=60)


def test_default_policy_has_every_quota_kind() -> None:
    assert set(DEFAULT_POLICY.limits) == set(QuotaKind)


def test_queue_below_threshold_is_admitted() -> None:
    assert check_backpressure(10, threshold=100).accepted


def test_queue_at_threshold_is_refused_with_retry_after() -> None:
    with pytest.raises(BackPressureActive) as excinfo:
        admit(100, threshold=100)
    assert excinfo.value.details["retry_after_seconds"] >= MIN_RETRY_AFTER_SECONDS
    assert excinfo.value.code == "back_pressure_active"


def test_retry_after_grows_with_the_overflow_and_stays_bounded() -> None:
    small = check_backpressure(120, threshold=100).retry_after_seconds
    large = check_backpressure(10_000, threshold=100).retry_after_seconds
    assert small < large <= MAX_RETRY_AFTER_SECONDS


def test_a_missing_threshold_fails_closed() -> None:
    verdict = check_backpressure(0, threshold=0)
    assert not verdict.accepted and verdict.retry_after_seconds == MAX_RETRY_AFTER_SECONDS
