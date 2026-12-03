"""Every agent has a matching in/out pair, and every pair is mission-scoped and accountable."""

from __future__ import annotations

import pytest
from conftest import SCHEMAS_DIR, load

AGENTS_DIR = SCHEMAS_DIR / "agents"
AGENTS = ("analyzer", "auditor", "editor", "verifier", "structurer")


@pytest.mark.parametrize("agent", AGENTS)
def test_pair_exists(agent: str) -> None:
    assert (AGENTS_DIR / f"{agent}.in.json").is_file()
    assert (AGENTS_DIR / f"{agent}.out.json").is_file()


@pytest.mark.parametrize("agent", AGENTS)
def test_input_carries_identity_and_imposed_limits(agent: str) -> None:
    document = load(AGENTS_DIR / f"{agent}.in.json")
    assert document["properties"]["invocation"]["$ref"].endswith("#/$defs/invocation")
    assert "invocation" in document["required"]
    invocation = load(AGENTS_DIR / "_agent-envelope.json")["$defs"]["invocation"]
    assert {"identity", "plan_id", "step_id", "attempt", "limits"} <= set(invocation["required"])
    assert invocation["properties"]["identity"]["$ref"].endswith("common/identity.json")


@pytest.mark.parametrize("agent", AGENTS)
def test_output_reports_an_outcome(agent: str) -> None:
    document = load(AGENTS_DIR / f"{agent}.out.json")
    assert "outcome" in document["required"]
    assert document["properties"]["outcome"]["$ref"].endswith("#/$defs/outcome")


@pytest.mark.parametrize("agent", AGENTS)
def test_output_cannot_widen_a_limit(agent: str) -> None:
    # Limits are input-only: an agent reports usage, it never returns a budget.
    names = set(load(AGENTS_DIR / f"{agent}.out.json")["properties"])
    assert not names & {"limits", "budgets", "budget", "max_tool_calls", "timeout_seconds"}


def test_usage_is_the_whole_of_what_a_trace_may_carry() -> None:
    usage = load(AGENTS_DIR / "_agent-envelope.json")["$defs"]["usage"]
    allowed = {
        "model_id",
        "provider",
        "tokens_in",
        "tokens_out",
        "duration_ms",
        "tool_calls",
        "cost_micros",
        "retries",
    }
    assert set(usage["properties"]) == allowed, "an LLM trace carries metrics, never content"


def test_inference_is_opt_in_for_the_analyzer() -> None:
    schema = load(AGENTS_DIR / "analyzer.in.json")["properties"]["allow_inference"]
    assert schema["default"] is False


def test_analyzer_needs_a_source() -> None:
    # No document and no evidence means no grounds; claims from the question alone are not
    # claims about a document.
    required_any = {
        entry["required"][0] for entry in load(AGENTS_DIR / "analyzer.in.json")["anyOf"]
    }
    assert required_any == {"document_ir", "evidence_pack"}
