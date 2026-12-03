"""The privacy guard, and the end-to-end proof that document text cannot reach a result record.

The guard bounds the *shape* of every string a record may hold. The canary tests bound its
*provenance*: a sentence planted in the input must not appear anywhere in the output, including
in a field the suite does not know about.
"""

from __future__ import annotations

import json

import pytest
from common.privacy import MAX_STRING_LENGTH, assert_no_free_text, find_free_text

# A sentence of the kind OCR produces. Whitespace, punctuation and length all violate the guard,
# which is the point: free text taken from a document cannot pass as an identifier.
CANARY = "Le locataire reconnait devoir la somme de 1240,50 EUR au bailleur"
CANARY_TOKEN = "bailleur"


class TestGuardShape:
    def test_identifier_like_values_pass(self) -> None:
        record = {
            "suite": "ocr-quality",
            "dataset": {"id": "fr-invoices-v1", "version": "1.0.0"},
            "language": "fr-ar",
            "config_hash": "0b38be85c21085a9",
            "cer_micro": 0.012,
            "n": 9,
            "flagged": True,
            "nothing": None,
            "rate": "unmeasured",
            "confusion": {"extract>unknown": 2},
            "ids": ["fr-inv-001:p1:c0"],
        }
        assert find_free_text(record) == []
        assert_no_free_text(record)

    def test_a_short_phrase_is_rejected_for_its_whitespace(self) -> None:
        violations = find_free_text({"overall": {"note": "somme de 1240 EUR"}})
        assert len(violations) == 1
        assert violations[0]["path"] == "overall.note"
        assert "whitespace" in str(violations[0]["reason"])

    def test_a_full_sentence_is_rejected(self) -> None:
        violations = find_free_text({"overall": {"note": CANARY}})
        assert len(violations) == 1
        assert violations[0]["path"] == "overall.note"

    def test_the_guard_never_echoes_the_text_it_caught(self) -> None:
        violation = find_free_text({"note": CANARY})[0]
        assert CANARY_TOKEN not in json.dumps(violation)
        assert violation["length"] == len(CANARY)
        assert len(str(violation["digest"])) == 8

    def test_an_email_address_is_rejected(self) -> None:
        assert find_free_text({"contact": "a.person@example.test"})

    def test_a_filename_is_rejected(self) -> None:
        assert find_free_text({"source": "contrat/bail 2026.pdf"})

    def test_an_overlong_identifier_is_rejected(self) -> None:
        assert find_free_text({"id": "a" * (MAX_STRING_LENGTH + 1)})

    def test_a_key_is_checked_too(self) -> None:
        violations = find_free_text({"extrait du document": 1})
        assert violations and "key" in str(violations[0]["reason"])

    def test_arabic_text_is_rejected(self) -> None:
        assert find_free_text({"text": "قيمة الإيجار"})

    def test_nested_list_is_walked(self) -> None:
        violations = find_free_text({"failures": [{"ok": "a"}, {"bad": CANARY}]})
        assert [v["path"] for v in violations] == ["failures[1].bad"]

    def test_assert_raises_with_a_count_and_no_text(self) -> None:
        with pytest.raises(ValueError) as caught:
            assert_no_free_text({"a": CANARY, "b": CANARY})
        message = str(caught.value)
        assert "2 field(s)" in message
        assert CANARY_TOKEN not in message


class TestNoHarnessOutputFieldCanHoldDocumentText:
    """Plant the canary in every input the three suites read; assert it never comes out."""

    def test_ocr_record_holds_no_document_text(self, make_dataset, tmp_path) -> None:
        from ocr_quality.run import run

        dataset = make_dataset(
            ocr_annotations=[
                {
                    "document_id": "d-1",
                    "page": 1,
                    "language": "fr",
                    "document_type": "contract",
                    "reference_text": CANARY,
                    "needs_review_expected": False,
                    "notes": CANARY,  # an annotator note: also must not propagate
                }
            ]
        )
        predictions = tmp_path / "pred.jsonl"
        predictions.write_text(
            json.dumps(
                {
                    "document_id": "d-1",
                    "page": 1,
                    "text": CANARY.replace("1240,50", "124O,50"),
                    "confidence": 0.9,
                    "needs_review": False,
                    "raw_engine_output": CANARY,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        record = run(dataset_dir=dataset, predictions_path=predictions)
        assert record["inputs_present"] is True
        serialised = json.dumps(record, ensure_ascii=False)
        assert CANARY_TOKEN not in serialised
        assert find_free_text(record) == []

    def test_rag_record_holds_no_question_text(self, make_dataset, tmp_path) -> None:
        from rag_quality.run import run

        dataset = make_dataset(
            rag_labels=[
                {
                    "query_id": "q-1",
                    "language": "fr",
                    "corpus": "unit-fixture-v1",
                    "document_type": "contract",
                    "answerable": True,
                    "relevant_chunk_ids": ["c1"],
                    "expected_citations": ["c1"],
                    "rationale": CANARY,  # an unknown free-text field must be ignored
                }
            ]
        )
        runs = tmp_path / "runs.jsonl"
        runs.write_text(
            json.dumps(
                {
                    "query_id": "q-1",
                    "retrieved_chunk_ids": ["c1"],
                    "citations": ["c1"],
                    "answered": True,
                    "answer": CANARY,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        record = run(dataset_dir=dataset, runs_path=runs)
        assert record["inputs_present"] is True
        assert CANARY_TOKEN not in json.dumps(record, ensure_ascii=False)
        assert find_free_text(record) == []

    def test_agent_record_holds_no_prompt_or_message(self, tmp_path) -> None:
        from agent_quality.run import run

        runs = tmp_path / "traces.jsonl"
        runs.write_text(
            json.dumps(
                {
                    "run_id": "r-1",
                    "tenant_id": "t-eval-a",
                    "workflow": "audit",
                    "document_type": "contract",
                    "status": "success",
                    "error_message": CANARY,  # unknown field: never read, never emitted
                    "tool_calls": [
                        {"tool": "fetch_ir", "verdict": "allowed", "args": CANARY}
                    ],
                    "human_review_required": True,
                    "human_override": False,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        record = run(runs_path=runs, min_population=1)
        assert record["inputs_present"] is True
        assert CANARY_TOKEN not in json.dumps(record, ensure_ascii=False)
        assert find_free_text(record) == []

    def test_a_non_enum_label_fails_the_suite_rather_than_being_published(
        self, make_dataset, tmp_path
    ) -> None:
        # A dataset that puts prose in a label field must break the run, not leak it.
        from ocr_quality.run import run

        dataset = make_dataset(
            ocr_annotations=[
                {
                    "document_id": "d-1",
                    "page": 1,
                    "language": "fr",
                    "document_type": "Contrat de bail signe",
                    "reference_text": "abc",
                }
            ]
        )
        predictions = tmp_path / "pred.jsonl"
        predictions.write_text(
            json.dumps({"document_id": "d-1", "page": 1, "text": "abc"}) + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="free text"):
            run(dataset_dir=dataset, predictions_path=predictions)
