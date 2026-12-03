"""Validate every evaluation dataset MANIFEST.json, and fail loudly when provenance is missing.

    .venv/bin/python evaluation/datasets/validate_manifest.py [--json] [PATH ...]

A dataset directory with no MANIFEST.json is an error, not a skip: the whole point of this check
is that an unprovenanced corpus cannot be used by accident. Uses pydantic (already a project
dependency) because a field-level error message is what makes the failure actionable; the harness
keeps its own standard-library-only minimal gate in evaluation/harness/common/dataset.py.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

DATASETS_ROOT = Path(__file__).resolve().parent
MANIFEST_NAME = "MANIFEST.json"
SCHEMA_NAME = "MANIFEST.schema.json"

Role = Literal[
    "platform_admin", "tenant_admin", "editor", "reviewer", "reader", "auditor"
]


class DatasetReport(TypedDict):
    """One report row. `dataset_dir`, `ok` and `errors` are present on every path; the rest
    only once the manifest parsed, which is why they are declared separately below."""

    dataset_dir: str
    ok: bool
    errors: list[str]


class ParsedDatasetReport(DatasetReport, total=False):
    dataset_id: str
    version: str
    origin: str
    licence: str
    real_material: bool


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    origin: Literal["synthetic", "licensed", "anonymised", "client"]
    produced_by_role: Role
    produced_on: str
    method: str = Field(pattern=r"^[a-z0-9-]+$")
    source_documents: str | None = None
    anonymisation: str | None = None

    @model_validator(mode="after")
    def _refuse_client_material(self) -> Provenance:
        if self.origin == "client":
            raise ValueError(
                "origin 'client': a client document is never an evaluation corpus"
            )
        return self


class Licence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    reference: str | None = None
    redistribution: Literal["permitted", "internal-only", "forbidden"]
    holder_role: str | None = None


class Consent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    real_material: bool
    tenant_written_instruction_ref: str | None = None
    instruction_date: str | None = None
    legal_basis: str | None = None
    approver_role: str | None = None

    @model_validator(mode="after")
    def _instruction_required_for_real_material(self) -> Consent:
        if not self.real_material:
            return self
        missing = [
            name
            for name in (
                "tenant_written_instruction_ref",
                "instruction_date",
                "legal_basis",
                "approver_role",
            )
            if not getattr(self, name)
        ]
        if missing:
            # No legal basis and purpose -> corpus blocked.
            raise ValueError(f"real material declared but {missing} missing")
        return self


class PrivacyReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed_on: str
    reviewer_role: str
    personal_data_present: Literal[False]
    notes_ref: str | None = None


class Retention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clock: str = Field(min_length=1)
    review_each_phase: bool
    retention_table_entry: str | None = None


class Storage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location: Literal["repository", "access-controlled-store"]
    tenant_store: Literal[False]
    indexed_into_tenant_corpus: Literal[False]


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manifest_schema_version: Literal["1"]
    dataset_id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*-v[0-9]+$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    title: str | None = Field(default=None, max_length=64)
    purpose: str = Field(min_length=1, max_length=64)
    description_ref: str | None = None
    languages: list[Literal["fr", "ar", "fr-ar", "en"]] = Field(min_length=1)
    document_types: list[str] = Field(min_length=1)
    sample_counts: dict[str, int] = Field(min_length=1)
    immutable: Literal[True]
    provenance: Provenance
    licence: Licence
    consent: Consent
    privacy_review: PrivacyReview
    retention: Retention
    storage: Storage
    layout: dict[str, str] | None = None

    @model_validator(mode="after")
    def _id_matches_directory(self) -> Manifest:
        for name, value in (("sample_counts", self.sample_counts),):
            if any(count < 0 for count in value.values()):
                raise ValueError(f"{name}: a negative count is not a count")
        return self


def discover(paths: list[Path]) -> list[Path]:
    """Dataset directories to check: those given, or every direct child of this folder."""
    if paths:
        return paths
    return sorted(
        child
        for child in DATASETS_ROOT.iterdir()
        if child.is_dir() and not child.name.startswith((".", "_"))
    )


def validate(dataset_dir: Path) -> ParsedDatasetReport:
    manifest_path = dataset_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        return {
            "dataset_dir": dataset_dir.name,
            "ok": False,
            "errors": [
                f"{MANIFEST_NAME} absent - a dataset without provenance is not usable"
            ],
        }
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return {
            "dataset_dir": dataset_dir.name,
            "ok": False,
            "errors": [f"invalid JSON: {error.msg}"],
        }
    try:
        manifest = Manifest.model_validate(payload)
    except Exception as error:  # noqa: BLE001 - any validation failure must become a
        # report line for this dataset, not an abort that hides the other manifests.
        return {
            "dataset_dir": dataset_dir.name,
            "ok": False,
            "errors": [line for line in str(error).splitlines() if line.strip()],
        }

    errors: list[str] = []
    if manifest.dataset_id != dataset_dir.name:
        errors.append(
            f"dataset_id {manifest.dataset_id!r} does not match directory name"
        )
    for relpath in manifest.layout or {}:
        if not (dataset_dir / relpath).exists():
            errors.append(f"layout lists {relpath!r} but it is absent")
    return {
        "dataset_id": manifest.dataset_id,
        "dataset_dir": dataset_dir.name,
        "version": manifest.version,
        "origin": manifest.provenance.origin,
        "licence": manifest.licence.name,
        "real_material": manifest.consent.real_material,
        "ok": not errors,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate evaluation dataset manifests."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path, help="dataset directories (default: all)"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the report on stdout as JSON"
    )
    args = parser.parse_args(argv)

    directories = discover(args.paths)
    results = [validate(directory) for directory in directories]
    report = {
        "schema": SCHEMA_NAME,
        "datasets_checked": len(results),
        "datasets_ok": sum(1 for r in results if r["ok"]),
        "results": results,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if not results:
            print("no dataset directory found")
        for result in results:
            status = "ok  " if result["ok"] else "FAIL"
            print(f"{status} {result['dataset_dir']}")
            for error in result["errors"]:
                print(f"       {error}")
        print(
            f"\n{report['datasets_ok']}/{report['datasets_checked']} dataset(s) valid"
        )

    if not results:
        return 2
    return 0 if report["datasets_ok"] == report["datasets_checked"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
