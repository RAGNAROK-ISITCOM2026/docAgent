"""The dataset contract: a corpus without recorded provenance must fail loudly, not be scored.

Two gates are tested together because they must agree: the standard-library gate the harness runs
(common/dataset.py) and the full pydantic schema check CI runs (datasets/validate_manifest.py).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import validate_manifest
from common.dataset import DatasetRefused, dataset_ref, load_manifest
from conftest import SELFTEST_DATASET, VALID_MANIFEST


def _manifest(**overrides) -> dict:
    payload = json.loads(json.dumps(VALID_MANIFEST))
    for dotted, value in overrides.items():
        keys = dotted.split("__")
        node = payload
        for key in keys[:-1]:
            node = node[key]
        if value is _DELETE:
            node.pop(keys[-1], None)
        else:
            node[keys[-1]] = value
    return payload


class _Delete:
    pass


_DELETE = _Delete()


def _write(tmp_path: Path, payload: dict | None, name: str = "unit-fixture-v1") -> Path:
    directory = tmp_path / name
    directory.mkdir(parents=True, exist_ok=True)
    if payload is not None:
        (directory / "MANIFEST.json").write_text(json.dumps(payload), encoding="utf-8")
    return directory


class TestHarnessGate:
    def test_a_valid_manifest_loads(self, tmp_path) -> None:
        manifest = load_manifest(_write(tmp_path, _manifest()))
        assert dataset_ref(manifest) == {"id": "unit-fixture-v1", "version": "1.0.0"}

    def test_only_id_and_version_reach_a_result_record(self, tmp_path) -> None:
        manifest = load_manifest(_write(tmp_path, _manifest()))
        assert set(dataset_ref(manifest)) == {"id", "version"}

    def test_an_absent_manifest_is_refused(self, tmp_path) -> None:
        with pytest.raises(DatasetRefused, match="is absent"):
            load_manifest(_write(tmp_path, None))

    def test_invalid_json_is_refused(self, tmp_path) -> None:
        directory = _write(tmp_path, None)
        (directory / "MANIFEST.json").write_text("{nope", encoding="utf-8")
        with pytest.raises(DatasetRefused, match="not valid JSON"):
            load_manifest(directory)

    @pytest.mark.parametrize(
        "dotted",
        [
            "dataset_id",
            "version",
            "provenance__origin",
            "provenance__produced_by_role",
            "provenance__produced_on",
            "provenance__method",
            "licence__name",
            "licence__redistribution",
            "privacy_review__reviewed_on",
            "privacy_review__reviewer_role",
        ],
    )
    def test_a_missing_provenance_field_is_refused(self, tmp_path, dotted) -> None:
        with pytest.raises(DatasetRefused, match="missing"):
            load_manifest(_write(tmp_path, _manifest(**{dotted: _DELETE})))

    def test_a_client_document_is_refused_by_name(self, tmp_path) -> None:
        with pytest.raises(DatasetRefused, match="never an eval corpus"):
            load_manifest(_write(tmp_path, _manifest(provenance__origin="client")))

    def test_an_unknown_origin_is_refused(self, tmp_path) -> None:
        with pytest.raises(DatasetRefused, match="is not one of"):
            load_manifest(_write(tmp_path, _manifest(provenance__origin="scraped")))

    def test_real_material_without_a_written_instruction_is_refused(
        self, tmp_path
    ) -> None:
        payload = _manifest(
            provenance__origin="anonymised",
            consent__real_material=True,
            consent__legal_basis="legitimate-interest",
        )
        with pytest.raises(
            DatasetRefused, match="legal basis means the corpus is blocked"
        ):
            load_manifest(_write(tmp_path, payload))

    def test_real_material_with_a_complete_instruction_is_accepted(
        self, tmp_path
    ) -> None:
        payload = _manifest(
            provenance__origin="anonymised",
            consent__real_material=True,
            consent__tenant_written_instruction_ref="docs-compliance-instr-0007",
            consent__instruction_date="2026-11-01",
            consent__legal_basis="contract-art6-1-b",
            consent__approver_role="tenant_admin",
        )
        assert (
            load_manifest(_write(tmp_path, payload))["consent"]["real_material"] is True
        )

    def test_declared_personal_data_is_refused(self, tmp_path) -> None:
        with pytest.raises(DatasetRefused, match="personal_data_present"):
            load_manifest(
                _write(tmp_path, _manifest(privacy_review__personal_data_present=True))
            )


class TestSchemaValidator:
    def test_the_shipped_selftest_dataset_is_valid(self) -> None:
        result = validate_manifest.validate(SELFTEST_DATASET)
        assert result["ok"] is True, result["errors"]
        assert result["origin"] == "synthetic"
        assert result["real_material"] is False

    def test_every_dataset_in_the_repository_validates(self) -> None:
        assert validate_manifest.main([]) == 0

    def test_a_dataset_id_that_does_not_match_its_directory_fails(
        self, tmp_path
    ) -> None:
        result = validate_manifest.validate(
            _write(tmp_path, _manifest(), name="other-v1")
        )
        assert result["ok"] is False
        assert any("does not match directory" in error for error in result["errors"])

    def test_an_unknown_field_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(_write(tmp_path, _manifest(surprise="x")))
        assert result["ok"] is False

    def test_a_mutable_dataset_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(
            _write(tmp_path, _manifest(immutable=False))
        )
        assert result["ok"] is False

    def test_a_dataset_id_without_a_version_suffix_is_rejected(self, tmp_path) -> None:
        directory = _write(
            tmp_path, _manifest(dataset_id="no-version"), name="no-version"
        )
        assert validate_manifest.validate(directory)["ok"] is False

    def test_a_missing_purpose_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(
            _write(tmp_path, _manifest(purpose=_DELETE))
        )
        assert result["ok"] is False

    def test_a_tenant_store_location_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(
            _write(tmp_path, _manifest(storage__tenant_store=True))
        )
        assert result["ok"] is False

    def test_an_indexed_tenant_corpus_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(
            _write(tmp_path, _manifest(storage__indexed_into_tenant_corpus=True))
        )
        assert result["ok"] is False

    def test_a_layout_entry_pointing_at_nothing_is_rejected(self, tmp_path) -> None:
        result = validate_manifest.validate(
            _write(
                tmp_path, _manifest(layout={"ocr/annotations.jsonl": "ground truth"})
            )
        )
        assert result["ok"] is False
        assert any("is absent" in error for error in result["errors"])

    def test_an_absent_manifest_reports_rather_than_skipping(self, tmp_path) -> None:
        result = validate_manifest.validate(_write(tmp_path, None))
        assert result["ok"] is False
        assert "without provenance" in result["errors"][0]

    def test_no_dataset_directory_is_a_missing_prerequisite_not_a_pass(
        self, tmp_path
    ) -> None:
        assert validate_manifest.main([str(tmp_path / "nothing-here")]) == 1


class TestShippedSelftestDataset:
    def test_it_declares_itself_fully_synthetic(self) -> None:
        manifest = json.loads(
            (SELFTEST_DATASET / "MANIFEST.json").read_text(encoding="utf-8")
        )
        assert manifest["provenance"]["origin"] == "synthetic"
        assert manifest["consent"]["real_material"] is False
        assert manifest["privacy_review"]["personal_data_present"] is False
        assert manifest["storage"]["tenant_store"] is False

    def test_declared_counts_match_the_files(self) -> None:
        manifest = json.loads(
            (SELFTEST_DATASET / "MANIFEST.json").read_text(encoding="utf-8")
        )
        for relpath, key in (
            ("ocr/annotations.jsonl", "ocr_pages"),
            ("rag/labels.jsonl", "rag_queries"),
        ):
            lines = [
                line
                for line in (SELFTEST_DATASET / relpath)
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip() and not line.startswith("#")
            ]
            assert len(lines) == manifest["sample_counts"][key], relpath

    def test_it_covers_french_msa_and_bilingual(self) -> None:
        languages = set()
        for line in (
            (SELFTEST_DATASET / "ocr" / "annotations.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ):
            if line.strip() and not line.startswith("#"):
                languages.add(json.loads(line)["language"])
        assert languages == {"fr", "ar", "fr-ar"}
