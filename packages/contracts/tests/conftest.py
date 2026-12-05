"""Shared loaders for the contract tests.

Deliberately stdlib-only: `jsonschema` is not in the repository virtualenv, and a contract
test suite that cannot run is worse than one that checks slightly less. Everything here is
structural - it reads the schema documents as data and asserts properties OF the contracts,
which is what catches a schema that quietly started accepting document text.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

CONTRACTS_DIR = Path(__file__).resolve().parents[1]
SCHEMAS_DIR = CONTRACTS_DIR / "schemas"
QUEUES_DIR = CONTRACTS_DIR / "queues"
OPENAPI_DOC = CONTRACTS_DIR / "openapi" / "api-v1.yaml"

# Names that would carry document content, a prompt, a model response or a person. This list
# is the test's own copy on purpose: it must be able to disagree with the schemas.
FORBIDDEN_CONTENT_FIELDS: frozenset[str] = frozenset(
    {
        "text",
        "content",
        "body",
        "excerpt",
        "passage",
        "passages",
        "prompt",
        "response",
        "completion",
        "question",
        "filename",
        "file_name",
        "email",
        "subject_text",
        "ocr_text",
    }
)

# Channels that may never carry content: the queue bus and the event stream.
CONTENT_FREE_FILES: tuple[Path, ...] = (
    QUEUES_DIR / "ocr.jobs.json",
    QUEUES_DIR / "agent.runs.json",
    QUEUES_DIR / "export.jobs.json",
    QUEUES_DIR / "privacy.erasure.json",
    QUEUES_DIR / "rag.index.json",
    QUEUES_DIR / "_queue-envelope.json",
    SCHEMAS_DIR / "agui-event.json",
)


def json_files() -> list[Path]:
    """Every hand-written JSON contract. generated/ is excluded: it is output, not contract."""
    found = sorted(SCHEMAS_DIR.rglob("*.json")) + sorted(QUEUES_DIR.glob("*.json"))
    return [path for path in found if "generated" not in path.parts]


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def walk(node: Any, pointer: str = "") -> Iterator[tuple[str, Any]]:
    """Every node of a schema document with its JSON Pointer."""
    yield pointer or "/", node
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(value, f"{pointer}/{key.replace('~', '~0').replace('/', '~1')}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{pointer}/{index}")


def property_names(node: Any) -> Iterator[tuple[str, str]]:
    """(pointer, name) for every declared property name anywhere in a schema document."""
    for pointer, value in walk(node):
        if pointer.endswith("/properties") and isinstance(value, dict):
            for name in value:
                yield pointer, name


def resolve_pointer(document: Any, pointer: str) -> Any:
    """Resolve a JSON Pointer; raise KeyError/IndexError when it does not exist."""
    current = document
    if pointer in ("", "#"):
        return current
    for raw in pointer.lstrip("#").lstrip("/").split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(token)]
        else:
            current = current[token]
    return current
