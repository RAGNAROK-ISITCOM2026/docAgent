"""Input loading and arithmetic shared by the quality suites. Standard library only.

Two rules are encoded here rather than repeated in each suite:

* An absent or empty input yields the literal ``"unmeasured"``, never 0.0 and never a default.
  A zero that means "nothing ran" is the single most expensive mistake an eval harness can make.
* A record carrying a forbidden key is a loud failure, not a silently dropped field. The agent
  suite uses this to refuse any per-person identifier.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

UNMEASURED = "unmeasured"

# Pages longer than this are excluded from edit-distance metrics and counted instead. Pure-Python
# DP is O(n*m); 20k x 20k cells would stall the suite, and a stalled suite reports nothing.
MAX_EDIT_CHARS = 20_000


class InputError(Exception):
    """A malformed input record. Raised with the file and line so it can be fixed, not guessed."""


def load_jsonl(
    path: Path,
    *,
    required_keys: Sequence[str] = (),
    forbidden_keys: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Read a JSONL file of objects. Blank lines and ``#`` comment lines are skipped."""
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for lineno, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise InputError(
                    f"{path}:{lineno}: not valid JSON - {error.msg}"
                ) from error
            if not isinstance(value, dict):
                raise InputError(f"{path}:{lineno}: expected a JSON object")
            missing = [key for key in required_keys if key not in value]
            if missing:
                raise InputError(f"{path}:{lineno}: missing required key(s) {missing}")
            present = [key for key in forbidden_keys if key in value]
            if present:
                raise InputError(
                    f"{path}:{lineno}: forbidden key(s) {present} - this suite reports "
                    "aggregates and must never receive a per-person identifier"
                )
            records.append(value)
    return records


def rate(numerator: float, denominator: int, *, min_population: int = 1) -> float | str:
    """A rate, or ``unmeasured`` when the population is too small to publish."""
    if denominator <= 0 or denominator < min_population:
        return UNMEASURED
    return round(numerator / denominator, 4)


def mean(values: Sequence[float], *, min_population: int = 1) -> float | str:
    if not values or len(values) < min_population:
        return UNMEASURED
    return round(sum(values) / len(values), 4)


def quantiles(
    values: Sequence[float], probes: Iterable[float]
) -> dict[str, float | str]:
    """Nearest-rank quantiles. Reported per probe so a thin sample is visible, not smoothed."""
    ordered = sorted(values)
    out: dict[str, float | str] = {}
    for probe in probes:
        label = f"p{round(probe * 100)}"
        if not ordered:
            out[label] = UNMEASURED
            continue
        index = min(len(ordered) - 1, max(0, round(probe * (len(ordered) - 1))))
        out[label] = round(float(ordered[index]), 4)
    return out


def histogram(values: Sequence[float], *, bins: int = 10) -> dict[str, int]:
    """Equal-width bins over [0, 1]; a distribution, because a mean confidence hides the tail."""
    counts = [0] * bins
    for value in values:
        clamped = min(1.0, max(0.0, float(value)))
        counts[min(bins - 1, int(clamped * bins))] += 1
    return {f"{i / bins:.1f}-{(i + 1) / bins:.1f}": counts[i] for i in range(bins)}


def normalise_text(text: str) -> str:
    """NFKC plus whitespace collapse - the only normalisation applied, so scores stay comparable.

    Deliberately script-agnostic: no Arabic diacritic or tatweel stripping, no case folding.
    A diacritic-insensitive MSA variant would be a different metric and is recorded as
    unmeasured rather than quietly folded into this one.
    """
    return " ".join(unicodedata.normalize("NFKC", text).split())


def edit_distance(
    a: Sequence[Any], b: Sequence[Any], *, cap: int = MAX_EDIT_CHARS
) -> int | None:
    """Levenshtein distance, or ``None`` when either side exceeds ``cap``.

    Common prefix and suffix are trimmed first: OCR errors are local, so this is the difference
    between a suite that finishes and one that does not.
    """
    if len(a) > cap or len(b) > cap:
        return None
    start = 0
    while start < len(a) and start < len(b) and a[start] == b[start]:
        start += 1
    end_a, end_b = len(a), len(b)
    while end_a > start and end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    left, right = a[start:end_a], b[start:end_b]
    if not left:
        return len(right)
    if not right:
        return len(left)

    previous = list(range(len(right) + 1))
    for i, item in enumerate(left, start=1):
        current = [i] + [0] * len(right)
        for j, other in enumerate(right, start=1):
            current[j] = min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (item != other),
            )
        previous = current
    return previous[-1]
