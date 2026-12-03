"""The output privacy guard: a metric record may hold identifiers, labels and numbers only.

The suites read datasets that *do* contain synthetic document text - CER cannot be computed
without a reference string. The guarantee is therefore about the *output*: no field of a result
record can carry a span of document text, a prompt or a user question.

Rather than blocklisting words, which never holds, every string leaf and every key must look like
an identifier or an enum label: no whitespace, a narrow charset, bounded length. Free text taken
from a document fails all three at once, and so does a filename with a space, an email address,
and a sentence of OCR output.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any

MAX_STRING_LENGTH = 64

# Identifiers, enum labels, language tags, hex hashes, ISO timestamps, "expected>actual" pairs,
# and the literal "unmeasured". Note the absence of "@", "/" and any whitespace.
_ALLOWED_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:>|-+"
)


def _walk(node: Any, path: str) -> Iterator[tuple[str, str, str]]:
    """Yield (json_path, offending_string, reason) for every string leaf and key that fails."""
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            reason = _reject(str(key))
            if reason:
                yield (child, str(key), f"key {reason}")
            yield from _walk(value, child)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{path}[{index}]")
    elif isinstance(node, str):
        reason = _reject(node)
        if reason:
            yield (path, node, reason)


def _reject(value: str) -> str | None:
    if value == "":
        return None  # an empty string carries nothing
    if len(value) > MAX_STRING_LENGTH:
        return f"longer than {MAX_STRING_LENGTH} characters"
    if any(character.isspace() for character in value):
        return "contains whitespace, so it may be free text"
    bad = sorted({c for c in value if c not in _ALLOWED_CHARS})
    if bad:
        return f"contains disallowed character(s) {bad}"
    return None


def find_free_text(record: Any) -> list[dict[str, object]]:
    """Every violation in a result record. An empty list is the publishable state.

    The offending string is never returned: a guard that echoes the text it caught would leak it
    into the CI log it was built to protect. A length and a short digest are enough to locate it.
    """
    return [
        {
            "path": path,
            "reason": reason,
            "length": len(value),
            "digest": hashlib.sha256(value.encode("utf-8")).hexdigest()[:8],
        }
        for path, value, reason in _walk(record, "")
    ]


def assert_no_free_text(record: Any) -> None:
    """Raise if a result record could carry document text. Called by every suite before output."""
    violations = find_free_text(record)
    if violations:
        detail = "; ".join(f"{v['path']}: {v['reason']}" for v in violations[:5])
        raise ValueError(
            f"result record holds {len(violations)} field(s) that may contain free text: {detail}"
        )
