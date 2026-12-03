"""Fixtures for the integration suite, and the one place the `integration` marker is declared.

THE MARKER IS DECLARED HERE, NOT IN `pyproject.toml`
----------------------------------------------------
`scripts/test-unit.sh` and `scripts/test-integration.sh` both pass `--strict-markers`, so an
undeclared marker is a collection error rather than a typo that silently selects nothing. It is
registered in this conftest because the marker belongs to this directory: a marker declared in
`pyproject.toml` outlives the suite that used it, and a stale selector that matches zero tests is
how a gate goes green over nothing. `scripts/test-integration.sh` discovers the suite by
directory name (`find -type d -name integration`), so nothing outside this folder needs editing.

EVERY ITEM HERE IS AUTOMATICALLY `integration`
----------------------------------------------
`pytest_collection_modifyitems` applies the marker by location rather than by decorator. A
decorator is something a new test can forget, and a forgotten decorator means
`scripts/test-integration.sh -m integration` quietly stops running it while
`scripts/test-unit.sh` starts running it against whatever database happens to be configured.
Location cannot be forgotten.

WHY THERE IS NO `autouse` DATABASE FIXTURE
------------------------------------------
Each test asks for `database` (or a fixture built on it) explicitly, and that request is what
triggers the skip. An autouse fixture would skip the whole module from a single hook, which reads
in the report as one skip for many tests and hides how much was not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from db_harness import Database, require_database, wired_client
from db_seed import Seeded, seeded_tenants
from fastapi import FastAPI
from fastapi.testclient import TestClient


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: exercises a real PostgreSQL server; skips with a reason when none is "
        "reachable and never substitutes the database.",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark by location. See the module docstring for why not by decorator."""
    for item in items:
        if "tests/integration/" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.integration)


@pytest.fixture
def database() -> Database:
    """The reachable database, or an explicit skip naming the variable that is missing.

    Memoisation lives in `db_harness.require_database`, not in a fixture scope, so the skip
    reason is computed once even though this fixture is function-scoped. Function scope is
    deliberate: a test that leaves a transaction open must not be able to hand it to the next.
    """
    return require_database()


@pytest.fixture
def seeded(database: Database) -> Iterator[Seeded]:
    """Two synthetic tenants, committed, each with a document, a job, a run and an event.

    Two and not one: every assertion in this suite about isolation needs a second tenant whose
    rows must stay invisible, and a suite where tenant B is optional is a suite where the
    interesting half is usually skipped.
    """
    with seeded_tenants(database, count=2) as fixture:
        yield fixture


@pytest.fixture
def client(database: Database) -> Iterator[TestClient]:
    """A caller arriving through the edge network, over an app whose REAL lifespan has run.

    The lifespan is `composition.wire` + `composition.dispose`, so entering the client is what
    makes this an integration fixture rather than a hand-assembled one. See
    `db_harness.wired_client` for why the transport harness cannot do this and this one must.
    """
    with wired_client(database) as wired:
        yield wired


@pytest.fixture
def app(client: TestClient) -> FastAPI:
    """The running app behind `client`. Derived from it, never built a second time."""
    assert isinstance(client.app, FastAPI)
    return client.app


@pytest.fixture
def adapters(app: FastAPI) -> dict[str, Any]:
    """Every adapter `wire()` attached, keyed by name — DERIVED from `app.state`, never listed.

    This is how a test asks "what did production actually wire?" without restating the answer.
    The predecessor's note is the reason: their hand-listed version went stale the same session
    new routers landed, and a stale list makes a missing adapter look deliberate.

    `app.state._state` and not `vars(app.state)`: Starlette's `State` keeps everything in a
    single `_state` dict, so `vars()` returns `{"_state": {...}}` — one key, no adapters, and
    every derived assertion silently true. Measured: a census built on `vars()` reported zero
    in-memory adapters while `wire()` had just logged fifteen.
    """
    held = getattr(app.state, "_state", None)
    assert isinstance(held, dict), (
        "app.state no longer keeps its attributes in `_state`; this fixture derives the adapter "
        "census from it and must be updated rather than left returning an empty mapping"
    )
    return dict(held)
