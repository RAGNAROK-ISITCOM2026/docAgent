from __future__ import annotations

import ast
import importlib
import inspect
import warnings
from datetime import UTC, datetime
from typing import Protocol, get_type_hints

import pytest
from conftest import make_scored
from pydantic import ValidationError

from docagent_shared import (
    ClockPort,
    EmbeddingDescriptor,
    EmbeddingPort,
    LoggerPort,
    VectorStorePort,
)
from docagent_shared import ports as ports_module

ALL_PORTS = [EmbeddingPort, VectorStorePort, LoggerPort, ClockPort]


@pytest.mark.parametrize("port", ALL_PORTS)
def test_every_port_is_a_protocol(port: type) -> None:
    assert issubclass(port, Protocol)
    assert getattr(port, "_is_protocol", False)


@pytest.mark.parametrize("port", ALL_PORTS)
def test_every_port_is_runtime_checkable(port: type) -> None:
    assert getattr(port, "_is_runtime_protocol", False)


def test_protocols_declare_no_implementation() -> None:
    # A port must never construct a client or hold state: its methods are signatures only.
    tree = ast.parse(inspect.getsource(ports_module))
    protocol_names = {port.__name__ for port in ALL_PORTS}
    checked = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in protocol_names:
            checked.add(node.name)
            for statement in node.body:
                assert isinstance(statement, (ast.FunctionDef, ast.Expr)), statement
                if isinstance(statement, ast.FunctionDef):
                    assert all(
                        isinstance(inner, (ast.Expr, ast.Pass)) for inner in statement.body
                    ), f"{node.name}.{statement.name} has a body"
    assert checked == protocol_names


def test_ports_module_has_no_import_time_side_effect() -> None:
    tree = ast.parse(inspect.getsource(ports_module))
    allowed = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Assign, ast.AnnAssign, ast.Expr)
    for node in tree.body:
        assert isinstance(node, allowed), node
        if isinstance(node, ast.Expr):
            assert isinstance(node.value, ast.Constant), "no call at module level"


def test_signatures_match_the_contract() -> None:
    assert list(inspect.signature(EmbeddingPort.describe).parameters) == ["self"]

    embed = inspect.signature(EmbeddingPort.embed)
    assert list(embed.parameters) == ["self", "texts", "ctx"]
    assert embed.parameters["ctx"].kind is inspect.Parameter.KEYWORD_ONLY

    search = inspect.signature(VectorStorePort.search)
    assert list(search.parameters) == ["self", "vector", "ctx", "top_k", "filters"]
    for name in ("ctx", "top_k", "filters"):
        assert search.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY

    assert list(inspect.signature(ClockPort.now).parameters) == ["self"]
    for method in ("info", "warn", "error"):
        assert list(inspect.signature(getattr(LoggerPort, method)).parameters) == [
            "self",
            "event",
            "fields",
        ]


def test_type_hints_resolve() -> None:
    for port in ALL_PORTS:
        for name, member in vars(port).items():
            if callable(member) and not name.startswith("_"):
                get_type_hints(member, vars(ports_module))


class _Logger:
    def info(self, event: str, **fields: object) -> None: ...
    def warn(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


class _Clock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)


class _Embeddings:
    def describe(self) -> EmbeddingDescriptor:
        return EmbeddingDescriptor(model_id="bge-m3", dimension=3, provider="local", version="1.5")

    def embed(self, texts, *, ctx):  # type: ignore[no-untyped-def]
        return [[0.0] * 3 for _ in texts]


class _VectorStore:
    def search(self, vector, *, ctx, top_k, filters):  # type: ignore[no-untyped-def]
        return [make_scored()][:top_k]


def test_conforming_fakes_satisfy_isinstance() -> None:
    assert isinstance(_Logger(), LoggerPort)
    assert isinstance(_Clock(), ClockPort)
    assert isinstance(_Embeddings(), EmbeddingPort)
    assert isinstance(_VectorStore(), VectorStorePort)


def test_non_conforming_object_fails_isinstance() -> None:
    class Partial:
        def info(self, event: str, **fields: object) -> None: ...

    assert not isinstance(Partial(), LoggerPort)
    assert not isinstance(object(), ClockPort)


def test_fakes_are_usable_through_the_ports(ctx) -> None:  # type: ignore[no-untyped-def]
    embeddings: EmbeddingPort = _Embeddings()
    store: VectorStorePort = _VectorStore()
    assert embeddings.describe().dimension == 3
    assert len(embeddings.embed(["a", "b"], ctx=ctx)) == 2
    assert (
        len(store.search([0.1, 0.2], ctx=ctx, top_k=1, filters={"tenant_id": ctx.tenant_id})) == 1
    )


# --- EmbeddingDescriptor ------------------------------------------------------


def _descriptor(**overrides: object) -> EmbeddingDescriptor:
    fields: dict[str, object] = {
        "model_id": "bge-m3",
        "dimension": 1024,
        "provider": "local",
        "version": "1.5",
    }
    fields.update(overrides)
    return EmbeddingDescriptor(**fields)  # type: ignore[arg-type]


def test_descriptor_happy_path() -> None:
    descriptor = _descriptor()
    assert descriptor.model_id == "bge-m3"
    assert descriptor.dimension == 1024


def test_descriptor_keeps_the_model_id_field_name_without_a_pydantic_warning() -> None:
    assert "model_id" in EmbeddingDescriptor.model_fields
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        importlib.reload(ports_module)


@pytest.mark.parametrize("field", ["model_id", "provider", "version"])
def test_descriptor_identifiers_must_not_be_blank(field: str) -> None:
    with pytest.raises(ValidationError):
        _descriptor(**{field: "  "})


@pytest.mark.parametrize("dimension", [0, -1])
def test_descriptor_dimension_must_be_positive(dimension: int) -> None:
    with pytest.raises(ValidationError):
        _descriptor(dimension=dimension)


def test_descriptor_frozen_and_hashable() -> None:
    descriptor = _descriptor()
    with pytest.raises(ValidationError):
        descriptor.dimension = 512
    assert hash(descriptor) == hash(_descriptor())


def test_descriptor_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        _descriptor(dimensions=1024)


def test_descriptor_repr_is_safe_to_log() -> None:
    # Model metadata is not personal data: it is meant to appear in logs and vector metadata.
    assert "bge-m3" in repr(_descriptor())
