"""Shared paths and dataset builders for the harness tests.

The suites are plain directories, not an installed distribution, so the harness root goes on
sys.path here rather than in a pyproject.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
EVALUATION_ROOT = HARNESS_ROOT.parent
REPO_ROOT = EVALUATION_ROOT.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SELFTEST_DATASET = EVALUATION_ROOT / "datasets" / "harness-selftest-v1"

if str(HARNESS_ROOT) not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT))
if str(EVALUATION_ROOT / "datasets") not in sys.path:
    sys.path.insert(0, str(EVALUATION_ROOT / "datasets"))

# A valid, fully synthetic manifest. Tests mutate a copy to build the refusal cases.
VALID_MANIFEST: dict[str, Any] = {
    "manifest_schema_version": "1",
    "dataset_id": "unit-fixture-v1",
    "version": "1.0.0",
    "purpose": "unit-test",
    "languages": ["fr"],
    "document_types": ["invoice"],
    "sample_counts": {"ocr_pages": 1},
    "immutable": True,
    "provenance": {
        "origin": "synthetic",
        "produced_by_role": "editor",
        "produced_on": "2026-12-02",
        "method": "hand-authored-for-this-harness",
    },
    "licence": {"name": "CC0-1.0", "redistribution": "permitted"},
    "consent": {"real_material": False},
    "privacy_review": {
        "reviewed_on": "2026-12-02",
        "reviewer_role": "editor",
        "personal_data_present": False,
    },
    "retention": {"clock": "none-fully-synthetic", "review_each_phase": True},
    "storage": {
        "location": "repository",
        "tenant_store": False,
        "indexed_into_tenant_corpus": False,
    },
}


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def make_dataset(tmp_path: Path):
    """Build a dataset directory: a manifest plus any of the OCR / RAG label files."""

    def _make(
        *,
        name: str = "unit-fixture-v1",
        manifest: dict[str, Any] | None = None,
        ocr_annotations: list[dict[str, Any]] | None = None,
        rag_labels: list[dict[str, Any]] | None = None,
        write_manifest: bool = True,
    ) -> Path:
        directory = tmp_path / name
        directory.mkdir(parents=True, exist_ok=True)
        if write_manifest:
            payload = json.loads(json.dumps(manifest or VALID_MANIFEST))
            payload["dataset_id"] = name
            (directory / "MANIFEST.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
        if ocr_annotations is not None:
            write_jsonl(directory / "ocr" / "annotations.jsonl", ocr_annotations)
        if rag_labels is not None:
            write_jsonl(directory / "rag" / "labels.jsonl", rag_labels)
        return directory

    return _make
