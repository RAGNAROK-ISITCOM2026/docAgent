"""Every contract document parses, identifies itself, and lives where its $id says."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import CONTRACTS_DIR, json_files, load

ALL = json_files()


def test_there_are_contracts_to_check() -> None:
    # A suite that silently finds nothing would pass forever after a bad move or rename.
    assert len(ALL) >= 20, f"expected the full contract set, found {len(ALL)}"


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_parses_as_json(path: Path) -> None:
    json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_declares_draft_and_identity(path: Path) -> None:
    document = load(path)
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert document["$id"].startswith("https://docagent.local/")
    assert document["title"], "every contract names itself"


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_id_matches_its_location(path: Path) -> None:
    # A copied $id is how two schemas end up claiming to be the same contract.
    relative = path.relative_to(CONTRACTS_DIR).as_posix()
    assert load(path)["$id"] == f"https://docagent.local/{relative}"
