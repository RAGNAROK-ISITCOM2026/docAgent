"""Seeding against the real schema, with removal that is proved rather than assumed.

WHY THIS IS NOT `tests/factories.py`
------------------------------------
`factories.py` builds Python objects. Nothing here builds an object: every function writes rows
that a PostgreSQL server has to accept, which means the schema's own CHECK constraints are part
of the test. That is deliberate and it has already paid: `documents.is_processable` is a
GENERATED column, `users.audit_pseudonym` is CHECKed at exactly 32 octets, and
`documents_readable_requires_clean_scan` forbids a readable lifecycle without a clean scan. A
factory cannot know any of that; a seed the server rejects says so immediately.

TWO WRITE MODES, AND WHY BOTH EXIST
-----------------------------------
* `seeded_tenants()` COMMITS. It has to: the app under test holds its own pool, on its own
  connections, so a row inside an open transaction is invisible to it. Committing against a
  possibly-shared dev database is why every identifier here is unique per call and why teardown
  is verified rather than trusted.
* `isolation_probe()` never commits. The RLS tests run inside one transaction that is rolled
  back, so they can `SET LOCAL ROLE` and seed two tenants without leaving a trace even if the
  assertion fails mid-way.

NO PERSONAL DATA, EVER
----------------------
`users.email` is NOT NULL in the schema, so a row must put something there. It gets a synthetic
token with no `@` and no resemblance to an address (`users_email_bounded` only constrains
length). `external_subject` is likewise a synthetic pseudonym, which is what the production
lookup joins on — `composition._TENANTS_FOR_PRINCIPAL` deliberately never joins on `email`.
Corpus rule: synthetic only, and nothing here derives from a real document or person.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

from db_harness import Database, run, unique_slug

# A 32-octet pseudonym, the length `users_pseudonym_is_hmac` demands. Not an HMAC of anything:
# there is no subject to pseudonymise, which is the point of a synthetic fixture.
_PSEUDONYM = bytes(range(32))
# 32 octets, the length `documents_sha256_length` demands. Content-free by construction.
_SHA256 = bytes(32)

# Child-first. A cascade from `tenants` would reach `users`, and `document_versions` has an
# ON DELETE RESTRICT author FK, so the order in which PostgreSQL walks the cascade decides
# whether teardown succeeds -- which is not something a test may depend on. Explicit order
# removes the question.
#
# `run_events` is ABSENT, and that is a measurement rather than an omission. Migration 0003
# calls `tenancy_rls.append_only("run_events", "event_id")`, whose trigger raises
# `restrict_violation` on DELETE for every role including the owner -- and a BEFORE DELETE row
# trigger fires on a CASCADE too. Measured 2026-12-03 against revision 0011:
#   DELETE FROM runs      -> ERROR: run_events is append-only: DELETE is refused
#   DELETE FROM documents -> same (cascades jobs -> runs -> run_events)
#   DELETE FROM tenants   -> same (cascades the whole tree)
# So a committed fixture that writes one run event can never remove itself, and neither can
# erasure. `integration/test_backstop_findings.py` carries it as W7-4; this constant
# only has to stay consistent with `COMMITTED_TABLES` below.
_TEARDOWN_ORDER: tuple[str, ...] = (
    "runs",
    "jobs",
    "document_blocks",
    "document_versions",
    "documents",
    "memberships",
    "users",
    "tenants",
)

# What the seeds actually WRITE, which is not the same as what teardown sweeps. Teardown is
# deliberately wider (it includes `document_blocks`, which nothing here inserts) because a
# too-wide DELETE of rows belonging to a synthetic tenant is free, while a too-narrow one leaves
# data behind. These two, by contrast, are what a test may make a NON-VACUOUS statement about:
# a table with no seeded row returns zero for every query, and a vacuous assertion reads exactly
# like a passing one. Exported so no test restates them.
COMMITTED_TABLES: tuple[str, ...] = (
    "tenants",
    "users",
    "memberships",
    "documents",
    "document_versions",
    "jobs",
    "runs",
)

# `isolation_probe` additionally writes `run_events`. It may, because nothing it writes is ever
# committed: ROLLBACK removes a row the append-only trigger would refuse to DELETE.
PROBE_TABLES: tuple[str, ...] = (*COMMITTED_TABLES, "run_events")


@dataclass
class Tenant:
    """One synthetic tenant and the principal that may act for it."""

    tenant_id: str
    slug: str
    subject: str
    user_id: str
    document_ids: list[str] = field(default_factory=list)
    job_ids: list[str] = field(default_factory=list)
    run_ids: list[str] = field(default_factory=list)


@dataclass
class Seeded:
    """What a test was given, plus the database it was written to."""

    database: Database
    tenants: tuple[Tenant, ...]

    @property
    def a(self) -> Tenant:
        return self.tenants[0]

    @property
    def b(self) -> Tenant:
        return self.tenants[1]


async def _connect(database: Database) -> Any:
    import asyncpg

    return await asyncpg.connect(database.dsn)


async def _insert_tenant(connection: Any, tenant: Tenant, *, role: str = "editor") -> None:
    await connection.execute(
        """
        INSERT INTO tenants (tenant_id, slug, tenant_name, data_region)
        VALUES ($1::uuid, $2, $3, 'eu-west')
        """,
        tenant.tenant_id,
        tenant.slug,
        f"integration fixture {tenant.slug}",
    )
    await connection.execute(
        """
        INSERT INTO users (user_id, tenant_id, external_subject, email, audit_pseudonym)
        VALUES ($1::uuid, $2::uuid, $3, $4, $5)
        """,
        tenant.user_id,
        tenant.tenant_id,
        tenant.subject,
        # Synthetic, deliberately not address-shaped. The column is NOT NULL; the value is inert.
        f"synthetic-{tenant.slug}",
        _PSEUDONYM,
    )
    await connection.execute(
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES ($1::uuid, $2::uuid, $3)",
        tenant.tenant_id,
        tenant.user_id,
        role,
    )


async def _insert_document(connection: Any, tenant: Tenant, *, corpus_id: str) -> str:
    document_id = f"doc-{uuid.uuid4().hex}"
    await connection.execute(
        """
        INSERT INTO documents (document_id, tenant_id, owner_user_id, corpus_id, mime_type,
                               byte_size, content_sha256, storage_bucket, storage_key)
        VALUES ($1, $2::uuid, $3::uuid, $4, 'application/pdf', 1024, $5, 'docagent-it', $6)
        """,
        document_id,
        tenant.tenant_id,
        tenant.user_id,
        corpus_id,
        _SHA256,
        f"{tenant.tenant_id}/{document_id}",
    )
    await connection.execute(
        """
        INSERT INTO document_versions (tenant_id, document_id, version_no, version_id,
                                       content_sha256, byte_size, created_by_user_id)
        VALUES ($1::uuid, $2, 1, $3, $4, 1024, $5::uuid)
        """,
        tenant.tenant_id,
        document_id,
        f"v-{uuid.uuid4().hex}",
        _SHA256,
        tenant.user_id,
    )
    tenant.document_ids.append(document_id)
    return document_id


async def _insert_job_run_event(
    connection: Any, tenant: Tenant, *, document_id: str, with_event: bool
) -> str:
    """A `jobs -> runs` chain, which is what `PostgresRunAccess` joins over, optionally plus an
    event.

    `with_event` is False for the committed fixture and True for the rolled-back probe, for the
    reason recorded on `_TEARDOWN_ORDER`: one `run_events` row makes the whole chain undeletable,
    so a committed fixture that wrote one would permanently pollute the database it ran against.
    """
    job_id = f"job-{uuid.uuid4().hex}"
    run_id = f"run-{uuid.uuid4().hex}"
    await connection.execute(
        """
        INSERT INTO jobs (job_id, tenant_id, job_type, document_id, idempotency_key,
                          correlation_id, created_by_user_id)
        VALUES ($1, $2::uuid, 'agent', $3, $4, $5, $6::uuid)
        """,
        job_id,
        tenant.tenant_id,
        document_id,
        # `jobs_idempotency_bounded`: 8..200 characters.
        f"idem-{uuid.uuid4().hex}",
        # `jobs_correlation_id_is_correlation_id`: ^[A-Za-z0-9._-]{8,128}$
        f"corr-{uuid.uuid4().hex}",
        tenant.user_id,
    )
    await connection.execute(
        """
        INSERT INTO runs (tenant_id, run_id, job_id, attempt, state, worker_kind)
        VALUES ($1::uuid, $2, $3, 1, 'running', 'worker_agent')
        """,
        tenant.tenant_id,
        run_id,
        job_id,
    )
    if with_event:
        await connection.execute(
            """
            INSERT INTO run_events (tenant_id, run_id, seq, event_type, detail_code, progress_pct)
            VALUES ($1::uuid, $2, 0, 'accepted', 'run.accepted', 0)
            """,
            tenant.tenant_id,
            run_id,
        )
    tenant.job_ids.append(job_id)
    tenant.run_ids.append(run_id)
    return run_id


def new_tenant(prefix: str) -> Tenant:
    slug = unique_slug(prefix)
    return Tenant(
        tenant_id=str(uuid.uuid4()),
        slug=slug,
        # `core.identity` refuses a principal containing "@", so this is a pseudonym by contract.
        subject=f"subject-{slug}",
        user_id=str(uuid.uuid4()),
    )


async def _teardown(connection: Any, tenants: tuple[Tenant, ...]) -> None:
    """Remove every seeded row and PROVE it, table by table.

    CLAUDE.md section 3: never report erased without proof. The same rule applied to a fixture is
    not pedantry — a leftover `tenants` row makes the next run's unique-slug assumption the only
    thing standing between this suite and cross-test contamination, and a leftover `documents`
    row is a row another tenant's isolation test would then have to explain.
    """
    ids = [tenant.tenant_id for tenant in tenants]
    for table in _TEARDOWN_ORDER:
        await connection.execute(f"DELETE FROM {table} WHERE tenant_id = ANY($1::uuid[])", ids)
    remaining = {}
    for table in _TEARDOWN_ORDER:
        count = await connection.fetchval(
            f"SELECT count(*) FROM {table} WHERE tenant_id = ANY($1::uuid[])", ids
        )
        if count:
            remaining[table] = count
    if remaining:
        raise AssertionError(
            f"integration seed did not fully remove itself: {remaining}. Rows for a synthetic "
            "tenant are still in the database; remove them before trusting another run."
        )


async def map_corpus(
    connection: Any, tenant: Tenant, *, corpus_id: str, document_type: str
) -> None:
    """Seed a corpus mapping directly; the dedicated route test covers production configuration."""
    await connection.execute(
        """
        INSERT INTO corpus_document_types
                    (tenant_id, corpus_id, document_type, configured_by_user_id, active)
             VALUES ($1::uuid, $2, $3, $4::uuid, true)
        ON CONFLICT (tenant_id, corpus_id)
          DO UPDATE SET document_type = EXCLUDED.document_type, active = true
        """,
        tenant.tenant_id,
        corpus_id,
        document_type,
        tenant.user_id,
    )


@contextmanager
def temporary_role(seeded: Seeded, tenant: Tenant, role: str) -> Iterator[None]:
    """Grant a synthetic membership role for one route test, then prove it was removed."""

    async def insert() -> None:
        connection = await _connect(seeded.database)
        try:
            await connection.execute(
                """
                INSERT INTO memberships (tenant_id, user_id, role)
                VALUES ($1::uuid, $2::uuid, $3)
                """,
                tenant.tenant_id,
                tenant.user_id,
                role,
            )
        finally:
            await connection.close()

    async def remove() -> None:
        connection = await _connect(seeded.database)
        try:
            result = await connection.execute(
                """
                DELETE FROM memberships
                 WHERE tenant_id = $1::uuid
                   AND user_id = $2::uuid
                   AND role = $3
                """,
                tenant.tenant_id,
                tenant.user_id,
                role,
            )
            if result != "DELETE 1":
                raise AssertionError(f"temporary membership cleanup failed: {result}")
        finally:
            await connection.close()

    run(insert())
    try:
        yield
    finally:
        run(remove())


@contextmanager
def temporary_corpus_mapping_cleanup(
    seeded: Seeded, tenant: Tenant, corpus_id: str
) -> Iterator[None]:
    """Keep the route-created mapping scoped to this test and prove cleanup."""

    async def clear() -> None:
        connection = await _connect(seeded.database)
        try:
            await connection.execute(
                """
                DELETE FROM corpus_document_types
                 WHERE tenant_id = $1::uuid
                   AND corpus_id = $2
                """,
                tenant.tenant_id,
                corpus_id,
            )
            remaining = await connection.fetchval(
                """
                SELECT count(*)
                  FROM corpus_document_types
                 WHERE tenant_id = $1::uuid
                   AND corpus_id = $2
                """,
                tenant.tenant_id,
                corpus_id,
            )
            if remaining:
                raise AssertionError("temporary corpus mapping survived cleanup")
        finally:
            await connection.close()

    run(clear())
    try:
        yield
    finally:
        run(clear())


@contextmanager
def mapped_corpus(seeded: Seeded, *, corpus_id: str, document_type: str) -> Iterator[None]:
    """`corpus_document_types` for tenant A, committed, and removed again afterwards.

    Separate from `seeded_tenants` on purpose: `test_an_unconfigured_corpus_blocks_the_upload`
    needs a tenant WITHOUT a mapping, and a fixture that always mapped one would make that test
    impossible to write — which is how a fail-closed path stops being tested.
    """

    async def build() -> None:
        connection = await _connect(seeded.database)
        try:
            async with connection.transaction():
                await map_corpus(
                    connection, seeded.a, corpus_id=corpus_id, document_type=document_type
                )
        finally:
            await connection.close()

    async def remove() -> None:
        connection = await _connect(seeded.database)
        try:
            await connection.execute(
                "DELETE FROM corpus_document_types WHERE tenant_id = $1::uuid",
                seeded.a.tenant_id,
            )
            left = await connection.fetchval(
                "SELECT count(*) FROM corpus_document_types WHERE tenant_id = $1::uuid",
                seeded.a.tenant_id,
            )
            assert not left, f"{left} corpus mapping(s) survived teardown"
        finally:
            await connection.close()

    run(build())
    try:
        yield
    finally:
        run(remove())


@contextmanager
def seeded_tenants(database: Database, count: int = 2) -> Iterator[Seeded]:
    """`count` synthetic tenants, COMMITTED, each with a document, a job, a run and an event.

    Committed because the app under test reads through its own pool on its own connections. The
    teardown runs in a `finally` and verifies itself, so a failing assertion still leaves the
    database as it was found.
    """
    tenants = tuple(new_tenant(f"w7{chr(ord('a') + index)}") for index in range(count))

    async def build() -> None:
        connection = await _connect(database)
        try:
            async with connection.transaction():
                for tenant in tenants:
                    await _insert_tenant(connection, tenant)
                    document_id = await _insert_document(
                        connection, tenant, corpus_id="corpus-main"
                    )
                    await _insert_job_run_event(
                        connection, tenant, document_id=document_id, with_event=False
                    )
        finally:
            await connection.close()

    async def remove() -> None:
        connection = await _connect(database)
        try:
            async with connection.transaction():
                await _teardown(connection, tenants)
        finally:
            await connection.close()

    run(build())
    try:
        yield Seeded(database=database, tenants=tenants)
    finally:
        run(remove())


@asynccontextmanager
async def isolation_probe(
    database: Database, count: int = 2
) -> AsyncIterator[tuple[Any, tuple[Tenant, ...]]]:
    """One connection, one transaction, ALWAYS rolled back, with `count` tenants seeded in it.

    This is the shape every RLS assertion needs and the reason they are cheap to write: the seed
    is done as the connecting role (which owns the tables), then the test switches role with
    `SET LOCAL ROLE` and the policies apply to the switched role. Nothing is ever committed, so
    the shared dev database cannot be polluted by an isolation test — not even a failing one.
    """
    tenants = tuple(new_tenant(f"w7{chr(ord('a') + index)}") for index in range(count))
    connection = await _connect(database)
    transaction = connection.transaction()
    await transaction.start()
    try:
        for tenant in tenants:
            await _insert_tenant(connection, tenant)
            document_id = await _insert_document(connection, tenant, corpus_id="corpus-main")
            await _insert_job_run_event(
                connection, tenant, document_id=document_id, with_event=True
            )
        yield connection, tenants
    finally:
        await transaction.rollback()
        await connection.close()
