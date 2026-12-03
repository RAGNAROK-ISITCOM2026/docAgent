"""Every $ref resolves: the file exists and the JSON Pointer inside it exists."""

from __future__ import annotations

import re

import pytest
from conftest import CONTRACTS_DIR, OPENAPI_DOC, json_files, load, resolve_pointer, walk

REFS: list[tuple[str, str, str]] = []  # (source file, pointer of the $ref, ref value)
for _path in json_files():
    for _pointer, _node in walk(load(_path)):
        if isinstance(_node, dict) and isinstance(_node.get("$ref"), str):
            REFS.append((_path.relative_to(CONTRACTS_DIR).as_posix(), _pointer, _node["$ref"]))


def test_refs_were_collected() -> None:
    assert len(REFS) >= 15, f"expected the schemas to be composed, found {len(REFS)} $ref"


@pytest.mark.parametrize("source,pointer,ref", REFS, ids=lambda v: str(v)[:60])
def test_ref_resolves(source: str, pointer: str, ref: str) -> None:
    file_part, _, fragment = ref.partition("#")
    base = CONTRACTS_DIR / source
    target = base if not file_part else (base.parent / file_part).resolve()
    assert target.is_file(), f"{source}{pointer} -> missing file {ref}"
    document = load(target)
    try:
        resolve_pointer(document, fragment)
    except (KeyError, IndexError, ValueError) as exc:  # pragma: no cover - failure message
        pytest.fail(f"{source}{pointer} -> unresolvable pointer {ref}: {exc!r}")


# The OpenAPI document is YAML and PyYAML is not installed in the repository virtualenv, so
# its refs are checked at text level: external targets must exist as files, internal ones must
# name a component that is actually declared. Weaker than a parse, still catches a typo.
OPENAPI_REFS = sorted(set(re.findall(r'\$ref:\s*"([^"]+)"', OPENAPI_DOC.read_text("utf-8"))))


def test_openapi_refs_were_collected() -> None:
    assert len(OPENAPI_REFS) >= 5


@pytest.mark.parametrize("ref", OPENAPI_REFS)
def test_openapi_ref_target_exists(ref: str) -> None:
    file_part, _, fragment = ref.partition("#")
    if file_part:
        target = (OPENAPI_DOC.parent / file_part).resolve()
        assert target.is_file(), f"openapi -> missing file {ref}"
        if target.suffix == ".json":
            resolve_pointer(load(target), fragment)
        return
    name = fragment.rstrip("/").rsplit("/", 1)[-1]
    text = OPENAPI_DOC.read_text("utf-8")
    assert re.search(rf"^\s{{2,6}}{re.escape(name)}:", text, re.MULTILINE), (
        f"openapi -> {ref} names a component that is not declared"
    )
