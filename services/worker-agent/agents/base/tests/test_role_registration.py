"""Which of the nine `AgentRole`s carry a contract, and why the other four deliberately do not.

`AgentRole` declares nine actors; five call `register_agent()`. The gap reads like four missing
implementations. It is not: three of the four are actors that *must not* be bounded by an
`AgentContract`, and one is a deterministic pipeline that already enforces more than the agent
runtime would. Registering them would produce entries no `run_agent` call site could ever use,
and in one case a mechanism able to discard a human decision.

This module exists so each decision is a checked invariant rather than a paragraph in a README.
Register one of the four and these tests go red, forcing whoever does it to come here and replace
the reasoning — which is the point. `test_contract.py` already covers registry *mechanics*
(duplicate refusal, fail-closed lookup, the five resolving); this file covers only the ledger.

See `agents/README.md` §4 for the long form of each decision.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from agents.base.contract import (
    REGISTRY,
    AgentRole,
    ContractLimits,
    get_contract,
)
from agents.base.errors import AgentContractError

# The four roles with no contract, and the one-line reason each is absent.
DELIBERATELY_UNREGISTERED: dict[AgentRole, str] = {
    AgentRole.INGESTION_OCR: "executes in the worker-ocr deployment unit, not in the agent plane",
    AgentRole.STRUCTURER_EXPORT: "deterministic export path; holds the object-store credential",
    AgentRole.EVALUATOR: "offline harness over recorded traces; no tenant content, no run",
    AgentRole.HUMAN_REVIEWER: "a person is not a bounded actor and takes no deadline",
}

SHIPPED: tuple[AgentRole, ...] = (
    AgentRole.ANALYZER,
    AgentRole.AUDITOR,
    AgentRole.EDITOR,
    AgentRole.RETRIEVER,
    AgentRole.VERIFIER,
)

_AGENTS_DIR = Path(__file__).resolve().parents[2]
_WORKER_ROOT = _AGENTS_DIR.parent
_THIS_FILE = Path(__file__).name
_OCR_DISTRIBUTION = "docagent-worker-ocr"


@pytest.fixture(autouse=True)
def _agent_modules_imported() -> None:
    """The registry is process-wide and filled at import time; import all five explicitly.

    Without this, the counts below would depend on which other suite ran first.
    """
    import agents.analyzer
    import agents.auditor
    import agents.editor
    import agents.retriever
    import agents.verifier  # noqa: F401


# --- the ledger: nine declared, five registered, four accounted for ----------------------------


def test_every_declared_role_is_either_registered_or_listed_as_deliberately_absent() -> None:
    """No role may be silently unaccounted for. This is the test that forces the decision."""
    accounted = set(SHIPPED) | set(DELIBERATELY_UNREGISTERED)

    assert accounted == set(AgentRole), (
        "a new AgentRole must either register a contract or be recorded here with its reason"
    )


def test_the_registry_holds_exactly_the_five_shipped_roles() -> None:
    """Pins both directions: a sixth registration and a deleted one are both failures."""
    assert REGISTRY.roles() == tuple(sorted(SHIPPED))


@pytest.mark.parametrize("role", sorted(DELIBERATELY_UNREGISTERED))
def test_an_unregistered_role_fails_closed_instead_of_returning_a_default(
    role: AgentRole,
) -> None:
    """Absence is reported, never improvised. A default contract would be a mission with no
    owner, an empty allowlist and a budget nobody chose — an agent that merely looks governed."""
    with pytest.raises(AgentContractError):
        get_contract(role)


@pytest.mark.parametrize("role", sorted(DELIBERATELY_UNREGISTERED))
def test_each_deliberate_absence_carries_a_recorded_reason(role: AgentRole) -> None:
    assert DELIBERATELY_UNREGISTERED[role].strip()


# --- INGESTION_OCR: a different deployment unit ------------------------------------------------


def test_the_agent_plane_cannot_even_import_the_ocr_implementation() -> None:
    """OCR is not an agent because it does not run here, and that is structural, not a preference.

    `worker_ocr` is a separate deployment unit owning the object store, the antivirus and the
    engine. Were `INGESTION_OCR` to hold a contract in this process, `run_agent` could name an
    actor it has no way to execute; giving it one would mean importing the OCR stack into the
    agent worker or turning an individual agent into a network microservice, which CLAUDE.md §1
    forbids outright. Its declared tools (S3, native PDF extraction, the OCR model) are also the
    worker's own capabilities, not broker-mediated tools some prompt chooses between — the Tool
    Broker exists to stop a prompted actor picking an unauthorized tool, and OCR picks nothing.

    Checked against what the image installs, not against `sys.path`: CI and local development put
    every package in one shared venv, where `worker_ocr` is always findable. The worker-agent image
    resolves only this package's pyproject and uv.lock, so neither may name the OCR distribution.
    """
    project = tomllib.loads((_WORKER_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = list(project["project"].get("dependencies", []))
    for extra in project["project"].get("optional-dependencies", {}).values():
        declared.extend(extra)
    assert not [dep for dep in declared if dep.lower().startswith(_OCR_DISTRIBUTION)]

    lock = (_WORKER_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert f'name = "{_OCR_DISTRIBUTION}"' not in lock


def test_no_agent_module_imports_the_ocr_worker() -> None:
    """Guards the boundary above against a future import instead of trusting sys.path."""
    offenders = [
        path.relative_to(_WORKER_ROOT).as_posix()
        for path in _AGENTS_DIR.rglob("*.py")
        if path.name != _THIS_FILE and "worker_ocr" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


# --- STRUCTURER_EXPORT: deterministic, and credential-holding ----------------------------------


def test_the_export_path_is_not_registered_as_an_agent() -> None:
    """The spec's Structurer/Export agent is `export/`, and it is deliberately not an agent.

    Its declared tools are schema validation, the renderers and VersityGW. The first is in-process
    type checking rather than a broker-mediated tool; the third is an object-store credential, and
    `agents/README.md` §1 is explicit that no agent holds general storage credentials. The
    `export.jobs` consumer holds that port instead, outside the agent plane.

    Nothing is lost by the split: `assert_export_allowed` proves ACL before assembly and again on
    the assembled result, and an export without citations is refused with no flag to disable it.
    Those are stronger controls than `run_agent`'s clamp, which bounds tokens, deadline, retries
    and tool calls — none of which an export consumes. Routing the path through an agent contract
    would add a layer whose only effect is to suggest the clamp is the enforcement.
    """
    export_dir = _WORKER_ROOT / "export"
    offenders = [
        path.relative_to(_WORKER_ROOT).as_posix()
        for path in export_dir.rglob("*.py")
        if "register_agent(" in path.read_text(encoding="utf-8")
    ]

    assert offenders == [], "export/ must not register an agent; see this test's docstring"


def test_the_structurer_selector_is_not_the_structurer_export_agent() -> None:
    """The naming trap, pinned. `agents/structurer/` picks a report outline from the subject and
    evidence statistics; it writes no artifact and is not this role's implementation."""
    import agents.structurer

    assert AgentRole.STRUCTURER_EXPORT not in REGISTRY
    assert not hasattr(agents.structurer, "STRUCTURER_EXPORT_CONTRACT")


# --- EVALUATOR: offline, which is what keeps it unable to gate a run ---------------------------


def test_no_agent_module_imports_the_evaluation_harness() -> None:
    """The Evaluator measures runs; it must not take part in one.

    The harness in `evaluation/harness/` is standard-library-only, reads recorded traces from
    JSONL, aggregates behind a minimum population and passes every output field through
    `assert_no_free_text`. It holds no `RequestContext`, so it has no tenant content access —
    which is exactly why a score it produces cannot reach into a live run and lower a review.
    Making it an in-graph agent would hand it the content it is designed not to see and would put
    a global score on the path of a decision policy assigns to a human. The spec's "review
    decision" half of this role is therefore still unbuilt, and when it is built it must be able
    only to RAISE review.
    """
    offenders = [
        path.relative_to(_WORKER_ROOT).as_posix()
        for path in _AGENTS_DIR.rglob("*.py")
        if path.name != _THIS_FILE and "evaluation.harness" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


# --- HUMAN_REVIEWER: the one whose registration would actively cause harm -----------------------


def test_a_contract_cannot_express_an_unbounded_deadline() -> None:
    """The reason the Human Reviewer must never be an `AgentContract`.

    `ContractLimits.timeout_seconds` is required and `ge=1`: there is no value meaning "wait as
    long as the person needs". `run_agent` re-checks the deadline *after* the handler returns, so
    a late result is discarded rather than accepted. Model a person with this and you have built
    a mechanism that throws away a human decision because it arrived late — precisely the
    review-removal CLAUDE.md §2 and ADR 0013 forbid.

    The role therefore stays what it is: a gate that halts the graph (`review_gate`) plus an
    approval route that re-checks authorization at decision time, with no deadline and no budget.
    """
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError; exact type irrelevant
        ContractLimits(
            max_output_tokens=1,
            timeout_seconds=None,  # type: ignore[arg-type]
            max_attempts=1,
            stop_condition_key="agent.human_reviewer.stop.never",
        )


def test_a_contract_cannot_express_unlimited_attempts_either() -> None:
    """`max_attempts` is capped at 5. A person is asked once; asking again is not a retry."""
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError; exact type irrelevant
        ContractLimits(
            max_output_tokens=1,
            timeout_seconds=1,
            max_attempts=1000,
            stop_condition_key="agent.human_reviewer.stop.never",
        )


def test_the_review_gate_is_where_the_human_reviewer_actually_lives() -> None:
    """A node in the graph, not an entry in this registry."""
    from orchestrator.nodes import NODE_REGISTRY, REVIEW_GATE

    assert REVIEW_GATE in NODE_REGISTRY
    assert AgentRole.HUMAN_REVIEWER not in REGISTRY
