"""The constraints the harness lives under: offline, dependency-free, deterministic, cheap.

These are tested rather than documented because every one of them is the kind of rule that decays
the first time someone adds a convenient import.
"""

from __future__ import annotations

import ast
import json
import sys
import time
from pathlib import Path

import pytest
from conftest import FIXTURES, HARNESS_ROOT, SELFTEST_DATASET

SUITE_DIRS = ("common", "ocr_quality", "rag_quality", "agent_quality")
SUITE_MODULES = ("ocr_quality.run", "rag_quality.run", "agent_quality.run")

# Anything that could reach the network, or that is not in the pinned interpreter.
FORBIDDEN_IMPORTS = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "yaml",
    "numpy",
    "pandas",
    "sklearn",
    "torch",
    "transformers",
    "ragas",
    "datasets",
    "openai",
    "anthropic",
    "pydantic",
    "qdrant_client",
    "psycopg",
    "redis",
    "pika",
}


def _source_files() -> list[Path]:
    return sorted(
        path
        for directory in SUITE_DIRS
        for path in (HARNESS_ROOT / directory).rglob("*.py")
    )


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


class TestNoNetworkNoExtraPackage:
    def test_source_files_exist(self) -> None:
        # Guards against the scan below silently passing over an empty list.
        assert len(_source_files()) >= 7

    @pytest.mark.parametrize("path", _source_files(), ids=lambda p: p.name)
    def test_no_forbidden_import(self, path: Path) -> None:
        offending = _imported_roots(path) & FORBIDDEN_IMPORTS
        assert not offending, (
            f"{path.relative_to(HARNESS_ROOT)} imports {sorted(offending)}"
        )

    @pytest.mark.parametrize("module", SUITE_MODULES)
    def test_every_suite_exposes_run_and_a_json_cli(self, module: str) -> None:
        imported = __import__(module, fromlist=["run"])
        assert callable(imported.run)
        assert callable(imported.main)
        with pytest.raises(SystemExit) as caught:
            imported.main(["--help"])
        assert caught.value.code == 0

    def test_the_interpreter_is_the_pinned_one(self) -> None:
        # A score produced on another interpreter is not comparable to a recorded baseline.
        assert sys.version_info[:2] == (3, 12)


class TestDeterminism:
    def test_the_ocr_suite_is_byte_identical_across_runs(self) -> None:
        from ocr_quality.run import run

        predictions = FIXTURES / "ocr_run_synthetic.jsonl"
        first = json.dumps(
            run(dataset_dir=SELFTEST_DATASET, predictions_path=predictions),
            sort_keys=True,
        )
        second = json.dumps(
            run(dataset_dir=SELFTEST_DATASET, predictions_path=predictions),
            sort_keys=True,
        )
        assert first == second

    def test_the_rag_suite_is_byte_identical_across_runs(self) -> None:
        from rag_quality.run import run

        runs = FIXTURES / "rag_run_synthetic.jsonl"
        assert json.dumps(
            run(dataset_dir=SELFTEST_DATASET, runs_path=runs), sort_keys=True
        ) == json.dumps(
            run(dataset_dir=SELFTEST_DATASET, runs_path=runs), sort_keys=True
        )

    def test_the_agent_suite_is_byte_identical_across_runs(self) -> None:
        from agent_quality.run import run

        first = run(runs_path=FIXTURES / "agent_runs_synthetic.jsonl")
        second = run(runs_path=FIXTURES / "agent_runs_synthetic.jsonl")
        assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)

    def test_the_config_hash_moves_when_the_sample_set_moves(
        self, make_dataset, tmp_path
    ) -> None:
        from conftest import write_jsonl
        from ocr_quality.run import run

        def hash_for(doc_ids: list[str]) -> str:
            dataset = make_dataset(
                name="unit-fixture-v1",
                ocr_annotations=[
                    {
                        "document_id": doc,
                        "page": 1,
                        "language": "fr",
                        "document_type": "invoice",
                        "reference_text": "abcde",
                    }
                    for doc in doc_ids
                ],
            )
            predictions = write_jsonl(
                tmp_path / f"{'-'.join(doc_ids)}.jsonl",
                [{"document_id": doc, "page": 1, "text": "abcde"} for doc in doc_ids],
            )
            return run(dataset_dir=dataset, predictions_path=predictions)["config"][
                "config_hash"
            ]

        assert hash_for(["d-1"]) != hash_for(["d-1", "d-2"])


class TestBudget:
    def test_all_three_suites_finish_well_under_a_second(self) -> None:
        from agent_quality.run import run as agent_run
        from ocr_quality.run import run as ocr_run
        from rag_quality.run import run as rag_run

        started = time.perf_counter()
        ocr_run(
            dataset_dir=SELFTEST_DATASET,
            predictions_path=FIXTURES / "ocr_run_synthetic.jsonl",
        )
        rag_run(
            dataset_dir=SELFTEST_DATASET, runs_path=FIXTURES / "rag_run_synthetic.jsonl"
        )
        agent_run(runs_path=FIXTURES / "agent_runs_synthetic.jsonl")
        assert time.perf_counter() - started < 1.0
