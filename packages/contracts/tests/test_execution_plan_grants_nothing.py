"""The Decision Maker selects a workflow. It can never grant anything.

The plan is the one agent output that steers the run, which makes it the obvious target for a
prompt injection: get the planner to emit a role, a tool or a wider budget and the rest of the
pipeline would honour it. So the plan has no field for any of that, and this test is what keeps
it that way when someone later adds "just one" convenience field.
"""

from __future__ import annotations

import pytest
from conftest import SCHEMAS_DIR, load, property_names, walk

PLAN = load(SCHEMAS_DIR / "execution-plan.json")

FORBIDDEN = frozenset(
    {
        "role",
        "roles",
        "permission",
        "permissions",
        "grant",
        "grants",
        "scope",
        "scopes",
        "acl",
        "acl_override",
        "capability",
        "capabilities",
        "tool",
        "tools",
        "tool_allowlist",
        "allowlist",
        "budget",
        "budgets",
        "limits",
        "max_tool_calls",
        "max_cost_micros",
        "timeout_seconds",
        "skip_review",
        "bypass_review",
        "waive_review",
        "review_waiver",
        "override",
        "overrides",
        "elevate",
        "impersonate",
        "service_account",
        "credentials",
        "api_key",
        "token",
        "secret",
    }
)


def test_plan_declares_no_authorising_field() -> None:
    declared = {name for _pointer, name in property_names(PLAN)}
    offenders = sorted(declared & FORBIDDEN)
    assert not offenders, f"execution-plan.json would grant: {offenders}"


def test_guard_is_applied_at_the_root_and_to_every_step() -> None:
    assert any(rule.get("$ref") == "#/$defs/grantsNothing" for rule in PLAN.get("allOf", [])), (
        "the root is not guarded"
    )
    for container in (PLAN["$defs"]["step"], PLAN["properties"]["decision"]):
        assert any(
            rule.get("$ref") == "#/$defs/grantsNothing" for rule in container.get("allOf", [])
        ), "a nested object is not guarded"


def test_guard_names_the_dangerous_fields() -> None:
    guarded = {entry["required"][0] for entry in PLAN["$defs"]["grantsNothing"]["not"]["anyOf"]}
    for critical in (
        "role",
        "permissions",
        "tools",
        "tool_allowlist",
        "budgets",
        "skip_review",
        "bypass_review",
        "impersonate",
        "api_key",
    ):
        assert critical in guarded, f"the guard does not forbid {critical}"


def test_review_required_is_mandatory() -> None:
    # Absent would be read as "no review needed", which is exactly the wrong default.
    assert "review_required" in PLAN["required"]
    assert PLAN["properties"]["review_required"]["type"] == "boolean"


def test_agents_and_workflows_come_from_closed_sets() -> None:
    step = PLAN["$defs"]["step"]
    assert step["properties"]["agent"]["enum"], "a plan could name an arbitrary agent"
    assert "pattern" in PLAN["properties"]["workflow_id"]
    assert "reason_key" in step["required"], "an unexplained step is not auditable"


@pytest.mark.parametrize("pointer_fragment", ["/properties", "/$defs"])
def test_no_free_text_rationale(pointer_fragment: str) -> None:
    # Reasons are catalogue keys. Model prose in a reason field is an injection surface and a
    # privacy leak at once.
    for pointer, node in walk(PLAN):
        if not (pointer.endswith("/properties") and isinstance(node, dict)):
            continue
        for name, schema in node.items():
            if name.endswith("_key") and isinstance(schema, dict):
                assert "pattern" in schema, f"{name} is not constrained to a key"
