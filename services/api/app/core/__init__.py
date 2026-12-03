"""core — settings, secrets, request context, redacted logging, health probes.

A library, never a service. Everything here is importable without a web framework so that the
rules it enforces (log allowlist, identity trust, context shape) can be tested directly.
"""

from .context import bind_context, current_context, reset_context
from .identity import ForwardedIdentity, IdentityNotTrusted, TrustedProxies, forwarded_identity
from .logging import LOG_FIELD_ALLOWLIST, StructuredLogger, log_line
from .secrets import SecretRef, SecretUnavailable
from .settings import Settings, load_settings

__all__ = [
    "LOG_FIELD_ALLOWLIST",
    "ForwardedIdentity",
    "IdentityNotTrusted",
    "SecretRef",
    "SecretUnavailable",
    "Settings",
    "StructuredLogger",
    "TrustedProxies",
    "bind_context",
    "current_context",
    "forwarded_identity",
    "load_settings",
    "log_line",
    "reset_context",
]
