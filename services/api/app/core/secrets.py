"""Secrets are referenced by environment-variable NAME and read at the moment of use.

The value never lands in a Settings field, a repr, a log line or an exception message: a
`SecretRef` only remembers where to look.
"""

from __future__ import annotations

import os

from ..errors import ApiError


class SecretUnavailable(ApiError):
    """Fail fast at startup over degrading silently at runtime."""

    code = "internal_error"
    http_status = 500


class SecretRef:
    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        if not name or not name.strip():
            raise ValueError("a secret reference needs an environment variable name")
        self._name = name.strip()

    @property
    def name(self) -> str:
        """The NAME is safe to log and document; the value is not."""
        return self._name

    def resolve(self, env: dict[str, str] | None = None) -> str:
        source = os.environ if env is None else env
        value = source.get(self._name)
        if value is None or value == "":
            # The name, never a hint about the expected value.
            raise SecretUnavailable("secret reference is not set", secret_name=self._name)
        return value

    def is_present(self, env: dict[str, str] | None = None) -> bool:
        source = os.environ if env is None else env
        return bool(source.get(self._name))

    def __repr__(self) -> str:
        return f"SecretRef(name={self._name!r}, value=<redacted>)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretRef) and other._name == self._name

    def __hash__(self) -> int:
        return hash(("SecretRef", self._name))


__all__ = ["SecretRef", "SecretUnavailable"]
