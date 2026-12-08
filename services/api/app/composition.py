"""Composition root: the one place that constructs adapters and attaches them to `app.state`.

Until this module existed `create_app()` wired nothing, so `core.deps.get_adapter` raised
`missing_adapter` on every business route and `RequestContextMiddleware` refused every
authenticated request with `no_membership_source`. The routers, the policy layer and the ports
were all finished; what was missing was the seam that joins them.

Three rules shape what follows.

**Tenancy comes from PostgreSQL, always.** `PostgresTenantMemberships` is the only adapter here
that may decide which tenant a principal belongs to, because that decision is the tenant boundary
itself. There is no in-memory stand-in: if the database cannot answer, `resolve_identity` turns the
failure into a refusal (`membership_unavailable`) and the request stops.

**Every adapter declares whether it is real.** `_Wiring.register` records each adapter with a
`provisional=` flag and `wire()` refuses to start a production environment while *any* flag is
still set, naming the offenders. The guard used to be a blanket refusal at the top of `wire()`,
which meant making an adapter real changed nothing; now making one real removes it from the
refusal and the refusal still fires for the rest.

| adapter | state |
| --- | --- |
| `tenant_memberships` | **real** — `memberships` x `users` |
| `publisher` | **real** — aio-pika, declares durable topology at startup, confirmed persistent publishes |
| `queue_depth_probe` | **real** — passive queue declare, read per request |
| `fanout` | **real** — Redis pub/sub, best effort by contract |
| `usage_counter` | **real** — Redis, atomic `INCRBY` + `EXPIRE NX`, window in the key |
| `scanner` | **real** — clamd, or `None`, which quarantines every upload |
| `dns_resolver` | **real** — `socket.getaddrinfo`, all answers |
| `document_repository`, `job_repository`, `event_journal`, `idempotency_store` | **real** under `sql_repositories` — see below |
| `run_ledger` | **real** under `sql_repositories` — `run_claims`, one-statement check-and-take |
| `run_documents` | **real** under `sql_repositories` — registered only there; absent is safe, partial is not |
| `acl_version_registry` store | **real** under `sql_repositories` — `acl_versions` |
| `run_repository`, `report_repository`, `run_command_repository` | provisional — `runs` has no review column; no table |
| `rights_repository` | **real under `sql_repositories`** — persists received requests and pending steps; work remains blocked pending identity verification |
| `legal_basis_registry` | **real** — PostgreSQL `legal_basis_per_document_type` |
| `run_access_provider` | **real** — `runs -> jobs -> documents` x `document_acl` |
| `corpus_document_types` | **real** — `corpus_document_types`, every query tenant-bound |
| `model_registry` | provisional — catalogue is a file |
| `provider_repository`, `artifact_store`, `assistant_repository` | **real** under `sql_repositories` — `provider_activations` (0020), `export_artifacts` (0022), `assistant_messages` (0024) |

**`settings.sql_repositories` is what selects the SQL repositories, and the default is `False`.**
The domain and transport suites run without a server, so a default that reached for a database
would turn a missing DSN into a startup crash in every one of them. Production cannot inherit the
default: with the flag off the stand-ins register `provisional=True` and `refuse_if_provisional`
refuses to boot, naming each. Forgetting the flag is a refusal to start, never a silent run on
dicts.

**Two controls on every statement, in this order.** `tenant_id` is bound *in the statement* --
that is the primary control, written out even where it looks redundant, because it holds
regardless of role, session state or policy definition. The RLS GUC is set per transaction as a
backstop. The second is not decoration and not optional:

    -- as docagent_api (not a superuser), FORCEd policies, no GUC set
    SELECT count(*) FROM documents;   -->  0
    SELECT set_config('docagent.tenant_id', '<tenant A>', true);
    SELECT count(*) FROM documents;   -->  1
    SELECT set_config('docagent.tenant_id', '<tenant B>', true);
    SELECT count(*) FROM documents;   -->  0

So a repository that never armed the GUC would read **nothing** in production while passing every
local check, because the development role is a superuser and bypasses RLS entirely. That is the
fail-closed direction, and also a completely non-functional API. Arming it here is one half of a
paired change: the other half is connecting as a role that RLS applies to, which is a deployment
concern. Until that lands the backstop is still disarmed — by the role, no longer by the API.

**What execution found that reading had not.** These are the defects a fake repository cannot
show, each measured against the server:

* `documents.av_scanned_at` -- a parameter inside `CASE WHEN ... THEN $n ELSE NULL END` has no
  inferable type and PostgreSQL resolves it to `text`: "column av_scanned_at is of type timestamp
  with time zone but expression is of type text". Every insert refused. Fixed with an explicit
  `::timestamptz`.
* `agui_event_journal.sequence` is `GENERATED ALWAYS AS IDENTITY`, so supplying a value -- even a
  correctly computed per-run `max(sequence) + 1` -- fails outright. The column is now omitted and
  the sequence is monotonic per *table*, which is all the resume contract needs.
* **`JobKind` and `JobState` are not the vocabulary `jobs` accepts.** `JobState.HELD` has no value
  in `jobs_state_known` at all, and it is the state that exists so a withheld job is *auditable*
  rather than absent; `JobKind.PRIVACY` has none either, because the table splits that work into
  `rights_request` and `retention_purge` and the record does not say which. `dead_lettered` and
  `dead_letter` are the same fact under two spellings and are translated. The first two are
  refused by name at the boundary: approximating `HELD` as `queued` would assert the broker had
  seen a command it has not. Both need a decision between the enum and the CHECK, which is not
  this module's to take alone.
* `record_ocr` cannot mark a version `ready`: `document_versions_ready_needs_ir` requires
  `ir_storage_key` AND `ir_sha256`, and the port is handed the IR's reference but never its hash.
  The reference is recorded and the status is left alone; reads drive off `documents
  .lifecycle_state`, which is updated. Writing a zero hash would turn a missing input into a false
  claim of integrity.

**What `insert` will not invent.** `documents.legal_basis` and `purpose` come from the tenant or
they stay NULL, and `is_processable` is generated as clean-scan AND basis AND purpose AND not
erased -- so a document with no recorded basis is unreadable. That is CLAUDE.md section 4 enforced
by the schema rather than by a check someone has to remember, not a gap to paper over.
`original_filename` is written NULL explicitly, and `owner_user_id` is resolved from the principal
inside the statement, so an upload by a principal with no user row is refused rather than stored
ownerless.

`acl_version_registry` deserves its own warning even now that it is real: `policy/acl.py` step 4
compares `record.acl_version` against `context.acl_version` by equality, so a wrong value here is
not a partial outage but a **silent deny-all** — every read answers `acl_version_stale` and no log
line says the counter is why. Verified against the server rather than assumed: a bump to 7 returns
7, a later bump to 3 still returns 7 (the `GREATEST` is in the statement, so concurrent bumps
cannot move it backwards), and a document whose `document_acl.acl_version` is `'7'` reads back
under a context stamped 7. A document with **no** grant row gets `_NO_ACL_VERSION`, which is
deliberately non-numeric: `INITIAL_ACL_VERSION` is `"0"`, so any numeric sentinel would start
matching a fresh context by coincidence and widen access instead of denying it.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import socket
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, cast

from docagent_shared import AuthorizationError, Role, Sensitivity, TenantIsolationError
from docagent_shared.objectstore import S3Config, missing_storage_env
from pydantic import BaseModel

from .core.identity import TrustedProxies
from .core.logging import StructuredLogger
from .core.qdrant_points import build_qdrant_points
from .core.settings import Settings
from .documents.antivirus import ClamdScanner
from .documents.objectstore import S3QuarantineWriter
from .documents.schemas import Document, DocumentState
from .documents.service import DocumentRow, NewDocument
from .documents.versions import HASH_PREFIX as _HASH_PREFIX
from .documents.versions import VersionRecord
from .errors import Conflict, InternalError, NotFound, ValidationFailed
from .jobs.idempotency import IdempotencyRecord
from .jobs.routing import ASSISTANT_ROUTE, JobKind, JobState, declared_routes
from .jobs.schemas import Analysis, Finding, Job, Report, ReportVersion, Run, RunState
from .jobs.service import JobRecord
from .llm.modes import Activation
from .llm.registry import ModelEntry, ModelRegistry
from .policy.acl import AclRecord, ResourceState, with_privacy_flags
from .policy.acl_versions import AclVersionRegistry
from .policy.usage import UsageUnavailable
from .privacy.corpus_types import CorpusDocumentTypeRepository, CorpusMapping
from .privacy.erasure_stores import build_erasers, not_provisioned_stores, unwired_stores
from .privacy.key_provisioning import select_key_custody
from .privacy.legal_basis import PostgresLegalBasisRegistry
from .privacy.purge_stores import build_purgers, unpurged_stores
from .privacy.rights_repository import PostgresRightsRepository
from .privacy.schemas import RightsRequestState
from .privacy.service import RightsRepositoryUnavailable, restriction_for_object
from .realtime.authorization import RunAccess
from .realtime.fanout import RedisFanoutSubscriber
from .realtime.service import MAX_RESUME_EVENTS
from .realtime.subscriptions import ConnectionLimits, RealtimeHub

_log = StructuredLogger()

# asyncpg is the API unit's only database driver. It is imported inside `open_pool` so the domain
# suite keeps running in an environment that has no driver installed.
DEFAULT_POOL_TIMEOUT_SECONDS: Final = 5.0
# Publishing is bounded: three attempts over a few hundred milliseconds, then the job row is
# flagged and the request fails. An unbounded retry would hold a web worker on an 8 GB host.
PUBLISH_ATTEMPTS: Final = 3
PUBLISH_BACKOFF_SECONDS: Final = 0.2
PUBLISH_TIMEOUT_SECONDS: Final = 5.0
# Resolves `Remote-User` against `users.external_subject`, never against `email`: the forwarded
# principal is pseudonymous by contract (`core.identity` refuses one containing "@"), and joining
# on an email would make personal data the join key of every authenticated request.
_TENANTS_FOR_PRINCIPAL: Final = """
    SELECT DISTINCT m.tenant_id::text
      FROM memberships m
      JOIN users u ON u.user_id = m.user_id
     WHERE u.external_subject = $1
       AND u.erased_at IS NULL
       AND u.status = 'active'
       AND m.revoked_at IS NULL
       AND (m.expires_at IS NULL OR m.expires_at > now())
     ORDER BY 1
"""

# How long a granted claim is honoured before another delivery may take it. Longer than a run
# should take and shorter than a human waits: a crashed worker must not strand a run for hours,
# and a slow one must not have its run stolen mid-flight.
LEASE_SECONDS: Final = 900

_TERMINAL_RUN_STATES: Final = frozenset({RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED})

# Sort order for a findings page: critical first. By value rather than by the enum, so the real
# SQL adapter can use the same mapping in an `ORDER BY CASE`.
_SEVERITY_RANK: Final[dict[str, int]] = {
    "info": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}


class PostgresTenantMemberships:
    """`TenantMembershipPort` over `memberships` x `users`.

    Returns every tenant recorded for the principal and nothing else. An unknown principal yields
    an empty sequence, which `resolve_identity` treats as "no tenancy" and refuses — the absence
    of a row is never read as permission.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def tenants_for(self, principal: str) -> Sequence[str]:
        rows = await self._pool.fetch(_TENANTS_FOR_PRINCIPAL, principal)
        return [row[0] for row in rows]


_CURRENT_ACL_VERSION: Final = """
    SELECT version::text FROM acl_versions WHERE tenant_id = $1::uuid
"""

# Monotonic by construction: the GREATEST() is in the statement, so two concurrent bumps cannot
# move the counter backwards whichever order the database serialises them in.
_BUMP_ACL_VERSION: Final = """
    INSERT INTO acl_versions (tenant_id, version)
         VALUES ($1::uuid, $2::bigint)
    ON CONFLICT (tenant_id)
      DO UPDATE SET version = GREATEST(acl_versions.version, EXCLUDED.version),
                    bumped_at = now()
      RETURNING version::text
"""


class PostgresAclVersions:
    """`AclVersionStore` over `acl_versions`. Replaces the in-memory counter, which reset on
    every restart — and a reset silently widened every read, because `policy.acl.evaluate`
    compares the record's snapshot against this value and a record stamped `7` would start
    matching a fresh `0` only by coincidence.

    It is also what makes `PostgresRunAccess` able to grant anything at all: the grants in
    `document_acl` carry a real `acl_version`, so a context stamped with the in-memory `0` denied
    every one of them as stale.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def current(self, tenant_id: str) -> str | None:
        # asyncpg is untyped; the column is text, so the row value is a str or NULL.
        return cast("str | None", await self._pool.fetchval(_CURRENT_ACL_VERSION, tenant_id))

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        value = await self._pool.fetchval(_BUMP_ACL_VERSION, tenant_id, _as_int(candidate))
        return str(value)


# `runs -> jobs -> documents`, with the grant alongside. Every join after `runs` is a LEFT JOIN
# on purpose: a document with no `document_acl` row must come back WITH NO GRANTS so the
# predicate denies it, and must never be dropped from the result. Dropping it would shrink the
# set `_decide` iterates over, and `_decide` denies only on the documents it is given — so a
# missing grant row would make the run look MORE readable, not less.
_RUN_ACCESS: Final = """
    SELECT r.state                                   AS run_state,
           j.document_id                             AS document_id,
           d.corpus_id                               AS corpus_id,
           d.sensitivity                             AS sensitivity,
           d.quarantine_state                        AS quarantine_state,
           d.is_processable                          AS is_processable,
           (d.erased_at IS NOT NULL)                 AS erased,
           a.acl_version                             AS acl_version,
           a.principals                              AS principals,
           a.roles_allowed                           AS roles_allowed,
           a.rag_enabled                             AS rag_enabled
      FROM runs r
      JOIN jobs j
        ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
      LEFT JOIN documents d
        ON d.tenant_id = j.tenant_id AND d.document_id = j.document_id
      LEFT JOIN document_acl a
        ON a.tenant_id = d.tenant_id AND a.document_id = d.document_id
     WHERE r.tenant_id = $1::uuid
       AND r.run_id = $2
"""

# The post-0015 vocabulary. This was {"running"} from the pre-0015 one, which made `accepted`,
# `planning` and `awaiting_review` terminal: every review of a run awaiting review answered 409.
# A state added later is still treated as terminal and refuses a command.
_LIVE_RUN_STATES: Final = frozenset({"accepted", "planning", "running", "awaiting_review"})


class RedisUsageCounter:
    """`policy.usage.UsageCounterPort` over Redis. The quota that was never counted.

    Both job routes used to pass `used=0`, so `consume_quota` compared 0 against the limit and no
    per-period quota could ever trip. `policy.usage` is the predicate half (teammate B owns it);
    this is the storage half.

    Redis is the right store here and that is a considered choice, not a shortcut: the value is a
    tenant id and an integer — no personal data — and `policy.usage.usage_key` puts the window
    start *in the key*, so expiry is structural and needs no sweep. The TTL is set on creation and
    is the quota window, which is what keeps this cache-only (ADR 0006).

    `INCRBY` plus `EXPIRE NX` in one pipeline is what makes the check atomic: `increment` returns
    the value *after* adding, so `consume_usage_quota` can compare without a read-then-write race
    that would let two concurrent requests both spend the last unit. Every failure is re-raised as
    `UsageUnavailable`, which `policy.usage` turns into `quota_exceeded` — an outage must not read
    as free capacity.
    """

    __slots__ = ("_client", "_url")

    def __init__(self, url: str) -> None:
        self._url = url
        self._client: Any = None

    def _connect(self) -> Any:
        if self._client is None:
            import redis.asyncio as redis

            self._client = redis.from_url(self._url, decode_responses=True)
        return self._client

    async def increment(self, *, key: str, amount: int, window_seconds: int) -> int:
        if window_seconds <= 0:
            # TTL is mandatory: a counter without one would become a permanent store.
            raise UsageUnavailable("quota_window_invalid")
        try:
            client = self._connect()
            pipe = client.pipeline(transaction=True)
            pipe.incrby(key, amount)
            # `nx=True`: the window's TTL is set once, by whoever created the key. Refreshing it
            # on every request would slide the window and never let the allowance reset.
            pipe.expire(key, window_seconds, nx=True)
            result = await pipe.execute()
        except RightsRepositoryUnavailable as exc:
            raise UsageUnavailable("usage_counter_error") from exc
        return int(result[0])

    async def release(self, *, key: str, amount: int) -> None:
        try:
            await self._connect().decrby(key, amount)
        except Exception as exc:
            raise UsageUnavailable("usage_counter_error") from exc

    async def current(self, *, key: str) -> int:
        try:
            value = await self._connect().get(key)
        except Exception as exc:
            raise UsageUnavailable("usage_counter_error") from exc
        return int(value or 0)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None


def _inequivalent_arg_errors() -> tuple[type[BaseException], ...]:
    """The broker's `PRECONDITION_FAILED - inequivalent arg` class, as an `except` tuple.

    Resolved at import time and tolerantly: aio-pika is an optional runtime client here, and the
    unit tests stub `aio_pika` with a namespace that has no submodules. An empty tuple catches
    nothing, which is the right answer when there is no broker client to raise it.
    """
    try:
        from aio_pika.exceptions import ChannelPreconditionFailed
    except Exception:  # noqa: BLE001 - absent or stubbed; see the docstring.
        return ()
    return (ChannelPreconditionFailed,)


class AmqpPublisher:
    """`core.broker.Publisher` over aio-pika, with publisher confirms and a bounded retry.

    This replaces `LoggingPublisher`, which logged `broker.publish_dropped` and **discarded the
    message**: every job row the API wrote was orphaned, because nothing ever reached a worker.

    Three properties make the publish trustworthy rather than merely attempted:

    * **Confirms.** The channel is opened with `publisher_confirms=True`, so `publish()` returns
      only once the broker has acknowledged. Without confirms a successful `await` means "handed
      to a socket", which is not durability.
    * **Persistence.** Messages are `DeliveryMode.PERSISTENT` onto a durable topic exchange, so a
      broker restart does not silently drop queued work.
    * **Bounded retry, then surface.** Three attempts with a short backoff; after that the error
      propagates, `jobs.service.create_job` flags the row through `mark_publish_failed` and the
      request fails. Nothing is swallowed, so a job never looks queued when it is not.

    The connection is made once (aio-pika reconnects underneath) and the channel is per publish,
    because a channel is cheap and a channel error must not poison later publishes.

    The queue topology carries the dead-letter path: each work queue is declared with
    `x-dead-letter-exchange`, so a worker's `nack(requeue=False)` routes the message to
    `<queue><suffix>` instead of dropping it. The API owns this declaration because it is the unit
    that is up before any worker is, and a queue created by a consumer would have no DLX.
    """

    # The exchange every work queue dead-letters through. One exchange, many routing keys.
    DLX_EXCHANGE = "docagent.dlx"

    __slots__ = (
        "_connection",
        "_dlq_ttl_ms",
        "_lock",
        "_max_queue_length",
        "_message_ttl_ms",
        "_suffix",
        "_url",
    )

    def __init__(
        self,
        url: str,
        *,
        max_queue_length: int = 1000,
        message_ttl_ms: int = 3_600_000,
        dlq_suffix: str = ".dlq",
        dlq_ttl_ms: int = 7 * 24 * 3_600_000,
    ) -> None:
        self._url = url
        self._connection: Any = None
        self._lock = asyncio.Lock()
        self._max_queue_length = max_queue_length
        self._message_ttl_ms = message_ttl_ms
        self._suffix = dlq_suffix
        self._dlq_ttl_ms = dlq_ttl_ms

    async def _channel(self) -> Any:
        import aio_pika

        async with self._lock:
            if self._connection is None or self._connection.is_closed:
                self._connection = await aio_pika.connect_robust(self._url)
        return await self._connection.channel(publisher_confirms=True)

    async def ensure_topology(self) -> None:
        """Declare every durable route and its dead-letter path before readiness passes.

        **A queue's arguments are immutable in RabbitMQ.** Re-declaring an existing queue with
        different `x-*` arguments is answered with `PRECONDITION_FAILED - inequivalent arg`, and
        that closes the channel. Any broker that served a deployment made before the dead-letter
        arguments existed holds exactly such a queue, so declaring them unconditionally made this
        method raise inside `wire()`: the API never finished starting, `/readyz` never answered,
        and the deploy failed with `container api-1 is unhealthy` while every other unit was
        healthy. The outage was total and the cause was a broker argument.

        So a drifted queue is ADOPTED, not fought: the existing queue is confirmed passively,
        bound to its exchange and used. The run keeps flowing. What is lost is the dead-letter
        path for that queue -- the behaviour every release before this one had -- so it is
        reported at WARNING with the queue's name, and `docs/runbooks/05-rabbitmq-dlq-triage.md`
        carries the one-time migration that restores it. Starting without a DLQ is a degraded
        broker; refusing to start is a dead API.
        """
        import aio_pika

        channel = await self._channel()
        # One DLX per channel, not one per route. A precondition failure closes the channel, so
        # the adoption path below replaces both before the next route is declared.
        dead_letters = await channel.declare_exchange(
            self.DLX_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
        )
        try:
            for route in declared_routes():
                dead_letter_key = f"{route.routing_key}{self._suffix}"
                try:
                    exchange = await channel.declare_exchange(
                        route.exchange, aio_pika.ExchangeType.TOPIC, durable=True
                    )
                    queue = await channel.declare_queue(
                        route.routing_key,
                        durable=True,
                        arguments=self._work_queue_arguments(route, dead_letter_key),
                    )
                    await queue.bind(exchange, routing_key=route.routing_key)
                    # The DLQ is bounded by time, not by count: 7 days is long enough for an
                    # operator to drain it and short enough that a broken worker cannot fill
                    # the disk.
                    dlq = await channel.declare_queue(
                        dead_letter_key,
                        durable=True,
                        arguments={"x-message-ttl": self._dlq_ttl_ms},
                    )
                    await dlq.bind(dead_letters, routing_key=dead_letter_key)
                except _inequivalent_arg_errors():
                    # Resolve the driver exception when it is raised, not at module import: aio-pika
                    # is an optional adapter and tests or another supported version may load it later.
                    # The refusal closed the channel, so everything below is on a fresh one.
                    channel = await self._channel()
                    await self._adopt_existing_queue(channel, route)
                    dead_letters = await channel.declare_exchange(
                        self.DLX_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
                    )
        finally:
            await channel.close()

    def _work_queue_arguments(self, route: Any, dead_letter_key: str) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "x-max-length": self._max_queue_length,
            "x-message-ttl": self._message_ttl_ms,
            "x-dead-letter-exchange": self.DLX_EXCHANGE,
            "x-dead-letter-routing-key": dead_letter_key,
        }
        if route.routing_key == ASSISTANT_ROUTE.routing_key:
            # A full chat queue refuses the publish (confirmed nack) instead of silently dropping
            # the oldest message: the turn then settles `publish_failed` and the user is told.
            arguments["x-overflow"] = "reject-publish"
        return arguments

    async def _adopt_existing_queue(self, channel: Any, route: Any) -> None:
        """Keep a queue whose arguments predate the dead-letter path, and say so.

        Passive: it asserts the queue is there and takes it as it is. A queue that is absent
        raises here, which is correct -- that is a broker fault, not argument drift.
        """
        import aio_pika

        exchange = await channel.declare_exchange(
            route.exchange, aio_pika.ExchangeType.TOPIC, durable=True
        )
        queue = await channel.declare_queue(route.routing_key, durable=True, passive=True)
        # Idempotent and argument-free, so re-binding an adopted queue is always safe.
        await queue.bind(exchange, routing_key=route.routing_key)
        _log.warn(
            "broker.queue_predates_dead_letter_path",
            name=route.routing_key,
            reason_code="queue_arguments_are_immutable",
        )

    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        import aio_pika

        last: Exception | None = None
        for attempt in range(1, PUBLISH_ATTEMPTS + 1):
            try:
                channel = await self._channel()
                try:
                    target = await channel.declare_exchange(
                        exchange, aio_pika.ExchangeType.TOPIC, durable=True
                    )
                    message = aio_pika.Message(
                        # `guard_payload` has already proved this is flat references only.
                        body=json.dumps(payload, separators=(",", ":"), default=str).encode(),
                        content_type="application/json",
                        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                        headers=dict(headers),
                        correlation_id=headers.get("correlation_id"),
                    )
                    await asyncio.wait_for(
                        target.publish(message, routing_key=routing_key),
                        timeout=PUBLISH_TIMEOUT_SECONDS,
                    )
                finally:
                    await channel.close()
                return
            except Exception as exc:  # noqa: BLE001 - retried below, then surfaced
                last = exc
                # The routing key is a stable code. The payload is never logged, not even its
                # keys: they identify which references a tenant's command carried.
                _log.warn(
                    "broker.publish_retry",
                    kind=routing_key,
                    attempt=attempt,
                    reason_code="publish_failed",
                )
                if attempt < PUBLISH_ATTEMPTS:
                    await asyncio.sleep(PUBLISH_BACKOFF_SECONDS * attempt)
        raise InternalError(
            "the broker did not confirm the message", reason_code="publish_failed"
        ) from last

    async def close(self) -> None:
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._connection = None


class AmqpQueueDepth:
    """The back-pressure probe. Replaces the literal `0` that made back-pressure unreachable.

    A *passive* declare is used deliberately: it reads the queue's message count without creating
    it, so the probe cannot conjure the queue it is measuring and a missing queue is an error
    rather than a reassuring zero. `core.deps.get_queue_depth` turns any failure into a depth over
    the threshold, so a broker the API cannot observe refuses new work.
    """

    __slots__ = ("_connection", "_lock", "_queue", "_url")

    def __init__(self, url: str, queue: str) -> None:
        self._url = url
        self._queue = queue
        self._connection: Any = None
        self._lock = asyncio.Lock()

    async def __call__(self) -> int:
        import aio_pika

        async with self._lock:
            if self._connection is None or self._connection.is_closed:
                self._connection = await aio_pika.connect_robust(self._url)
        channel = await self._connection.channel()
        try:
            queue = await channel.declare_queue(self._queue, passive=True)
            return int(queue.declaration_result.message_count or 0)
        finally:
            await channel.close()

    async def close(self) -> None:
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._connection = None


class RedisFanout:
    """`realtime.service.Fanout` over Redis pub/sub.

    Consistent with "Redis is cache-only": pub/sub stores nothing at all. The durable journal is
    written *first* by `realtime.service.emit`, which then treats a fan-out failure as degradation
    and logs `realtime.fanout.degraded`. A reconnecting client replays from PostgreSQL, so losing
    a published frame costs latency and never an event.
    """

    __slots__ = ("_client", "_url")

    def __init__(self, url: str) -> None:
        self._url = url
        self._client: Any = None

    async def publish(self, channel: str, payload: str) -> None:
        if self._client is None:
            import redis.asyncio as redis

            self._client = redis.from_url(self._url, decode_responses=True)
        await self._client.publish(channel, payload)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None


def system_resolver(host: str) -> Sequence[str]:
    """`llm.endpoints.Resolver`: every address the name resolves to, for the SSRF gate.

    *Every* address, not the first: `validate_endpoint` refuses the whole name if any answer is
    non-public, which is what makes one poisoned record enough to refuse. A resolution failure
    returns nothing, and `validate_endpoint` turns that into `dns_no_answer` — a refusal, not a
    bypass.
    """
    try:
        answers = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return ()
    return tuple({str(answer[4][0]) for answer in answers})


class InMemoryAclVersions:
    """`AclVersionStore` with no table behind it.

    `db/migrations` declares no `acl_versions` relation, so there is nothing to read. Returning
    `None` makes `resolve_identity` fall back to `INITIAL_ACL_VERSION`, which keeps the comparison
    in `policy.acl.evaluate` server-value against server-value. `bump_if_newer` is monotonic so a
    concurrent bump cannot move the counter backwards, matching the contract the SQL version will
    have to honour.
    """

    __slots__ = ("_lock", "_versions")

    def __init__(self) -> None:
        self._versions: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def current(self, tenant_id: str) -> str | None:
        return self._versions.get(tenant_id)

    async def bump_if_newer(self, tenant_id: str, candidate: str) -> str:
        async with self._lock:
            held = self._versions.get(tenant_id)
            if held is None or _as_int(candidate) > _as_int(held):
                self._versions[tenant_id] = candidate
                return candidate
            return held


class InMemoryDocumentRepository:
    """`DocumentRepository`. Provisional — see the module docstring.

    Every read goes through `_matches`, which compares the caller's scoped filters against the
    stored row. The tenant filter is therefore applied here exactly as it would be in a WHERE
    clause: a row whose `tenant_id` differs is invisible, not merely unranked.
    """

    __slots__ = ("_rows", "_versions")

    def __init__(self) -> None:
        self._rows: list[tuple[dict[str, Any], DocumentRow]] = []
        self._versions: list[tuple[dict[str, Any], Any]] = []

    def add(self, keys: Mapping[str, Any], row: DocumentRow) -> None:
        self._rows.append((dict(keys), row))

    async def insert(self, record: NewDocument) -> None:
        # The keys are the columns a query may scope by. `object_key` and `owner_principal` are
        # stored on the row, never used as a filter: neither is a thing a reader searches on.
        self._rows.append(
            (
                {
                    "tenant_id": record.tenant_id,
                    "document_id": record.row.metadata.document_id,
                    "corpus_id": record.corpus_id,
                    "state": record.row.metadata.state.value,
                },
                record.row,
            )
        )
        self._versions.append(
            (
                {
                    "tenant_id": record.tenant_id,
                    "document_id": record.version.document_id,
                    "version_id": record.version.version_id,
                },
                record.version,
            )
        )

    async def record_ocr(
        self,
        *,
        filters: Mapping[str, Any],
        state: DocumentState,
        page_count: int | None,
        ir_object_ref: str | None,
        ir_sha256: str | None = None,
        error_code: str | None,
    ) -> None:
        # `ir_sha256` is accepted and ignored: this stand-in holds no version rows, so it has no
        # `document_versions_ready_needs_ir` to satisfy. Present so the port is one shape.
        del ir_sha256
        # `version_id` scopes the version row, not the document row, so it is dropped here.
        document_filters = {k: v for k, v in filters.items() if k != "version_id"}
        for index, (keys, row) in enumerate(self._rows):
            if not _matches(keys, document_filters):
                continue
            metadata = row.metadata.model_copy(
                update={
                    "state": state,
                    "page_count": page_count,
                    "needs_review": state is DocumentState.NEEDS_REVIEW,
                }
            )
            # The ACL record's state is what `policy.acl.evaluate` reads, so it has to move with
            # the document's: leaving it behind would keep a ready document unreadable.
            #
            # The ENUM, not `state.value`. `model_copy` does not re-validate, so assigning the
            # raw string leaves `AclRecord.state` a `str` — and `evaluate` step 3 asks
            # `record.state is ResourceState.ERASED`, which a string never satisfies. That would
            # make an erased document readable: a fail-open, from a one-word shortcut.
            acl = row.acl.model_copy(update={"state": ResourceState(state.value)})
            self._rows[index] = (
                {**keys, "state": state.value},
                DocumentRow(acl=acl, metadata=metadata),
            )
            return

    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None:
        for keys, row in self._rows:
            if _matches(keys, filters):
                return row
        return None

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]:
        matched = [row for keys, row in self._rows if _matches(keys, filters)]
        start = int(cursor) if cursor and cursor.isdigit() else 0
        page = matched[start : start + limit]
        nxt = str(start + limit) if start + limit < len(matched) else None
        return page, nxt

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[Any]:
        stored = [version for keys, version in self._versions if _matches(keys, filters)]
        if stored:
            return stored
        row = await self.get(filters=filters)
        return list(getattr(row.metadata, "versions", ())) if row is not None else []


class InMemoryJobRepository:
    """`JobRepository`. Provisional — see the module docstring.

    The write and read sides speak different types on purpose, and the repository is where they
    meet. `insert` takes the internal `JobRecord` (it carries `tenant_id`, which never leaves the
    server), while `get` and `list` return the public `Job` schema — `jobs/router.py` rejects
    anything else with `isinstance(job, Job)` and `JobPage` validates its items. Returning the
    record from a read therefore 500s the route, so the mapping happens here, once.
    """

    __slots__ = ("_records",)

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], JobRecord] = {}

    async def insert(self, record: JobRecord) -> None:
        self._records[(str(record.tenant_id), record.job_id)] = record

    async def mark_publish_failed(self, *, tenant_id: str, job_id: str) -> None:
        # The row stays; only the operator-visible state changes. Dropping it would lose the
        # evidence that a command was accepted but never reached the broker.
        _log.error("job.publish_failed", job_id=job_id, code="publish_failed")

    async def get(self, *, filters: Mapping[str, Any]) -> Job | None:
        tenant_id = str(filters.get("tenant_id", ""))
        job_id = str(filters.get("job_id", ""))
        record = self._records.get((tenant_id, job_id))
        return _as_job(record) if record is not None else None

    async def list(
        self, *, filters: Mapping[str, Any], limit: int = 50, cursor: str | None = None
    ) -> tuple[Sequence[Job], str | None]:
        tenant_id = str(filters.get("tenant_id", ""))
        matched = [record for (held, _), record in self._records.items() if held == tenant_id]
        start = int(cursor) if cursor and cursor.isdigit() else 0
        page = matched[start : start + limit]
        nxt = str(start + limit) if start + limit < len(matched) else None
        return [_as_job(record) for record in page], nxt


class InMemoryRunRepository:
    """`realtime.execution.RunRepository`. Provisional — `runs` has no column for a review.

    Registered rather than left absent for one reason: `run_repository` is named by
    `api_v1.read_run`, `api_v1.review_run`, `internal_v1.report_run` and the command executor, and
    its absence made every one of them 500 with `missing_adapter`. A provisional repository that is
    honest about being one is better than a surface nobody can exercise.
    """

    __slots__ = ("_reviewers", "_reviews", "_runs")

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], Run] = {}
        self._reviews: dict[tuple[str, str], str] = {}
        self._reviewers: dict[tuple[str, str], str] = {}

    def add(self, tenant_id: str, run: Run) -> None:
        self._runs[(tenant_id, run.run_id)] = run

    async def get(self, *, filters: Mapping[str, Any]) -> Run | None:
        return self._runs.get(_run_key(filters))

    async def record_review(
        self,
        *,
        filters: Mapping[str, Any],
        decision: str,
        reason_key: str | None,
        note: str | None,
        reviewed_by: str,
    ) -> Run | None:
        _require_reviewer(reviewed_by, filters)
        key = _run_key(filters)
        run = self._runs.get(key)
        if run is None:
            return None
        # `note` is accepted and dropped rather than logged: it is free text a reviewer typed and
        # it belongs in PostgreSQL, which this adapter is not.
        self._reviews[key] = decision
        self._reviewers[key] = reviewed_by
        updated = run.model_copy(
            update={
                "state": RunState.COMPLETED if decision == "approve" else RunState.FAILED,
                "review_required": False,
            }
        )
        self._runs[key] = updated
        return updated

    async def record_state(
        self,
        *,
        filters: Mapping[str, Any],
        state: RunState,
        tool_calls_used: int | None = None,
    ) -> Run | None:
        key = _run_key(filters)
        run = self._runs.get(key)
        if run is None:
            return None
        update: dict[str, Any] = {
            "state": state,
            "review_required": run.review_required or state is RunState.AWAITING_REVIEW,
        }
        if tool_calls_used is not None:
            update["tool_calls_used"] = tool_calls_used
        updated = run.model_copy(update=update)
        self._runs[key] = updated
        return updated

    def review_of(self, tenant_id: str, run_id: str) -> str | None:
        return self._reviews.get((tenant_id, run_id))

    async def review_record(self, *, filters: Mapping[str, Any]) -> ReviewRecordRow | None:
        """The recorded decision, for the export gate. No timestamp is kept here, so none is
        invented: `reviewed_at` is None and the export route stamps the read time instead."""
        key = _run_key(filters)
        decision = self._reviews.get(key)
        if decision is None:
            return None
        return ReviewRecordRow(
            decision=decision, reviewed_by=self._reviewers.get(key) or "", reviewed_at=None
        )

    def reviewer_of(self, tenant_id: str, run_id: str) -> str | None:
        return self._reviewers.get((tenant_id, run_id))


def _require_reviewer(reviewed_by: str, filters: Mapping[str, Any]) -> None:
    """Fail CLOSED on a decision nobody can be held to.

    `reviewed_by` used to fall back to `"unknown"`, and since no caller passed it, every recorded
    review was attributed to nobody. An audit record with an invented reviewer is worse than a
    refused decision: it satisfies `runs_review_is_complete` while proving nothing. The identity
    itself is never put in the error -- in some deployments `user_id` is an email.
    """
    if not reviewed_by or not reviewed_by.strip():
        raise AuthorizationError(
            "a review decision requires an attributable reviewer",
            tenant_id=str(filters.get("tenant_id") or ""),
            reason_code="reviewer_missing",
        )


@dataclass(frozen=True, slots=True)
class ClaimOutcome:
    """What `POST /internal/v1/runs/{id}/claim` answers with.

    Three states, not two, and conflating any pair of them loses a run: granted, already settled
    (the worker acknowledges), and held by a live lease (the worker requeues).
    """

    claimed: bool
    held_by_another: bool = False
    reason: str | None = None


class InMemoryRunLedger:
    """`worker-agent` `RunLedgerPort` over a lease table. Provisional — see the module docstring.

    This is the only thing standing between a redelivery and a second execution of a run, so the
    rules are worth stating:

    * A **settled** run refuses every later claim (`already_settled`), which is what makes a
      redelivery a duplicate the worker can safely acknowledge.
    * A claim is granted with a **lease**. A worker that dies mid-run leaves its claim open, and
      the expiry here is what releases it — the worker never decides a foreign claim is stale and
      its port offers no method to, because only the ledger can see all the claimants.
    * While a lease is live, another delivery is **held**, never refused. `claimed: false` makes
      the consumer acknowledge and drop the delivery, so answering false for a busy run would
      lose it silently; the route turns `held_by_another` into `423`, which the worker requeues.
    * The same holder re-claiming is granted. That is a redelivery to the worker that already
      owns the run — refusing it would strand the delivery behind its own lease.
    """

    __slots__ = ("_claims", "_lease_seconds", "_lock", "_settled")

    def __init__(self, *, lease_seconds: int = LEASE_SECONDS) -> None:
        self._claims: dict[tuple[str, str], tuple[str, datetime]] = {}
        self._settled: set[tuple[str, str]] = set()
        self._lease_seconds = lease_seconds
        self._lock = asyncio.Lock()

    async def claim(
        self,
        *,
        filters: Mapping[str, Any],
        attempt: int,
        holder: str,
        now: datetime | None = None,
    ) -> ClaimOutcome:
        key = _run_key(filters)
        moment = now or datetime.now(UTC)
        # One lock around read-and-write: checking the lease and then taking it in two steps is
        # the race this whole object exists to prevent.
        async with self._lock:
            if key in self._settled:
                return ClaimOutcome(claimed=False, reason="already_settled")
            held = self._claims.get(key)
            if held is not None:
                owner, expires_at = held
                if expires_at > moment and owner != holder:
                    return ClaimOutcome(claimed=False, held_by_another=True, reason="lease_held")
            self._claims[key] = (holder, moment + timedelta(seconds=self._lease_seconds))
            return ClaimOutcome(claimed=True, reason=None if held is None else "lease_taken_over")

    async def finish(
        self, *, filters: Mapping[str, Any], status: str, failure_code: str | None
    ) -> None:
        """Settle the run. Only a settled run makes a later redelivery a duplicate."""
        key = _run_key(filters)
        async with self._lock:
            self._settled.add(key)
            self._claims.pop(key, None)
        _log.info("ledger.run_settled", run_id=key[1], state=status, error_code=failure_code)

    def is_settled(self, tenant_id: str, run_id: str) -> bool:
        return (tenant_id, run_id) in self._settled


@dataclass(frozen=True, slots=True)
class ReviewRecordRow:
    """A run's recorded review decision, as the export gate reads it."""

    decision: str
    reviewed_by: str
    reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class StoredExport:
    """`jobs.exports.ExportArtifact`: the stored bytes and the worker's manifest."""

    manifest: Mapping[str, Any]
    content: bytes

    async def chunks(self) -> AsyncIterator[bytes]:
        # One chunk: the artefact is capped at 6 MiB and already in memory once read.
        yield self.content


# `status_of` answers in the vocabulary `jobs.exports._refuse_absent` reads. The key is the code
# the worker settles with (`export.errors.RendererUnavailableError.code`); it was
# "renderer_unavailable", which nothing sends, so an Arabic PDF read as a plain failure instead of
# naming DOCX as the alternative.
_EXPORT_FAILED_STATUS: Final = {"export_renderer_unavailable": "renderer_unavailable"}
EXPORT_LEASE_SECONDS: Final = 300


def _export_status(state: str, failure_code: str | None) -> str | None:
    if state in {"queued", "running"}:
        return "pending"
    if state == "failed":
        return _EXPORT_FAILED_STATUS.get(failure_code or "", "failed")
    return None


class InMemoryExportStore:
    """`jobs.exports.ArtifactStore` plus the export ledger, with no database.

    Provisional. The same surface as `PostgresExportStore` so the transport suite and a stack with
    no PostgreSQL exercise the whole export path; nothing here survives a restart.
    """

    __slots__ = ("_rows",)

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}

    async def insert_requested(self, **row: Any) -> None:
        key = (str(row["tenant_id"]), str(row["export_id"]))
        if key in self._rows:
            raise Conflict("that export already exists", export_id=row["export_id"])
        self._rows[key] = {
            **row,
            "state": "queued",
            "failure_code": None,
            "attempt": 0,
            "lease_expires_at": None,
            "manifest": None,
            "content": None,
            "expires_at": datetime.now(UTC) + timedelta(days=7),
        }

    async def delete_requested(self, *, tenant_id: str, export_id: str) -> None:
        self._rows.pop((tenant_id, export_id), None)

    async def snapshot(self, *, filters: Mapping[str, Any]) -> dict[str, Any] | None:
        row = self._rows.get(_export_key(filters))
        return dict(row) if row else None

    async def get(self, *, filters: Mapping[str, Any]) -> StoredExport | None:
        row = self._rows.get(_export_key(filters))
        if not row or row["state"] != "succeeded" or row["content"] is None:
            return None
        return StoredExport(manifest=row["manifest"], content=row["content"])

    async def status_of(self, *, filters: Mapping[str, Any]) -> str | None:
        row = self._rows.get(_export_key(filters))
        return None if row is None else _export_status(row["state"], row["failure_code"])

    async def claim(self, *, tenant_id: str, export_id: str, attempt: int, holder: str) -> str:
        row = self._rows.get((tenant_id, export_id))
        if row is None:
            return "unknown"
        if row["state"] in {"succeeded", "failed"}:
            return "settled"
        now = datetime.now(UTC)
        lease = row["lease_expires_at"]
        if row["state"] == "running" and lease is not None and lease > now:
            return "leased"
        row.update(
            state="running",
            attempt=attempt,
            lease_holder=holder,
            lease_expires_at=now + timedelta(seconds=EXPORT_LEASE_SECONDS),
        )
        return "claimed"

    async def put_artifact(self, *, tenant_id: str, export_id: str, **artifact: Any) -> str:
        row = self._rows.get((tenant_id, export_id))
        if row is None:
            return "unknown"
        if row["content"] is not None:
            return "same" if row["content_hash"] == artifact["content_hash"] else "conflict"
        row.update(artifact)
        return "stored"

    async def finish(
        self, *, tenant_id: str, export_id: str, failed: bool, failure_code: str | None
    ) -> bool:
        row = self._rows.get((tenant_id, export_id))
        if row is None:
            return False
        if row["state"] in {"succeeded", "failed"}:
            return True
        if not failed and row["content"] is None:
            raise Conflict("an export cannot succeed without its artefact", export_id=export_id)
        row.update(
            state="failed" if failed else "succeeded",
            failure_code=(failure_code or "export_failed") if failed else None,
            lease_holder=None,
            lease_expires_at=None,
        )
        return True


class InMemoryReportRepository:
    """Report reads for `api_v1.read_report`. Provisional — there is no `reports` table."""

    __slots__ = ("_reports",)

    def __init__(self) -> None:
        self._reports: dict[tuple[str, str], Report] = {}

    def add(self, tenant_id: str, report: Report) -> None:
        self._reports[(tenant_id, report.run_id)] = report

    async def get(self, *, filters: Mapping[str, Any]) -> Report | None:
        return self._reports.get(_run_key(filters))


class InMemoryRunDocuments:
    """`runs_for_document` for `jobs.findings.list_document_runs`. Provisional, and *bounded*.

    `wire()` registers `PostgresRunDocuments` only under `sql_repositories`, with the recorded
    reason that "absent is safe here in a way that partial is not" — because
    `realtime.authorization._decide` authorises against the subset it is handed, so an incomplete
    set there fails **open**.

    That reason does not extend to this adapter, and the distinction is the whole justification
    for its existence: nothing authorises against it. `list_document_runs` puts the document
    through the document read path first and returns run *identifiers* only; every run is then
    authorised again by `GET /runs/{run_id}/analysis`, which is where data is actually released.
    So an incomplete index costs a missing row in a list — it cannot widen access. It is still
    `provisional=True`, so production refuses to start on it.

    It is deliberately **not** registered under the name a future authorising consumer would
    reach for by habit: if one appears, it must go through `PostgresRunDocuments` or state its own
    case, rather than inheriting this one.
    """

    __slots__ = ("_runs",)

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], list[str]] = {}

    def add(self, tenant_id: str, document_id: str, run_id: str) -> None:
        held = self._runs.setdefault((tenant_id, document_id), [])
        if run_id not in held:
            held.append(run_id)

    async def runs_for_document(self, *, tenant_id: str, document_id: str) -> list[str]:
        if not tenant_id.strip():
            raise TenantIsolationError(
                "repository query built without a tenant scope",
                tenant_id="",
                reason_code="unscoped_query",
            )
        return list(self._runs.get((tenant_id, document_id), ()))


class InMemoryFindingRepository:
    """`jobs.findings.list_findings`. Provisional — there is no `findings` table.

    Registered rather than left absent, for the same reason `InMemoryExportStore` is: the route
    then answers an empty page for a run with no findings instead of 500 `missing_adapter`, which
    is what a client should see for "nothing was raised". The filtering is done here rather than
    in the route so the real adapter has a predicate to port into SQL: `tenant_id` and `run_id`
    are part of the key, so a scan never visits another tenant's bucket.
    """

    __slots__ = ("_findings",)

    def __init__(self) -> None:
        self._findings: dict[tuple[str, str], list[Finding]] = {}

    def add(self, tenant_id: str, run_id: str, *findings: Finding) -> None:
        self._findings.setdefault((tenant_id, run_id), []).extend(findings)

    async def list(
        self,
        *,
        filters: Mapping[str, Any],
        severity: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        tenant_id = _scoped_tenant(filters)
        run_id = str(filters.get("run_id") or "")
        rows = [
            finding
            for finding in self._findings.get((tenant_id, run_id), [])
            if (severity is None or finding.severity.value == severity)
            and (status is None or finding.status.value == status)
        ]
        # Severity first so the Audit Center's first page is the part that matters, then the
        # detection time, then the id — a total order, so a cursor cannot skip or repeat a row.
        rows.sort(key=lambda f: (-_SEVERITY_RANK[f.severity.value], f.detected_at, f.finding_id))
        start = _cursor_offset(cursor)
        page = rows[start : start + limit]
        more = start + limit < len(rows)
        return {"items": page, "next_cursor": str(start + limit) if more else None}


class InMemoryAnalysisRepository:
    """`jobs.findings.read_analysis`. Provisional — there is no `run_analyses` table.

    `None` for an unknown run is meaningful: the route turns it into 404, so a run that has not
    reached the Analyzer reads as "no analysis yet" rather than as an empty one, which would
    report full coverage over zero claims.
    """

    __slots__ = ("_analyses",)

    def __init__(self) -> None:
        self._analyses: dict[tuple[str, str], Analysis] = {}

    def add(self, tenant_id: str, analysis: Analysis) -> None:
        self._analyses[(tenant_id, analysis.run_id)] = analysis

    async def get(self, *, filters: Mapping[str, Any]) -> Analysis | None:
        return self._analyses.get(_run_key(filters))


class InMemoryReportVersionRepository:
    """`jobs.patches` without a database; `PostgresReportVersionRepository` is the real one.

    `append` enforces the one invariant the store itself must hold, rather than trusting the
    caller to have computed it: a version may only be added at `head + 1`, and an existing
    version is never replaced. The domain already refuses a stale `base_version`, but the store
    is where two concurrent requests actually race, so the check belongs in both places. The real
    adapter gets the same property from a primary key on `(tenant_id, run_id, version)`.
    """

    __slots__ = ("_versions",)

    def __init__(self) -> None:
        self._versions: dict[tuple[str, str], dict[int, ReportVersion]] = {}

    def add(self, tenant_id: str, version: ReportVersion) -> None:
        self._versions.setdefault((tenant_id, version.run_id), {})[version.version] = version

    async def append(self, *, filters: Mapping[str, Any], version: ReportVersion) -> None:
        key = _run_key(filters)
        held = self._versions.setdefault(key, {})
        if version.version in held:
            raise Conflict(
                "that report version already exists",
                run_id=version.run_id,
                version=version.version,
            )
        expected = (max(held) + 1) if held else 1
        if version.version != expected:
            raise Conflict(
                "report versions are append-only and contiguous",
                run_id=version.run_id,
                version=version.version,
            )
        held[version.version] = version

    async def head(self, *, filters: Mapping[str, Any]) -> ReportVersion | None:
        held = self._versions.get(_run_key(filters))
        return held[max(held)] if held else None

    async def get(self, *, filters: Mapping[str, Any], version: int) -> ReportVersion | None:
        return self._versions.get(_run_key(filters), {}).get(int(version))

    async def list(self, *, filters: Mapping[str, Any]) -> list[ReportVersion]:
        held = self._versions.get(_run_key(filters), {})
        return [held[number] for number in sorted(held)]


class InMemoryRunCommandRepository:
    """`GET /internal/v1/runs/{run_id}/command`. Provisional — no table holds a run command.

    An absent command is `None`, which the route turns into 404. A worker therefore gets a clean
    "nothing stored for that run" rather than an empty envelope it would try to execute.
    """

    __slots__ = ("_commands",)

    def __init__(self) -> None:
        self._commands: dict[tuple[str, str], dict[str, Any]] = {}

    def add(self, tenant_id: str, run_id: str, command: Mapping[str, Any]) -> None:
        self._commands[(tenant_id, run_id)] = dict(command)

    async def insert(
        self,
        *,
        tenant_id: str,
        run_id: str,
        job_id: str,
        plan_ref: str,
        command: Mapping[str, Any],
    ) -> None:
        # First write wins, like `ON CONFLICT DO NOTHING` in the real adapter.
        self._commands.setdefault((tenant_id, run_id), dict(command))

    async def get(
        self, *, filters: Mapping[str, Any], plan_ref: str | None = None
    ) -> dict[str, Any] | None:
        return self._commands.get(_run_key(filters))

    async def processing_grounds(
        self, *, tenant_id: str, document_id: str
    ) -> tuple[str | None, str | None]:
        # No `documents` table here: the grounds are unknown, so the worker's corpus gate refuses.
        return None, None


class InMemoryProviderRepository:
    """Provider activations for `llm/router.py`. Provisional — no activation table exists.

    `get` returning `None` is meaningful rather than empty: `modes.require_active` turns it into
    `provider_not_activated`, so an unstored provider is refused — which is the default the spec
    asks for ("no provider is active by default").
    """

    __slots__ = ("_activations",)

    def __init__(self) -> None:
        self._activations: dict[tuple[str, str], Activation] = {}

    async def save(self, activation: Activation) -> None:
        self._activations[(activation.tenant_id, activation.provider_id)] = activation

    async def get(self, *, tenant_id: str, provider_id: str) -> Activation | None:
        return self._activations.get((tenant_id, provider_id))

    async def list(self, *, tenant_id: str) -> list[Activation]:
        """Every activation for one tenant, ordered so the Admin surface renders stably.

        Scoped in the lookup, not filtered afterwards: the tenant is half the dict key, so a key
        for another tenant is never visited. `llm/router.list_providers` re-checks each row
        anyway, because a post-check over a store that cannot be wrong is what catches the store
        that becomes wrong.
        """
        return [
            activation
            for (held, _provider), activation in sorted(self._activations.items())
            if held == tenant_id
        ]


class InMemoryCorpusDocumentTypes:
    """`privacy.corpus_types.CorpusDocumentTypeRepository`'s surface, with no database.

    Provisional, and it exists for two callers: a stack with no PostgreSQL, and the transport
    suite. It implements the **whole** repository surface — the read port *and* the admin writes
    — because a stand-in that satisfies only half a port is a stand-in that passes a test the
    real adapter would fail.

    Empty by default, and empty **blocks every upload** with `corpus_blocked`. That is the
    project's "no legal basis and purpose -> corpus blocked" rule in force rather than described:
    the document type selects which legal basis gates an upload, so it is resolved server-side
    from the corpus and never taken from a form field the uploader controls.
    """

    __slots__ = ("_types",)

    def __init__(self) -> None:
        # (tenant_id, corpus_id) -> (document_type, active)
        self._types: dict[tuple[str, str], tuple[str, bool]] = {}

    def register(self, *, tenant_id: str, corpus_id: str, document_type: str) -> None:
        self._types[(tenant_id, corpus_id)] = (document_type, True)

    async def document_type_for(self, *, tenant_id: str, corpus_id: str) -> str | None:
        # `active` is part of the lookup, not a flag the caller checks afterwards: deactivating
        # a corpus has to stop its uploads immediately.
        entry = self._types.get((tenant_id, corpus_id))
        if entry is None or not entry[1]:
            return None
        return entry[0]

    async def configure(
        self,
        *,
        tenant_id: str,
        corpus_id: str,
        document_type: str,
        actor_external_subject: str | None,
    ) -> CorpusMapping:
        self._types[(tenant_id, corpus_id)] = (document_type, True)
        return CorpusMapping(
            tenant_id=tenant_id, corpus_id=corpus_id, document_type=document_type, active=True
        )

    async def deactivate(
        self, *, tenant_id: str, corpus_id: str, actor_external_subject: str | None
    ) -> None:
        entry = self._types.get((tenant_id, corpus_id))
        if entry is None:
            # Same answer the SQL repository gives: a corpus that was never configured cannot be
            # deactivated, and reporting success would be a lie an operator would act on.
            raise NotFound("corpus is not configured for this tenant", corpus_id=corpus_id)
        self._types[(tenant_id, corpus_id)] = (entry[0], False)

    async def list_for_tenant(
        self, *, tenant_id: str, limit: int = 100
    ) -> tuple[CorpusMapping, ...]:
        return tuple(
            CorpusMapping(
                tenant_id=tenant_id, corpus_id=corpus_id, document_type=entry[0], active=entry[1]
            )
            for (held, corpus_id), entry in sorted(self._types.items())
            if held == tenant_id
        )[:limit]


class InMemoryRightsRepository:
    """`RightsRepository`. Provisional — see the module docstring."""

    __slots__ = ("_document_ids", "_states")

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], RightsRequestState] = {}
        self._document_ids: dict[tuple[str, str], str | None] = {}

    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None:
        tenant_id = str(filters.get("tenant_id", ""))
        request_id = str(filters.get("request_id", ""))
        return self._states.get((tenant_id, request_id))

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]:
        tenant_id = str(filters.get("tenant_id", ""))
        document_id = filters.get("document_id")
        return [
            state
            for key, state in self._states.items()
            if key[0] == tenant_id
            and (
                document_id is None
                or self._document_ids.get(key) is None
                or self._document_ids.get(key) == str(document_id)
            )
        ]

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None:
        self._states[(tenant_id, str(state.request_id))] = state

    async def save_request(
        self,
        *,
        tenant_id: str,
        state: RightsRequestState,
        document_id: str | None,
        scope: str = "subject",
        subject_ref: str | None = None,
        correlation_id: str = "",
    ) -> None:
        """Retain the request's object scope for the ACL lookup without widening the public state."""
        key = (tenant_id, str(state.request_id))
        self._states[key] = state
        self._document_ids[key] = document_id


class InMemoryEventJournal:
    """`EventJournal`. Provisional — see the module docstring.

    The sequence is global rather than per-run, which is all the resume contract needs: `since`
    filters by run and the client only ever compares sequences within one run.
    """

    __slots__ = ("_lock", "_rows", "_sequence")

    def __init__(self) -> None:
        self._rows: list[dict[str, object]] = []
        self._sequence = 0
        self._lock = asyncio.Lock()

    async def append(self, row: dict[str, object]) -> int:
        async with self._lock:
            self._sequence += 1
            self._rows.append({**row, "sequence": self._sequence})
            return self._sequence

    async def since(
        self, *, tenant_id: str, run_id: str, after: int, limit: int
    ) -> Sequence[dict[str, object]]:
        capped = min(limit, MAX_RESUME_EVENTS)
        return [
            row
            for row in self._rows
            if row.get("tenant_id") == tenant_id
            and row.get("run_id") == run_id
            and int(cast("int", row.get("sequence", 0))) > after
        ][:capped]


class InMemoryIdempotencyStore:
    """`IdempotencyStore`. Provisional — see the module docstring."""

    __slots__ = ("_records",)

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        return self._records.get((tenant_id, key))

    async def put(self, record: IdempotencyRecord) -> None:
        self._records[(record.tenant_id, record.key)] = record


class LoggingPublisher:
    """`Publisher` that records the command instead of sending it. **Tests only.**

    Kept because the suite needs a publisher with no broker, and because asserting on `published`
    is how the ordering tests show the row preceded the message. `wire()` never registers it —
    `AmqpPublisher` is what a deployment gets. It logs the routing key as a code and nothing else.
    """

    __slots__ = ("_published",)

    def __init__(self) -> None:
        self._published: list[tuple[str, str]] = []

    @property
    def published(self) -> Sequence[tuple[str, str]]:
        return tuple(self._published)

    async def publish(
        self, exchange: str, routing_key: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        self._published.append((exchange, routing_key))
        _log.warn("broker.publish_dropped", kind=routing_key, reason_code="no_broker_client")


def load_model_registry(path: str | None) -> ModelRegistry:
    """Read the model catalogue from a file, or return an empty registry.

    Empty is the honest default: `ModelEntry` requires the governance facts (region, retention,
    trains-on-data, verification date and source), and an entry without them would make the
    activation screen overstate what we know. No file therefore means no model is offered, not a
    model with reassuring blanks. A malformed file is a startup failure rather than a silent empty
    registry — a typo must not quietly remove every model.
    """
    if not path:
        _log.warn("llm.registry.empty", reason_code="no_catalogue_configured")
        return ModelRegistry(())
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        entries = tuple(ModelEntry.model_validate(item) for item in raw)
    except Exception as exc:
        raise InternalError(
            "the model catalogue could not be read",
            reason_code="bad_model_catalogue",
            setting="LLM_MODEL_CATALOGUE_PATH",
        ) from exc
    _log.info("llm.registry.loaded", result_count=len(entries))
    return ModelRegistry(entries)


def resource_state_of(row: Mapping[str, Any]) -> ResourceState:
    """A document row -> the state `policy.acl.evaluate` reads. Fail closed in every branch.

    `documents.quarantine_state` is about the *scan* ("quarantined", "scanning", "clean",
    "infected", "scan_unavailable") and is not the lifecycle vocabulary `ResourceState` uses, so
    it cannot be cast across. The mapping leans on `documents.is_processable`, which the database
    computes and no caller can assert: clean antivirus AND a legal basis AND a purpose AND not
    erased. Anything short of that is not readable.
    """
    if row.get("erased"):
        return ResourceState.ERASED
    if row.get("quarantine_state") == "infected":
        return ResourceState.REJECTED
    if not row.get("is_processable"):
        # Covers a pending or unavailable scan *and* a clean document with no legal basis. One
        # branch, because the consequence is identical: it may not be read.
        return ResourceState.QUARANTINED
    return ResourceState.ACCEPTED


_INSERT_RUN: Final = """
    INSERT INTO runs (tenant_id, run_id, job_id, attempt, state, worker_kind, review_required)
         VALUES ($1::uuid, $2, $3, $4, $5, $6, $7)
    ON CONFLICT (tenant_id, job_id, attempt) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

_GET_RUN: Final = """
    SELECT tenant_id::text AS tenant_id,
           run_id, state, structure_id, template_id, tool_calls_used, review_required
      FROM runs
     WHERE tenant_id = $1::uuid AND run_id = $2
"""

_RECORD_RUN_STATE: Final = """
    UPDATE runs
       SET state = $3,
           -- A terminal state ends the run, so the clock stops with it rather than in a second
           -- statement that could be skipped. `completed`/`failed`/`cancelled` are terminal;
           -- `awaiting_review` is NOT -- the run is still open, waiting on a person.
           finished_at = CASE WHEN $3 IN ('completed', 'failed', 'cancelled')
                              THEN now() ELSE finished_at END,
           -- `runs_failure_has_code` requires a code on a failure. The API records the state
           -- transition and does not invent a cause, so a bare failure carries the one honest
           -- code available: that the run failed without the worker saying why.
           error_code = CASE WHEN $3 = 'failed' AND error_code IS NULL
                             THEN 'run_failed_without_report' ELSE error_code END,
           -- The worker's own count, carried by its outcome callback. NULL (the ledger's finish,
           -- a cancel) keeps what is stored: without this the column never left its DEFAULT 0.
           tool_calls_used = COALESCE($4::integer, tool_calls_used),
           -- Raised when the run halts for a person, never lowered here: only `record_review`
           -- clears it. Without this the column stayed false and the report gate was inert.
           review_required = review_required OR $3 = 'awaiting_review'
     WHERE tenant_id = $1::uuid AND run_id = $2
 RETURNING tenant_id::text AS tenant_id,
           run_id, state, structure_id, template_id, tool_calls_used, review_required
"""

_GET_RUN_REVIEW: Final = """
    SELECT tenant_id::text AS tenant_id, review_decision, reviewed_by, reviewed_at
      FROM runs
     WHERE tenant_id = $1::uuid AND run_id = $2
"""

_RECORD_RUN_REVIEW: Final = """
    UPDATE runs
       SET review_decision = $3,
           review_reason_key = $4,
           review_note = $5,
           reviewed_at = now(),
           reviewed_by = $6,
           -- The decision closes the gate: `runs_awaiting_review_has_no_verdict` forbids a
           -- verdict while the run still reads `awaiting_review`, so the two move together.
           review_required = false,
           state = CASE WHEN $3 = 'approve' THEN 'completed' ELSE 'failed' END,
           finished_at = now(),
           error_code = CASE WHEN $3 = 'approve' THEN error_code
                             ELSE COALESCE(error_code, 'review_rejected') END
     WHERE tenant_id = $1::uuid AND run_id = $2
 RETURNING tenant_id::text AS tenant_id,
           run_id, state, structure_id, template_id, tool_calls_used, review_required
"""


def _as_run(row: Mapping[str, Any]) -> Run:
    return Run(
        run_id=row["run_id"],
        state=RunState(row["state"]),
        structure_id=row["structure_id"],
        template_id=row["template_id"],
        tool_calls_used=int(row["tool_calls_used"] or 0),
        review_required=bool(row["review_required"]),
    )


class PostgresRunRepository:
    """`realtime.execution.RunRepository` against the `runs` table.

    Replaces `InMemoryRunRepository`, which was provisional because "`runs` has no column for a
    review". Migration `0017` added them, and the consequence of the gap is what makes this
    worth stating plainly: **no run row was ever written**, so `GET /api/v1/runs/{run_id}`
    answered 404 for a run id the API had minted one request earlier. The run page, the review
    queue and the decision journal were all blocked behind that single absence.

    Every statement binds `tenant_id` and every result is re-checked through `_recheck`, like
    the other repositories here: a run is readable only inside the tenant that owns it.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def insert(
        self,
        *,
        tenant_id: str,
        run_id: str,
        job_id: str,
        attempt: int = 1,
        state: RunState = RunState.ACCEPTED,
        # `runs_worker_kind_known` vocabulary, NOT the job kind: the column names the unit
        # that executes the run, and "agent" (a JobKind) is refused by the constraint.
        worker_kind: str = "worker_agent",
        review_required: bool = False,
    ) -> None:
        """Record the run at creation, before its job is published.

        `ON CONFLICT DO NOTHING` on `(tenant_id, job_id, attempt)`: a retried create must not
        mint a second run for one job. The insert is deliberately first -- an accepted run with
        no job is visible and honest, while a published job with no run is the defect above.
        """
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _INSERT_RUN,
                tenant_id,
                run_id,
                job_id,
                attempt,
                state.value,
                worker_kind,
                review_required,
            )
        _recheck(tenant_id, rows)

    async def get(self, *, filters: Mapping[str, Any]) -> Run | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_GET_RUN, tenant_id, str(filters.get("run_id", "")))
        _recheck(tenant_id, rows)
        return _as_run(rows[0]) if rows else None

    async def record_state(
        self,
        *,
        filters: Mapping[str, Any],
        state: RunState,
        tool_calls_used: int | None = None,
    ) -> Run | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _RECORD_RUN_STATE,
                tenant_id,
                str(filters.get("run_id", "")),
                state.value,
                tool_calls_used,
            )
        _recheck(tenant_id, rows)
        return _as_run(rows[0]) if rows else None

    async def review_record(self, *, filters: Mapping[str, Any]) -> ReviewRecordRow | None:
        """The recorded decision for the export gate, or None when no review was recorded."""
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _GET_RUN_REVIEW, tenant_id, str(filters.get("run_id", ""))
            )
        _recheck(tenant_id, rows)
        if not rows or rows[0]["review_decision"] is None:
            return None
        row = rows[0]
        return ReviewRecordRow(
            decision=str(row["review_decision"]),
            reviewed_by=str(row["reviewed_by"] or ""),
            reviewed_at=row["reviewed_at"],
        )

    async def record_review(
        self,
        *,
        filters: Mapping[str, Any],
        decision: str,
        reason_key: str | None,
        note: str | None,
        reviewed_by: str,
    ) -> Run | None:
        """Record one human decision. The note is STORED and never logged.

        `runs_review_is_complete` requires the key, the time and the reviewer together, so a
        decision missing any of them is refused by the database rather than half-written. The
        reviewer is checked here too, before a connection is taken: a placeholder would satisfy
        the constraint, so the constraint alone cannot catch a missing identity.
        """
        tenant_id = _scoped_tenant(filters)
        _require_reviewer(reviewed_by, filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _RECORD_RUN_REVIEW,
                tenant_id,
                str(filters.get("run_id", "")),
                decision,
                reason_key,
                note,
                reviewed_by,
            )
        _recheck(tenant_id, rows)
        return _as_run(rows[0]) if rows else None


_INSERT_REPORT_VERSION: Final = """
    INSERT INTO report_versions
           (tenant_id, run_id, version, origin, parent_version, report, decisions)
         VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7::jsonb)
    ON CONFLICT (tenant_id, run_id, version) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

# Newest version wins. A report is read as "the current one", and `report_versions` keeps the
# history, so the surface that asks for a run's report is asking for its latest version.
_GET_REPORT: Final = """
    SELECT tenant_id::text AS tenant_id, report
      FROM report_versions
     WHERE tenant_id = $1::uuid AND run_id = $2
     ORDER BY version DESC
     LIMIT 1
"""

_INSERT_FINDING: Final = """
    INSERT INTO findings
           (tenant_id, finding_id, run_id, type, severity, status, summary_key, resolution_key,
            summary, resolution_note, evidence, claim_ids, confidence, detected_by, detected_at,
            requires_human_review, review_record_id, resolved_at)
         VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb, $12::jsonb, $13,
                 $14, $15, $16, $17, $18)
    ON CONFLICT (tenant_id, finding_id) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

# Severity first so the Audit Center's first page is the part that matters, then detection time,
# then the id -- a TOTAL order, which is what stops a cursor skipping or repeating a row.
_LIST_FINDINGS: Final = """
    SELECT tenant_id::text AS tenant_id, finding_id, run_id, type, severity, status,
           summary_key, resolution_key, summary, resolution_note, evidence, claim_ids,
           confidence, detected_by, detected_at, requires_human_review, review_record_id,
           resolved_at
      FROM findings
     WHERE tenant_id = $1::uuid
       AND run_id = $2
       AND ($3::text IS NULL OR severity = $3)
       AND ($4::text IS NULL OR status = $4)
     ORDER BY CASE severity
                WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2
                WHEN 'low' THEN 3 ELSE 4 END,
              detected_at, finding_id
     LIMIT $5 OFFSET $6
"""

_INSERT_ANALYSIS: Final = """
    INSERT INTO run_analyses (tenant_id, run_id, claims, coverage, language)
         VALUES ($1::uuid, $2, $3::jsonb, $4::jsonb, $5)
    ON CONFLICT (tenant_id, run_id) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

# `generated_at` is `created_at` because the row is written once (`ON CONFLICT DO NOTHING`), so
# the insert time IS when the Analyzer's output was recorded. `Analysis.generated_at` is required:
# a query that omitted it made every analysis read a validation error, i.e. a 500.
_GET_ANALYSIS: Final = """
    SELECT tenant_id::text AS tenant_id, run_id, claims, coverage, language,
           created_at AS generated_at
      FROM run_analyses
     WHERE tenant_id = $1::uuid AND run_id = $2
"""

# The document's most recently STARTED analysed run, through `runs -> jobs -> document_id` --
# the same join the erasure specs and `PostgresRunAccess` take. Ordered by `started_at` rather
# than by the analysis row, because the question is "what did the latest run conclude", and a
# re-analysis of an older run must not outrank a newer run's answer.
_GET_ANALYSIS_FOR_DOCUMENT: Final = """
    SELECT a.tenant_id::text AS tenant_id, a.run_id, a.claims, a.coverage, a.language,
           a.created_at AS generated_at
      FROM run_analyses a
      JOIN runs r ON r.tenant_id = a.tenant_id AND r.run_id = a.run_id
      JOIN jobs j ON j.tenant_id = r.tenant_id AND j.job_id = r.job_id
     WHERE a.tenant_id = $1::uuid AND j.document_id = $2
     ORDER BY r.started_at DESC
     LIMIT 1
"""


def _json_arg(value: Any) -> str:
    """A model (or list of models) as the JSON string asyncpg binds to `jsonb`.

    `mode="json"` matters: `datetime` and `Enum` have no JSON representation of their own, and
    the default dump would hand asyncpg objects it cannot encode.
    """
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    if isinstance(value, (list, tuple)):
        return json.dumps(
            [
                item.model_dump(mode="json") if isinstance(item, BaseModel) else item
                for item in value
            ]
        )
    return json.dumps(value)


def _loads(value: Any) -> Any:
    """asyncpg returns `jsonb` as text unless a codec is installed. Accept either."""
    return json.loads(value) if isinstance(value, (str, bytes)) else value


class PostgresReportRepository:
    """`report_versions` — the report a run produced, newest version wins.

    Replaces `InMemoryReportRepository`, provisional because the table did not exist. Writes go
    through `add_version`, which is append-only by grant: there is no UPDATE privilege, so a
    correction is a new version rather than an edit of the record of what was said before.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def add_version(
        self,
        *,
        tenant_id: str,
        run_id: str,
        report: Report,
        version: int = 1,
        origin: str = "generated",
        parent_version: int | None = None,
        decisions: Sequence[Any] = (),
    ) -> None:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _INSERT_REPORT_VERSION,
                tenant_id,
                run_id,
                version,
                origin,
                parent_version,
                _json_arg(report),
                _json_arg(list(decisions)),
            )
        _recheck(tenant_id, rows)

    async def get(self, *, filters: Mapping[str, Any]) -> Report | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_GET_REPORT, tenant_id, str(filters.get("run_id", "")))
        _recheck(tenant_id, rows)
        return Report.model_validate(_loads(rows[0]["report"])) if rows else None


_VERSION_COLUMNS: Final = """
    tenant_id::text AS tenant_id, run_id, version, origin, parent_version, report, decisions,
    created_at, restored_from, decided_by, reason_key, note, patch_id
"""

_APPEND_REPORT_VERSION: Final = """
    INSERT INTO report_versions
           (tenant_id, run_id, version, origin, parent_version, report, decisions, created_at,
            restored_from, decided_by, reason_key, note, patch_id)
         VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8, $9, $10, $11, $12, $13)
    ON CONFLICT (tenant_id, run_id, version) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

_LIST_REPORT_VERSIONS: Final = f"""
    SELECT {_VERSION_COLUMNS}
      FROM report_versions
     WHERE tenant_id = $1::uuid AND run_id = $2
     ORDER BY version
"""

_HEAD_REPORT_VERSION: Final = f"""
    SELECT {_VERSION_COLUMNS}
      FROM report_versions
     WHERE tenant_id = $1::uuid AND run_id = $2
     ORDER BY version DESC
     LIMIT 1
"""

_GET_REPORT_VERSION: Final = f"""
    SELECT {_VERSION_COLUMNS}
      FROM report_versions
     WHERE tenant_id = $1::uuid AND run_id = $2 AND version = $3
"""


def _as_report_version(row: Mapping[str, Any]) -> ReportVersion:
    """One `report_versions` row as the editor's model.

    Version 1 is written by the run-outputs route through `PostgresReportRepository.add_version`
    with `decisions = []`. The editor's version 1 has every section `pending`
    (`jobs.patches.initial_version`), so an empty decision list is read as exactly that rather
    than as "no section exists" - the two writers then agree without either knowing the other.
    """
    report = Report.model_validate(_loads(row["report"]))
    decisions = _loads(row["decisions"]) or []
    if not decisions and row["origin"] == "generated":
        decisions = [{"section_id": section.section_id} for section in report.sections]
    return ReportVersion.model_validate(
        {
            "run_id": row["run_id"],
            "version": row["version"],
            "origin": row["origin"],
            "report": report,
            "decisions": decisions,
            "created_at": row["created_at"],
            "parent_version": row["parent_version"],
            "restored_from": row["restored_from"],
            "decided_by": row["decided_by"],
            "reason_key": row["reason_key"],
            "note": row["note"],
            "patch_id": row["patch_id"],
        }
    )


class PostgresReportVersionRepository:
    """`jobs.patches` over `report_versions` (attribution columns from `0021`).

    Same contract as `InMemoryReportVersionRepository`: versions are appended, never replaced. The
    primary key `(tenant_id, run_id, version)` is the race guard - two reviewers patching the same
    head both compute `head + 1`, one insert lands, the other returns no row and is a `409`, which
    the editor shows as "the report moved on". The table has no UPDATE grant, so a version cannot be
    edited after the fact even by a bug here.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def append(self, *, filters: Mapping[str, Any], version: ReportVersion) -> None:
        tenant_id = _scoped_tenant(filters)
        run_id = str(filters.get("run_id", ""))
        if version.run_id != run_id:
            raise Conflict("the version names another run", run_id=run_id, version=version.version)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _APPEND_REPORT_VERSION,
                tenant_id,
                run_id,
                version.version,
                version.origin.value,
                version.parent_version,
                _json_arg(version.report),
                _json_arg(list(version.decisions)),
                version.created_at,
                version.restored_from,
                version.decided_by,
                version.reason_key,
                version.note,
                version.patch_id,
            )
        _recheck(tenant_id, rows)
        if not rows:
            raise Conflict(
                "that report version already exists", run_id=run_id, version=version.version
            )

    async def head(self, *, filters: Mapping[str, Any]) -> ReportVersion | None:
        rows = await self._fetch(_HEAD_REPORT_VERSION, filters)
        return _as_report_version(rows[0]) if rows else None

    async def get(self, *, filters: Mapping[str, Any], version: int) -> ReportVersion | None:
        rows = await self._fetch(_GET_REPORT_VERSION, filters, int(version))
        return _as_report_version(rows[0]) if rows else None

    async def list(self, *, filters: Mapping[str, Any]) -> list[ReportVersion]:
        rows = await self._fetch(_LIST_REPORT_VERSIONS, filters)
        return [_as_report_version(row) for row in rows]

    async def _fetch(self, query: str, filters: Mapping[str, Any], *extra: Any) -> Sequence[Any]:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(query, tenant_id, str(filters.get("run_id", "")), *extra)
        return _recheck(tenant_id, rows)


# `requested_by_user_id` is the subject-erasure key, resolved here like `_USER_SURROGATE` (with
# the principal in $7): an erasure binds the `users.user_id` uuid, never the forwarded name, and
# the name stops resolving once that erasure anonymises the `users` row. An unknown principal
# yields NULL, which the NOT NULL column refuses.
_INSERT_EXPORT: Final = """
    INSERT INTO export_artifacts (
        tenant_id, export_id, run_id, format, locale, correlation_id,
        requested_by, requested_by_user_id, requested_roles, acl_version, corpus_id
    ) VALUES ($1::uuid, $2, $3, $4, $5, $6, $7,
              (SELECT u.user_id FROM users u
                WHERE u.tenant_id = $1::uuid AND u.external_subject = $7 AND u.erased_at IS NULL),
              $8::text[], $9, $10)
    ON CONFLICT (tenant_id, export_id) DO NOTHING
 RETURNING tenant_id::text AS tenant_id
"""

_DELETE_REQUESTED_EXPORT: Final = """
    DELETE FROM export_artifacts
     WHERE tenant_id = $1::uuid AND export_id = $2 AND state = 'queued'
"""

_EXPORT_COLUMNS: Final = """
           tenant_id::text AS tenant_id, export_id, run_id, format, locale, correlation_id,
           requested_by, requested_roles, acl_version, corpus_id, state, failure_code, attempt,
           lease_holder, lease_expires_at, media_type, byte_size, content_hash, expires_at
"""

_GET_EXPORT_ROW: Final = f"""
    SELECT {_EXPORT_COLUMNS}
      FROM export_artifacts
     WHERE tenant_id = $1::uuid AND export_id = $2
"""

_GET_EXPORT_ARTIFACT: Final = """
    SELECT tenant_id::text AS tenant_id, manifest, content
      FROM export_artifacts
     WHERE tenant_id = $1::uuid AND export_id = $2 AND state = 'succeeded'
       AND content IS NOT NULL AND expires_at > now()
"""

# Check-and-take in one statement, under the row lock: a second worker sees the live lease.
_CLAIM_EXPORT: Final = """
    UPDATE export_artifacts
       SET state = 'running', attempt = $3, lease_holder = $4,
           lease_expires_at = now() + make_interval(secs => $5)
     WHERE tenant_id = $1::uuid AND export_id = $2
       AND (state = 'queued'
            OR (state = 'running' AND (lease_expires_at IS NULL OR lease_expires_at <= now())))
 RETURNING tenant_id::text AS tenant_id
"""

_PUT_EXPORT_ARTIFACT: Final = """
    UPDATE export_artifacts
       SET manifest = $3::jsonb, content = $4, media_type = $5, byte_size = $6, content_hash = $7
     WHERE tenant_id = $1::uuid AND export_id = $2 AND content IS NULL
 RETURNING tenant_id::text AS tenant_id
"""

_FINISH_EXPORT: Final = """
    UPDATE export_artifacts
       SET state = CASE WHEN $3 THEN 'failed' ELSE 'succeeded' END,
           failure_code = CASE WHEN $3 THEN COALESCE($4, 'export_failed') ELSE NULL END,
           lease_holder = NULL, lease_expires_at = NULL, finished_at = now()
     WHERE tenant_id = $1::uuid AND export_id = $2 AND state IN ('queued', 'running')
       AND ($3 OR content IS NOT NULL)
 RETURNING tenant_id::text AS tenant_id
"""

# The export's job row settles with it, so `GET /jobs/{id}` stops reading `queued` for ever.
_FINISH_EXPORT_JOB: Final = """
    UPDATE jobs
       SET state = CASE WHEN $3 THEN 'failed' ELSE 'succeeded' END,
           error_code = CASE WHEN $3 THEN COALESCE($4, 'export_failed') ELSE NULL END,
           finished_at = now()
     WHERE tenant_id = $1::uuid AND job_id = $2 AND state IN ('queued', 'running')
"""


class PostgresExportStore:
    """`export_artifacts` (0022): ledger, artefact and requester snapshot for one export.

    Every statement binds the tenant, and every read is re-checked through `_recheck`. The worker
    never reaches this table: `/internal/v1/exports` calls these methods on its behalf.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def insert_requested(
        self,
        *,
        tenant_id: str,
        export_id: str,
        run_id: str,
        format: str,
        locale: str,
        correlation_id: str,
        requested_by: str,
        requested_roles: Sequence[str],
        acl_version: str,
        corpus_id: str,
    ) -> None:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _INSERT_EXPORT,
                tenant_id,
                export_id,
                run_id,
                format,
                locale,
                correlation_id,
                requested_by,
                list(requested_roles),
                acl_version,
                corpus_id,
            )
        _recheck(tenant_id, rows)
        if not rows:
            raise Conflict("that export already exists", export_id=export_id)

    async def delete_requested(self, *, tenant_id: str, export_id: str) -> None:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            await connection.execute(_DELETE_REQUESTED_EXPORT, tenant_id, export_id)

    async def snapshot(self, *, filters: Mapping[str, Any]) -> dict[str, Any] | None:
        rows = await self._fetch(_GET_EXPORT_ROW, filters)
        return dict(rows[0]) if rows else None

    async def get(self, *, filters: Mapping[str, Any]) -> StoredExport | None:
        rows = await self._fetch(_GET_EXPORT_ARTIFACT, filters)
        if not rows:
            return None
        manifest = rows[0]["manifest"]
        if isinstance(manifest, str):
            manifest = json.loads(manifest)
        return StoredExport(manifest=manifest, content=bytes(rows[0]["content"]))

    async def status_of(self, *, filters: Mapping[str, Any]) -> str | None:
        rows = await self._fetch(_GET_EXPORT_ROW, filters)
        return _export_status(rows[0]["state"], rows[0]["failure_code"]) if rows else None

    async def claim(self, *, tenant_id: str, export_id: str, attempt: int, holder: str) -> str:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            taken = await connection.fetch(
                _CLAIM_EXPORT, tenant_id, export_id, attempt, holder, float(EXPORT_LEASE_SECONDS)
            )
            _recheck(tenant_id, taken)
            if taken:
                return "claimed"
            rows = await connection.fetch(_GET_EXPORT_ROW, tenant_id, export_id)
        _recheck(tenant_id, rows)
        if not rows:
            return "unknown"
        return "settled" if rows[0]["state"] in {"succeeded", "failed"} else "leased"

    async def put_artifact(
        self,
        *,
        tenant_id: str,
        export_id: str,
        manifest: Mapping[str, Any],
        content: bytes,
        media_type: str,
        byte_size: int,
        content_hash: str,
    ) -> str:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            stored = await connection.fetch(
                _PUT_EXPORT_ARTIFACT,
                tenant_id,
                export_id,
                json.dumps(dict(manifest), default=str),
                content,
                media_type,
                byte_size,
                content_hash,
            )
            _recheck(tenant_id, stored)
            if stored:
                return "stored"
            rows = await connection.fetch(_GET_EXPORT_ROW, tenant_id, export_id)
        _recheck(tenant_id, rows)
        if not rows:
            return "unknown"
        # Already written: idempotent for the same bytes, refused for different ones.
        return "same" if rows[0]["content_hash"] == content_hash else "conflict"

    async def finish(
        self, *, tenant_id: str, export_id: str, failed: bool, failure_code: str | None
    ) -> bool:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            settled = await connection.fetch(
                _FINISH_EXPORT, tenant_id, export_id, failed, failure_code
            )
            _recheck(tenant_id, settled)
            if settled:
                await connection.execute(
                    _FINISH_EXPORT_JOB, tenant_id, export_id, failed, failure_code
                )
                return True
            rows = await connection.fetch(_GET_EXPORT_ROW, tenant_id, export_id)
        _recheck(tenant_id, rows)
        if not rows:
            return False
        if rows[0]["state"] in {"succeeded", "failed"}:
            return True
        raise Conflict("an export cannot succeed without its artefact", export_id=export_id)

    async def _fetch(self, query: str, filters: Mapping[str, Any]) -> Sequence[Any]:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(query, tenant_id, str(filters.get("export_id", "")))
        return _recheck(tenant_id, rows)


class PostgresFindingRepository:
    """`findings` — the typed problems a run raised, severity-ordered for the Audit Center."""

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def add(self, tenant_id: str, run_id: str, *findings: Finding) -> None:
        if not findings:
            return
        async with _tenant_scope(self._pool, tenant_id) as connection:
            for finding in findings:
                rows = await connection.fetch(
                    _INSERT_FINDING,
                    tenant_id,
                    finding.finding_id,
                    run_id,
                    finding.type.value,
                    finding.severity.value,
                    finding.status.value,
                    finding.summary_key,
                    finding.resolution_key,
                    finding.summary,
                    finding.resolution_note,
                    _json_arg(list(finding.evidence)),
                    _json_arg(list(finding.claim_ids)),
                    finding.confidence,
                    finding.detected_by.value,
                    finding.detected_at,
                    finding.requires_human_review,
                    finding.review_record_id,
                    finding.resolved_at,
                )
                _recheck(tenant_id, rows)

    async def list(
        self,
        *,
        filters: Mapping[str, Any],
        severity: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        tenant_id = _scoped_tenant(filters)
        offset = _cursor_offset(cursor)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _LIST_FINDINGS,
                tenant_id,
                str(filters.get("run_id") or ""),
                severity,
                status,
                # One row beyond the page, so "is there a next page" is answered by the query
                # rather than by a second count that could disagree with it.
                limit + 1,
                offset,
            )
        _recheck(tenant_id, rows)
        more = len(rows) > limit
        page = [_as_finding(row) for row in rows[:limit]]
        return {"items": page, "next_cursor": str(offset + limit) if more else None}


class PostgresAnalysisRepository:
    """`run_analyses` — the Analyzer's claims and coverage for one run, written once."""

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def add(self, tenant_id: str, analysis: Analysis) -> None:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _INSERT_ANALYSIS,
                tenant_id,
                analysis.run_id,
                _json_arg(list(analysis.claims)),
                _json_arg(analysis.coverage),
                analysis.language,
            )
        _recheck(tenant_id, rows)

    async def get(self, *, filters: Mapping[str, Any]) -> Analysis | None:
        """By run, or -- when the caller names a document instead -- by its latest analysed run.

        `/documents/{id}/analysis` has no run to name: no endpoint links a document to its most
        recent run, and a client that guessed one would present the guess as the document's
        state. The join is therefore made here, inside the tenant scope, where the ACL and the
        RLS policy already apply.
        """
        tenant_id = _scoped_tenant(filters)
        document_id = str(filters.get("document_id") or "")
        run_id = str(filters.get("run_id") or "")
        query = _GET_ANALYSIS if run_id else _GET_ANALYSIS_FOR_DOCUMENT
        key = run_id or document_id
        if not key:
            return None
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(query, tenant_id, key)
        _recheck(tenant_id, rows)
        if not rows:
            return None
        row = rows[0]
        return Analysis.model_validate(
            {
                "run_id": row["run_id"],
                "claims": _loads(row["claims"]),
                "coverage": _loads(row["coverage"]),
                "language": row["language"],
                "generated_at": row["generated_at"],
            }
        )


def _as_finding(row: Mapping[str, Any]) -> Finding:
    return Finding.model_validate(
        {
            "finding_id": row["finding_id"],
            "type": row["type"],
            "severity": row["severity"],
            "status": row["status"],
            "summary_key": row["summary_key"],
            "resolution_key": row["resolution_key"],
            "summary": row["summary"],
            "resolution_note": row["resolution_note"],
            "evidence": _loads(row["evidence"]),
            "claim_ids": _loads(row["claim_ids"]),
            "confidence": row["confidence"],
            "detected_by": row["detected_by"],
            "detected_at": row["detected_at"],
            "requires_human_review": row["requires_human_review"],
            "review_record_id": row["review_record_id"],
            "resolved_at": row["resolved_at"],
        }
    )


class PostgresRunAccess:
    """`run_access_provider` over `runs -> jobs -> documents`, with `document_acl` alongside.

    Until this existed the provider returned `documents=()`, and
    `realtime.authorization._decide` denies on an empty tuple — so **every** subscribe was
    refused `acl_denied` and the entire realtime surface was unreachable: the SSE route, the
    WebSocket, `GET /runs/{id}`, the review route and the report route. Four teammates' work sat
    behind this one join. It was recorded as "the fail-closed direction", which was true and
    incomplete: it was also simply broken.

    **Why a partial result must refuse rather than authorise.** `_decide` iterates the documents
    it is handed and denies if any one fails. Hand it a subset and it authorises against the
    subset — so a caller who may read one of a run's three documents would be allowed to
    subscribe to all three. An incomplete join therefore fails *open*, not closed, which is the
    opposite of what it looks like. Two defences:

    * every join after `runs` is a LEFT JOIN, so a document with no grant row comes back with no
      grants and denies, instead of vanishing from the set;
    * `jobs` has one `document_id` column, so a run naming several documents cannot be recorded
      completely. `JobRecord.document_count` carries how many were named, so the gap is visible
      in the row rather than inferred. The real fix is a `run_documents` table, requested from
      teammate B.

    **Paths this join does NOT cover.** Each one makes the set smaller, and a smaller set is a
    *wider* grant, so none of these is safe to leave implicit. Recorded here rather than
    discovered later, because every one of them looks exactly like the bug this class fixed:

    1. **A run naming several documents — closed, by an interim guard upstream.** `agent.runs`
       permits `document_ids` up to 100 and `jobs` has one column, so only the first could be
       recorded, and this provider would then authorise against a subset. That *was* the live
       over-grant. It is now refused at creation instead: `jobs.service.create_job` rejects a job
       naming more than one document (`document_set_not_recordable`), so every persisted run
       names at most one and the set this join returns is complete by construction. The guard is
       upstream rather than here because refusing at read time needs the count persisted and no
       column holds it — `JobRecord.document_count` never reaches the database. **`run_documents`
       removes the need for the guard** and turns multi-document runs from refused into working;
       until then the invariant is structural, which is stronger than a check.
    2. **A corpus-scoped run.** An agent run carries `corpus_id`, and retrieval over a corpus
       touches documents nobody enumerated at creation time. The join cannot see them even in
       principle; only a post-retrieval re-check can, which is `worker-agent`'s
       `assert_export_allowed`/retrieval ACL and not this adapter's job.
    3. **A re-run or a retry under a new job id.** `runs.job_id` points at one job; a run
       re-queued under a different job row would resolve through whichever job the `runs` row
       names, so a document added on the second attempt is invisible.
    4. **A document reached through a derived artefact.** An export's sources are recorded in its
       manifest, not in `jobs`; that path is authorised separately by
       `documents.service.assert_sources_readable`, which is why it exists.
    5. **`review_required`.** Not in the schema at all. Defaulted to True here, which is the
       conservative direction, so a report read demands a recorded human decision.

    Items 2 and 4 are correct-by-design: those documents are authorised where they are actually
    resolved. Items 1 and 3 are gaps in what is *persisted*, and both close with a
    `run_documents` table.
    """

    __slots__ = ("_pool", "_rights_repository")

    def __init__(self, pool: Any, *, rights_repository: Any) -> None:
        self._pool = pool
        self._rights_repository = rights_repository

    async def __call__(self, context: Any, run_id: str) -> RunAccess | None:
        tenant_id = str(context.tenant_id)
        rows = await self._pool.fetch(_RUN_ACCESS, tenant_id, run_id)
        if not rows:
            # No run, or another tenant's. The caller is told "not found" either way.
            return None

        run_state = str(rows[0]["run_state"])
        documents: list[AclRecord] = []
        for row in rows:
            if not row["document_id"]:
                # The run's job names no document. Nothing to authorise against, so nothing is
                # authorised; the empty set below denies.
                continue
            record = AclRecord(
                resource_id=str(row["document_id"]),
                tenant_id=tenant_id,
                corpus_id=str(row["corpus_id"] or ""),
                # No grant row -> no acl_version to match -> stale -> deny. The document
                # stays in the set so that denial actually happens.
                acl_version=str(row["acl_version"] or ""),
                state=resource_state_of(row),
                sensitivity=Sensitivity.resolve(row["sensitivity"]),
                principals=frozenset(row["principals"] or ()),
                roles_allowed=frozenset(
                    _role_or_none(value) for value in (row["roles_allowed"] or ())
                )
                - {None},  # type: ignore[arg-type]
                rag_enabled=bool(row["rag_enabled"]),
            )
            documents.append(
                await _apply_privacy_flags(record, rights_repository=self._rights_repository)
            )
        if not documents:
            _log.warn(
                "run_access.no_documents",
                run_id=run_id,
                tenant_id=tenant_id,
                reason_code="run_names_no_document",
            )
        return RunAccess(
            run_id=run_id,
            tenant_id=tenant_id,
            documents=tuple(documents),
            # `runs` records no review requirement, so this cannot be read from the schema.
            # True is the conservative answer: it makes `assert_review_satisfied` demand a
            # recorded human decision before a report may be read. False would skip a review
            # that policy imposed, which is the one direction that must never be guessed.
            review_required=True,
            terminal=run_state not in _LIVE_RUN_STATES,
        )


def _role_or_none(value: object) -> Role | None:
    """An unrecognised role name grants nothing rather than raising: least privilege by default,
    and the same rule `identity.parse_roles` applies to a forwarded group."""
    try:
        return Role(str(value).strip().lower())
    except ValueError:
        return None


def default_run_access(repository: InMemoryRunRepository) -> Any:
    """`run_access_provider`: the callable `realtime.ws_router._run_access` expects.

    Its absence alone took six of eleven business routes out with `missing_adapter`. The ACL facts
    it returns come from the run's documents, because a subscription must not outlive the ACL of
    what the run reads — and a run with no readable document yields an empty `documents`, which
    `authorization._decide` denies on rather than defaulting to allow. Provisional with the
    repository it reads: once `runs` can be joined to the documents a run touched, this returns
    their real `AclRecord`s.
    """

    async def provide(context: Any, run_id: str) -> RunAccess | None:
        run = await repository.get(filters={"tenant_id": str(context.tenant_id), "run_id": run_id})
        if run is None:
            return None
        return RunAccess(
            run_id=run_id,
            tenant_id=str(context.tenant_id),
            documents=(),
            review_required=run.review_required,
            terminal=run.state in _TERMINAL_RUN_STATES,
        )

    return provide


async def open_pool(settings: Settings) -> Any:
    """Create the asyncpg pool from the DSN the settings only *reference*.

    `settings.db_dsn` is a `SecretRef`: the value is read here, handed to asyncpg, and never
    stored on a field, logged, or put in an exception message.
    """
    try:
        import asyncpg
    except ModuleNotFoundError as exc:
        raise InternalError(
            "no database driver is installed", reason_code="missing_driver"
        ) from exc

    dsn = settings.db_dsn.resolve()
    # SQLAlchemy-style driver suffixes are a migrations-layer concern; asyncpg wants plain libpq.
    dsn = dsn.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    return await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=settings.db_pool_size,
        timeout=DEFAULT_POOL_TIMEOUT_SECONDS,
        command_timeout=settings.db_statement_timeout_ms / 1000,
    )


# --- the SQL repositories -----------------------------------------------------------------------
# Two controls, in this order, on every statement below.
#
# 1. `tenant_id` is bound **in the statement**. That is the primary control and it is written out
#    even where it looks redundant, because it is the only one that holds regardless of role,
#    session state or policy definition.
# 2. The RLS GUC is set per transaction, as a backstop. This is not decoration: the policies are
#    FORCEd and deny by default, and the `docagent_api` role is NOT a superuser, so a statement
#    that never set `docagent.tenant_id` returns zero rows in production. The dev role *is* a
#    superuser and bypasses RLS entirely, which means a repository leaning on the policy alone
#    passes every local check and denies everything once deployed. `set_config(..., true)` is
#    transaction-local, so a pooled connection cannot carry one tenant's scope into the next
#    caller's query.
_SET_TENANT_GUC: Final = "SELECT set_config('docagent.tenant_id', $1::text, true)"


@asynccontextmanager
async def _tenant_scope(pool: Any, tenant_id: str) -> AsyncIterator[Any]:
    """One connection, one transaction, the tenant GUC bound for its duration."""
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute(_SET_TENANT_GUC, tenant_id)
        yield connection


def _scoped_tenant(filters: Mapping[str, Any]) -> str:
    """The repository's own tenant assertion, not the caller's.

    `policy.tenant.require_scoped` already runs in the service layer, and this repeats its first
    and most important check one layer lower on purpose: a helper that performs its own read
    deserves its own assertion. `require_scoped` itself needs a `RequestContext`, which a
    repository is deliberately not given — so what is re-asserted here is the part that does not
    need one. An unscoped filter raises instead of issuing a statement that would be bounded by
    nothing but RLS.
    """
    tenant_id = filters.get("tenant_id")
    if not tenant_id or not str(tenant_id).strip():
        raise TenantIsolationError(
            "repository query built without a tenant scope",
            tenant_id="",
            reason_code="unscoped_query",
        )
    return str(tenant_id)


def _recheck(tenant_id: str, rows: Sequence[Any]) -> Sequence[Any]:
    """Re-check the tenant on the result (CLAUDE.md section 2: before the read *and* after).

    Every read below selects `tenant_id::text`, so there is always something to compare. A row
    whose tenant differs cannot be returned to the caller even once, so this raises rather than
    filtering: a store that answered outside its scope is broken, and quietly dropping the row
    would hide that.
    """
    for row in rows:
        held = row["tenant_id"]
        if held is not None and str(held) != tenant_id:
            raise TenantIsolationError(
                "stored row does not belong to the querying tenant",
                tenant_id=tenant_id,
                reason_code="row_not_scoped",
            )
    return rows


# `documents.quarantine_state` is the *scan* vocabulary and `lifecycle_state` is the lifecycle
# one; `documents_readable_requires_clean_scan` ties them together, so the pair is derived here
# rather than stored twice by the caller. Unknown maps to "quarantined": fail closed.
_QUARANTINE_FOR_STATE: Final = {
    DocumentState.QUARANTINED: "quarantined",
    DocumentState.SCANNING: "scanning",
    DocumentState.REJECTED: "infected",
    DocumentState.ACCEPTED: "clean",
    DocumentState.EXTRACTING: "clean",
    DocumentState.READY: "clean",
    DocumentState.NEEDS_REVIEW: "clean",
    DocumentState.ERASED: "clean",
}

# A grant row that does not exist must deny, and `policy.acl.evaluate` step 4 compares
# `acl_version` by equality. "0" would be wrong here: `core.identity.INITIAL_ACL_VERSION` is "0",
# so a document with no grant row would start *matching* a fresh context. `acl_versions.version`
# is `>= 1` and rendered as digits, so a non-numeric sentinel can never equal a real version.
_NO_ACL_VERSION: Final = "no-acl"

# The owning principal is resolved to the `users` surrogate key inside the statement.
# `RequestContext.user_id` is an `external_subject` (pseudonymous, possibly an email in some
# deployments), never the uuid `users.user_id`, and the API has no other way to reach it:
# `PostgresTenantMemberships` deliberately returns tenant ids only. An unknown principal makes
# this subquery NULL, which the NOT NULL column refuses -- so an upload by a principal with no
# user row fails rather than being stored ownerless.
_USER_SURROGATE: Final = """
    (SELECT u.user_id FROM users u
      WHERE u.tenant_id = $1::uuid AND u.external_subject = $2 AND u.erased_at IS NULL)
"""

_DOCUMENT_READ_COLUMNS: Final = """
           d.tenant_id::text                         AS tenant_id,
           d.document_id                             AS document_id,
           d.corpus_id                               AS corpus_id,
           d.lifecycle_state                         AS lifecycle_state,
           d.sensitivity                             AS sensitivity,
           d.page_count                              AS page_count,
           -- Re-prefixed on the way out. The column is 32 raw octets; the application's
           -- representation is `sha256:<64 hex>` (documents/versions.py:HASH_PREFIX), and
           -- `is_content_hash` rejects a bare digest. Bare hex here would make a round trip
           -- through the database silently change the value's shape.
           'sha256:' || encode(d.content_sha256, 'hex')  AS content_hash,
           d.rag_enabled                             AS rag_enabled,
           d.created_at                              AS created_at,
           d.quarantine_state                        AS quarantine_state,
           d.is_processable                          AS is_processable,
           (d.erased_at IS NOT NULL)                 AS erased,
           a.acl_version                             AS acl_version,
           a.principals                              AS principals,
           a.roles_allowed                           AS roles_allowed,
           a.rag_enabled                             AS acl_rag_enabled
"""


# `documents.content_sha256` and `document_versions.content_sha256` are bytea, and both INSERTs
# wrap their parameter in `decode($n, 'hex')`. The application's representation is NOT bare hex:
# `documents/versions.py:content_hash` returns `sha256:<64 hex>`, a self-describing value that
# names its own algorithm. Feeding that straight to decode() fails on the first character -
#   asyncpg.exceptions.InvalidParameterValueError: invalid hexadecimal digit: "s"
# - which is a 500 on every upload that reaches storage. Nothing had reached storage before: the
# corpus gate refused each one earlier, so this sat behind a closed door until 0016 opened it.
#
# Validated rather than sliced. A silent `value[7:]` would turn a differently-prefixed or
# truncated hash into a short bytea, and `documents_sha256_length` would then reject the row with
# a constraint error that names the column but not the cause. This names the cause.
def _sha256_hex(value: str, *, document_id: str) -> str:
    """The bare 64-character hex of a `sha256:`-prefixed content hash."""
    bare = value[len(_HASH_PREFIX) :] if value.startswith(_HASH_PREFIX) else ""
    if len(bare) != 64 or not all(c in "0123456789abcdef" for c in bare):
        # The value itself is never logged: a content hash identifies a document.
        raise InternalError(
            "content hash is not a sha256 digest in the expected form",
            reason_code="content_hash_malformed",
            document_id=document_id,
        )
    return bare


_INSERT_DOCUMENT: Final = f"""
    INSERT INTO documents (
           tenant_id, document_id, owner_user_id, corpus_id, original_filename,
           mime_type, byte_size, content_sha256, page_count, sensitivity,
           lifecycle_state, quarantine_state, av_scanned_at, legal_basis, purpose,
           rag_enabled, current_version_no, storage_bucket, storage_key, created_at, updated_at)
    VALUES ($1::uuid, $3, {_USER_SURROGATE}, $4, NULL,
            $5, $6, decode($7, 'hex'), $8, $9,
            $10, $11,
            -- `documents_clean_needs_scan` requires a scan timestamp exactly when the scan came
            -- back clean, so the column is derived from the state rather than passed separately.
            -- The cast is load-bearing: inside a CASE whose other branch is NULL the parameter's
            -- type cannot be inferred from context, and PostgreSQL resolves it to `text` --
            -- "column av_scanned_at is of type timestamp with time zone but expression is of
            -- type text". A fake repository never sees it; the server refuses every insert.
            CASE WHEN $11 = 'clean' THEN $12::timestamptz ELSE NULL END, $13, $14,
            false, 1, $15, $16, $12::timestamptz, $12::timestamptz)
"""

# Every value comes from the `AclRecord` the caller already built; nothing is decided here.
# `documents/service.py:store_upload` says the grant "is a policy fact" and constructs it -
# depositor as the only principal, `roles_allowed` empty, rag off, `acl_version` taken from the
# request context. This statement persists that record and must not re-derive any of it: two
# places deciding one grant is how they drift.
#
# Why the record's values are the right ones, since this table had no writer at all before:
#   principals   = the depositor alone. `policy/acl.py:evaluate` step 6 allows on
#                  `user_id in principals` OR `roles_allowed & roles`, so putting the
#                  depositor's ROLE in `roles_allowed` would hand every editor in the tenant
#                  read access to every document anyone uploads.
#   acl_version  = the caller's context version. Step 4 denies a record whose version differs
#                  from the context, so any other value yields a row unreadable by the person
#                  who just uploaded it.
_INSERT_DOCUMENT_ACL: Final = """
    INSERT INTO document_acl (tenant_id, document_id, corpus_id, acl_version,
                              principals, roles_allowed, rag_enabled, updated_by_user_id)
         VALUES ($1::uuid, $2, $3, $4, $5::text[], $6::text[], $7, NULL)
    ON CONFLICT (tenant_id, document_id) DO NOTHING
"""


_INSERT_VERSION: Final = f"""
    INSERT INTO document_versions (
           tenant_id, document_id, version_no, version_id, status,
           content_sha256, byte_size, page_count, created_by_user_id, created_at)
    VALUES ($1::uuid, $3, 1, $4, $5, decode($6, 'hex'), $7, $8, {_USER_SURROGATE}, $9)
"""

_GET_DOCUMENT: Final = f"""
    SELECT {_DOCUMENT_READ_COLUMNS}
      FROM documents d
      LEFT JOIN document_acl a
        ON a.tenant_id = d.tenant_id AND a.document_id = d.document_id
     WHERE d.tenant_id = $1::uuid
       AND d.document_id = $2
       AND ($3::text IS NULL OR d.corpus_id = $3)
       AND ($4::text IS NULL OR d.lifecycle_state = $4)
"""

# `OFFSET` rather than a keyset cursor, to keep the opaque-cursor contract the in-memory
# repository established (`DocumentListQuery.cursor` is an opaque string the client echoes back).
# Bounded by `limit <= 100` from the query model, so the scan cannot grow without bound.
_LIST_DOCUMENTS: Final = f"""
    SELECT {_DOCUMENT_READ_COLUMNS}
      FROM documents d
      LEFT JOIN document_acl a
        ON a.tenant_id = d.tenant_id AND a.document_id = d.document_id
     WHERE d.tenant_id = $1::uuid
       AND ($2::text IS NULL OR d.corpus_id = $2)
       AND ($3::text IS NULL OR d.lifecycle_state = $3)
     ORDER BY d.created_at DESC, d.document_id
     LIMIT $4 OFFSET $5
"""

_LIST_VERSIONS: Final = """
    SELECT v.tenant_id::text                         AS tenant_id,
           v.document_id                             AS document_id,
           v.version_id                              AS version_id,
           -- Re-prefixed on the way out. The column is 32 raw octets; the application's
           -- representation is `sha256:<64 hex>` (documents/versions.py:HASH_PREFIX), and
           -- `is_content_hash` rejects a bare digest. Bare hex here would make a round trip
           -- through the database silently change the value's shape.
           'sha256:' || encode(v.content_sha256, 'hex')  AS content_hash,
           v.created_at                              AS created_at,
           v.ir_storage_key                          AS ir_object_ref,
           -- Re-prefixed exactly like content_hash above, and for the same reason.
           CASE WHEN v.ir_sha256 IS NULL THEN NULL
                ELSE 'sha256:' || encode(v.ir_sha256, 'hex') END AS ir_sha256,
           (SELECT p.version_id FROM document_versions p
             WHERE p.tenant_id = v.tenant_id
               AND p.document_id = v.document_id
               AND p.version_no = v.supersedes_version_no) AS supersedes
      FROM document_versions v
     WHERE v.tenant_id = $1::uuid
       AND v.document_id = $2
       AND ($3::text IS NULL OR v.version_id = $3)
     ORDER BY v.version_no
"""

_RECORD_OCR_DOCUMENT: Final = """
    UPDATE documents
       SET lifecycle_state = $3,
           page_count = COALESCE($4, page_count),
           updated_at = now()
     WHERE tenant_id = $1::uuid
       AND document_id = $2
 RETURNING tenant_id::text AS tenant_id
"""

# A success can now reach 'ready', because the missing input arrived: the worker always computed
# the digest of the IR bytes it wrote, `OcrResult` simply forbade the field and the API threw it
# away. `document_versions_ready_needs_ir` requires `ir_storage_key` AND `ir_sha256` for 'ready',
# and both are bound here.
#
# The promotion is still CONDITIONAL on having them, which is the part that must not be lost: a
# result with no digest leaves `status` alone rather than claiming readability, so the CHECK is
# satisfied by evidence and never by a zero hash or a relaxed constraint. A failure still wins
# over a success -- `error_code` is tested first -- and reads continue to drive off
# `documents.lifecycle_state`.
_RECORD_OCR_VERSION: Final = """
    UPDATE document_versions
       SET status = CASE
                      WHEN $5::text IS NOT NULL THEN 'ocr_failed'
                      WHEN COALESCE($6, ir_storage_key) IS NOT NULL
                       AND COALESCE($7::bytea, ir_sha256) IS NOT NULL THEN 'ready'
                      ELSE status
                    END,
           page_count = COALESCE($4, page_count),
           ir_storage_key = COALESCE($6, ir_storage_key),
           ir_sha256 = COALESCE($7::bytea, ir_sha256)
     WHERE tenant_id = $1::uuid
       AND document_id = $2
       AND ($3::text IS NULL OR version_id = $3)
"""


def _ir_digest_bytes(ir_sha256: str | None) -> bytes | None:
    """`sha256:<64 hex>` -> the 32 raw bytes the column holds, or None.

    `document_versions_ir_sha256_length` requires exactly 32 octets, so a malformed value is
    returned as None rather than padded or truncated: the version then stays un-promoted, which
    is the fail-closed reading. `OcrResult.ir_sha256` already constrains the shape, so this is
    the second check, not the first.
    """
    if not ir_sha256:
        return None
    _, _, hex_digest = ir_sha256.partition("sha256:")
    if len(hex_digest) != 64:
        return None
    try:
        return bytes.fromhex(hex_digest)
    except ValueError:
        return None


def _as_document_row(row: Mapping[str, Any]) -> DocumentRow:
    """One joined row -> `DocumentRow`. The ACL half is built from `document_acl`, the metadata
    half from `documents`, and the readable state from `resource_state_of` so the database's
    generated `is_processable` is what decides readability rather than anything a caller asserted.
    """
    state = DocumentState(row["lifecycle_state"])
    metadata = Document(
        document_id=row["document_id"],
        corpus_id=row["corpus_id"],
        state=state,
        sensitivity=Sensitivity(row["sensitivity"]),
        page_count=row["page_count"],
        content_hash=row["content_hash"],
        needs_review=state is DocumentState.NEEDS_REVIEW,
        created_at=row["created_at"],
        rag_enabled=bool(row["rag_enabled"]),
    )
    acl = AclRecord(
        resource_id=row["document_id"],
        tenant_id=row["tenant_id"],
        corpus_id=row["corpus_id"],
        acl_version=row["acl_version"] or _NO_ACL_VERSION,
        state=resource_state_of(row),
        sensitivity=Sensitivity(row["sensitivity"]),
        principals=frozenset(row["principals"] or ()),
        # An unrecognised role name is dropped, not carried: a role this build does not know
        # cannot be matched against the caller's roles, so dropping it can only ever deny.
        roles_allowed=frozenset(
            Role(name) for name in (row["roles_allowed"] or ()) if name in _ROLE_VALUES
        ),
        rag_enabled=bool(row["acl_rag_enabled"]),
    )
    return DocumentRow(acl=acl, metadata=metadata)


async def _apply_privacy_flags(record: AclRecord, *, rights_repository: Any) -> AclRecord:
    """Apply the tenant-scoped open-rights effect before any ACL evaluation or post-check."""
    try:
        effects = await restriction_for_object(
            tenant_id=str(record.tenant_id),
            document_id=str(record.resource_id),
            repository=rights_repository,
        )
    except Exception as exc:
        _log.error(
            "composition.document_restriction.unavailable",
            document_id=record.resource_id,
            reason_code="restriction_unavailable",
        )
        raise InternalError(
            "the restriction register could not be read",
            reason_code="restriction_unavailable",
            document_id=record.resource_id,
        ) from exc
    return with_privacy_flags(record, access_blocked=effects.access_blocked, frozen=effects.frozen)


_ROLE_VALUES: Final = frozenset(role.value for role in Role)


class PostgresDocumentRepository:
    """`DocumentRepository` over `documents` x `document_versions` x `document_acl`.

    Replaces the in-process list, which lost every upload on restart and was never shared between
    web workers. Three things are worth knowing before changing it:

    * **The filename column is written NULL, explicitly.** `documents.original_filename` is
      nullable precisely so this plane can decline it; passing the value through would store
      personal data the logging layer forbids by field name.
    * **`insert` is one transaction.** The document row and its first version land together or
      not at all; a committed document with no version is a row no reader can resolve.
    * **A document with no legal basis is unreadable, and that is the rule, not a gap.**
      `documents.is_processable` is generated as clean-scan AND legal basis AND purpose AND not
      erased, and `resource_state_of` maps a false value to `QUARANTINED`. So a corpus with no
      recorded basis yields documents nothing can read -- CLAUDE.md section 4, enforced by the
      schema rather than by a check someone has to remember.
    """

    __slots__ = ("_document_bucket", "_pool", "_quarantine_bucket", "_rights_repository")

    def __init__(
        self,
        pool: Any,
        *,
        document_bucket: str,
        quarantine_bucket: str,
        rights_repository: Any,
    ) -> None:
        self._pool = pool
        self._document_bucket = document_bucket
        self._quarantine_bucket = quarantine_bucket
        self._rights_repository = rights_repository

    async def insert(self, record: NewDocument) -> None:
        metadata = record.row.metadata
        state = metadata.state
        quarantine = _QUARANTINE_FOR_STATE.get(state, "quarantined")
        if record.mime_type is None or record.byte_size is None:
            # Both columns are NOT NULL and neither is derivable. Refusing is the only honest
            # branch: a placeholder media type would be a fact about the document that nothing
            # measured, stored in the column other services route on.
            raise InternalError(
                "document record carries no validated media type or size",
                reason_code="document_facts_missing",
                document_id=metadata.document_id,
            )
        # A document that has not been cleared stays in the quarantine bucket. The bucket follows
        # the scan, so releasing a document is a deliberate move between buckets rather than a
        # flag change on a row that readers already point at.
        bucket = self._document_bucket if quarantine == "clean" else self._quarantine_bucket
        async with _tenant_scope(self._pool, record.tenant_id) as connection:
            await connection.execute(
                _INSERT_DOCUMENT,
                record.tenant_id,
                record.owner_principal,
                metadata.document_id,
                record.corpus_id,
                record.mime_type,
                record.byte_size,
                _sha256_hex(metadata.content_hash, document_id=metadata.document_id),
                metadata.page_count,
                metadata.sensitivity.value,
                state.value,
                quarantine,
                metadata.created_at,
                record.legal_basis,
                record.purpose,
                bucket,
                record.object_key,
            )
            # The depositor's grant, in the SAME transaction as the document and its version.
            #
            # Nothing wrote this table. `_LIST_DOCUMENTS` LEFT JOINs it, so a document with no
            # row came back with empty `principals` and `roles_allowed`, and
            # `documents/service.py:list_documents` then dropped it in `filter_results` - the
            # deposit returned 202, the row was in PostgreSQL, and the workspace showed "No
            # documents" with `documents.listed result_count=0 dropped_count=5`. A user could
            # not see the file they had just uploaded. Reproduced live 2026-12-04.
            #
            # In the transaction, not after it, for the same reason the version is: a committed
            # document nobody can read is worse than no document, because it is invisible to its
            # owner and still occupies their quota.
            #
            # Persisted exactly as `store_upload` decided it; see the statement's comment.
            await connection.execute(
                _INSERT_DOCUMENT_ACL,
                record.tenant_id,
                metadata.document_id,
                record.corpus_id,
                record.row.acl.acl_version,
                sorted(record.row.acl.principals),
                sorted(record.row.acl.roles_allowed),
                bool(record.row.acl.rag_enabled),
            )
            await connection.execute(
                _INSERT_VERSION,
                record.tenant_id,
                record.owner_principal,
                record.version.document_id,
                record.version.version_id,
                "ocr_pending" if quarantine == "clean" else "draft",
                _sha256_hex(record.version.content_hash, document_id=metadata.document_id),
                record.byte_size,
                metadata.page_count,
                record.version.created_at,
            )

    async def record_ocr(
        self,
        *,
        filters: Mapping[str, Any],
        state: DocumentState,
        page_count: int | None,
        ir_object_ref: str | None,
        ir_sha256: str | None = None,
        error_code: str | None,
    ) -> None:
        tenant_id = _scoped_tenant(filters)
        document_id = str(filters.get("document_id", ""))
        version_id = filters.get("version_id")
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _RECORD_OCR_DOCUMENT, tenant_id, document_id, state.value, page_count
            )
            _recheck(tenant_id, rows)
            await connection.execute(
                _RECORD_OCR_VERSION,
                tenant_id,
                document_id,
                str(version_id) if version_id else None,
                page_count,
                error_code,
                ir_object_ref,
                _ir_digest_bytes(ir_sha256),
            )

    async def get(self, *, filters: Mapping[str, Any]) -> DocumentRow | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _GET_DOCUMENT,
                tenant_id,
                str(filters.get("document_id", "")),
                filters.get("corpus_id"),
                _state_filter(filters),
            )
        _recheck(tenant_id, rows)
        if not rows:
            return None
        row = _as_document_row(rows[0])
        return DocumentRow(
            acl=await _apply_privacy_flags(row.acl, rights_repository=self._rights_repository),
            metadata=row.metadata,
        )

    async def list(
        self, *, filters: Mapping[str, Any], limit: int, cursor: str | None
    ) -> tuple[Sequence[DocumentRow], str | None]:
        tenant_id = _scoped_tenant(filters)
        start = int(cursor) if cursor and cursor.isdigit() else 0
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _LIST_DOCUMENTS,
                tenant_id,
                filters.get("corpus_id"),
                _state_filter(filters),
                limit + 1,
                start,
            )
        _recheck(tenant_id, rows)
        # One row beyond the page is fetched purely to decide whether a cursor is owed, so an
        # exact multiple of `limit` does not hand out a cursor to an empty next page.
        has_more = len(rows) > limit
        documents = [_as_document_row(row) for row in rows[:limit]]
        documents = [
            DocumentRow(
                acl=await _apply_privacy_flags(row.acl, rights_repository=self._rights_repository),
                metadata=row.metadata,
            )
            for row in documents
        ]
        return documents, (str(start + limit) if has_more else None)

    async def versions(self, *, filters: Mapping[str, Any]) -> Sequence[Any]:
        tenant_id = _scoped_tenant(filters)
        version_id = filters.get("version_id")
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _LIST_VERSIONS,
                tenant_id,
                str(filters.get("document_id", "")),
                str(version_id) if version_id else None,
            )
        _recheck(tenant_id, rows)
        return [
            VersionRecord(
                document_id=row["document_id"],
                version_id=row["version_id"],
                content_hash=row["content_hash"],
                created_at=row["created_at"],
                supersedes=row["supersedes"],
                ir_object_ref=row["ir_object_ref"],
                ir_sha256=row["ir_sha256"],
            )
            for row in rows
        ]


def _state_filter(filters: Mapping[str, Any]) -> str | None:
    state = filters.get("state")
    if state is None:
        return None
    return state.value if isinstance(state, DocumentState) else str(state)


_INSERT_JOB: Final = """
    INSERT INTO jobs (tenant_id, job_id, job_type, state, document_id, idempotency_key,
                      correlation_id, attempts, queued_at)
         VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9)
    ON CONFLICT (tenant_id, job_id) DO NOTHING
"""

# The row stays and only the operator-visible state moves: dropping it would destroy the evidence
# that a command was accepted and never reached the broker.
_MARK_PUBLISH_FAILED: Final = """
    UPDATE jobs
       SET state = 'failed', error_code = 'publish_failed', finished_at = now()
     WHERE tenant_id = $1::uuid
       AND job_id = $2
       AND state = 'queued'
 RETURNING tenant_id::text AS tenant_id
"""

_JOB_READ_COLUMNS: Final = """
           j.tenant_id::text AS tenant_id,
           j.job_id          AS job_id,
           j.job_type        AS job_type,
           j.state           AS state,
           j.attempts        AS attempts,
           j.queued_at       AS queued_at,
           (SELECT r.run_id FROM runs r
             WHERE r.tenant_id = j.tenant_id AND r.job_id = j.job_id
             ORDER BY r.started_at DESC NULLS LAST LIMIT 1) AS run_id
"""

_GET_JOB: Final = f"""
    SELECT {_JOB_READ_COLUMNS} FROM jobs j
     WHERE j.tenant_id = $1::uuid AND j.job_id = $2
"""

# `$4 IS NULL OR ...` rather than two statements: one plan, and the tenant clause cannot be
# detached from the optional one by a later edit. Ordered newest-first, so "the latest run for
# this document" is the first row rather than something the caller has to compute.
_LIST_JOBS: Final = f"""
    SELECT {_JOB_READ_COLUMNS} FROM jobs j
     WHERE j.tenant_id = $1::uuid
       AND ($4::text IS NULL OR j.document_id = $4)
     ORDER BY j.queued_at DESC, j.job_id
     LIMIT $2 OFFSET $3
"""


# The enum and `jobs_state_known` now use the SAME vocabulary, so this is an identity map.
#
# It used to be a translation, and it was stale in both directions after
# `0015_state_vocabulary` moved the database onto the contract's words:
#
#   * `JobState.HELD` was absent entirely. `held` is the state a job takes when the quarantine
#     gate withheld the publish, which is every upload on a stack with no antivirus - so
#     `insert` refused with `job_state_not_representable` and the POST answered 500 AFTER the
#     document row had already been committed. The deposit left a document with no job behind
#     it and the user saw "Erreur interne". Reproduced live 2026-12-04.
#   * `DEAD_LETTERED` still mapped to the pre-0015 spelling `dead_letter`, which the current
#     CHECK rejects - so the one path that was translated would now fail too.
#
# 0015's own docstring said this entry "can go" once the database moved. It did move; this is
# the other half of that change.
#
# Kept as an explicit map rather than `state.value`: `insert` refuses a state that is absent
# here by name, and that guard is the thing that turned a silent constraint violation into a
# typed error in the first place. Listing all seven keeps the guard meaningful while making the
# two vocabularies verifiably identical.
_JOB_STATE_TO_DB: Final = {
    JobState.QUEUED: "queued",
    JobState.HELD: "held",
    JobState.RUNNING: "running",
    JobState.SUCCEEDED: "succeeded",
    JobState.FAILED: "failed",
    JobState.CANCELLED: "cancelled",
    JobState.DEAD_LETTERED: "dead_lettered",
}
_JOB_STATE_FROM_DB: Final = {value: key for key, value in _JOB_STATE_TO_DB.items()}

_JOB_KIND_TO_DB: Final = {
    JobKind.OCR: "ocr",
    JobKind.AGENT: "agent",
    JobKind.EXPORT: "export",
}
_JOB_KIND_FROM_DB: Final = {value: key for key, value in _JOB_KIND_TO_DB.items()}


class PostgresJobRepository:
    """`JobRepository` over `jobs`, mapping the internal record to the public schema on read.

    The write and read sides speak different types and this is where they meet, exactly as in the
    in-memory version: `insert` takes `JobRecord` (which carries `tenant_id`), while `get` and
    `list` return `Job` (which deliberately does not). `jobs.created_by_user_id` is left NULL
    because it is a uuid surrogate and `JobRecord` carries no principal to resolve it from; the
    column is nullable, so this is an absent fact rather than an invented one.

    **Two job values cannot be stored at all, and this refuses rather than approximates them.**
    Found by executing the statement, not by reading either side:

    * `JobState.HELD` has no value in `jobs_state_known`. It is the state a job takes when the
      quarantine gate withheld the publish, and it exists specifically so a withheld job is
      auditable instead of absent. Writing it as `queued` would assert the broker has seen a
      command it has not, so the one state whose whole purpose is an honest audit trail is the one
      the schema cannot hold.
    * `JobKind.PRIVACY` has no value either: the table splits that work into `rights_request` and
      `retention_purge`, and `JobRecord` does not say which, so any translation would be a guess
      that discards the distinction the schema was designed around.

    Both need a decision between the two vocabularies -- an enum change here or a CHECK change in
    `db/migrations` -- and neither is this module's to take unilaterally. Until then an affected
    job fails loudly at the boundary, naming the value and the constraint.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def insert(self, record: JobRecord) -> None:
        kind = _JOB_KIND_TO_DB.get(record.kind)
        state = _JOB_STATE_TO_DB.get(record.state)
        if kind is None:
            raise InternalError(
                "job kind has no value in the jobs_type_known constraint",
                reason_code="job_kind_not_representable",
                job_id=record.job_id,
                kind=record.kind.value,
            )
        if state is None:
            raise InternalError(
                "job state has no value in the jobs_state_known constraint",
                reason_code="job_state_not_representable",
                job_id=record.job_id,
                state=record.state.value,
            )
        async with _tenant_scope(self._pool, str(record.tenant_id)) as connection:
            await connection.execute(
                _INSERT_JOB,
                str(record.tenant_id),
                record.job_id,
                kind,
                state,
                record.document_id,
                # `jobs.idempotency_key` is NOT NULL and the unique index
                # `(tenant_id, job_type, idempotency_key)` is what makes a retried POST collide
                # instead of creating a second job. `JobRecord` carries no key, so the job id is
                # used: it is unique per job, which preserves the NOT NULL and the index without
                # inventing a client key. A retry that must collide is caught one layer up by
                # `idempotency_store`, which is the layer that actually sees the client's key.
                record.job_id,
                str(record.run_id) if record.run_id else record.job_id,
                record.attempt,
                record.created_at,
            )

    async def mark_publish_failed(self, *, tenant_id: str, job_id: str) -> None:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_MARK_PUBLISH_FAILED, tenant_id, job_id)
        _recheck(tenant_id, rows)
        _log.error("job.publish_failed", job_id=job_id, code="publish_failed")

    async def get(self, *, filters: Mapping[str, Any]) -> Job | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_GET_JOB, tenant_id, str(filters.get("job_id", "")))
        _recheck(tenant_id, rows)
        return _job_from_row(rows[0]) if rows else None

    async def list(
        self, *, filters: Mapping[str, Any], limit: int = 50, cursor: str | None = None
    ) -> tuple[Sequence[Job], str | None]:
        tenant_id = _scoped_tenant(filters)
        start = int(cursor) if cursor and cursor.isdigit() else 0
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _LIST_JOBS, tenant_id, limit + 1, start, filters.get("document_id")
            )
        _recheck(tenant_id, rows)
        has_more = len(rows) > limit
        return [_job_from_row(row) for row in rows[:limit]], (
            str(start + limit) if has_more else None
        )


def _job_from_row(row: Mapping[str, Any]) -> Job:
    """A stored row -> the public schema, translating the two vocabularies back.

    `JobKind(row["job_type"])` and `JobState(row["state"])` would raise `ValueError` on any value
    the enum does not carry -- `dead_letter`, `av_scan`, `rights_request`, `retention_purge`,
    `rag_index` -- turning a readable row into a 500 on a route that only wanted to list jobs.
    An unmappable value is reported as a named internal error instead of an enum traceback.
    """
    kind = _JOB_KIND_FROM_DB.get(row["job_type"])
    state = _JOB_STATE_FROM_DB.get(row["state"])
    if kind is None or state is None:
        raise InternalError(
            "stored job uses a vocabulary this build cannot represent",
            reason_code="job_vocabulary_unknown",
            job_id=row["job_id"],
        )
    return Job(
        job_id=row["job_id"],
        kind=kind,
        state=state,
        run_id=row["run_id"],
        attempt=row["attempts"],
        created_at=row["queued_at"],
    )


# `sequence` is assigned by the database and is deliberately NOT in the column list: it is
# `GENERATED ALWAYS AS IDENTITY`, so supplying a value -- even a correctly computed
# `max(sequence) + 1` for the run -- fails outright with "cannot insert a non-DEFAULT value into
# column sequence". Measured against the server; no fake journal can show it.
#
# The consequence is worth stating because it reads like a bug and is not: identity makes the
# sequence monotonic **per table**, not per run, so one run's numbers have gaps where another
# run's events interleave. That is exactly what the in-memory journal did and all the resume
# contract needs -- `since` filters by run and a client only ever compares sequences within one
# run. What identity buys over a per-run `max() + 1` is that two API replicas appending to the
# same run cannot both compute 5: the counter is outside the transaction, so there is no race to
# lose. `expires_at` is likewise generated (7 days from `occurred_at`) and must be omitted too.
_APPEND_EVENT: Final = """
    INSERT INTO agui_event_journal (tenant_id, run_id, event_type, step_code,
                                    progress_ratio, error_code, correlation_id)
         VALUES ($1::uuid, $2, $3, $4, $5::numeric, $6, $7)
      RETURNING sequence
"""

_EVENTS_SINCE: Final = """
    SELECT tenant_id::text        AS tenant_id,
           run_id                 AS run_id,
           sequence               AS sequence,
           event_type             AS event_type,
           step_code              AS step_code,
           progress_ratio         AS progress_ratio,
           error_code             AS error_code,
           correlation_id         AS correlation_id,
           occurred_at            AS occurred_at
      FROM agui_event_journal
     WHERE tenant_id = $1::uuid
       AND run_id = $2
       AND sequence > $3
     ORDER BY sequence
     LIMIT $4
"""


class PostgresEventJournal:
    """`EventJournal` over `agui_event_journal` -- **not** `run_events`.

    The two are different journals and the distinction is load-bearing: `run_events` is the OCR
    worker's progress journal (the api role holds SELECT only on it), while this table matches
    `realtime.events.journal_row` field for field and is the one the resume contract reads.

    The sequence is **assigned by the database**, via an identity column. The in-memory version
    used a process-wide counter, which was adequate only because one process held every event;
    with two replicas both would mint the same number and a resuming client would skip events it
    had never seen. Identity is monotonic per table rather than per run, so a single run's
    sequences have gaps -- which the resume contract tolerates, because `since` filters by run and
    a client only ever compares sequences within one run.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def append(self, row: dict[str, object]) -> int:
        """`journal_row`'s FIELD names onto this table's COLUMN names.

        `realtime.events.journal_row` says plainly that it emits `AguiEvent` field names and that
        "an adapter maps the names onto its columns (`step_id -> step_code`, `emitted_at ->
        occurred_at`, `progress -> progress_ratio`)". This adapter never did the mapping: it read
        `event_type`, `step_code` and `progress_ratio` straight out of a dict that has `event`,
        `step_id` and `progress`.

        Every key therefore missed, and `event_type` defaulted to the empty string, which
        `agui_event_journal_type_known` refuses. So **no AG-UI event had ever been stored** --
        the journal was empty not because nothing emitted, but because every insert failed.
        Invisible until now for a second reason: the OCR path was the first emitter to run, and
        until this session it had no run to emit against.

        The three live-only field names are read with the column name as a fallback, so a caller
        that already speaks columns keeps working.
        """
        tenant_id = _scoped_tenant(row)
        progress = row.get("progress", row.get("progress_ratio"))
        async with _tenant_scope(self._pool, tenant_id) as connection:
            sequence = await connection.fetchval(
                _APPEND_EVENT,
                tenant_id,
                str(row.get("run_id", "")),
                str(row.get("event", row.get("event_type", ""))),
                row.get("step_id", row.get("step_code")),
                None if progress is None else str(progress),
                row.get("error_code"),
                row.get("correlation_id"),
            )
        return int(sequence)

    async def since(
        self, *, tenant_id: str, run_id: str, after: int, limit: int
    ) -> Sequence[dict[str, object]]:
        if not tenant_id:
            raise TenantIsolationError(
                "journal resume built without a tenant scope",
                tenant_id="",
                reason_code="unscoped_query",
            )
        capped = min(limit, MAX_RESUME_EVENTS)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_EVENTS_SINCE, tenant_id, run_id, after, capped)
        _recheck(tenant_id, rows)
        # Back to `AguiEvent` FIELD names, the mirror of `append` above. `ws_router` re-validates
        # every replayed row as an `AguiEvent` before it reaches a client, so a row keyed by
        # column names fails validation and takes the whole stream down with it -- which is what
        # turned `GET /runs/{id}/events` into a 502 the moment the journal held its first row.
        # `emitted_at` is required by the model and was not even selected.
        return [
            {
                "tenant_id": row["tenant_id"],
                "run_id": row["run_id"],
                "sequence": int(row["sequence"]),
                "event": row["event_type"],
                "step_id": row["step_code"],
                "progress": (
                    None if row["progress_ratio"] is None else float(row["progress_ratio"])
                ),
                "error_code": row["error_code"],
                "correlation_id": row["correlation_id"],
                "emitted_at": row["occurred_at"],
            }
            for row in rows
        ]


# `client_key` holds the derived key, which already hashes tenant + subject + route + client key
# (`jobs.idempotency.derive_key`), so `(tenant_id, client_key)` is unique per user and route even
# though the index also names `user_id` and `route`.
_PUT_IDEMPOTENCY: Final = f"""
    INSERT INTO idempotency_records (tenant_id, user_id, route, client_key, request_hash,
                                     response_json, status_code, created_at)
         VALUES ($1::uuid, {_USER_SURROGATE}, $3, $4, decode($5, 'hex'), $6, $7, $8)
    ON CONFLICT (tenant_id, user_id, route, client_key) DO NOTHING
"""

_GET_IDEMPOTENCY: Final = """
    SELECT tenant_id::text                 AS tenant_id,
           route                           AS route,
           client_key                      AS client_key,
           encode(request_hash, 'hex')     AS request_hash,
           response_json                   AS response_json,
           status_code                     AS status_code,
           created_at                      AS created_at
      FROM idempotency_records
     WHERE tenant_id = $1::uuid
       AND client_key = $2
       AND expires_at > now()
"""


class PostgresIdempotencyStore:
    """`IdempotencyStore` over `idempotency_records`. Without it a retried POST creates a second
    job, a second document and a second export, because the first response was never stored
    anywhere a second web worker could find it.

    The 24-hour TTL is the schema's: `expires_at` is a generated column, and the read filters on
    it so an expired record is invisible rather than relying on a sweep having run.

    `response_json` is bounded to 16 KiB by CHECK. The bodies stored here are a `Job` or a
    `DocumentAccepted` -- identifiers, a state, a timestamp -- so the bound is comfortable and is
    deliberately not raised: it is what stops a replay cache from becoming a document store.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def get(self, *, tenant_id: str, key: str) -> IdempotencyRecord | None:
        if not tenant_id:
            raise TenantIsolationError(
                "idempotency read built without a tenant scope",
                tenant_id="",
                reason_code="unscoped_query",
            )
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_GET_IDEMPOTENCY, tenant_id, key)
        _recheck(tenant_id, rows)
        if not rows:
            return None
        row = rows[0]
        return IdempotencyRecord(
            key=row["client_key"],
            tenant_id=row["tenant_id"],
            route=row["route"],
            request_hash=row["request_hash"],
            response_json=row["response_json"],
            status_code=row["status_code"],
            created_at=row["created_at"],
            user_principal=None,
        )

    async def put(self, record: IdempotencyRecord) -> None:
        if not record.user_principal:
            # `idempotency_records.user_id` is NOT NULL and the subject is part of the uniqueness
            # that stops a same-tenant cross-user replay. A record with no principal cannot be
            # stored under one, and guessing would be the defect `derive_key` exists to prevent.
            raise InternalError(
                "idempotency record carries no principal to scope it to",
                reason_code="idempotency_subject_missing",
            )
        async with _tenant_scope(self._pool, record.tenant_id) as connection:
            await connection.execute(
                _PUT_IDEMPOTENCY,
                record.tenant_id,
                record.user_principal,
                record.route,
                record.key,
                record.request_hash,
                record.response_json,
                record.status_code,
                record.created_at,
            )


# The whole check-and-take, in one statement. PostgreSQL evaluates the `WHERE` of the
# `DO UPDATE` while holding the conflicting row's lock, so this is atomic across every replica
# with no advisory lock and no application-side read-then-write.
_CLAIM_RUN: Final = """
    INSERT INTO run_claims (tenant_id, run_id, holder, attempt, lease_expires_at)
         VALUES ($1::uuid, $2, $3, $4, now() + ($5::text || ' seconds')::interval)
    ON CONFLICT (tenant_id, run_id) DO UPDATE
            SET holder = EXCLUDED.holder,
                attempt = EXCLUDED.attempt,
                claimed_at = now(),
                lease_expires_at = EXCLUDED.lease_expires_at
          WHERE run_claims.settled_at IS NULL
            AND (run_claims.lease_expires_at <= now() OR run_claims.holder = EXCLUDED.holder)
      RETURNING holder, (claimed_at = lease_expires_at) AS unused
"""

# Zero rows from the claim is a refusal, and the two refusals the port must report differently
# are split here rather than guessed.
_CLAIM_REFUSAL: Final = """
    SELECT (settled_at IS NOT NULL) AS settled
      FROM run_claims
     WHERE tenant_id = $1::uuid AND run_id = $2
"""

_SETTLE_RUN: Final = """
    INSERT INTO run_claims (tenant_id, run_id, holder, attempt, settled_at,
                            settled_status, failure_code)
         VALUES ($1::uuid, $2, $3, 1, now(), $4, $5)
    ON CONFLICT (tenant_id, run_id) DO UPDATE
            SET settled_at = now(), settled_status = $4, failure_code = $5
"""


# The worker settles in its own vocabulary (`completed`, `awaiting_review`, ...); the column only
# accepts these four (`run_claims_settled_status_known`, migration 0010). Writing the worker's
# value raw failed the CHECK, the settle 500'd, the worker requeued, and a run that had already
# reached `awaiting_review` re-executed ~140 times a second (2026-12-08). The ledger records
# only that the delivery is finished; whether a reviewer is needed lives in `runs.state`.
_SETTLED_STATUS: Final[Mapping[str, str]] = {
    "succeeded": "succeeded",
    "completed": "succeeded",
    "awaiting_review": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "timed_out": "timed_out",
}


def settled_status(status: str) -> str:
    """The `run_claims.settled_status` for a worker's terminal status; a non-terminal one raises.

    `pending` and `running` have no mapping on purpose: settling a run that has not finished
    would make every redelivery a duplicate and drop work nobody completed.
    """
    mapped = _SETTLED_STATUS.get(status)
    if mapped is None:
        raise InternalError(
            "only a finished run can be settled",
            reason_code="settle_status_not_terminal",
            state=status,
        )
    return mapped


class PostgresRunLedger:
    """The run lease as a row, so "exactly one worker executes this run" survives a second replica.

    `InMemoryRunLedger` implemented every rule correctly and all of it was process-local: two API
    replicas would hold two dictionaries, both would grant the same run, and the run would execute
    twice. A process-local lease is not a lease once a second replica exists -- which is why this
    is the one provisional adapter that was *wrong* rather than merely volatile.

    The three outcomes are preserved exactly, because conflating any pair loses a run:

    * **settled** -> `claimed: false`. The consumer acknowledges and drops the delivery, so this
      value may mean only "settled" and nothing else.
    * **a live lease held by someone else** -> `claimed: false, held_by_another: true`, which the
      route turns into `423` and the worker client treats as transient and requeues. Answering a
      plain `false` here would silently discard a live run.
    * **granted** -> `claimed: true`, including for the same holder re-claiming (a redelivery to
      the worker that already owns the run) and for a lease that has expired.
    """

    __slots__ = ("_lease_seconds", "_pool")

    def __init__(self, pool: Any, *, lease_seconds: int = LEASE_SECONDS) -> None:
        self._pool = pool
        self._lease_seconds = lease_seconds

    async def claim(
        self,
        *,
        filters: Mapping[str, Any],
        attempt: int,
        holder: str,
        now: datetime | None = None,
    ) -> ClaimOutcome:
        tenant_id = _scoped_tenant(filters)
        run_id = str(filters.get("run_id", ""))
        async with _tenant_scope(self._pool, tenant_id) as connection:
            granted = await connection.fetchrow(
                _CLAIM_RUN, tenant_id, run_id, holder, attempt, str(self._lease_seconds)
            )
            if granted is not None:
                return ClaimOutcome(claimed=True)
            settled = await connection.fetchval(_CLAIM_REFUSAL, tenant_id, run_id)
        if settled:
            return ClaimOutcome(claimed=False, reason="already_settled")
        return ClaimOutcome(claimed=False, held_by_another=True, reason="lease_held")

    async def finish(
        self, *, filters: Mapping[str, Any], status: str, failure_code: str | None
    ) -> None:
        tenant_id = _scoped_tenant(filters)
        run_id = str(filters.get("run_id", ""))
        # Must satisfy `run_claims_holder_is_service_id`; `svc-api` is the settling plane itself,
        # used when no claim row exists yet (the INSERT branch of the upsert).
        holder = str(filters.get("holder") or "svc-api")
        # `run_claims_failure_has_code` makes the pair exact in both directions:
        # `settled_status = 'failed'` iff `failure_code IS NOT NULL`. Checked here because the
        # database would otherwise refuse the settle, and a refused settle is the dangerous
        # failure: an unsettled run stays claimable, so a redelivery re-executes work that has
        # already finished. Raising names the real problem instead of surfacing a CHECK violation.
        if (status == "failed") != (failure_code is not None):
            raise InternalError(
                "a failed run must carry a failure code, and only a failed run may carry one",
                reason_code="settle_status_code_mismatch",
                run_id=run_id,
                state=status,
            )
        async with _tenant_scope(self._pool, tenant_id) as connection:
            await connection.execute(
                _SETTLE_RUN, tenant_id, run_id, holder, settled_status(status), failure_code
            )
        _log.info("ledger.run_settled", run_id=run_id, state=status, error_code=failure_code)


_RECORD_RUN_DOCUMENT: Final = """
    INSERT INTO run_documents (tenant_id, run_id, document_id)
         VALUES ($1::uuid, $2, $3)
    ON CONFLICT (tenant_id, run_id, document_id) DO NOTHING
"""

_DOCUMENTS_FOR_RUN: Final = """
    SELECT tenant_id::text AS tenant_id, document_id
      FROM run_documents
     WHERE tenant_id = $1::uuid AND run_id = $2
     ORDER BY document_id
"""

_RUNS_FOR_DOCUMENT: Final = """
    SELECT tenant_id::text AS tenant_id, run_id
      FROM run_documents
     WHERE tenant_id = $1::uuid AND document_id = $2
     ORDER BY run_id
"""


class PostgresRunDocuments:
    """Every document a run touches, so the authorisation join can deny on all of them.

    The table exists because a **partial** authorisation set fails OPEN:
    `realtime.authorization._decide` iterates the documents it is handed, so a set missing one
    document authorises against the subset. An empty set denies, which is safe; a partial set
    widens access, which is not.

    Today `create_job` refuses a job naming more than one document, so the set the join returns is
    complete by construction and this table is what makes multi-document runs *possible* rather
    than what makes them *safe*. Whoever lifts that restriction must populate this table in the
    same change: the moment a run may name two documents, an incomplete set here fails open again.

    `MAX_DOCUMENTS_PER_RUN` is enforced in the API plane because a row count cannot be a CHECK.
    """

    __slots__ = ("_pool",)

    # Matches `queues/agent.runs.json`, named in `0011_run_documents` as living here.
    MAX_DOCUMENTS_PER_RUN: Final = 100

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def record(self, *, tenant_id: str, run_id: str, document_ids: Sequence[str]) -> None:
        if not tenant_id:
            raise TenantIsolationError(
                "run document set built without a tenant scope",
                tenant_id="",
                reason_code="unscoped_query",
            )
        if len(document_ids) > self.MAX_DOCUMENTS_PER_RUN:
            raise ValidationFailed(
                "run names more documents than a run may carry",
                field="document_ids",
                limit=self.MAX_DOCUMENTS_PER_RUN,
            )
        async with _tenant_scope(self._pool, tenant_id) as connection:
            for document_id in document_ids:
                # The composite FK to `documents(tenant_id, document_id)` is what refuses a row
                # naming another tenant's document: a cross-tenant entry here would be a direct
                # disclosure, so the database rejects it rather than the application catching it.
                await connection.execute(_RECORD_RUN_DOCUMENT, tenant_id, run_id, document_id)

    async def for_run(self, *, tenant_id: str, run_id: str) -> Sequence[str]:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_DOCUMENTS_FOR_RUN, tenant_id, run_id)
        _recheck(tenant_id, rows)
        return [row["document_id"] for row in rows]

    async def runs_for_document(self, *, tenant_id: str, document_id: str) -> Sequence[str]:
        """Which runs touched this document -- the question an erasure sweep asks, and the reason
        `run_documents_document_idx` exists alongside the run-leading primary key."""
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_RUNS_FOR_DOCUMENT, tenant_id, document_id)
        _recheck(tenant_id, rows)
        return [row["run_id"] for row in rows]


_INSERT_RUN_COMMAND: Final = """
    INSERT INTO run_commands (tenant_id, run_id, job_id, plan_ref, payload, roles, acl_version)
         VALUES ($1::uuid, $2, $3, $4, $5::jsonb, $6::text[], $7)
    ON CONFLICT (tenant_id, run_id) DO NOTHING
      RETURNING tenant_id::text AS tenant_id
"""

_GET_RUN_COMMAND: Final = """
    SELECT tenant_id::text AS tenant_id, payload
      FROM run_commands
     WHERE tenant_id = $1::uuid AND run_id = $2 AND payload IS NOT NULL
"""

# The grounds the upload gate recorded. A document reaches `ready` only with both set
# (`documents.is_processable`), so NULL here means "not processable", never "unknown, allow".
_DOCUMENT_GROUNDS: Final = """
    SELECT tenant_id::text AS tenant_id, legal_basis, purpose
      FROM documents
     WHERE tenant_id = $1::uuid AND document_id = $2
"""


class PostgresRunCommandRepository:
    """`run_commands.payload` (0020): the stored `RunInput` behind `GET /internal/v1/.../command`.

    Replaces `InMemoryRunCommandRepository`, which no code ever wrote: every agent run 404'd at
    its first read and could never start. The payload holds the user's question, so it is read by
    the API only (the worker role lost SELECT in 0020) and never logged.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def insert(
        self,
        *,
        tenant_id: str,
        run_id: str,
        job_id: str,
        plan_ref: str,
        command: Mapping[str, Any],
    ) -> None:
        encoded = json.dumps(dict(command), separators=(",", ":"))
        if len(encoded.encode("utf-8")) > _MAX_RUN_COMMAND_OCTETS:
            # The CHECK would refuse it too; refusing here names the field instead of a 500.
            raise ValidationFailed("run command too large", field="subject")
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _INSERT_RUN_COMMAND,
                tenant_id,
                run_id,
                job_id,
                plan_ref,
                encoded,
                list(command.get("roles") or ()),
                str(command.get("acl_version") or ""),
            )
        _recheck(tenant_id, rows)

    async def get(
        self, *, filters: Mapping[str, Any], plan_ref: str | None = None
    ) -> dict[str, Any] | None:
        tenant_id = _scoped_tenant(filters)
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(
                _GET_RUN_COMMAND, tenant_id, str(filters.get("run_id") or "")
            )
        _recheck(tenant_id, rows)
        return dict(_loads(rows[0]["payload"])) if rows else None

    async def processing_grounds(
        self, *, tenant_id: str, document_id: str
    ) -> tuple[str | None, str | None]:
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_DOCUMENT_GROUNDS, tenant_id, document_id)
        _recheck(tenant_id, rows)
        if not rows:
            return None, None
        return rows[0]["legal_basis"], rows[0]["purpose"]


_MAX_RUN_COMMAND_OCTETS: Final = 16_384

# `llm.modes.ProviderMode` -> the `provider_activations.mode` vocabulary of 0009.
_ACTIVATION_MODE_TO_ROW: Final = {
    "A_local": "local",
    "B_tenant_provider": "external",
    "C_platform_key": "managed",
}
_ACTIVATION_MODE_FROM_ROW: Final = {row: mode for mode, row in _ACTIVATION_MODE_TO_ROW.items()}

_REVOKE_ACTIVATION: Final = """
    UPDATE provider_activations
       SET revoked_at = now()
     WHERE tenant_id = $1::uuid AND provider_id = $2 AND revoked_at IS NULL
 RETURNING tenant_id::text AS tenant_id
"""

_INSERT_ACTIVATION: Final = """
    INSERT INTO provider_activations
           (tenant_id, provider_id, mode, region, external_sensitive_authorised,
            activated_at, endpoint_url, dpa_on_file, displayed_text_hash, retention_days,
            confirmed_by)
         VALUES ($1::uuid, $2, $3, $4, false, COALESCE($5, now()), $6, $7, $8, $9, $10)
      RETURNING tenant_id::text AS tenant_id
"""

_SELECT_ACTIVATIONS: Final = """
    SELECT tenant_id::text AS tenant_id, provider_id, mode, region, external_sensitive_authorised,
           activated_at, endpoint_url, dpa_on_file, displayed_text_hash, retention_days,
           confirmed_by
      FROM provider_activations
     WHERE tenant_id = $1::uuid AND revoked_at IS NULL AND ($2::text IS NULL OR provider_id = $2)
     ORDER BY provider_id
"""


class PostgresProviderRepository:
    """`provider_activations` (0009 + 0020): the tenant's explicit, logged provider activation.

    Replaces `InMemoryProviderRepository`, which lost every activation on restart. A save never
    edits history: it revokes the current row and, for an activation, inserts a new one, so the
    table keeps the record of every authorisation and when it ended. Deactivation is a revoke
    only, and `get` then answers None, which `modes.require_active` refuses.

    `external_sensitive_authorised` is always written false here: 0009 requires a named user id
    and a retention statement reference for it, and this route records neither. Authorising
    Sensitive content to leave is therefore refused, not silently persisted half-attributed.
    """

    __slots__ = ("_pool",)

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def save(self, activation: Activation) -> None:
        tenant_id = activation.tenant_id
        if activation.active and activation.external_sensitive_authorised:
            raise ValidationFailed(
                "authorising Sensitive content needs a recorded retention statement",
                field="external_sensitive_authorised",
            )
        mode = _ACTIVATION_MODE_TO_ROW[activation.mode.value]
        if activation.active and mode != "local" and not (activation.region or "").strip():
            # An external transfer must name its region (`provider_activations_region_required`).
            raise ValidationFailed("a remote provider must name its region", field="region")
        async with _tenant_scope(self._pool, tenant_id) as connection:
            await connection.fetch(_REVOKE_ACTIVATION, tenant_id, activation.provider_id)
            if not activation.active:
                return
            rows = await connection.fetch(
                _INSERT_ACTIVATION,
                tenant_id,
                activation.provider_id,
                mode,
                (activation.region or "").strip(),
                activation.confirmed_at,
                activation.endpoint_url,
                activation.dpa_on_file,
                activation.displayed_text_hash,
                activation.retention_days,
                activation.confirmed_by,
            )
        _recheck(tenant_id, rows)

    async def get(self, *, tenant_id: str, provider_id: str) -> Activation | None:
        rows = await self._select(tenant_id, provider_id)
        return rows[0] if rows else None

    async def list(self, *, tenant_id: str) -> builtins.list[Activation]:
        return await self._select(tenant_id, None)

    async def _select(self, tenant_id: str, provider_id: str | None) -> builtins.list[Activation]:
        _scoped_tenant({"tenant_id": tenant_id})
        async with _tenant_scope(self._pool, tenant_id) as connection:
            rows = await connection.fetch(_SELECT_ACTIVATIONS, tenant_id, provider_id)
        _recheck(tenant_id, rows)
        return [
            Activation(
                provider_id=row["provider_id"],
                tenant_id=row["tenant_id"],
                mode=_ACTIVATION_MODE_FROM_ROW[row["mode"]],  # type: ignore[arg-type]
                endpoint_url=row["endpoint_url"],
                active=True,
                confirmed_by=row["confirmed_by"],
                confirmed_at=row["activated_at"],
                displayed_text_hash=row["displayed_text_hash"],
                dpa_on_file=row["dpa_on_file"],
                external_sensitive_authorised=row["external_sensitive_authorised"],
                region=row["region"] or None,
                retention_days=row["retention_days"],
            )
            for row in rows
        ]


class _Wiring:
    """Attach adapters and remember which of them are still provisional.

    The production guard used to be one refusal at the top of `wire()`, which meant making an
    adapter real changed nothing at all. Recording the flag per adapter makes the refusal shrink
    as adapters become real, and keeps it firing — by name — for everything that has not.
    """

    __slots__ = ("_app", "provisional")

    def __init__(self, app: Any) -> None:
        self._app = app
        self.provisional: list[str] = []

    def register(self, name: str, adapter: Any, *, provisional: bool = False) -> Any:
        setattr(self._app.state, name, adapter)
        if provisional:
            self.provisional.append(name)
        return adapter

    def refuse_if_provisional(self, settings: Settings) -> None:
        if not settings.is_production or not self.provisional:
            return
        raise InternalError(
            "some adapters are still provisional and must not run in production",
            reason_code="provisional_adapters_in_production",
            missing=sorted(self.provisional),
        )


async def wire(app: Any, settings: Settings) -> None:
    """Attach every adapter to `app.state`. Called from the lifespan, before the first request.

    Production refuses any adapter still backed by a dict: shipping an API whose documents live in
    this process would lose a tenant's data on the next restart and report success while doing it.
    The refusal is per adapter now — see `_Wiring` — so the list shrinks as the migrations land.
    """
    wiring = _Wiring(app)

    pool = await open_pool(settings)
    app.state.db_pool = pool
    # The realtime registry is created before the ACL registry so an ACL bump can revoke the
    # sockets that were authorized under the old version. The connection caps and heartbeat
    # intervals come from `Settings`, which validated them at boot.
    realtime_hub = wiring.register(
        "realtime_hub",
        RealtimeHub(
            limits=ConnectionLimits(
                per_user=settings.realtime_max_connections_per_user,
                per_tenant=settings.realtime_max_connections_per_tenant,
                per_process=settings.realtime_max_connections_per_process,
            ),
            ping_interval=float(settings.realtime_ping_interval_seconds),
            idle_timeout=float(settings.realtime_idle_timeout_seconds),
        ),
    )
    wiring.register("tenant_memberships", PostgresTenantMemberships(pool))
    # The registry, not the bare store: `AclVersionSource.current` must return a `str`, and only
    # the registry turns an absent row into `INITIAL_VERSION` and refuses a store that errors.
    # Attaching the store directly makes `resolve_identity` stamp `acl_version=None`, which then
    # fails Pydantic validation deep inside the request instead of at the boundary.
    # The registry, not the bare store: `AclVersionSource.current` must return a `str`, and only
    # the registry turns an absent row into `INITIAL_VERSION` and refuses a store that errors.
    # Attaching the store directly makes `resolve_identity` stamp `acl_version=None`, which then
    # fails validation deep inside the request instead of at the boundary.
    #
    # REAL as of `0008_acl_and_corpus`: `acl_versions` is the per-tenant monotonic counter.
    # This is deliberately not a cosmetic swap. `policy.acl.evaluate` step 4 compares
    # `record.acl_version` against `context.acl_version` by equality and denies on a mismatch, so
    # this registry decides the value every `document_acl.acl_version` row must equal. Getting it
    # wrong is a **silent deny-all**, not a partial outage: every read returns `acl_version_stale`
    # and nothing in a log says the counter is the reason. The in-memory counter reset to absent
    # on every restart, which made `resolve_identity` fall back to `INITIAL_ACL_VERSION` ("0") and
    # silently widened every cached read; it is kept for the suites that run without a server.
    wiring.register(
        "acl_version_registry",
        AclVersionRegistry(
            PostgresAclVersions(pool) if settings.sql_repositories else InMemoryAclVersions(),
            notifier=realtime_hub,
        ),
        provisional=not settings.sql_repositories,
    )

    # --- real adapters -----------------------------------------------------------------------
    publisher = wiring.register(
        "publisher",
        AmqpPublisher(
            settings.rabbitmq_url.resolve(),
            max_queue_length=settings.rabbitmq_max_queue_length,
            message_ttl_ms=settings.rabbitmq_message_ttl_ms,
            dlq_suffix=settings.rabbitmq_dlq_suffix,
            dlq_ttl_ms=settings.rabbitmq_dlq_ttl_ms,
        ),
    )
    depth = wiring.register(
        "queue_depth_probe",
        AmqpQueueDepth(settings.rabbitmq_url.resolve(), settings.broker_backpressure_queue),
    )
    # The assistant meters its OWN queue (ADR 0023): `queue_depth_probe` reads the OCR queue,
    # which says nothing about whether chat replies are keeping up.
    assistant_depth = wiring.register(
        "assistant_queue_depth_probe",
        AmqpQueueDepth(settings.rabbitmq_url.resolve(), ASSISTANT_ROUTE.routing_key),
    )
    fanout = wiring.register("fanout", RedisFanout(settings.redis_url.resolve()))
    # The read side of the same transport. Started by the lifespan, not here: `wire()` is also
    # called by suites that never run one, and a background task created on a loop that ends is a
    # cancelled task, not a subscriber.
    realtime_subscriber = wiring.register(
        "realtime_subscriber",
        RedisFanoutSubscriber(settings.redis_url.resolve(), realtime_hub),
    )
    # `policy.usage.UsageCounterPort`, requested by teammate B in handoff.md: the
    # predicate is theirs, the storage is the composition root's.
    usage = wiring.register("usage_counter", RedisUsageCounter(settings.redis_url.resolve()))
    wiring.register("dns_resolver", system_resolver)
    # `None` here is a configuration, not a gap: no scanner means every upload is quarantined
    # with an operational alert, which is why `core.deps.get_scanner` returns it as-is.
    wiring.register(
        "scanner",
        ClamdScanner(
            settings.antivirus_host,
            settings.antivirus_port,
            connect_timeout_seconds=min(5.0, settings.antivirus_timeout_seconds),
        )
        if settings.antivirus_host
        else None,
    )
    if settings.antivirus_host is None:
        _log.error("composition.no_scanner", reason_code="antivirus_unavailable")
    # The deposit's write path. `None` is NOT a configuration here, unlike the scanner: an upload
    # with nowhere to put the bytes is refused, because a document row whose object was never
    # written is one every downstream reader trusts and nothing can satisfy. Registered
    # `provisional` when absent so `refuse_if_provisional` names it at boot in production,
    # instead of letting the first upload discover it.
    storage_config = S3Config.from_env()
    wiring.register(
        "quarantine_writer",
        S3QuarantineWriter(storage_config) if storage_config is not None else None,
        provisional=storage_config is None,
    )
    if storage_config is None:
        # Variable NAMES only -- never a value, never the endpoint, never a bucket.
        _log.error(
            "composition.no_object_storage",
            reason_code="storage_unavailable",
            env_var=list(missing_storage_env()),
        )
    # The internal-surface peer set, read by `internal_v1._principal`. Absent when unconfigured,
    # which makes `internal_principal` refuse the whole surface.
    app.state.internal_proxies = (
        TrustedProxies(settings.internal_peer_cidrs) if settings.internal_peer_cidrs else None
    )

    # --- the SQL repositories, and the stand-ins that remain ---------------------------------
    # `settings.sql_repositories` selects between them. It defaults to False so the domain and
    # transport suites keep running without a server; production cannot inherit that default,
    # because the stand-ins register `provisional=True` and `refuse_if_provisional` then refuses
    # to boot and names them. Forgetting the flag is a refusal to start, not a silent run on
    # dicts.
    sql = settings.sql_repositories
    rights_repository = wiring.register(
        "rights_repository",
        PostgresRightsRepository(lambda tenant_id: _tenant_scope(pool, tenant_id))
        if sql
        else InMemoryRightsRepository(),
        provisional=not sql,
    )
    wiring.register(
        "document_repository",
        PostgresDocumentRepository(
            pool,
            document_bucket=settings.document_bucket,
            quarantine_bucket=settings.quarantine_bucket,
            rights_repository=rights_repository,
        )
        if sql
        else InMemoryDocumentRepository(),
        provisional=not sql,
    )
    wiring.register(
        "job_repository",
        PostgresJobRepository(pool) if sql else InMemoryJobRepository(),
        provisional=not sql,
    )
    # REAL as of `0016_legal_basis_register`. The comment here used to say the table "does not
    # exist yet", and that stayed true long enough to become the platform's state: an empty
    # in-memory register answered False for every document, so every upload was quarantined with
    # `no_legal_basis` and no operator action could change it. Fail-closed, and permanently shut.
    #
    # The direction is unchanged — an empty TABLE still blocks every upload, and every branch of
    # `resolve_basis` still applies. What is new is only that a tenant can now record a basis and
    # have it honoured, and that a withdrawal takes effect immediately, because the adapter reads
    # per upload instead of holding a snapshot.
    wiring.register(
        "legal_basis_registry",
        PostgresLegalBasisRegistry(lambda tenant_id: _tenant_scope(pool, tenant_id)),
    )
    # REAL as of B's `0008_acl_and_corpus`: `corpus_document_types` exists and
    # `CorpusDocumentTypeRepository` binds `tenant_id` in every statement with RLS beneath it.
    # `_tenant_scope` sets the transaction-local RLS context — the pool stays here, in the root.
    wiring.register(
        "corpus_document_types",
        CorpusDocumentTypeRepository(lambda tenant_id: _tenant_scope(pool, tenant_id)),
    )
    # `agui_event_journal`, NOT `run_events`: the latter is the OCR worker's journal and the api
    # role holds SELECT only on it. The sequence moves from a process-wide counter to a per-run
    # one the database assigns, so two replicas cannot mint the same number for one run.
    wiring.register(
        "event_journal",
        PostgresEventJournal(pool) if sql else InMemoryEventJournal(),
        provisional=not sql,
    )
    wiring.register(
        "idempotency_store",
        PostgresIdempotencyStore(pool) if sql else InMemoryIdempotencyStore(),
        provisional=not sql,
    )
    # REAL as of `0017_run_projection_and_review`. The in-memory stand-in was provisional
    # because `runs` had no review columns; it now has them, and the gap it left was not
    # cosmetic: no run row was written at all, so every `GET /runs/{run_id}` answered 404 one
    # request after the API minted that very id. The stand-in stays in the module for the
    # suites that run without a server.
    wiring.register(
        "run_repository",
        PostgresRunRepository(pool) if sql else InMemoryRunRepository(),
        provisional=not sql,
    )
    # REAL: the `runs -> jobs -> documents` join, with `document_acl` beside it. Its absence
    # refused every subscribe, so the whole realtime surface authorised through a tuple that was
    # always empty. `default_run_access` stays in the module for a stack with no database.
    wiring.register(
        "run_access_provider",
        PostgresRunAccess(pool, rights_repository=rights_repository),
    )
    # REAL as of `0018_run_outputs`. All three were provisional for one reason -- "no
    # `findings`, `run_analyses` or `report_versions` table exists" -- and that absence reached
    # further than the adapters: `/analysis/{document_id}` and `/audit/{run_id}` had nothing to
    # render, an export had no report to render, and an agent's output would not have survived
    # a restart. The tables exist now, with tenant RLS, retention rules and erasure specs.
    #
    # The in-memory versions stay in the module for the suites that run without a server.
    wiring.register(
        "report_repository",
        PostgresReportRepository(pool) if sql else InMemoryReportRepository(),
        provisional=not sql,
    )
    wiring.register(
        "finding_repository",
        PostgresFindingRepository(pool) if sql else InMemoryFindingRepository(),
        provisional=not sql,
    )
    wiring.register(
        "analysis_repository",
        PostgresAnalysisRepository(pool) if sql else InMemoryAnalysisRepository(),
        provisional=not sql,
    )
    # REAL as of `0021_report_version_attribution`: patched and restored versions carry their
    # reviewer, reason and source version in columns, so the editor's decisions survive a restart.
    wiring.register(
        "report_version_repository",
        PostgresReportVersionRepository(pool) if sql else InMemoryReportVersionRepository(),
        provisional=not sql,
    )
    # REAL as of `0020_run_payload_activations`: `POST /jobs` now writes the command
    # inline, and the worker reads it back over /internal/v1. Nothing wrote it before.
    wiring.register(
        "run_command_repository",
        PostgresRunCommandRepository(pool) if sql else InMemoryRunCommandRepository(),
        provisional=not sql,
    )
    # The run ledger: the idempotency boundary for an agent delivery (worker-agent's
    # `RunLedgerPort`). This was the most urgent of the stand-ins because it was the only one that
    # was *wrong* rather than merely volatile: a process-local lease is not a lease once a second
    # API replica exists, since both would grant the same run and it would execute twice.
    # `run_claims` makes check-and-take one statement, atomic across replicas under the row lock.
    wiring.register(
        "run_ledger",
        PostgresRunLedger(pool) if sql else InMemoryRunLedger(),
        provisional=not sql,
    )
    # Every document a run touches, so the authorisation join can deny on all of them. No
    # in-memory counterpart: nothing consumed it before, and a stand-in whose set is incomplete
    # would fail OPEN — `realtime.authorization._decide` authorises against the subset it is
    # handed. Absent is safe here in a way that partial is not.
    # `PostgresRunDocuments` when there is a database; otherwise the bounded stand-in, whose
    # docstring records why a partial index is admissible for a discovery read and would not be
    # for an authorising one. Previously the adapter was simply absent without SQL, which made
    # `GET /documents/{id}/runs` answer 500 `missing_adapter` — a wiring-bug signal for what is
    # actually a deployment that has no index to read.
    wiring.register(
        "run_documents",
        PostgresRunDocuments(pool) if sql else InMemoryRunDocuments(),
        provisional=not sql,
    )
    # REAL as of `0022_export_artifacts`: the export ledger, artefact and requester snapshot. The
    # in-memory store was empty by construction, so every `GET /exports/{id}` answered 404.
    wiring.register(
        "artifact_store",
        PostgresExportStore(pool) if sql else InMemoryExportStore(),
        provisional=not sql,
    )
    # REAL as of `0024_assistant_messages`: chat turns (ADR 0023). The in-memory store is the
    # stand-in for the suites that run without a server, and is provisional like the others.
    from .assistant.repository import InMemoryAssistantMessages, PostgresAssistantMessages

    wiring.register(
        "assistant_repository",
        PostgresAssistantMessages(pool) if sql else InMemoryAssistantMessages(),
        provisional=not sql,
    )
    # REAL as of 0020: an activation survives a restart. The in-memory one lost every activation.
    wiring.register(
        "provider_repository",
        PostgresProviderRepository(pool) if sql else InMemoryProviderRepository(),
        provisional=not sql,
    )
    # Teammate B's key custody (handoff.md B-5), read by `llm/keys.py`, and W5-1 item 3.
    # `select_key_custody()` replaces the hardcoded `RefusingKeyCustody()`: with
    # `DOCAGENT_PROVIDER_KEY_MASTER` unset it returns exactly that backend, so this changes no
    # behaviour today — it adds a REASON an operator can read (`master_key_unavailable`) instead
    # of a refusal with no explanation. No KEK is defaulted or generated here, deliberately.
    custody = select_key_custody()
    wiring.register("provider_key_custody", custody.backend, provisional=True)
    app.state.provider_key_custody_reason = custody.reason_code
    # Provisional only while the catalogue is absent. `load_model_registry` returns an empty
    # registry for an unset path and says so (`llm.registry.empty`); an empty registry offers no
    # model, so flagging it provisional is right. A catalogue that loaded is a real adapter and
    # marking it provisional anyway would keep `/readyz` and the wiring report wrong about what
    # this instance can do.
    model_registry = load_model_registry(settings.model_catalogue_path)
    wiring.register("model_registry", model_registry, provisional=not model_registry.entries)

    # --- erasure and retention (W5-1) ---------------------------------------------------------
    # `pool.acquire` is the `ConnectionSource`: the pool stays in the composition root and
    # `app/privacy/` never sees a DSN or a credential. This turns 7 PostgreSQL policy ids into
    # real erasers and registers `NotProvisionedEraser` for `langgraph.checkpoints`.
    #
    # **`redis_keyspace` and `queue_references` are deliberately not passed.** Both ports need a
    # `count_*` that really counts *after* the delete, and `core.cache.CacheBackend` has
    # `delete_prefix` with no count at all. An adapter whose count returns 0 without looking is
    # the single failure this design cannot detect, so those two stores keep reporting
    # `unverifiable` — which is the true answer — until a counting adapter exists.
    #
    # `qdrant.chunks` is wired only when `QDRANT_URL` is set: delete by tenant + document, then an
    # exact count as the proof. Unset, it stays unwired and reports `unverifiable`, as before.
    # The key is resolved here, so a URL whose key variable is empty refuses to boot.
    #
    # The other stores with no adapter are likewise left alone. `unwired_stores` names them; a
    # stand-in that returned success would close a request on stores nobody erased.
    vector_points = build_qdrant_points(settings)
    erasers = wiring.register(
        "erasers", build_erasers(connection_source=pool.acquire, vector_points=vector_points)
    )
    purgers = wiring.register("purgers", build_purgers(connection_source=pool.acquire))
    # **No purge-run repository, and that is a refusal rather than an omission.**
    # `retention_purge_runs.policy_id` is `NOT NULL` with a composite FK into
    # `retention_policies(tenant_id, policy_id)`, and `purge_job.PurgeRunRecord` carries no
    # `policy_id` — so an adapter here would have to invent one, or write a sweep against a
    # policy row that does not exist. Either way the proof art. 5(1)(e) needs would be a
    # fabrication. `run_purge(repository=None)` still runs and still returns its record; what is
    # missing is the durable row, and it stays missing visibly. Raised as I1-3 in handoff.md.
    app.state.purge_run_repository = None
    # What an operator has to be able to read before believing an erasure report. Each list is a
    # different kind of gap and they are kept apart on purpose: `unwired` needs an adapter,
    # `not_provisioned` needs the store to be built, `unpurged` needs a scheduled sweep.
    app.state.erasure_readiness = {
        "unwired_stores": unwired_stores(erasers),
        "not_provisioned_stores": not_provisioned_stores(),
        "unpurged_stores": unpurged_stores(purgers),
        "purge_run_recording": "unavailable_policy_id_required",
        "provider_key_custody": custody.reason_code,
    }
    _log.info(
        "composition.erasure_wired",
        result_count=len(erasers),
        dropped_count=len(unwired_stores(erasers)),
        reason_code=custody.reason_code,
    )

    wiring.refuse_if_provisional(settings)
    # Workers wait for this service to become healthy. Provision the queues they consume before
    # /readyz's passive back-pressure probe checks the OCR queue.
    await publisher.ensure_topology()

    async def database_probe() -> None:
        await pool.fetchval("SELECT 1")

    async def broker_probe() -> None:
        # Readiness asks the broker the same question back-pressure does, so a broker the API
        # cannot measure makes the instance unready instead of silently refusing every job.
        await depth()

    app.state.readiness_probes = {"database": database_probe, "broker": broker_probe}
    app.state.closeables = [publisher, depth, assistant_depth, fanout, realtime_subscriber, usage]
    if vector_points is not None:
        app.state.closeables.append(vector_points)
    _log.info(
        "composition.wired",
        kind=settings.env,
        result_count=len(wiring.provisional),
        missing=sorted(wiring.provisional),
    )


async def dispose(app: Any) -> None:
    """Release every client and the pool. A lifespan that opened one must close it."""
    for closeable in getattr(app.state, "closeables", ()):
        try:
            await closeable.close()
        except Exception:  # noqa: BLE001 - shutdown must not fail on an already-dead socket
            _log.warn("composition.close_failed", reason_code="close_failed")
    app.state.closeables = []
    pool = getattr(app.state, "db_pool", None)
    if pool is not None:
        await pool.close()
        app.state.db_pool = None


def _as_job(record: JobRecord) -> Job:
    """Internal record -> public schema. `tenant_id` is deliberately not carried across: the
    caller's tenant is already established by the request context, and echoing it would put an
    organisation identifier in a response body that never needs one."""
    return Job(
        job_id=record.job_id,
        kind=record.kind,
        state=record.state,
        run_id=record.run_id,
        attempt=record.attempt,
        created_at=record.created_at,
    )


def _export_key(filters: Mapping[str, Any]) -> tuple[str, str]:
    return str(filters.get("tenant_id", "")), str(filters.get("export_id", ""))


def _cursor_offset(cursor: str | None) -> int:
    """An offset cursor, refused rather than coerced when it is not one.

    A bad cursor silently read as 0 would re-serve page one and look like a client bug. This is
    an offset only because the stand-in has no stable row id to key from; a keyset cursor is owed
    with the real adapter, because an offset shifts under concurrent inserts.
    """
    if cursor is None:
        return 0
    if not cursor.isdigit():
        raise ValidationFailed("cursor is not a valid page cursor", field="cursor")
    return int(cursor)


def _run_key(filters: Mapping[str, Any]) -> tuple[str, str]:
    return str(filters.get("tenant_id", "")), str(filters.get("run_id", ""))


def _matches(keys: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    """Every filter the caller scoped must match. A filter naming an absent key never matches,
    so a missing `tenant_id` column cannot widen a query into another tenant's rows."""
    return all(key in keys and str(keys[key]) == str(value) for key, value in filters.items())


def _as_int(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return -1


__all__ = [
    "AmqpPublisher",
    "AmqpQueueDepth",
    "ClaimOutcome",
    "InMemoryAclVersions",
    "InMemoryAnalysisRepository",
    "InMemoryCorpusDocumentTypes",
    "InMemoryDocumentRepository",
    "InMemoryEventJournal",
    "InMemoryExportStore",
    "InMemoryFindingRepository",
    "InMemoryIdempotencyStore",
    "InMemoryJobRepository",
    "InMemoryProviderRepository",
    "InMemoryReportRepository",
    "InMemoryReportVersionRepository",
    "InMemoryRightsRepository",
    "InMemoryRunCommandRepository",
    "InMemoryRunDocuments",
    "InMemoryRunLedger",
    "InMemoryRunRepository",
    "LoggingPublisher",
    "PostgresAclVersions",
    "PostgresExportStore",
    "PostgresRunAccess",
    "PostgresTenantMemberships",
    "RedisFanout",
    "RedisUsageCounter",
    "default_run_access",
    "dispose",
    "load_model_registry",
    "open_pool",
    "resource_state_of",
    "system_resolver",
    "wire",
]
