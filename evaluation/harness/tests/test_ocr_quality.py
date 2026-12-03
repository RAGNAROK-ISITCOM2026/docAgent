"""OCR quality suite: hand-checkable CER/WER, confidence distribution, needs_review rate."""

from __future__ import annotations

import json

import pytest
from common.records import UNMEASURED
from conftest import FIXTURES, SELFTEST_DATASET, write_jsonl
from ocr_quality.run import main, render, run


def _annotation(doc: str, page: int, text: str, **extra) -> dict:
    base = {
        "document_id": doc,
        "page": page,
        "language": extra.pop("language", "fr"),
        "document_type": extra.pop("document_type", "invoice"),
        "reference_text": text,
    }
    base.update(extra)
    return base


class TestAbsentInputs:
    def test_no_arguments_yields_unmeasured_not_zero(self) -> None:
        record = run()
        assert record["inputs_present"] is False
        assert record["overall"]["cer_micro"] == UNMEASURED
        assert record["overall"]["wer_micro"] == UNMEASURED
        assert record["dataset"]["id"] == UNMEASURED
        assert record["config"]["config_hash"] == UNMEASURED

    def test_absent_prediction_file_is_unmeasured(self, make_dataset, tmp_path) -> None:
        dataset = make_dataset(ocr_annotations=[_annotation("d-1", 1, "abc")])
        record = run(dataset_dir=dataset, predictions_path=tmp_path / "missing.jsonl")
        assert record["inputs_present"] is False
        assert record["overall"]["cer_micro"] == UNMEASURED

    def test_unpaired_predictions_are_unmeasured(self, make_dataset, tmp_path) -> None:
        dataset = make_dataset(ocr_annotations=[_annotation("d-1", 1, "abc")])
        predictions = write_jsonl(
            tmp_path / "p.jsonl", [{"document_id": "other", "page": 1, "text": "abc"}]
        )
        record = run(dataset_dir=dataset, predictions_path=predictions)
        assert record["inputs_present"] is False

    def test_dataset_without_ocr_annotations_is_an_input_error(
        self, make_dataset, tmp_path
    ) -> None:
        from common.records import InputError

        dataset = make_dataset()
        with pytest.raises(InputError, match="no OCR annotations"):
            run(dataset_dir=dataset, predictions_path=tmp_path / "p.jsonl")


class TestKnownArithmetic:
    @pytest.fixture
    def record(self, make_dataset, tmp_path):
        dataset = make_dataset(
            ocr_annotations=[
                _annotation("d-1", 1, "abcde fghij", needs_review_expected=False),
                _annotation("d-1", 2, "klmno", needs_review_expected=True),
            ]
        )
        predictions = write_jsonl(
            tmp_path / "p.jsonl",
            [
                # one substituted character in the second word: 1 char error, 1 word error
                {
                    "document_id": "d-1",
                    "page": 1,
                    "text": "abcde fghiX",
                    "confidence": 0.9,
                    "needs_review": False,
                },
                {
                    "document_id": "d-1",
                    "page": 2,
                    "text": "klmno",
                    "confidence": 0.5,
                    "needs_review": False,
                },
            ],
        )
        return run(dataset_dir=dataset, predictions_path=predictions)

    def test_cer_micro_is_errors_over_reference_characters(self, record) -> None:
        # 1 error over 11 + 5 reference characters
        assert record["overall"]["cer_micro"] == round(1 / 16, 4)

    def test_cer_macro_averages_pages_not_characters(self, record) -> None:
        assert record["overall"]["cer_macro"] == round(((1 / 11) + 0.0) / 2, 4)

    def test_wer_micro_is_word_errors_over_reference_words(self, record) -> None:
        assert record["overall"]["wer_micro"] == round(1 / 3, 4)

    def test_exact_match_rate(self, record) -> None:
        assert record["overall"]["exact_match_rate"] == 0.5

    def test_needs_review_rate_is_what_the_pipeline_flagged(self, record) -> None:
        assert record["overall"]["needs_review_rate"] == 0.0

    def test_needs_review_miss_rate_is_the_unsafe_direction(self, record) -> None:
        # One page should have been flagged and was not: a 100% miss rate on one labelled page.
        assert record["overall"]["needs_review_miss_rate"] == 1.0

    def test_over_flag_rate_is_reported_separately(self, record) -> None:
        assert record["overall"]["needs_review_over_flag_rate"] == 0.0

    def test_confidence_quantiles_and_histogram(self, record) -> None:
        assert record["overall"]["confidence_quantiles"]["p50"] == 0.5
        assert record["confidence_histogram"]["0.9-1.0"] == 1
        assert record["confidence_histogram"]["0.5-0.6"] == 1

    def test_coverage_counts(self, record) -> None:
        assert record["coverage"] == {
            "annotated_pages": 2,
            "predicted_pages": 2,
            "paired_pages": 2,
            "missing_predictions": 0,
            "unexpected_predictions": 0,
            "languages_seen": ["fr"],
        }

    def test_config_hash_is_recorded(self, record) -> None:
        assert len(record["config"]["config_hash"]) == 16


class TestBreakdowns:
    def test_no_single_global_score_language_and_type_are_always_present(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(
            ocr_annotations=[
                _annotation("d-1", 1, "abcde", language="fr", document_type="invoice"),
                _annotation("d-2", 1, "fghij", language="ar", document_type="contract"),
                _annotation(
                    "d-3", 1, "klmno", language="fr-ar", document_type="report"
                ),
            ]
        )
        predictions = write_jsonl(
            tmp_path / "p.jsonl",
            [
                {"document_id": "d-1", "page": 1, "text": "abcde"},
                {"document_id": "d-2", "page": 1, "text": "fghiX"},
                {"document_id": "d-3", "page": 1, "text": "klmno"},
            ],
        )
        record = run(dataset_dir=dataset, predictions_path=predictions)
        assert sorted(record["per_language"]) == ["ar", "fr", "fr-ar"]
        assert sorted(record["per_document_type"]) == ["contract", "invoice", "report"]
        assert record["per_language"]["ar"]["cer_micro"] == 0.2
        assert record["per_language"]["fr"]["cer_micro"] == 0.0

    def test_min_population_suppresses_a_thin_slice(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(ocr_annotations=[_annotation("d-1", 1, "abcde")])
        predictions = write_jsonl(
            tmp_path / "p.jsonl", [{"document_id": "d-1", "page": 1, "text": "abcde"}]
        )
        record = run(
            dataset_dir=dataset, predictions_path=predictions, min_population=10
        )
        assert record["overall"]["cer_micro"] == UNMEASURED
        assert record["overall"]["n"] == 1  # the count is still published


class TestOversizedPages:
    def test_a_page_over_the_cap_is_excluded_and_counted(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(
            ocr_annotations=[
                _annotation("d-1", 1, "a" * 50),
                _annotation("d-2", 1, "abcde"),
            ]
        )
        predictions = write_jsonl(
            tmp_path / "p.jsonl",
            [
                {"document_id": "d-1", "page": 1, "text": "a" * 50},
                {"document_id": "d-2", "page": 1, "text": "abcdX"},
            ],
        )
        record = run(
            dataset_dir=dataset, predictions_path=predictions, max_edit_chars=10
        )
        assert record["overall"]["pages_excluded_oversized"] == 1
        assert record["overall"]["pages_scored"] == 1
        assert record["overall"]["cer_micro"] == 0.2


class TestCli:
    def test_json_flag_prints_a_parseable_record(self, capsys) -> None:
        code = main(
            [
                "--dataset",
                str(SELFTEST_DATASET),
                "--predictions",
                str(FIXTURES / "ocr_run_synthetic.jsonl"),
                "--json",
            ]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["suite"] == "ocr-quality"
        assert payload["coverage"]["paired_pages"] == 9

    def test_absent_inputs_exit_2_and_never_0(self, capsys) -> None:
        assert main([]) == 2
        assert "NOTHING MEASURED" in capsys.readouterr().err

    def test_refused_dataset_exits_3(self, make_dataset, capsys) -> None:
        dataset = make_dataset(write_manifest=False)
        assert (
            main(["--dataset", str(dataset), "--predictions", str(dataset / "p.jsonl")])
            == 3
        )
        assert "DATASET REFUSED" in capsys.readouterr().err

    def test_max_cer_gate_fails_on_a_breach(self, capsys) -> None:
        code = main(
            [
                "--dataset",
                str(SELFTEST_DATASET),
                "--predictions",
                str(FIXTURES / "ocr_run_synthetic.jsonl"),
                "--max-cer",
                "0.001",
            ]
        )
        assert code == 1
        assert "FAIL cer_micro" in capsys.readouterr().err

    def test_render_of_an_unmeasured_record_does_not_crash(self) -> None:
        text = render(run())
        assert "inputs present     False" in text
        assert "unmeasured" in text
