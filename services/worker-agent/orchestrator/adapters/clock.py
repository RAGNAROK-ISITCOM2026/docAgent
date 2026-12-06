"""The production `ClockPort`. Timezone-aware UTC, as every stored timestamp must be."""

from __future__ import annotations

from datetime import UTC, datetime


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


__all__ = ["SystemClock"]
