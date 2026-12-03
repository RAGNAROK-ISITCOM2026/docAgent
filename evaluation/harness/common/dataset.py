"""Reading a dataset's MANIFEST, and refusing the dataset when provenance is missing.

This is the harness-side gate, deliberately small and standard-library only: a dataset with no
recorded provenance must fail the suite rather than be scored. The full field-by-field schema
check lives with the datasets themselves (``evaluation/datasets/validate_manifest.py``) and runs
in CI; both exist so a missing MANIFEST cannot be discovered only at review time.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MANIFEST_NAME = "MANIFEST.json"

# Origins the harness will score. "client" is listed so that naming it is an explicit refusal
# rather than an unrecognised value that falls through.
SCORABLE_ORIGINS = frozenset({"synthetic", "licensed", "anonymised"})
REFUSED_ORIGINS = frozenset({"client"})

_REQUIRED = (
    ("dataset_id",),
    ("version",),
    ("provenance", "origin"),
    ("provenance", "produced_by_role"),
    ("provenance", "produced_on"),
    ("provenance", "method"),
    ("licence", "name"),
    ("licence", "redistribution"),
    ("consent", "real_material"),
    ("privacy_review", "reviewed_on"),
    ("privacy_review", "reviewer_role"),
    ("privacy_review", "personal_data_present"),
)

# Required in addition, and only, when real material is involved.
_REQUIRED_IF_REAL = (
    ("consent", "tenant_written_instruction_ref"),
    ("consent", "instruction_date"),
    ("consent", "legal_basis"),
    ("consent", "approver_role"),
)


class DatasetRefused(Exception):
    """The dataset may not be scored. Raised loudly; never downgraded to a warning."""


def _get(manifest: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = manifest
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def load_manifest(dataset_dir: Path) -> dict[str, Any]:
    """Load and gate a MANIFEST. Raises ``DatasetRefused`` rather than returning a default."""
    path = dataset_dir / MANIFEST_NAME
    if not path.is_file():
        raise DatasetRefused(
            f"{path} is absent: a dataset without recorded provenance is not scored "
            "(evaluation/datasets/README.md)"
        )
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise DatasetRefused(f"{path}: not valid JSON - {error.msg}") from error
    if not isinstance(manifest, dict):
        raise DatasetRefused(f"{path}: expected a JSON object at the top level")

    missing = [
        ".".join(keys) for keys in _REQUIRED if _get(manifest, keys) in (None, "")
    ]
    if missing:
        raise DatasetRefused(f"{path}: MANIFEST is missing {missing}")

    origin = _get(manifest, ("provenance", "origin"))
    if origin in REFUSED_ORIGINS:
        raise DatasetRefused(
            f"{path}: origin {origin!r} is refused - a client document is never an eval corpus"
        )
    if origin not in SCORABLE_ORIGINS:
        raise DatasetRefused(
            f"{path}: origin {origin!r} is not one of {sorted(SCORABLE_ORIGINS)}"
        )

    if _get(manifest, ("consent", "real_material")) is True:
        absent = [
            ".".join(keys)
            for keys in _REQUIRED_IF_REAL
            if _get(manifest, keys) in (None, "")
        ]
        if absent:
            raise DatasetRefused(
                f"{path}: real material declared but {absent} missing - no written instruction "
                "and no legal basis means the corpus is blocked"
            )
    if _get(manifest, ("privacy_review", "personal_data_present")) is True:
        raise DatasetRefused(
            f"{path}: personal_data_present is true - this corpus may not be used for evaluation"
        )
    return manifest


def dataset_ref(manifest: dict[str, Any]) -> dict[str, str]:
    """The only part of a MANIFEST that reaches a result record: id and version."""
    return {"id": str(manifest["dataset_id"]), "version": str(manifest["version"])}
