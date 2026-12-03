"""Agent quality suite: outcomes, retries, timeouts, broker rejections, override rate.

The refusal tests matter as much as the arithmetic: this suite must be impossible to point at a
person, and impossible to feed a status it does not understand.
"""

from __future__ import annotations

import json

import pytest
from agent_quality.run import main, render, run
from common.records import UNMEASURED, InputError
from conftest import FIXTURES, write_jsonl

TRACES = FIXTURES / "agent_runs_synthetic.jsonl"


def _trace(run_id: str, **extra) -> dict:
    base = {
        "run_id": run_id,
        "tenant_id": extra.pop("tenant_id", "t-eval-a"),
        "workflow": extra.pop("workflow", "audit"),
        "document_type": extra.pop("document_type", "contract"),
        "status": extra.pop("status", "success"),
    }
    base.update(extra)
    return base


class TestAbsentInputs:
    def test_no_arguments_yields_unmeasured(self) -> None:
        record = run()
        assert record["inputs_present"] is False
        for key in (
            "success_rate",
            "failure_rate",
            "timeout_rate",
            "human_override_rate",
        ):
            assert record["overall"][key] == UNMEASURED

    def test_absent_file_is_unmeasured(self, tmp_path) -> None:
        assert run(runs_path=tmp_path / "missing.jsonl")["inputs_present"] is False

    def test_empty_file_is_unmeasured(self, tmp_path) -> None:
        path = tmp_path / "empty.jsonl"
        path.write_text("# only a comment\n", encoding="utf-8")
        assert run(runs_path=path)["inputs_present"] is False


class TestNoPerPersonMetric:
    @pytest.mark.parametrize(
        "field", ["user_id", "user", "actor", "operator", "reviewer_id", "email"]
    )
    def test_a_per_person_identifier_is_refused(self, tmp_path, field) -> None:
        path = write_jsonl(tmp_path / "t.jsonl", [_trace("r-1", **{field: "someone"})])
        with pytest.raises(InputError, match="per-person identifier"):
            run(runs_path=path)

    @pytest.mark.parametrize(
        "field", ["prompt", "response", "llm_response", "question"]
    )
    def test_a_content_field_is_refused(self, tmp_path, field) -> None:
        path = write_jsonl(tmp_path / "t.jsonl", [_trace("r-1", **{field: "x"})])
        with pytest.raises(InputError, match="forbidden key"):
            run(runs_path=path)

    def test_tenant_ids_are_counted_not_listed(self) -> None:
        record = run(runs_path=TRACES, min_population=1)
        assert record["coverage"]["tenants_seen"] == 2
        assert "t-eval-a" not in json.dumps(record)


class TestInputValidation:
    def test_an_unknown_status_is_rejected(self, tmp_path) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl", [_trace("r-1", status="probably_fine")]
        )
        with pytest.raises(InputError, match="is not one of"):
            run(runs_path=path)

    def test_a_tool_call_without_a_verdict_is_rejected(self, tmp_path) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl", [_trace("r-1", tool_calls=[{"tool": "x"}])]
        )
        with pytest.raises(InputError, match="needs a verdict"):
            run(runs_path=path)

    def test_tool_calls_must_be_a_list(self, tmp_path) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl", [_trace("r-1", tool_calls={"tool": "x"})]
        )
        with pytest.raises(InputError, match="must be a list"):
            run(runs_path=path)

    def test_a_missing_workflow_is_rejected(self, tmp_path) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl", [{"run_id": "r-1", "status": "success"}]
        )
        with pytest.raises(InputError, match="missing required key"):
            run(runs_path=path)


class TestKnownArithmetic:
    @pytest.fixture
    def record(self):
        return run(runs_path=TRACES, min_population=1)

    def test_outcome_rates(self, record) -> None:
        # 8 success, 1 failure + 1 abandoned + 1 rejected, 1 timeout, of 12 runs
        assert record["overall"]["n"] == 12
        assert record["overall"]["success_rate"] == round(8 / 12, 4)
        assert record["overall"]["failure_rate"] == 0.25
        assert record["overall"]["timeout_rate"] == round(1 / 12, 4)

    def test_retry_rate_and_retries_per_run_are_different_questions(
        self, record
    ) -> None:
        assert record["overall"]["retry_rate"] == round(5 / 12, 4)
        assert record["overall"]["retries_per_run"] == round(8 / 12, 4)
        assert record["overall"]["max_retries_observed"] == 3

    def test_tool_call_rejection_rate_is_over_calls_not_runs(self, record) -> None:
        assert record["overall"]["tool_calls"] == 14
        assert record["overall"]["tool_call_rejection_rate"] == round(4 / 14, 4)
        assert record["overall"]["runs_with_a_rejected_tool_call"] == 4

    def test_rejection_reasons_are_broken_out(self, record) -> None:
        assert record["tool_rejection_reasons"] == {
            "acl_denied": 1,
            "broker_timeout": 1,
            "not_allowlisted": 1,
            "schema_invalid": 1,
        }

    def test_override_rate_is_over_runs_that_reached_a_reviewer(self, record) -> None:
        assert record["overall"]["runs_requiring_review"] == 8
        assert record["overall"]["runs_reviewed"] == 8
        assert record["overall"]["human_override_rate"] == 0.25

    def test_status_and_error_codes_are_counted(self, record) -> None:
        assert record["status_counts"]["success"] == 8
        assert record["error_codes"]["run_timeout"] == 1

    def test_duration_quantiles(self, record) -> None:
        assert record["overall"]["duration_ms"]["p99"] == 60000.0

    def test_breakdowns_exist_for_workflow_and_document_type(self, record) -> None:
        assert sorted(record["per_workflow"]) == [
            "analyze",
            "audit",
            "structure",
            "verify",
        ]
        assert sorted(record["per_document_type"]) == ["contract", "invoice", "report"]


class TestOverrideScope:
    def test_a_run_that_never_reached_review_is_not_in_the_denominator(
        self, tmp_path
    ) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl",
            [
                _trace("r-1", human_review_required=True, human_override=True),
                _trace("r-2", human_review_required=False),
            ],
        )
        record = run(runs_path=path, min_population=1)
        assert record["overall"]["runs_reviewed"] == 1
        assert record["overall"]["human_override_rate"] == 1.0

    def test_review_pending_is_excluded_rather_than_counted_as_no_override(
        self, tmp_path
    ) -> None:
        path = write_jsonl(
            tmp_path / "t.jsonl", [_trace("r-1", human_review_required=True)]
        )
        record = run(runs_path=path, min_population=1)
        assert record["overall"]["runs_requiring_review"] == 1
        assert record["overall"]["runs_reviewed"] == 0
        assert record["overall"]["human_override_rate"] == UNMEASURED


class TestMinPopulation:
    def test_the_default_threshold_suppresses_a_thin_slice(self) -> None:
        record = run(runs_path=TRACES)  # default min_population is 10
        assert record["overall"]["success_rate"] == round(8 / 12, 4)
        # every per-workflow slice is below 10 runs and must not be published as a percentage
        for block in record["per_workflow"].values():
            assert block["success_rate"] == UNMEASURED
            assert block["n"] >= 1  # the count is still published

    def test_counts_are_never_suppressed(self) -> None:
        record = run(runs_path=TRACES)
        assert record["coverage"]["run_records"] == 12
        assert record["status_counts"]["success"] == 8


class TestCli:
    def test_json_flag_prints_a_parseable_record(self, capsys) -> None:
        assert main(["--runs", str(TRACES), "--json", "--min-population", "1"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["suite"] == "agent-quality"
        assert payload["coverage"]["run_records"] == 12

    def test_absent_inputs_exit_2(self, capsys) -> None:
        assert main([]) == 2
        assert "NOTHING MEASURED" in capsys.readouterr().err

    def test_invalid_input_exits_3(self, tmp_path, capsys) -> None:
        path = write_jsonl(tmp_path / "t.jsonl", [_trace("r-1", status="nope")])
        assert main(["--runs", str(path)]) == 3
        assert "INVALID INPUT" in capsys.readouterr().err

    def test_min_success_rate_gate(self, capsys) -> None:
        code = main(
            [
                "--runs",
                str(TRACES),
                "--min-population",
                "1",
                "--min-success-rate",
                "0.95",
            ]
        )
        assert code == 1
        assert "FAIL success_rate" in capsys.readouterr().err

    def test_a_suppressed_rate_fails_the_gate_rather_than_passing_it(
        self, capsys
    ) -> None:
        # min_population 100 makes the rate unmeasured; an unmeasured gate must not pass.
        code = main(
            [
                "--runs",
                str(TRACES),
                "--min-population",
                "100",
                "--min-success-rate",
                "0.1",
            ]
        )
        assert code == 1

    def test_render_of_an_unmeasured_record_does_not_crash(self) -> None:
        assert "unmeasured" in render(run())
