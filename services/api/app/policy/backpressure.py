"""Back-pressure: above the operational queue threshold the API refuses new work instead of
letting the queue grow. On an 8 GB / 4 vCPU VPS an unbounded queue is an outage with a delay.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import BackPressureActive

# Retry-After is proportional to how far past the threshold the queue is, within bounds.
MIN_RETRY_AFTER_SECONDS = 5
MAX_RETRY_AFTER_SECONDS = 300


@dataclass(frozen=True, slots=True)
class BackPressureVerdict:
    accepted: bool
    queue_depth: int
    threshold: int
    retry_after_seconds: int

    def raise_if_rejected(self) -> None:
        if self.accepted:
            return
        raise BackPressureActive(
            "queue depth above the operational threshold",
            queue_depth=self.queue_depth,
            limit=self.threshold,
            retry_after_seconds=self.retry_after_seconds,
        )


def check_backpressure(queue_depth: int, *, threshold: int) -> BackPressureVerdict:
    if threshold < 1:
        # A missing threshold means "no measurement", which fails closed.
        return BackPressureVerdict(False, queue_depth, threshold, MAX_RETRY_AFTER_SECONDS)
    if queue_depth < threshold:
        return BackPressureVerdict(True, queue_depth, threshold, 0)
    overflow_ratio = (queue_depth - threshold) / threshold
    retry_after = int(MIN_RETRY_AFTER_SECONDS * (1 + overflow_ratio * 10))
    return BackPressureVerdict(
        False,
        queue_depth,
        threshold,
        min(MAX_RETRY_AFTER_SECONDS, max(MIN_RETRY_AFTER_SECONDS, retry_after)),
    )


def admit(queue_depth: int, *, threshold: int) -> BackPressureVerdict:
    verdict = check_backpressure(queue_depth, threshold=threshold)
    verdict.raise_if_rejected()
    return verdict


__all__ = [
    "MAX_RETRY_AFTER_SECONDS",
    "MIN_RETRY_AFTER_SECONDS",
    "BackPressureVerdict",
    "admit",
    "check_backpressure",
]
