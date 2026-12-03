"""Where `gateway.Target.key_ref` comes from. References only — never a key value.

The custody *rule* is `../privacy/key_custody.py`: privacy supplies the constraint, and
`privacy/README.md` assigns key *handling* to this module. This file is deliberately thin. It
exists so exactly one place in the LLM path answers "which secret does this tenant's call to this
provider use?", and so the answer is always a `SecretRef` — a NAME — that the transport resolves
at the moment of the call.

The hard rule, restated because it is the whole point: **nothing here returns, logs, stores,
compares or raises key material.** `SecretRef.resolve()` is called by the provider client at send
time; the value is never assigned to a field, never put in an exception message, and never written
into a test fixture. A key that reaches a traceback is a leaked key.

One key per tenant per provider, never shared. A platform key spread across tenants would turn a
provider's rate limit, its bill and its abuse history into a cross-tenant channel, and would make
revoking one tenant's access impossible without revoking everyone's — which is why mode C is off
by default and gated on a DPA (`modes.confirm_activation`).
"""

from __future__ import annotations

from datetime import UTC, datetime

from ..core.secrets import SecretRef
from ..privacy.key_custody import (
    KeyCustodyPort,
    SealedProviderKey,
    resolve_provider_key,
    tenant_key_ref,
)
from .modes import Activation, ProviderMode, require_active


def key_ref_for(
    activation: Activation | None,
    *,
    provider_id: str,
    tenant_id: str,
    custody: KeyCustodyPort | None = None,
    sealed: SealedProviderKey | None = None,
    now: datetime | None = None,
) -> SecretRef | None:
    """The secret reference for one tenant's call to one provider, or `None` for a local model.

    Raises rather than returning a reference that would fail later: `resolve_provider_key`
    refuses a tenant with no configured key and a sealed-only tenant (`key_is_sealed`), because a
    sealed key yields *material*, not a reference. `unseal_provider_key` is that other path, and
    it is called at the point of use so the material goes out of scope with the request.

    Activation is checked **first** and that ordering is the point: `require_active` raises
    `provider_not_activated` for a provider the tenant never turned on, so an inactive provider
    cannot acquire a key reference at all. Resolving the reference first and checking activation
    afterwards would leave a deactivated provider holding a usable handle for as long as the call
    took to assemble.

    Mode A (a local endpoint the tenant controls) has no key. `None` is the correct answer there,
    not a missing one, and the gateway must not read it as a failed lookup.
    """
    active = require_active(activation, provider_id=provider_id, tenant_id=tenant_id)
    if active.mode is ProviderMode.LOCAL:
        return None
    return resolve_provider_key(
        custody,
        tenant_id=tenant_id,
        provider_id=provider_id,
        sealed=sealed,
        now=now or datetime.now(UTC),
    )


def expected_key_name(tenant_id: str, provider_id: str) -> str:
    """The env var NAME an operator must set for this tenant and provider.

    A string, because the name is the one thing about a key that *is* safe to show: an operator
    configuring a deployment needs it, and "set `DOCAGENT_PROVIDER_KEY__ACME__OPENAI`" is
    actionable where "key missing" is not. The value behind it never passes through here.
    """
    return tenant_key_ref(tenant_id, provider_id).name


def assert_key_available(
    activation: Activation | None,
    *,
    provider_id: str,
    tenant_id: str,
) -> None:
    """Resolve the reference now, so a misconfiguration lands before a prompt is composed.

    This deliberately does **not** re-implement the presence check.
    `privacy.key_custody.resolve_provider_key` already refuses a tenant with no configured key
    (`no_tenant_key`) and a sealed-only tenant (`key_is_sealed`), and it names the secret without
    revealing it. Restating that here would be a second copy of a privacy rule B owns — and the
    copy that drifts is the one that eventually says yes when the original says no.

    All this adds is *when*: calling it at the start of a call path means the failure arrives
    before a request is built and a budget reserved, rather than halfway through.
    """
    key_ref_for(activation, provider_id=provider_id, tenant_id=tenant_id)


__all__ = ["assert_key_available", "expected_key_name", "key_ref_for"]
