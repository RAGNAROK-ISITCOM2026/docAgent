"""Harness for the transport suite: a real ASGI app, exercised over real HTTP.

Every other suite in this package calls a domain function with a hand-built `RequestContext`.
That is deliberate and it is why the rules are testable — but it means `create_app`, the
middleware, the exception handlers, the routers and the dependency wiring have never executed.
A route that 500s with `missing_adapter` passes every one of those tests.

This conftest builds the app the way `main.py` does, then attaches the in-memory adapters by
hand instead of running the lifespan. The lifespan calls `composition.wire`, which opens a
PostgreSQL pool; the point here is the transport seam, not the driver, so the pool is the one
thing replaced. Everything above it — middleware order, identity trust, dependency resolution,
response models, exception handlers — is the production code path.

Peer addresses matter in this file and are not arbitrary:
  10.0.0.0/24  the edge network      -> `API_TRUSTED_PROXY_CIDRS`
  10.9.0.0/24  the worker network    -> `API_INTERNAL_PEER_CIDRS`
  203.0.113.x  neither (TEST-NET-3)  -> every identity header is refused
`Settings.__post_init__` refuses to start when those first two overlap, which is what keeps a
request that arrived through the edge from satisfying the internal peer check.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.composition import (
    default_run_access,
)
from app.core.secrets import SecretRef
from app.core.settings import Settings
from app.factory import create_app

# --- the three networks ----------------------------------------------------------------------
EDGE_CIDR = "10.0.0.0/24"
WORKER_CIDR = "10.9.0.0/24"
EDGE_PEER = ("10.0.0.7", 51000)
WORKER_PEER = ("10.9.0.4", 51000)
# TEST-NET-3 (RFC 5737): guaranteed never routable, so a leak would be obvious.
OUTSIDE_PEER = ("203.0.113.9", 51000)

TENANT_A = "tenant-a"
TENANT_B = "tenant-b"
OCR_SERVICE = "worker-ocr"
AGENT_SERVICE = "worker-agent"


class FakePublisher:
    """`core.broker.Publisher`. Records, never sends — and asserts nothing about the payload.

    The payload guard is `broker.guard_payload`'s job and `test_broker_contract.py` already
    pins it. Re-checking here would make this fixture a second, weaker copy of that rule.
    """

    def __init__(self) -> None:
        self.published: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self.topology_ready = False

    async def ensure_topology(self) -> None:
        self.topology_ready = True

    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        self.published.append((exchange, routing_key, dict(payload), dict(headers)))


class FakeUsageCounter:
    """`policy.usage.UsageCounterPort`. Counts in a dict with the window as part of the key."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def increment(self, *, key: str, amount: int, window_seconds: int) -> int:
        self.values[key] = self.values.get(key, 0) + amount
        return self.values[key]

    async def release(self, *, key: str, amount: int) -> None:
        self.values[key] = max(0, self.values.get(key, 0) - amount)

    async def current(self, *, key: str) -> int:
        return self.values.get(key, 0)


class FakeMemberships:
    """`core.identity.TenantMembershipPort`. The server-side answer to "which tenant?"."""

    def __init__(self, rows: Mapping[str, Sequence[str]] | None = None) -> None:
        self.rows: dict[str, tuple[str, ...]] = {
            principal: tuple(tenants) for principal, tenants in (rows or {}).items()
        }

    async def tenants_for(self, principal: str) -> Sequence[str]:
        return self.rows.get(principal, ())


def make_settings(**overrides: Any) -> Settings:
    """A `Settings` the suite controls, built directly rather than from the environment.

    `load_settings` reads `os.environ`, which would make the suite depend on the shell that
    launched it. Everything secret stays a `SecretRef` — a NAME, never a value.
    """
    base: dict[str, Any] = {
        "env": "test",
        "trusted_proxy_cidrs": (EDGE_CIDR,),
        "db_dsn": SecretRef("API_DB_DSN_TEST"),
        "redis_url": SecretRef("API_REDIS_URL_TEST"),
        "rabbitmq_url": SecretRef("API_RABBITMQ_URL_TEST"),
        "internal_peer_cidrs": (WORKER_CIDR,),
        "internal_ocr_service_ids": (OCR_SERVICE,),
        "internal_agent_service_ids": (AGENT_SERVICE,),
    }
    base.update(overrides)
    return Settings(**base)


class FakeCorpusDocumentTypes:
    """Stands in for `privacy.corpus_types.CorpusDocumentTypeRepository`, which needs a pool.

    It is the only adapter this harness re-implements rather than reuses, and only because the
    real one is pure SQL. The four methods are the port the routes call; the shape rules
    (`_assert_corpus_id`, `_assert_document_type`) stay in the real adapter, so this double
    deliberately does NOT restate them -- a test that needs them tests the adapter directly.
    """

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[str, bool]] = {}

    async def document_type_for(self, *, tenant_id: str, corpus_id: str) -> str | None:
        found = self.rows.get((tenant_id, corpus_id))
        return found[0] if found is not None and found[1] else None

    async def configure(
        self,
        *,
        tenant_id: str,
        corpus_id: str,
        document_type: str,
        actor_external_subject: str | None,
    ) -> Any:
        from app.privacy.corpus_types import CorpusMapping

        self.rows[(tenant_id, corpus_id)] = (document_type, True)
        return CorpusMapping(
            tenant_id=tenant_id, corpus_id=corpus_id, document_type=document_type, active=True
        )

    async def deactivate(
        self, *, tenant_id: str, corpus_id: str, actor_external_subject: str | None
    ) -> None:
        from app.errors import NotFound

        held = self.rows.get((tenant_id, corpus_id))
        if held is None:
            raise NotFound("corpus is not configured for this tenant", corpus_id=corpus_id)
        self.rows[(tenant_id, corpus_id)] = (held[0], False)

    async def list_for_tenant(self, *, tenant_id: str, limit: int = 200) -> tuple[Any, ...]:
        from app.privacy.corpus_types import CorpusMapping

        return tuple(
            CorpusMapping(
                tenant_id=tenant_id, corpus_id=corpus_id, document_type=kind, active=active
            )
            for (held, corpus_id), (kind, active) in self.rows.items()
            if held == tenant_id
        )[:limit]


class FakeQuarantineWriter:
    """Records the deposit instead of PUTting it, and refuses the same things the adapter does.

    Not a no-op: `wire()` builds the real `S3QuarantineWriter` only when the S3 variables are
    set, so without this the upload route refuses every call with `storage_unavailable` and the
    transport suite would stop exercising the accept path while still passing -- its one
    assertion is `!= 500`. The tenant prefix is asserted here because that is the invariant the
    route depends on and it costs one line to keep honest.
    """

    def __init__(self) -> None:
        self.written: list[tuple[str, int, str, str]] = []

    async def store_original(
        self,
        object_ref: str,
        data: bytes,
        *,
        tenant_id: str,
        media_type: str,
        sensitivity: str,
    ) -> str:
        assert object_ref.split("/")[0] == tenant_id, "the deposit key must be tenant-prefixed"
        self.written.append((object_ref, len(data), media_type, sensitivity))
        return f"sha256:{hashlib.sha256(data).hexdigest()}"


class FakePool:
    """Enough asyncpg surface for `wire()` to build. No query from a route reaches it.

    The pool-backed adapters `wire()` creates -- `tenant_memberships`, `corpus_document_types`
    and `run_access_provider` -- are replaced immediately afterwards, so this only has to survive
    construction and the readiness probe. `fetch` is here as a backstop: if a new pool-backed
    adapter is registered and nobody substitutes it, an empty result denies rather than raising
    an AttributeError that surfaces as a 500 with no clue in it.
    """

    async def fetchval(self, *args: Any, **kwargs: Any) -> int:
        return 1

    async def fetch(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def close(self) -> None:
        return None

    def acquire(self) -> Any:
        raise AssertionError(
            "a route reached the database: the adapter that uses the pool was not replaced"
        )


def attach_adapters(app: FastAPI, settings: Settings) -> None:
    """Run the REAL `composition.wire()`, with only the four drivers substituted.

    Deliberately not a hand-written list of adapters. A hand-written list goes stale the moment
    somebody registers a new one, and "the harness forgot to wire it" is indistinguishable from
    "production forgot to wire it" -- which is the exact defect this suite exists to detect. By
    calling `wire()` itself, a route whose adapter nobody registered still fails here, and a
    route whose adapter was registered works without anyone updating this file.

    Substituted, and nothing else:
      `open_pool`          -> `FakePool`       (asyncpg, needs a server)
      `AmqpPublisher`      -> `FakePublisher`  (aio-pika, needs a broker)
      `AmqpQueueDepth`     -> a probe reading 0
      `RedisFanout`        -> None             (best-effort transport; absent is a valid state)
      `RedisUsageCounter`  -> `FakeUsageCounter`
    Then the two pool-backed repositories are replaced, because a fake pool cannot serve SQL.
    """
    from app import composition

    originals = {
        name: getattr(composition, name)
        for name in (
            "open_pool",
            "AmqpPublisher",
            "AmqpQueueDepth",
            "RedisFanout",
            "RedisUsageCounter",
        )
    }

    async def fake_open_pool(_settings: Settings) -> Any:
        return FakePool()

    class FakeQueueDepth:
        async def __call__(self) -> int:
            return 0

        async def close(self) -> None:
            return None

    class FakeFanout:
        async def publish(self, *args: Any, **kwargs: Any) -> None:
            return None

        async def close(self) -> None:
            return None

    composition.open_pool = fake_open_pool
    composition.AmqpPublisher = lambda *a, **k: FakePublisher()
    composition.AmqpQueueDepth = lambda *a, **k: FakeQueueDepth()
    composition.RedisFanout = lambda *a, **k: FakeFanout()
    composition.RedisUsageCounter = lambda *a, **k: FakeUsageCounter()
    try:
        asyncio.run(composition.wire(app, settings))
    finally:
        for name, value in originals.items():
            setattr(composition, name, value)

    # The adapters that genuinely need SQL. Everything else above is the production object.
    app.state.tenant_memberships = FakeMemberships(
        {"user-1": (TENANT_A,), "user-b": (TENANT_B,), "user-multi": (TENANT_A, TENANT_B)}
    )
    app.state.corpus_document_types = FakeCorpusDocumentTypes()
    from app.privacy.legal_basis import InMemoryLegalBasisRegistry

    app.state.legal_basis_registry = InMemoryLegalBasisRegistry()
    # Substituted for the same reason as the pool: the real writer needs a gateway.
    app.state.quarantine_writer = FakeQuarantineWriter()
    # `wire()` registers `PostgresRunAccess`, which runs the `runs -> jobs -> documents` join.
    # Substituted with the in-memory provider from the same module rather than a bespoke fake, so
    # an unseeded run still answers 404 and a seeded one is readable -- which is what the
    # realtime tests override on top of.
    app.state.run_access_provider = default_run_access(app.state.run_repository)


def build_app(**setting_overrides: Any) -> FastAPI:
    # `wire()` calls `SecretRef.resolve()`, which refuses an unset variable. These are the NAMES
    # the test settings reference and the values are inert placeholders, never a real credential.
    for name in ("API_DB_DSN_TEST", "API_REDIS_URL_TEST", "API_RABBITMQ_URL_TEST"):
        os.environ.setdefault(name, "unused-by-the-fakes")
    settings = make_settings(**setting_overrides)
    app = create_app(settings)
    attach_adapters(app, settings)
    return app


def make_client(app: FastAPI, *, peer: tuple[str, int] = EDGE_PEER) -> TestClient:
    """A client whose peer address is the thing under test.

    `raise_server_exceptions=False` is required, not convenient: with it True, Starlette
    re-raises an unhandled exception instead of letting `create_app`'s `Exception` handler
    answer, and the handler is one of the three things this suite exists to exercise.

    The client is never entered as a context manager anywhere in this suite. `__enter__` runs
    the ASGI lifespan, and this app's lifespan is `composition.wire`, which opens a PostgreSQL
    pool. `attach_adapters` stands in for exactly that one step and nothing above it.
    """
    return TestClient(app, client=peer, raise_server_exceptions=False)


def edge_headers(
    *, user: str = "user-1", groups: str = "editor,reviewer,tenant_admin", **extra: str
) -> dict[str, str]:
    """What `edge-auth` forwards. Exactly `FORWARDED_HEADERS`, nothing more."""
    headers = {"Remote-User": user, "Remote-Groups": groups}
    headers.update(extra)
    return headers


def worker_headers(service: str = AGENT_SERVICE, **extra: str) -> dict[str, str]:
    headers = {"Remote-Service": service}
    headers.update(extra)
    return headers


def run(coro: Any) -> Any:
    """`asyncio.run` under the suite's own name, so seeding helpers read like the tests do."""
    return asyncio.run(coro)


def seed_approved_run(
    app: FastAPI, run_id: str = "run-1", *, tenant_id: str = TENANT_A, decision: str = "approve"
) -> None:
    """A run one readable document backs, with a recorded review, for `POST /exports`.

    The export gate refuses an unknown run (404), a run with no readable document (403) and an
    unapproved one (409), so a test of what happens AFTER the gate has to clear all three.
    """
    from factories import make_record

    from app.core.context import DEFAULT_CORPUS
    from app.core.identity import INITIAL_ACL_VERSION
    from app.jobs.schemas import Run, RunState
    from app.realtime.authorization import RunAccess

    repository = app.state.run_repository
    repository.add(tenant_id, Run(run_id=run_id, state=RunState.COMPLETED, review_required=True))
    repository._reviews[(tenant_id, run_id)] = decision
    repository._reviewers[(tenant_id, run_id)] = "user-reviewer"

    async def provide(context: Any, wanted: str) -> RunAccess | None:
        held = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": wanted})
        if held is None:
            return None
        return RunAccess(
            run_id=wanted,
            tenant_id=str(context.tenant_id),
            documents=(
                make_record(
                    resource_id=f"doc-of-{wanted}"[:64],
                    corpus_id=DEFAULT_CORPUS,
                    acl_version=INITIAL_ACL_VERSION,
                ),
            ),
            review_required=True,
            terminal=True,
        )

    app.state.run_access_provider = provide
