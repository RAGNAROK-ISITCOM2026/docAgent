"""The ports of the run plane: one delivery, the stored run command, the four protocols.

`ports.py` is where the queue boundary is declared, so two properties live here and nowhere else:
a delivery `body` is `repr=False` — a stray `repr(message)` in a log line would print the raw
`agent.runs` JSON — and `RunInput.request` is `repr=False` because it holds the user's question.
Both are one keyword away from disappearing while every other test in the suite still passes, so
they are asserted directly rather than implied.

The protocols carry no implementation, so what is testable about them is the shape they promise:
the fakes the suite injects must satisfy them, and an adapter missing a method must not.
"""

from __future__ import annotations

import pytest
from docagent_shared.context import Role
from docagent_shared.evidence import Sensitivity
from pydantic import ValidationError

from orchestrator import ports as ports_module
from orchestrator.decision import PolicySnapshot, WorkflowPlan
from orchestrator.ports import (
    ConsumerPort,
    QueueMessage,
    RunCallbackPort,
    RunInput,
    RunInputPort,
    RunLedgerPort,
)
from orchestrator.runs import FORBIDDEN_FIELDS
from orchestrator.state import ReportRequest

from .conftest import PERSONAL_DATA_SENTINELS, SUBJECT_SENTINEL

BODY = b'{"identity": {"run_id": "run-1"}, "plan_ref": "plan/abc"}'


@pytest.fixture
def run_input(policy: PolicySnapshot, plan: WorkflowPlan) -> RunInput:
    return RunInput(
        request=ReportRequest(subject_text=SUBJECT_SENTINEL, language="fr", top_k=5),
        policy=policy,
        plan=plan,
        roles=frozenset({Role.READER, Role.REVIEWER}),
        acl_version="acl-7",
    )


# ------------------------------------------------------------------ QueueMessage


def test_a_delivery_carries_a_tag_a_body_and_the_redelivered_flag() -> None:
    message = QueueMessage(delivery_tag="dt-1", body=BODY, redelivered=True)
    assert message.delivery_tag == "dt-1"
    assert message.body == BODY
    assert message.redelivered is True


def test_redelivered_defaults_to_false() -> None:
    assert QueueMessage(delivery_tag="dt-1", body=BODY).redelivered is False


def test_the_delivery_body_is_never_in_the_repr() -> None:
    # A delivery is references-only by contract, but a broken producer's body is exactly what must
    # not reach a log line through an incidental repr(message).
    hostile = b'{"question": "' + SUBJECT_SENTINEL.encode() + b'"}'
    rendered = repr(QueueMessage(delivery_tag="dt-1", body=hostile))
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered
    assert "dt-1" in rendered  # the identifier stays, so the log line is still useful


def test_a_delivery_is_frozen() -> None:
    message = QueueMessage(delivery_tag="dt-1", body=BODY)
    with pytest.raises(ValidationError):
        message.delivery_tag = "dt-2"


def test_a_delivery_refuses_an_unknown_field() -> None:
    with pytest.raises(ValidationError):
        QueueMessage(delivery_tag="dt-1", body=BODY, headers={})  # type: ignore[call-arg]


def test_a_delivery_without_a_tag_or_a_body_is_refused() -> None:
    with pytest.raises(ValidationError):
        QueueMessage(body=BODY)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        QueueMessage(delivery_tag="dt-1")  # type: ignore[call-arg]


# --------------------------------------------------------------------- RunInput


def test_the_stored_command_hides_the_question_from_the_repr(run_input: RunInput) -> None:
    assert SUBJECT_SENTINEL not in repr(run_input)
    assert "acl-7" in repr(run_input)  # identifiers still show


def test_the_stored_command_is_frozen(run_input: RunInput) -> None:
    with pytest.raises(ValidationError):
        run_input.acl_version = "acl-8"


def test_the_stored_command_refuses_an_unknown_field(
    policy: PolicySnapshot, plan: WorkflowPlan
) -> None:
    # The worker reads its scope from here; a smuggled field must not become a de facto grant.
    with pytest.raises(ValidationError):
        RunInput(
            request=ReportRequest(subject_text="s"),
            policy=policy,
            plan=plan,
            roles=frozenset({Role.READER}),
            acl_version="acl-7",
            extra_grants=["platform_admin"],  # type: ignore[call-arg]
        )


def test_an_empty_acl_version_is_refused(policy: PolicySnapshot, plan: WorkflowPlan) -> None:
    # Without an ACL version the cache scope and the post-read re-check have nothing to pin to.
    with pytest.raises(ValidationError):
        RunInput(
            request=ReportRequest(subject_text="s"),
            policy=policy,
            plan=plan,
            roles=frozenset({Role.READER}),
            acl_version="",
        )


def test_an_empty_role_set_is_representable_so_the_gate_can_refuse_it(
    policy: PolicySnapshot, plan: WorkflowPlan
) -> None:
    # The refusal belongs to RequestContext.requires_content_access(), not to this model: a
    # command whose caller lost every role must be loadable in order to be refused.
    run_input = RunInput(
        request=ReportRequest(subject_text="s"),
        policy=policy,
        plan=plan,
        roles=frozenset(),
        acl_version="acl-7",
    )
    assert run_input.log_fields()["role_count"] == 0


# ----------------------------------------------------------- RunInput.log_fields


def test_log_fields_are_exactly_the_published_projection(run_input: RunInput) -> None:
    assert set(run_input.log_fields()) == {
        "acl_version",
        "role_count",
        "review_required",
        "rag_enabled",
        "sensitivity",
        "plan_step_count",
        "llm_bound",
        "llm_refusal_code",
    }


def test_log_fields_count_the_roles_rather_than_naming_them(run_input: RunInput) -> None:
    fields = run_input.log_fields()
    assert fields["role_count"] == 2
    assert "roles" not in fields
    assert "reader" not in str(fields)


def test_log_fields_count_the_plan_steps_rather_than_carrying_the_plan(
    run_input: RunInput,
) -> None:
    fields = run_input.log_fields()
    assert fields["plan_step_count"] == len(run_input.plan.steps)
    assert "plan" not in fields
    assert "rationale_key" not in fields


def test_log_fields_carry_no_personal_data(run_input: RunInput) -> None:
    rendered = repr(run_input.log_fields())
    for sentinel in PERSONAL_DATA_SENTINELS:
        assert sentinel not in rendered


def test_no_log_field_name_is_itself_a_forbidden_content_field(run_input: RunInput) -> None:
    assert not FORBIDDEN_FIELDS.intersection(run_input.log_fields())


def test_sensitivity_is_logged_as_a_label(run_input: RunInput) -> None:
    assert str(run_input.log_fields()["sensitivity"]) == str(Sensitivity.INTERNAL)


# ---------------------------------------------------------------- the protocols


class _Consumer:
    def next_message(self, *, timeout_seconds: float) -> QueueMessage | None:
        return None

    def ack(self, delivery_tag: str) -> None:
        return None

    def nack(self, delivery_tag: str, *, requeue: bool) -> None:
        return None


class _Ledger:
    def claim(self, run_id: str, *, tenant_id: str, attempt: int) -> bool:
        return True

    def finish(self, run_id: str, **kwargs: object) -> None:
        return None


class _Callback:
    def report(self, payload: object) -> None:
        return None


class _HalfConsumer:
    """ack only: a broker adapter that cannot nack would silently lose every DLQ decision."""

    def ack(self, delivery_tag: str) -> None:
        return None


def test_the_fakes_satisfy_their_protocols(run_input: RunInput) -> None:
    class _Input:
        def fetch(self, plan_ref: str, **kwargs: object) -> RunInput:
            return run_input

    assert isinstance(_Consumer(), ConsumerPort)
    assert isinstance(_Ledger(), RunLedgerPort)
    assert isinstance(_Callback(), RunCallbackPort)
    assert isinstance(_Input(), RunInputPort)


def test_an_adapter_missing_a_method_is_not_a_consumer() -> None:
    assert not isinstance(_HalfConsumer(), ConsumerPort)
    assert not isinstance(object(), RunLedgerPort)


def test_the_public_surface_is_exactly_the_declared_one() -> None:
    # The consumer imports these by name; an accidental removal must be a test failure, not an
    # ImportError discovered at startup on the VPS.
    assert set(ports_module.__all__) == {
        "ConsumerPort",
        "LlmTarget",
        "PortsFactory",
        "QueueMessage",
        "RunCallbackPort",
        "RunInput",
        "RunInputPort",
        "RunLedgerPort",
        "RunOutputPort",
        "RunProgressPort",
    }
    for name in ports_module.__all__:
        assert hasattr(ports_module, name)
