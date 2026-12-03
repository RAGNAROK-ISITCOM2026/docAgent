"""Second net: scrub the values of fields that passed the allowlist.

The allowlist is the guarantee; this is best effort against a value that is shaped like a secret
or like personal data even under an innocent field name (a `reason_code` built by string
concatenation, for instance). Redaction can never be disabled, in any environment.
"""

from __future__ import annotations

import re
from typing import Final

REDACTED: Final = "[redacted]"

_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),  # email
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+"),  # bearer token
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}\b"),  # provider api key
    re.compile(r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[:=]\s*\S+"),  # key=value secret
    re.compile(r"(?i)\b[a-z+]+://[^\s/@]+:[^\s/@]+@\S+"),  # dsn with password
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # ssn-like
    re.compile(r"(?i)\bset-cookie\b.*"),  # cookie header echo
    re.compile(r"\b[\w,\s-]+\.(?:pdf|docx?|xlsx?|png|jpe?g|tiff?|txt|csv)\b"),  # filename
)


def redact_text(value: str) -> str:
    redacted = value
    for pattern in _PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def redact_fields(fields: dict[str, object]) -> dict[str, object]:
    return {
        name: redact_text(value) if isinstance(value, str) else value
        for name, value in fields.items()
    }


__all__ = ["REDACTED", "redact_fields", "redact_text"]
