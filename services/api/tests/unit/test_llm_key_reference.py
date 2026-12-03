"""`app/llm/keys.py`: the answer is always a NAME, and activation is checked first.

Two properties, both of which the module states and neither of which was checked:

1. **Activation is checked before the key is resolved**, so a provider the tenant never turned on
   cannot acquire a usable handle at all. Resolving first and checking after would leave a
   deactivated provider holding a reference for as long as the call took to assemble.
2. **Nothing here returns, logs or raises key material.** The tests below assert on
   `SecretRef.name` and on the *absence* of the value from every exception they provoke. The
   environment variable is set to an inert placeholder, never a credential.
"""

from __future__ import annotations

import pytest
from docagent_shared import DocAgentError

from app.errors import ProviderNotActivated
from app.llm.keys import assert_key_available, expected_key_name, key_ref_for
from app.llm.modes import Activation, ProviderMode
from app.privacy.key_custody import tenant_key_ref

TENANT = "tenant-a"
PROVIDER = "openai"
# An inert placeholder. The point of every assertion below is that this string never appears
# anywhere except the environment it is set in.
PLACEHOLDER = "not-a-real-key-placeholder"


def activation(mode: ProviderMode, *, active: bool = True) -> Activation:
    return Activation(
        provider_id=PROVIDER,
        tenant_id=TENANT,
        mode=mode,
        active=active,
        endpoint_url="https://api.example.test/v1" if mode is not ProviderMode.LOCAL else None,
    )


def test_the_expected_variable_name_is_disclosable_and_is_only_a_name() -> None:
    """An operator needs the name; "key missing" is not actionable."""
    name = expected_key_name(TENANT, PROVIDER)

    assert name == tenant_key_ref(TENANT, PROVIDER).name
    assert PLACEHOLDER not in name


def test_a_local_provider_has_no_key_and_that_is_an_answer_not_a_failure() -> None:
    """Mode A runs on a machine the tenant controls; `None` is correct, not a missing lookup."""
    assert (
        key_ref_for(activation(ProviderMode.LOCAL), provider_id=PROVIDER, tenant_id=TENANT) is None
    )


def test_an_inactive_provider_is_refused_before_any_key_is_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key IS configured here, so only the ordering can produce the refusal."""
    monkeypatch.setenv(expected_key_name(TENANT, PROVIDER), PLACEHOLDER)

    with pytest.raises(ProviderNotActivated):
        key_ref_for(
            activation(ProviderMode.TENANT_PROVIDER, active=False),
            provider_id=PROVIDER,
            tenant_id=TENANT,
        )


def test_a_provider_that_was_never_activated_is_refused() -> None:
    with pytest.raises(ProviderNotActivated):
        key_ref_for(None, provider_id=PROVIDER, tenant_id=TENANT)


def test_an_activated_provider_with_a_configured_key_yields_its_name_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(expected_key_name(TENANT, PROVIDER), PLACEHOLDER)

    ref = key_ref_for(
        activation(ProviderMode.TENANT_PROVIDER), provider_id=PROVIDER, tenant_id=TENANT
    )

    assert ref is not None
    assert ref.name == expected_key_name(TENANT, PROVIDER)
    # The reference is a name. The value is fetched at send time and never assigned to a field,
    # so neither repr nor str may carry it — a key that reaches a traceback is a leaked key.
    assert PLACEHOLDER not in repr(ref)
    assert PLACEHOLDER not in str(ref)


def test_an_activated_provider_with_no_configured_key_is_refused_by_name_not_by_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`no_tenant_key`: the refusal names the variable an operator must set, and nothing else."""
    monkeypatch.delenv(expected_key_name(TENANT, PROVIDER), raising=False)

    with pytest.raises(DocAgentError) as excinfo:
        key_ref_for(
            activation(ProviderMode.TENANT_PROVIDER), provider_id=PROVIDER, tenant_id=TENANT
        )

    message = f"{excinfo.value.message} {excinfo.value.details}"
    assert PLACEHOLDER not in message
    assert expected_key_name(TENANT, PROVIDER) in message


def test_assert_key_available_fails_early_rather_than_mid_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All it adds is WHEN: before a prompt is composed and a budget reserved."""
    monkeypatch.delenv(expected_key_name(TENANT, PROVIDER), raising=False)
    with pytest.raises(DocAgentError):
        assert_key_available(
            activation(ProviderMode.TENANT_PROVIDER), provider_id=PROVIDER, tenant_id=TENANT
        )

    monkeypatch.setenv(expected_key_name(TENANT, PROVIDER), PLACEHOLDER)
    assert (
        assert_key_available(
            activation(ProviderMode.TENANT_PROVIDER), provider_id=PROVIDER, tenant_id=TENANT
        )
        is None
    )


def test_assert_key_available_refuses_an_inactive_provider_too() -> None:
    with pytest.raises(ProviderNotActivated):
        assert_key_available(
            activation(ProviderMode.TENANT_PROVIDER, active=False),
            provider_id=PROVIDER,
            tenant_id=TENANT,
        )
