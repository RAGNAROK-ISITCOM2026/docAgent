"""ASGI entrypoint. `uvicorn app.main:app`, with concurrency and recycling from settings.

Nothing is constructed at import time except the app itself: settings are validated here, so a
missing or malformed required value aborts startup instead of degrading at runtime.
"""

from __future__ import annotations

from .factory import create_app

app = create_app()

__all__ = ["app"]
