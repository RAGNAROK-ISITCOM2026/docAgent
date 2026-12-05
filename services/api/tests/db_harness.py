"""Harness for the integration suite: a real ASGI app over a real PostgreSQL server.

HOW THIS DIFFERS FROM `tests/transport_harness.py`
--------------------------------------------------
The transport harness substitutes five network drivers, including `open_pool`, because its
subject is the transport seam. The consequence is that **no test in this repository had ever
opened a socket**: every suite ran against a dict.

This harness substitutes the broker and Redis and **nothing else**. `open_pool` is the
production function, the DSN is a real DSN, and every statement in `PostgresTenantMemberships`,
`PostgresAclVersions`, `PostgresRunAccess` and `CorpusDocumentTypeRepository` is executed by a
PostgreSQL server. RabbitMQ and Redis stay substituted for one reason only: this suite's subject
is the database. `scripts/test-integration.sh` brings up the broker too, and a broker suite
belongs beside this one rather than inside it.

WHY IT CALLS `composition.wire()` INSTEAD OF LISTING ADAPTERS
------------------------------------------------------------
Inherited verbatim from `transport_harness.attach_adapters`, including the reason: a
hand-written list of adapters goes stale the moment somebody registers a new one, and "the
harness forgot to wire it" is indistinguishable from "production forgot to wire it". The
predecessor's note that their hand-listed version *did* go stale mid-session is the evidence.
So: `wire()` is called, four factories are swapped, and nothing is enumerated.

THE SKIP IS THE POINT
---------------------
`require_database()` returns a skip whose message names the missing variable or the missing
migration. An integration suite that reports success against no database is worse than no suite
at all, so every exit from here is either a real connection or an explicit skip. There is no
third branch.

Credentials are referred to by VARIABLE NAME and never by value — including in skip messages and
including in the text of a connection error, which is why `_probe` discards the exception
message and keeps only its type.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.secrets import SecretRef
from app.core.settings import Settings
from app.factory import create_app

# --- where the DSN may come from, in order ------------------------------------------------------
# Suite-specific first so a developer can point this at a throwaway database without touching the
# variables the dev stack uses. Names only ever appear here; values never leave asyncpg.
DSN_VARIABLES: tuple[str, ...] = (
    "DOCAGENT_IT_DB_DSN",
    "API_DB_DSN_TEST",
    "API_DB_DSN",
)

# The revision this suite's headline flow needs. Recorded as a revision rather than "head" on
# purpose: "head" moves, and a suite that silently starts skipping because somebody added a
# migration is the quiet-pass failure mode this file exists to prevent.
MINIMUM_REVISION = "0006_audit_log"

# The three networks, identical to `transport_harness` so a test reads the same in both suites.
EDGE_CIDR = "10.0.0.0/24"
WORKER_CIDR = "10.9.0.0/24"
EDGE_PEER = ("10.0.0.7", 51000)
WORKER_PEER = ("10.9.0.4", 51000)


@dataclass(frozen=True)
class Database:
    """A reachable database, described without naming a credential.

    `dsn_variable` is the NAME that resolved; `dsn` is held only to hand to asyncpg, and
    `__repr__` is overridden so an accidental `print` or a pytest assertion diff cannot put the
    value in a log.
    """

    dsn_variable: str
    dsn: str
    revision: str

    def __repr__(self) -> str:
        return f"Database(dsn_variable={self.dsn_variable!r}, revision={self.revision!r})"


_RESOLVED: Database | None = None
_SKIP_REASON: str | None = None


def _normalise(dsn: str) -> str:
    """Strip SQLAlchemy driver suffixes exactly as `composition.open_pool` does."""
    return dsn.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )


async def _probe(dsn: str) -> tuple[str | None, str | None]:
    """Connect once and read the applied Alembic revision. Returns `(revision, failure)`.

    The failure string carries the exception **type** and never its message: asyncpg puts the
    host, the user and sometimes the whole DSN into connection errors, and a skip reason is a log
    line. CLAUDE.md section 3 forbids that, so the diagnosis is the type plus the variable name,
    which is enough to act on and carries no secret.
    """
    try:
        import asyncpg
    except ModuleNotFoundError:
        return None, "asyncpg is not installed; install services/api with the `adapters` extra"
    connection = None
    try:
        connection = await asyncio.wait_for(asyncpg.connect(dsn), timeout=5.0)
        revision = await connection.fetchval("SELECT version_num FROM alembic_version")
        return (str(revision) if revision is not None else ""), None
    except Exception as exc:  # noqa: BLE001 - the type is the whole diagnosis, see docstring
        return None, type(exc).__name__
    finally:
        if connection is not None:
            await connection.close()


def require_database() -> Database:
    """The reachable database, or `pytest.skip` with a reason that names what is missing.

    Resolved once per session and memoised in both directions: a skip is as much a result as a
    connection, and re-probing a dead server once per test turns a 5-second timeout into minutes.
    """
    global _RESOLVED, _SKIP_REASON
    import pytest

    if _RESOLVED is not None:
        return _RESOLVED
    if _SKIP_REASON is not None:
        pytest.skip(_SKIP_REASON)

    present = [name for name in DSN_VARIABLES if os.environ.get(name)]
    if not present:
        _SKIP_REASON = (
            "no database DSN is configured: set one of "
            f"{', '.join(DSN_VARIABLES)} to a PostgreSQL DSN. This suite does NOT substitute "
            "the database, so it skips rather than reporting a pass it did not earn. "
            "`scripts/test-integration.sh --yes --target local` provides one."
        )
        pytest.skip(_SKIP_REASON)

    variable = present[0]
    dsn = _normalise(os.environ[variable])
    revision, failure = asyncio.run(_probe(dsn))
    if failure is not None:
        _SKIP_REASON = (
            f"{variable} is set but no PostgreSQL server answered it ({failure}). "
            "The DSN value is deliberately not reproduced here."
        )
        pytest.skip(_SKIP_REASON)
    if not revision:
        _SKIP_REASON = (
            f"{variable} reached a server with no `alembic_version` row: the schema has never "
            f"been migrated. Run `scripts/migrate.sh` to at least {MINIMUM_REVISION}."
        )
        pytest.skip(_SKIP_REASON)

    _RESOLVED = Database(dsn_variable=variable, dsn=dsn, revision=str(revision))
    return _RESOLVED


def require_tables(*tables: str) -> None:
    """Skip, naming the table, when a migration this test needs has not been applied.

    Used by the isolation tests: `run_documents`, `run_claims` and `document_acl` arrive in
    migrations 0008-0011, and a database stopped at 0006 cannot answer a question about them. The
    alternative — asserting against a table that does not exist — reports a schema gap as a test
    failure, which sends the reader to the wrong file.
    """
    import pytest

    database = require_database()
    missing = sorted(set(tables) - set(run(existing_tables(database.dsn))))
    if missing:
        pytest.skip(
            f"{', '.join(missing)} absent from the database behind {database.dsn_variable} "
            f"(applied revision {database.revision}); the migration that creates it has not "
            "been applied. Not a test failure: `scripts/migrate.sh` is the fix."
        )


async def existing_tables(dsn: str) -> Sequence[str]:
    import asyncpg

    connection = await asyncpg.connect(dsn)
    try:
        rows = await connection.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return [row[0] for row in rows]
    finally:
        await connection.close()


# --- the app ------------------------------------------------------------------------------------


class RecordingPublisher:
    """`core.broker.Publisher`. Records, never sends.

    The same decision as `transport_harness.FakePublisher` and for the same reason: the payload
    guard belongs to `broker.guard_payload` and `test_broker_contract.py` already pins it, so a
    second weaker copy here would only drift. What this suite asserts is that a job row and a
    published reference happen together, which needs the recording and not the wire.
    """

    def __init__(self) -> None:
        self.published: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []

    async def ensure_topology(self) -> None:
        return None

    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        self.published.append((exchange, routing_key, dict(payload), dict(headers)))

    async def close(self) -> None:
        return None


class CountingUsageCounter:
    """`policy.usage.UsageCounterPort` in a dict. Redis is cache-only (CLAUDE.md section 5), so no
    assertion in this suite may depend on it and substituting it costs nothing."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def increment(self, *, key: str, amount: int, window_seconds: int) -> int:
        self.values[key] = self.values.get(key, 0) + amount
        return self.values[key]

    async def release(self, *, key: str, amount: int) -> None:
        self.values[key] = max(0, self.values.get(key, 0) - amount)

    async def current(self, *, key: str) -> int:
        return self.values.get(key, 0)

    async def close(self) -> None:
        return None


def make_settings(database: Database, **overrides: Any) -> Settings:
    """`Settings` holding a `SecretRef` to the variable that resolved — never to its value."""
    base: dict[str, Any] = {
        "env": "test",
        "trusted_proxy_cidrs": (EDGE_CIDR,),
        "db_dsn": SecretRef(database.dsn_variable),
        "redis_url": SecretRef("API_REDIS_URL_IT"),
        "rabbitmq_url": SecretRef("API_RABBITMQ_URL_IT"),
        "internal_peer_cidrs": (WORKER_CIDR,),
        "internal_ocr_service_ids": ("worker-ocr",),
        "internal_agent_service_ids": ("worker-agent",),
    }
    base.update(overrides)
    return Settings(**base)


SUBSTITUTED_FACTORIES: tuple[str, ...] = (
    "AmqpPublisher",
    "AmqpQueueDepth",
    "RedisFanout",
    "RedisUsageCounter",
)


@contextmanager
def _substituted_drivers() -> Iterator[None]:
    """Swap the broker and Redis factories, and restore them on every exit path.

    Substituted — and every entry is a deliberate narrowing of this suite's subject, not a
    convenience:

      `AmqpPublisher`     -> `RecordingPublisher`   (the broker has its own suite)
      `AmqpQueueDepth`    -> a probe reading 0      (same)
      `RedisFanout`       -> a no-op                (best-effort transport; absent is valid)
      `RedisUsageCounter` -> `CountingUsageCounter` (Redis is cache-only)

    NOT substituted, which is the whole point: `open_pool`, and therefore every pool-backed
    adapter `wire()` chooses to register, now or later. Nothing is named, so a repository W2
    makes real is exercised here the day it lands with no edit to this file.
    """
    from app import composition

    originals = {name: getattr(composition, name) for name in SUBSTITUTED_FACTORIES}

    class ZeroQueueDepth:
        async def __call__(self) -> int:
            return 0

        async def close(self) -> None:
            return None

    class SilentFanout:
        async def publish(self, *args: Any, **kwargs: Any) -> None:
            return None

        async def close(self) -> None:
            return None

    # `wire()` calls `SecretRef.resolve()`, which refuses an unset variable. These two name the
    # substituted clients, so the values are inert placeholders and never a real credential.
    for name in ("API_REDIS_URL_IT", "API_RABBITMQ_URL_IT"):
        os.environ.setdefault(name, "unused-by-the-substitutes")

    composition.AmqpPublisher = lambda *a, **k: RecordingPublisher()
    composition.AmqpQueueDepth = lambda *a, **k: ZeroQueueDepth()
    composition.RedisFanout = lambda *a, **k: SilentFanout()
    composition.RedisUsageCounter = lambda *a, **k: CountingUsageCounter()
    try:
        yield
    finally:
        for name, value in originals.items():
            setattr(composition, name, value)


@contextmanager
def wired_client(
    database: Database, *, peer: tuple[str, int] = EDGE_PEER, **setting_overrides: Any
) -> Iterator[TestClient]:
    """A client over the production app, wired by the production **lifespan**.

    WHY THIS ENTERS `TestClient` AND THE TRANSPORT HARNESS DOES NOT
    --------------------------------------------------------------
    `transport_harness.make_client` documents that it never enters the client, because
    `__enter__` runs the ASGI lifespan and that lifespan opens a PostgreSQL pool. Here the pool
    is the subject, so the reasoning inverts — and entering is not merely allowed, it is
    required:

    **an asyncpg pool is bound to the event loop that created it.** Calling `wire()` under
    `asyncio.run` creates the pool in a loop that closes the moment that call returns; the
    requests then run in `TestClient`'s own loop and `dispose()` in a third, which fails with
    `RuntimeError: Event loop is closed`. Measured, not theorised: that is exactly how the first
    version of this harness broke.

    Entering the client puts `wire()`, every request and `dispose()` in ONE loop — the portal's —
    which is also what uvicorn does in production. So this harness runs strictly more production
    code than the transport one: `create_app`, the real lifespan, `wire`, the middleware, the
    routers, and `dispose` on the way out, on every exit path including a failure.
    """
    with _substituted_drivers():
        settings = make_settings(database, **setting_overrides)
        app = create_app(settings)
        # `raise_server_exceptions=False` for the reason the transport harness records: with it
        # True, Starlette re-raises instead of letting `create_app`'s handler answer, and the
        # handler is production code.
        client = TestClient(app, client=peer, raise_server_exceptions=False)
        with client:
            yield client


def make_client(app: FastAPI, *, peer: tuple[str, int] = EDGE_PEER) -> TestClient:
    """A second client onto an ALREADY-RUNNING app, for a different peer address.

    Used to ask the same app a question as the worker network or as an untrusted peer. It is
    deliberately not entered: the lifespan has already run under `wired_client`, and running it
    twice would open a second pool that nobody closes.
    """
    return TestClient(app, client=peer, raise_server_exceptions=False)


def edge_headers(
    *, user: str, groups: str = "editor,reviewer,tenant_admin", **extra: str
) -> dict[str, str]:
    """What `edge-auth` forwards. `user` has no default here, unlike the transport harness: the
    principal must exist in `users.external_subject` for a real membership lookup to resolve it,
    so a test that forgets to say which seeded subject it is must fail rather than borrow one."""
    headers = {"Remote-User": user, "Remote-Groups": groups}
    headers.update(extra)
    return headers


def worker_headers(service: str = "worker-agent", **extra: str) -> dict[str, str]:
    headers = {"Remote-Service": service}
    headers.update(extra)
    return headers


def run(coro: Any) -> Any:
    """`asyncio.run` under the suite's own name. There is no pytest-asyncio in this venv, and the
    transport suite already reads this way."""
    return asyncio.run(coro)


def unique_slug(prefix: str = "w7") -> str:
    """A `tenants.slug` matching `^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$`, unique per call.

    Unique because this suite may run against the shared dev database: a fixed slug would make
    two concurrent runs — or a run beside a developer's — collide on the unique index and fail
    for a reason that has nothing to do with the assertion.
    """
    return f"{prefix}-{uuid.uuid4().hex[:20]}"
