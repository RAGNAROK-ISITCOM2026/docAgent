"""No silent fallback: not to another provider, not to another region, not to another retention
policy — and Sensitive content never leaves a local provider without a logged authorization.
"""

from __future__ import annotations

import pytest
from docagent_shared import Sensitivity
from factories import make_context

from app.errors import (
    EndpointRefused,
    ProviderBudgetExceeded,
    ProviderNotActivated,
    ProviderUnavailable,
)
from app.llm import (
    Activation,
    CallBudget,
    Capability,
    ModelEntry,
    ModelRegistry,
    ProviderMode,
    TaskClass,
    resolve_target,
)
from app.llm.gateway import filter_tool_calls
from app.llm.modes import confirm_activation, deactivate

BUDGET = CallBudget(
    max_output_tokens=2048,
    timeout_seconds=30,
    max_retries=2,
    remaining_tokens=10_000,
    remaining_cost_micros=1_000_000,
)


def registry() -> ModelRegistry:
    return ModelRegistry(
        (
            ModelEntry(
                provider_id="local-ollama",
                model_id="qwen2.5",
                version="7b",
                task_classes=frozenset({TaskClass.ECONOMY}),
                capabilities=frozenset({Capability.CHAT, Capability.JSON_SCHEMA}),
                context_length=8192,
                max_output_tokens=1024,
                is_local=True,
            ),
            ModelEntry(
                provider_id="vendor-x",
                model_id="big-model",
                version="2026-01",
                task_classes=frozenset({TaskClass.REASONING}),
                capabilities=frozenset({Capability.CHAT}),
                context_length=100_000,
                max_output_tokens=4096,
            ),
        )
    )


def resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def activation(**kwargs: object) -> Activation:
    base: dict[str, object] = {
        "provider_id": "vendor-x",
        "tenant_id": "tenant-a",
        "mode": ProviderMode.TENANT_PROVIDER,
        "endpoint_url": "https://api.vendor-x.example/v1",
        "active": True,
        "region": "eu-west",
        "retention_days": 0,
    }
    return Activation.model_validate({**base, **kwargs})


def test_no_provider_is_active_by_default() -> None:
    with pytest.raises(ProviderNotActivated):
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=None,
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )


def test_a_deactivated_provider_stops_new_sends() -> None:
    with pytest.raises(ProviderNotActivated):
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=deactivate(activation()),
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )


def test_a_missing_capability_fails_instead_of_switching_provider() -> None:
    with pytest.raises(ProviderUnavailable) as excinfo:
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=activation(),
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            required_capabilities=frozenset({Capability.TOOL_CALLING}),
            budget=BUDGET,
            resolver=resolver,
        )
    assert excinfo.value.details["reason_code"] == "capability_missing"
    # The other provider in the registry is never considered as a substitute.
    assert excinfo.value.details["provider"] == "vendor-x"


def test_a_missing_task_class_does_not_fall_back_to_another_class() -> None:
    with pytest.raises(ProviderUnavailable):
        resolve_target(
            make_context(),
            task_class=TaskClass.FAST,
            registry=registry(),
            activation=activation(),
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )


def test_sensitive_content_refuses_a_non_local_provider() -> None:
    with pytest.raises(ProviderNotActivated) as excinfo:
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=activation(),
            sensitivity=Sensitivity.SENSITIVE,
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )
    assert excinfo.value.details["reason_code"] == "sensitive_requires_local"


def test_unknown_sensitivity_is_treated_as_sensitive_here_too() -> None:
    with pytest.raises(ProviderNotActivated):
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=activation(),
            sensitivity="not-a-level",
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )


def test_sensitive_reaches_an_external_provider_only_with_both_authorizations() -> None:
    target = resolve_target(
        make_context(),
        task_class=TaskClass.REASONING,
        registry=registry(),
        activation=activation(external_sensitive_authorised=True),
        sensitivity=Sensitivity.SENSITIVE,
        external_sensitive_authorised=True,
        budget=BUDGET,
        resolver=resolver,
    )
    assert target.provider_id == "vendor-x"


def test_sensitive_is_fine_on_a_local_provider() -> None:
    target = resolve_target(
        make_context(),
        task_class=TaskClass.ECONOMY,
        registry=registry(),
        activation=activation(
            provider_id="local-ollama", mode=ProviderMode.LOCAL, endpoint_url=None
        ),
        sensitivity=Sensitivity.SENSITIVE,
        external_sensitive_authorised=False,
        budget=BUDGET,
        resolver=resolver,
    )
    assert target.mode is ProviderMode.LOCAL and target.endpoint is None


def test_an_exhausted_budget_stops_the_run() -> None:
    with pytest.raises(ProviderBudgetExceeded):
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=activation(),
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            budget=CallBudget(2048, 30, 2, 0, 1_000),
            resolver=resolver,
        )


def test_output_cap_is_the_stricter_of_budget_and_model() -> None:
    target = resolve_target(
        make_context(),
        task_class=TaskClass.ECONOMY,
        registry=registry(),
        activation=activation(
            provider_id="local-ollama", mode=ProviderMode.LOCAL, endpoint_url=None
        ),
        sensitivity=Sensitivity.INTERNAL,
        external_sensitive_authorised=False,
        budget=BUDGET,
        resolver=resolver,
    )
    assert target.budget.max_output_tokens == 1024


def test_a_refused_endpoint_is_not_replaced_by_another() -> None:
    with pytest.raises(EndpointRefused):
        resolve_target(
            make_context(),
            task_class=TaskClass.REASONING,
            registry=registry(),
            activation=activation(endpoint_url="https://169.254.169.254/v1"),
            sensitivity=Sensitivity.INTERNAL,
            external_sensitive_authorised=False,
            budget=BUDGET,
            resolver=resolver,
        )


def test_platform_key_mode_is_refused_when_disabled() -> None:
    from datetime import UTC, datetime

    from app.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        confirm_activation(
            activation(mode=ProviderMode.PLATFORM_KEY, active=False),
            confirmed_by="user-1",
            confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
            displayed_text_hash="abc",
            platform_key_enabled=False,
        )


def test_tool_calls_outside_the_allowlist_are_dropped() -> None:
    kept, dropped = filter_tool_calls(
        ["search_documents", "exfiltrate", "rm_rf"], allowlist=frozenset({"search_documents"})
    )
    assert kept == ("search_documents",) and len(dropped) == 2
