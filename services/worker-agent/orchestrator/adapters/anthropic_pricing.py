"""Anthropic list prices, in integer micro-USD per million tokens. Dated; never inferred.

Source: platform.claude.com model overview pages, read 2026-12-05 (Claude Sonnet 5.5: $2 / $10
per MTok; Claude Opus 5.5: $4 / $20 per MTok). Claude Haiku 5.5 is priced in tiers ("from $0.10 /
$0.50"), which this table does not model, so it is absent and a run naming it is refused rather
than budgeted at a guessed price. A price change is a new dated table, not an edit of this one.

Money is integer micro-USD throughout: no float reaches a budget.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

PRICES_AS_OF: Final = "2026-12-05"
_PER_MILLION: Final = 1_000_000


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input_micros_per_mtok: int
    output_micros_per_mtok: int

    def cost_micros(self, *, input_tokens: int, output_tokens: int) -> int:
        """Rounded up, so a budget can only be over-estimated, never under-estimated."""
        total = (
            input_tokens * self.input_micros_per_mtok + output_tokens * self.output_micros_per_mtok
        )
        return -(-total // _PER_MILLION)


PRICES: Final[dict[str, ModelPrice]] = {
    "claude-sonnet-5-5": ModelPrice(2_000_000, 10_000_000),
    "claude-opus-5-5": ModelPrice(4_000_000, 20_000_000),
}


def price_of(model_id: str) -> ModelPrice | None:
    return PRICES.get(model_id)


__all__ = ["PRICES", "PRICES_AS_OF", "ModelPrice", "price_of"]
