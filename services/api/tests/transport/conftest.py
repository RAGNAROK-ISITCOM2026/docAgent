"""Pytest fixtures for the transport suite.

The builders live in `tests/transport_harness.py` so test modules can import them directly,
mirroring how `factories.py` serves the unit suite under pytest's importlib mode. This file
holds nothing but the fixtures that wrap them.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from transport_harness import OUTSIDE_PEER, WORKER_PEER, build_app, make_client


@pytest.fixture
def app() -> FastAPI:
    """A fully wired app: `create_app` plus the adapters, minus the PostgreSQL pool."""
    return build_app()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """A caller arriving through the edge network."""
    return make_client(app)


@pytest.fixture
def worker_client(app: FastAPI) -> TestClient:
    """A caller on the worker network, for `/internal/v1`."""
    return make_client(app, peer=WORKER_PEER)


@pytest.fixture
def outside_client(app: FastAPI) -> TestClient:
    """A caller on neither network. Every identity header it sends must be refused."""
    return make_client(app, peer=OUTSIDE_PEER)
