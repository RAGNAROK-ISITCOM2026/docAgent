from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from docagent_shared import errors as err_module
from docagent_shared.errors import (
    AuthorizationError,
    ChunkingError,
    CorpusBlockedError,
    DocAgentError,
    EmbeddingBudgetError,
    EmbeddingError,
    FieldInvariantError,
    NoEvidenceError,
    RenderError,
    RetrievalBudgetError,
    StructureSelectionError,
    TenantIsolationError,
)

ALL_ERRORS = [
    AuthorizationError,
    TenantIsolationError,
    CorpusBlockedError,
    RetrievalBudgetError,
    NoEvidenceError,
    StructureSelectionError,
    RenderError,
    FieldInvariantError,
    ChunkingError,
    EmbeddingError,
    EmbeddingBudgetError,
]


@pytest.mark.parametrize("error_type", ALL_ERRORS)
def test_every_error_inherits_base_and_has_a_code(error_type: type[DocAgentError]) -> None:
    assert issubclass(error_type, DocAgentError)
    assert isinstance(error_type.code, str) and error_type.code


def test_codes_are_unique_and_stable() -> None:
    codes = [error_type.code for error_type in ALL_ERRORS]
    assert len(set(codes)) == len(codes)
    assert AuthorizationError.code == "authorization_denied"
    assert TenantIsolationError.code == "tenant_isolation_violation"
    assert CorpusBlockedError.code == "corpus_blocked"
    assert RetrievalBudgetError.code == "retrieval_budget_exceeded"
    assert NoEvidenceError.code == "no_evidence"
    assert StructureSelectionError.code == "structure_selection_failed"
    assert RenderError.code == "render_failed"
    assert ChunkingError.code == "chunking_failed"
    assert EmbeddingError.code == "embedding_failed"
    assert EmbeddingBudgetError.code == "embedding_budget_exceeded"


def test_envelope_shape() -> None:
    error = NoEvidenceError("below relevance threshold", chunk_count=0, run_id="run-1")
    assert error.as_envelope("corr-9") == {
        "code": "no_evidence",
        "message": "below relevance threshold",
        "correlation_id": "corr-9",
        "details": {"chunk_count": 0, "run_id": "run-1"},
    }


def test_envelope_omits_empty_details_and_defaults_message_to_code() -> None:
    envelope = RenderError().as_envelope("corr-1")
    assert envelope == {
        "code": "render_failed",
        "message": "render_failed",
        "correlation_id": "corr-1",
    }


def test_details_are_copied_so_a_caller_cannot_mutate_the_envelope() -> None:
    error = RenderError("x", run_id="run-1")
    envelope = error.as_envelope("corr-1")
    envelope["details"]["run_id"] = "tampered"
    assert error.details["run_id"] == "run-1"


def test_module_exports_only_error_types() -> None:
    assert set(err_module.__all__) == {error_type.__name__ for error_type in ALL_ERRORS} | {
        "DocAgentError"
    }


def test_errors_module_does_no_work_at_import() -> None:
    # The template registry raises StructureSelectionError at import time: this module must be
    # safe to import that early, so it may only define classes.
    tree = ast.parse(Path(err_module.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        assert isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Assign, ast.Expr)), (
            node
        )
        if isinstance(node, ast.Expr):
            assert isinstance(node.value, ast.Constant), "no call at module level"
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for statement in node.body:
                assert isinstance(statement, (ast.AnnAssign, ast.FunctionDef, ast.Expr)), statement


def test_errors_module_imports_nothing_but_typing() -> None:
    # No pydantic, no I/O: an import-time raise must not depend on a heavy module graph.
    tree = ast.parse(Path(err_module.__file__).read_text(encoding="utf-8"))
    modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module != "__future__"
    }
    assert modules == {"typing"}


def test_structure_selection_error_is_importable_at_module_level() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from docagent_shared.errors import StructureSelectionError as E;"
                " raise SystemExit(0 if E.code == 'structure_selection_failed' else 1)"
            ),
        ],
        # The returncode is asserted below, so a non-zero exit must reach the assertion
        # with its stderr rather than raise CalledProcessError.
        check=False,
        cwd=Path(err_module.__file__).parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
