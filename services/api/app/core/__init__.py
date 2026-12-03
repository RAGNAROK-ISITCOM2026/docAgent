"""core — settings, secrets, request context, redacted logging, health probes.

A library, never a service. Everything here is importable without a web framework so that the
rules it enforces (log allowlist, identity trust, context shape) can be tested directly.
"""

from .context import bind_context, current_context, reset_context
from .identity import (
    AclVersionSource,
    ForwardedIdentity,
    ForwardedPrincipal,
    IdentityNotTrusted,
    TenantMembershipPort,
    TrustedProxies,
    forwarded_principal,
    resolve_identity,
)
from .logging import LOG_FIELD_ALLOWLIST, StructuredLogger, log_line
from .secrets import SecretRef, SecretUnavailable
from .settings import Settings, load_settings

__all__ = [
    "LOG_FIELD_ALLOWLIST",
    "AclVersionSource",
    "ForwardedIdentity",
    "ForwardedPrincipal",
    "IdentityNotTrusted",
    "SecretRef",
    "SecretUnavailable",
    "Settings",
    "StructuredLogger",
    "TenantMembershipPort",
    "TrustedProxies",
    "bind_context",
    "current_context",
    "forwarded_principal",
    "load_settings",
    "log_line",
    "reset_context",
    "resolve_identity",
]
