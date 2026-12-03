"""Fixtures for the migration tests.

These tests exercise the **generated DDL as text**, and execute each `upgrade()` against a
recording `op`. They need no PostgreSQL, which is the point: `tenancy_rls.py` is the database half
of tenant isolation and it was entirely unverified, so the first thing to pin is that the
statements it emits say what the isolation model claims. A live round-trip against a real cluster
is a separate, additional gate (`scripts/migrate-check.sh` without `--offline`, and
`scripts/erasure-e2e-test.sh`) - not a substitute for this one, and not a reason to skip it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import VERSIONS, RecordingOp


@pytest.fixture
def rls(monkeypatch: pytest.MonkeyPatch) -> tuple[object, RecordingOp]:
    """`tenancy_rls` with its `op` replaced by a recorder."""
    import tenancy_rls

    recorder = RecordingOp()
    monkeypatch.setattr(tenancy_rls, "op", recorder)
    return tenancy_rls, recorder


@pytest.fixture
def version_files() -> list[Path]:
    return sorted(path for path in VERSIONS.glob("[0-9][0-9][0-9][0-9]_*.py"))
