"""Pytest fixtures. The builders live in `factories.py` so test modules can import them
directly under pytest's importlib mode.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from docagent_shared import RequestContext, Role
from factories import make_context


@pytest.fixture
def reader_context() -> RequestContext:
    return make_context(roles={Role.READER})


@pytest.fixture
def editor_context() -> RequestContext:
    return make_context(roles={Role.EDITOR})


@pytest.fixture
def now() -> datetime:
    return datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
