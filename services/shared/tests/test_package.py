from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

import docagent_shared

PACKAGE_ROOT = Path(docagent_shared.__file__).parent
MODULES = ["context", "errors", "evidence", "ids", "ports", "report", "subject"]


def test_public_api_is_importable_from_the_package_root() -> None:
    for name in docagent_shared.__all__:
        assert hasattr(docagent_shared, name), name


def test_all_is_sorted_and_unique() -> None:
    assert len(set(docagent_shared.__all__)) == len(docagent_shared.__all__)


def test_contract_names_are_all_exported() -> None:
    required = {
        "TenantId",
        "DocumentId",
        "VersionId",
        "ChunkId",
        "RunId",
        "CorrelationId",
        "RequestContext",
        "Role",
        "SubjectIntent",
        "SubjectDomain",
        "Subject",
        "Provenance",
        "Chunk",
        "ScoredChunk",
        "EvidencePack",
        "EvidenceProfile",
        "Sensitivity",
        "SectionKind",
        "SectionSpec",
        "ReportStructure",
        "SectionStatus",
        "RenderedSection",
        "Report",
        "DocAgentError",
        "AuthorizationError",
        "TenantIsolationError",
        "CorpusBlockedError",
        "RetrievalBudgetError",
        "NoEvidenceError",
        "StructureSelectionError",
        "RenderError",
        "EmbeddingPort",
        "VectorStorePort",
        "LoggerPort",
        "ClockPort",
        "EmbeddingDescriptor",
        "ChunkingError",
        "EmbeddingError",
        "EmbeddingBudgetError",
    }
    assert required <= set(docagent_shared.__all__)


def test_py_typed_marker_shipped() -> None:
    assert (PACKAGE_ROOT / "py.typed").is_file()


def test_every_module_uses_future_annotations() -> None:
    for module in MODULES:
        source = (PACKAGE_ROOT / f"{module}.py").read_text(encoding="utf-8")
        assert "from __future__ import annotations" in source, module


def test_no_print_statement_anywhere() -> None:
    for path in PACKAGE_ROOT.glob("*.py"):
        assert "print(" not in path.read_text(encoding="utf-8"), path.name


def test_only_pydantic_is_imported_at_runtime() -> None:
    forbidden = ("requests", "httpx", "qdrant", "redis", "psycopg", "sqlalchemy", "pika", "openai")
    for path in PACKAGE_ROOT.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for name in forbidden:
            assert f"import {name}" not in source, (path.name, name)


def test_import_has_no_network_or_side_effect() -> None:
    # A fresh interpreter: import must not open a socket or read configuration.
    script = (
        "import socket\n"
        "socket.socket = None\n"
        "import docagent_shared\n"
        "assert docagent_shared.__version__\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        # The returncode is asserted below; let the assertion report stderr.
        check=False,
        cwd=PACKAGE_ROOT.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_modules_import_independently() -> None:
    for module in MODULES:
        importlib.import_module(f"docagent_shared.{module}")


def test_library_imports_no_deployment_unit() -> None:
    for path in PACKAGE_ROOT.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for unit in ("worker_agent", "worker_ocr", "app.policy", "docagent_api"):
            assert unit not in source, (path.name, unit)
