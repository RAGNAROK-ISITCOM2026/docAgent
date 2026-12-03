"""RAG quality suite: hand-checkable hit rate, MRR, NDCG, citation accuracy, abstention split."""

from __future__ import annotations

import json
import math

import pytest
from common.records import UNMEASURED
from conftest import FIXTURES, SELFTEST_DATASET, write_jsonl
from rag_quality.run import main, render, run


def _label(query_id: str, **extra) -> dict:
    base = {
        "query_id": query_id,
        "language": extra.pop("language", "fr"),
        "corpus": extra.pop("corpus", "unit-fixture-v1"),
        "document_type": extra.pop("document_type", "invoice"),
        "answerable": extra.pop("answerable", True),
    }
    base.update(extra)
    return base


class TestAbsentInputs:
    def test_no_arguments_yields_unmeasured(self) -> None:
        record = run()
        assert record["inputs_present"] is False
        for key in ("hit_rate", "mrr", "ndcg", "citation_exact_set_rate"):
            assert record["overall"][key] == UNMEASURED

    def test_absent_runs_file_is_unmeasured(self, make_dataset, tmp_path) -> None:
        dataset = make_dataset(rag_labels=[_label("q-1", relevant_chunk_ids=["c1"])])
        record = run(dataset_dir=dataset, runs_path=tmp_path / "missing.jsonl")
        assert record["inputs_present"] is False

    def test_dataset_without_labels_is_an_input_error(
        self, make_dataset, tmp_path
    ) -> None:
        from common.records import InputError

        with pytest.raises(InputError, match="no retrieval labels"):
            run(dataset_dir=make_dataset(), runs_path=tmp_path / "r.jsonl")


class TestRankingArithmetic:
    @pytest.fixture
    def record(self, make_dataset, tmp_path):
        dataset = make_dataset(
            rag_labels=[
                _label(
                    "q-1",
                    relevant_chunk_ids=["c1"],
                    graded_relevance={"c1": 3},
                    expected_citations=["c1"],
                )
            ]
        )
        runs = write_jsonl(
            tmp_path / "r.jsonl",
            [
                {
                    "query_id": "q-1",
                    "k": 5,
                    # the single relevant chunk sits at rank 2
                    "retrieved_chunk_ids": ["c0", "c1", "c2"],
                    "citations": ["c1"],
                    "answered": True,
                }
            ],
        )
        return run(dataset_dir=dataset, runs_path=runs)

    def test_hit_rate(self, record) -> None:
        assert record["overall"]["hit_rate"] == 1.0

    def test_mrr_is_one_over_the_rank(self, record) -> None:
        assert record["overall"]["mrr"] == 0.5

    def test_ndcg_uses_graded_relevance(self, record) -> None:
        expected = (3 / math.log2(3)) / 3.0
        assert record["overall"]["ndcg"] == round(expected, 4)

    def test_recall_at_k(self, record) -> None:
        assert record["overall"]["recall_at_k"] == 1.0

    def test_citation_metrics(self, record) -> None:
        assert record["overall"]["citation_precision"] == 1.0
        assert record["overall"]["citation_recall"] == 1.0
        assert record["overall"]["citation_exact_set_rate"] == 1.0
        assert record["overall"]["ungrounded_citation_rate"] == 0.0

    def test_k_truncates_the_retrieved_list(self, make_dataset, tmp_path) -> None:
        dataset = make_dataset(rag_labels=[_label("q-1", relevant_chunk_ids=["c1"])])
        runs = write_jsonl(
            tmp_path / "r.jsonl",
            [{"query_id": "q-1", "k": 1, "retrieved_chunk_ids": ["c0", "c1"]}],
        )
        record = run(dataset_dir=dataset, runs_path=runs)
        assert record["overall"]["hit_rate"] == 0.0
        assert record["overall"]["mrr"] == 0.0

    def test_binary_labels_are_graded_one(self, make_dataset, tmp_path) -> None:
        dataset = make_dataset(rag_labels=[_label("q-1", relevant_chunk_ids=["c1"])])
        runs = write_jsonl(
            tmp_path / "r.jsonl", [{"query_id": "q-1", "retrieved_chunk_ids": ["c1"]}]
        )
        record = run(dataset_dir=dataset, runs_path=runs)
        assert record["overall"]["ndcg"] == 1.0


class TestCitationHonesty:
    def test_a_citation_outside_the_retrieved_set_is_counted(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(
            rag_labels=[
                _label("q-1", relevant_chunk_ids=["c1"], expected_citations=["c1"])
            ]
        )
        runs = write_jsonl(
            tmp_path / "r.jsonl",
            [
                {
                    "query_id": "q-1",
                    "retrieved_chunk_ids": ["c1"],
                    "citations": [
                        "c1",
                        "c9",
                    ],  # c9 was never retrieved: a fabricated reference
                    "answered": True,
                }
            ],
        )
        record = run(dataset_dir=dataset, runs_path=runs)
        assert record["overall"]["ungrounded_citation_rate"] == 0.5
        assert record["overall"]["citation_precision"] == 0.5
        assert record["overall"]["citation_exact_set_rate"] == 0.0
        assert record["miss_reasons"]["citation_outside_retrieved_set"] == 1
        assert record["failing_query_ids"] == ["q-1"]

    def test_citation_metrics_are_unmeasured_without_a_label(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(rag_labels=[_label("q-1", relevant_chunk_ids=["c1"])])
        runs = write_jsonl(
            tmp_path / "r.jsonl",
            [{"query_id": "q-1", "retrieved_chunk_ids": ["c1"], "citations": ["c1"]}],
        )
        record = run(dataset_dir=dataset, runs_path=runs)
        assert record["overall"]["citation_precision"] == UNMEASURED
        assert record["overall"]["citation_exact_set_rate"] == UNMEASURED


class TestAbstention:
    @pytest.fixture
    def record(self, make_dataset, tmp_path):
        dataset = make_dataset(
            rag_labels=[
                _label("q-ok", relevant_chunk_ids=["c1"]),
                _label("q-wrongly-declined", relevant_chunk_ids=["c2"]),
                _label(
                    "q-unanswerable-declined", answerable=False, relevant_chunk_ids=[]
                ),
                _label(
                    "q-unanswerable-answered", answerable=False, relevant_chunk_ids=[]
                ),
            ]
        )
        runs = write_jsonl(
            tmp_path / "r.jsonl",
            [
                {"query_id": "q-ok", "retrieved_chunk_ids": ["c1"], "answered": True},
                {
                    "query_id": "q-wrongly-declined",
                    "retrieved_chunk_ids": ["c2"],
                    "insufficient_evidence": True,
                },
                {
                    "query_id": "q-unanswerable-declined",
                    "retrieved_chunk_ids": ["c8"],
                    "insufficient_evidence": True,
                },
                {
                    "query_id": "q-unanswerable-answered",
                    "retrieved_chunk_ids": ["c8"],
                    "answered": True,
                },
            ],
        )
        return run(dataset_dir=dataset, runs_path=runs)

    def test_overall_insufficient_evidence_rate(self, record) -> None:
        assert record["overall"]["insufficient_evidence_rate"] == 0.5

    def test_abstention_is_split_into_correct_and_wrongful(self, record) -> None:
        assert record["overall"]["correct_abstention_rate"] == 0.5
        assert record["overall"]["wrongful_abstention_rate"] == 0.5

    def test_answering_an_unanswerable_question_is_its_own_rate(self, record) -> None:
        assert record["overall"]["answered_when_unanswerable_rate"] == 0.5

    def test_retrieval_metrics_exclude_unanswerable_questions(self, record) -> None:
        assert record["overall"]["answerable_n"] == 2
        assert record["overall"]["hit_rate"] == 1.0

    def test_miss_reasons_are_counted_by_reason(self, record) -> None:
        assert record["miss_reasons"] == {
            "abstained_on_answerable": 1,
            "answered_when_unanswerable": 1,
        }


class TestBreakdowns:
    def test_language_corpus_and_type_are_always_present(self) -> None:
        record = run(
            dataset_dir=SELFTEST_DATASET, runs_path=FIXTURES / "rag_run_synthetic.jsonl"
        )
        assert sorted(record["per_language"]) == ["ar", "fr", "fr-ar"]
        assert list(record["per_corpus"]) == ["harness-selftest-v1"]
        assert sorted(record["per_document_type"]) == ["contract", "invoice", "report"]

    def test_min_population_suppresses_a_thin_slice(
        self, make_dataset, tmp_path
    ) -> None:
        dataset = make_dataset(rag_labels=[_label("q-1", relevant_chunk_ids=["c1"])])
        runs = write_jsonl(
            tmp_path / "r.jsonl", [{"query_id": "q-1", "retrieved_chunk_ids": ["c1"]}]
        )
        record = run(dataset_dir=dataset, runs_path=runs, min_population=10)
        assert record["overall"]["hit_rate"] == UNMEASURED
        assert record["overall"]["n"] == 1


class TestCli:
    def test_json_flag_prints_a_parseable_record(self, capsys) -> None:
        code = main(
            [
                "--dataset",
                str(SELFTEST_DATASET),
                "--runs",
                str(FIXTURES / "rag_run_synthetic.jsonl"),
                "--json",
            ]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["suite"] == "rag-quality"
        assert payload["coverage"]["paired_queries"] == 8

    def test_absent_inputs_exit_2(self, capsys) -> None:
        assert main([]) == 2
        assert "NOTHING MEASURED" in capsys.readouterr().err

    def test_min_hit_rate_gate(self, capsys) -> None:
        code = main(
            [
                "--dataset",
                str(SELFTEST_DATASET),
                "--runs",
                str(FIXTURES / "rag_run_synthetic.jsonl"),
                "--min-hit-rate",
                "0.99",
            ]
        )
        assert code == 1
        assert "FAIL hit_rate" in capsys.readouterr().err

    def test_render_of_an_unmeasured_record_does_not_crash(self) -> None:
        assert "unmeasured" in render(run())
