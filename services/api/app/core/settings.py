"""Typed settings, validated once at startup. A missing required value aborts; nothing defaults
to something more permissive than the configured state.

Only environment variable NAMES appear here. Values that are secrets stay behind `SecretRef`.
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from ..errors import ValidationFailed
from .secrets import SecretRef

# Secret-bearing settings are references: the env var named by `*_REF` holds the value.
DB_DSN_REF_VAR: Final = "API_DB_DSN_REF"
REDIS_URL_REF_VAR: Final = "API_REDIS_URL_REF"
RABBITMQ_URL_REF_VAR: Final = "API_RABBITMQ_URL_REF"
LLM_KEY_ENCRYPTION_KEY_REF_VAR: Final = "LLM_KEY_ENCRYPTION_KEY_REF"
QDRANT_API_KEY_REF_VAR: Final = "API_QDRANT_API_KEY_REF"
# The collection name becomes a URL path segment, so it is a fixed shape, never free text.
QDRANT_COLLECTION_SHAPE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")

REQUIRED_VARS: Final[tuple[str, ...]] = (
    "API_ENV",
    "API_TRUSTED_PROXY_CIDRS",
    DB_DSN_REF_VAR,
    REDIS_URL_REF_VAR,
    RABBITMQ_URL_REF_VAR,
)


@dataclass(frozen=True, slots=True)
class Settings:
    env: str
    trusted_proxy_cidrs: tuple[str, ...]
    db_dsn: SecretRef
    redis_url: SecretRef
    rabbitmq_url: SecretRef
    llm_key_encryption_key: SecretRef | None = None

    # The service-to-service surface. Empty by default, and empty means `/internal/v1` refuses
    # every request: the worker plane is opt-in, never on because nobody configured it.
    internal_peer_cidrs: tuple[str, ...] = ()
    internal_ocr_service_ids: tuple[str, ...] = ()
    internal_agent_service_ids: tuple[str, ...] = ()
    # The export worker's identities, kept apart from the agent worker's: it may claim, read and
    # settle exports, and nothing else on the internal surface.
    internal_export_service_ids: tuple[str, ...] = ()

    # Antivirus. No host means no scanner, which means every upload stays quarantined — the
    # fail-closed default, chosen rather than inherited.
    antivirus_host: str | None = None
    antivirus_port: int = 3310
    antivirus_timeout_seconds: float = 20.0

    # The queue the back-pressure probe measures. One queue, because `admit()` takes one depth.
    broker_backpressure_queue: str = "ocr.extract"
    # Job-queue topology declared by the API before readiness. The dead-letter path is a property
    # of the *queue* in RabbitMQ: a worker's `nack(requeue=False)` routes to the DLX named here,
    # so omitting these arguments would silently discard every failed delivery instead.
    rabbitmq_max_queue_length: int = 1000
    rabbitmq_message_ttl_ms: int = 3_600_000
    rabbitmq_dlq_suffix: str = ".dlq"
    rabbitmq_dlq_ttl_ms: int = 7 * 24 * 3_600_000
    # A JSON array of `llm.registry.ModelEntry`. Absent means an empty registry: no model is
    # offered for activation until someone has recorded its governance facts.
    model_catalogue_path: str | None = None

    # Qdrant, reached only to erase points. No URL: the store stays unwired, so unverifiable.
    qdrant_url: str | None = None
    qdrant_api_key: SecretRef | None = None
    qdrant_collection: str = "docagent_chunks"
    qdrant_timeout_seconds: float = 10.0

    log_level: str = "INFO"
    log_sampling_rate: float = 1.0

    # VPS budget: bounded web workers and a reduced pool keep >= 1 GB system RAM free.
    web_concurrency: int = 2
    worker_max_requests: int = 1000
    db_pool_size: int = 4
    db_max_overflow: int = 2
    db_statement_timeout_ms: int = 5_000

    # Select the SQL repositories over the in-process stand-ins. Default `False` so the domain and
    # transport suites keep running without a server, and because a default that reached for a
    # database would turn a missing DSN into a startup crash in every test.
    # Production is NOT allowed to inherit the default: the in-memory repositories are registered
    # `provisional=True`, so `composition._Wiring.refuse_if_provisional` refuses to boot a
    # production environment while this is off, naming each one. Forgetting the flag is therefore
    # a refusal to start, never a silent run on dicts.
    sql_repositories: bool = False

    # Where an object lands, recorded on the row as `documents.storage_bucket`. Two buckets, not
    # one, because a quarantined object must not sit in the bucket readers and the OCR worker are
    # pointed at: the separation is what makes "antivirus unavailable -> stays in quarantine"
    # a storage fact rather than a flag someone can flip. Names only; no credential here.
    document_bucket: str = "docagent-documents"
    quarantine_bucket: str = "docagent-quarantine"

    redis_default_ttl_seconds: int = 300
    readiness_timeout_ms: int = 750

    max_file_bytes: int = 25 * 1024 * 1024
    max_pages: int = 300
    max_run_duration_seconds: int = 900
    upload_session_ttl_seconds: int = 7 * 24 * 3600

    queue_backpressure_threshold: int = 500
    llm_default_timeout_seconds: int = 30
    llm_max_retries: int = 2
    llm_max_output_tokens: int = 2048
    llm_allow_private_endpoints: bool = False
    llm_platform_key_enabled: bool = False
    # The NAME of the platform key's secret in the agent worker's environment. Never a value: the
    # API holds no provider key and sends only this name in a run's LLM target.
    llm_platform_key_ref: str = "ANTHROPIC_API_KEY"
    # Which registry task class answers a document question, and the per-run ceilings the worker
    # enforces before every call. Integer micro-USD: no float near a budget.
    llm_analyzer_task_class: str = "fast"
    llm_run_max_tokens: int = 200_000
    llm_run_max_cost_micros: int = 2_000_000

    otlp_endpoint: str | None = None
    breakglass_max_ttl_seconds: int = 3600

    realtime_ping_interval_seconds: int = 20
    realtime_idle_timeout_seconds: int = 120
    realtime_max_connections_per_user: int = 4
    realtime_max_connections_per_tenant: int = 64
    realtime_max_connections_per_process: int = 256

    is_production: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "is_production", self.env.lower() in {"prod", "production"})
        if not self.trusted_proxy_cidrs:
            # No trusted network means no identity may be accepted at all: fail closed.
            raise ValidationFailed(
                "no trusted proxy network configured", setting="API_TRUSTED_PROXY_CIDRS"
            )
        if self.llm_analyzer_task_class not in {"economy", "reasoning", "fast"}:
            raise ValidationFailed("unknown analyzer task class", setting="LLM_ANALYZER_TASK_CLASS")
        if self.llm_run_max_tokens < 1 or self.llm_run_max_cost_micros < 1:
            # A zero ceiling would refuse every call; refusing at boot says why.
            raise ValidationFailed(
                "per-run LLM ceilings must be positive", setting="LLM_RUN_MAX_TOKENS"
            )
        if self.db_pool_size < 1 or self.db_pool_size > 16:
            raise ValidationFailed(
                "database pool size outside the VPS budget", setting="API_DB_POOL_SIZE"
            )
        if self.web_concurrency < 1:
            raise ValidationFailed(
                "web concurrency must be at least 1", setting="API_WEB_CONCURRENCY"
            )
        if self.db_pool_size * self.web_concurrency > 24:
            # Asserted at startup rather than discovered as an OOM under load.
            raise ValidationFailed(
                "pool size x web concurrency exceeds the VPS budget", setting="API_DB_POOL_SIZE"
            )
        if not 0.0 < self.log_sampling_rate <= 1.0:
            raise ValidationFailed(
                "log sampling rate must be in (0, 1]", setting="API_LOG_SAMPLING_RATE"
            )
        if self.redis_default_ttl_seconds < 1 or self.redis_default_ttl_seconds > 3600:
            # Redis is cache-only and the retention table caps it at one hour.
            raise ValidationFailed(
                "redis TTL must be between 1s and 3600s", setting="API_REDIS_DEFAULT_TTL_SECONDS"
            )
        _assert_internal_network_is_separate(self.trusted_proxy_cidrs, self.internal_peer_cidrs)
        _assert_qdrant_is_reachable_safely(self)
        _assert_agent_services_can_hold_a_claim(self.internal_agent_service_ids)
        _assert_agent_services_can_hold_a_claim(self.internal_export_service_ids)
        if set(self.internal_export_service_ids) & set(
            self.internal_agent_service_ids + self.internal_ocr_service_ids
        ):
            # One identity per surface: an id on two allowlists would let one worker act on both.
            raise ValidationFailed(
                "an export service id must not be on another internal allowlist",
                setting="API_INTERNAL_EXPORT_SERVICE_IDS",
            )
        if self.antivirus_timeout_seconds <= 0 or self.antivirus_timeout_seconds > 120:
            raise ValidationFailed(
                "antivirus timeout must be in (0, 120]s", setting="AV_SCANNER_TIMEOUT_SECONDS"
            )
        if self.realtime_ping_interval_seconds < 1:
            raise ValidationFailed(
                "realtime ping interval must be at least 1s", setting="REALTIME_PING_INTERVAL"
            )
        if self.realtime_idle_timeout_seconds <= self.realtime_ping_interval_seconds:
            # A connection closed between two pings would look dead while healthy.
            raise ValidationFailed(
                "realtime idle timeout must exceed the ping interval",
                setting="REALTIME_IDLE_TIMEOUT",
            )
        if (
            min(
                self.realtime_max_connections_per_user,
                self.realtime_max_connections_per_tenant,
                self.realtime_max_connections_per_process,
            )
            < 1
        ):
            raise ValidationFailed(
                "realtime connection caps must be at least 1",
                setting="REALTIME_MAX_CONNECTIONS_PER_USER",
            )
        if self.upload_session_ttl_seconds < 1:
            raise ValidationFailed(
                "upload session TTL must be positive", setting="DOCUMENTS_UPLOAD_SESSION_TTL"
            )
        if self.rabbitmq_max_queue_length < 1:
            raise ValidationFailed(
                "queue length limit must be positive", setting="RABBITMQ_MAX_QUEUE_LENGTH"
            )
        if self.rabbitmq_message_ttl_ms < 1 or self.rabbitmq_dlq_ttl_ms < 1:
            raise ValidationFailed(
                "queue message TTLs must be positive", setting="RABBITMQ_MESSAGE_TTL_MS"
            )
        if not re.fullmatch(r"\.[A-Za-z0-9_-]{1,32}", self.rabbitmq_dlq_suffix):
            # The suffix becomes part of a queue name; a free-form value would let a setting
            # rename a queue into another route's namespace.
            raise ValidationFailed(
                "DLQ suffix must be a dotted queue-name fragment",
                setting="RABBITMQ_DLQ_SUFFIX",
            )


def load_settings(env: dict[str, str] | None = None) -> Settings:
    source = dict(os.environ if env is None else env)
    missing = [name for name in REQUIRED_VARS if not source.get(name)]
    if missing:
        raise ValidationFailed("required settings are missing", missing=sorted(missing))

    return Settings(
        env=source["API_ENV"],
        trusted_proxy_cidrs=_csv(source["API_TRUSTED_PROXY_CIDRS"]),
        db_dsn=SecretRef(source[DB_DSN_REF_VAR]),
        redis_url=SecretRef(source[REDIS_URL_REF_VAR]),
        rabbitmq_url=SecretRef(source[RABBITMQ_URL_REF_VAR]),
        llm_key_encryption_key=(
            SecretRef(source[LLM_KEY_ENCRYPTION_KEY_REF_VAR])
            if source.get(LLM_KEY_ENCRYPTION_KEY_REF_VAR)
            else None
        ),
        log_level=source.get("API_LOG_LEVEL", "INFO").upper(),
        log_sampling_rate=_float(source, "API_LOG_SAMPLING_RATE", 1.0),
        web_concurrency=_int(source, "API_WEB_CONCURRENCY", 2),
        worker_max_requests=_int(source, "API_WORKER_MAX_REQUESTS", 1000),
        db_pool_size=_int(source, "API_DB_POOL_SIZE", 4),
        db_max_overflow=_int(source, "API_DB_MAX_OVERFLOW", 2),
        db_statement_timeout_ms=_int(source, "API_DB_STATEMENT_TIMEOUT_MS", 5_000),
        sql_repositories=_bool(source, "API_SQL_REPOSITORIES", False),
        document_bucket=source.get("S3_BUCKET_DOCUMENTS") or "docagent-documents",
        quarantine_bucket=source.get("S3_BUCKET_QUARANTINE") or "docagent-quarantine",
        redis_default_ttl_seconds=_int(source, "API_REDIS_DEFAULT_TTL_SECONDS", 300),
        readiness_timeout_ms=_int(source, "API_READINESS_TIMEOUT_MS", 750),
        max_file_bytes=_int(source, "DOCUMENTS_MAX_FILE_BYTES", 25 * 1024 * 1024),
        max_pages=_int(source, "DOCUMENTS_MAX_PAGES", 300),
        max_run_duration_seconds=_int(source, "RUNS_MAX_DURATION_SECONDS", 900),
        upload_session_ttl_seconds=_int(source, "DOCUMENTS_UPLOAD_SESSION_TTL", 7 * 24 * 3600),
        queue_backpressure_threshold=_int(source, "QUEUE_BACKPRESSURE_THRESHOLD", 500),
        llm_default_timeout_seconds=_int(source, "LLM_DEFAULT_TIMEOUT_SECONDS", 30),
        llm_max_retries=_int(source, "LLM_MAX_RETRIES", 2),
        llm_max_output_tokens=_int(source, "LLM_MAX_OUTPUT_TOKENS", 2048),
        llm_allow_private_endpoints=_bool(source, "LLM_ALLOW_PRIVATE_ENDPOINTS", False),
        llm_platform_key_enabled=_bool(source, "LLM_PLATFORM_KEY_ENABLED", False),
        llm_platform_key_ref=source.get("LLM_PLATFORM_KEY_REF") or "ANTHROPIC_API_KEY",
        llm_analyzer_task_class=source.get("LLM_ANALYZER_TASK_CLASS") or "fast",
        llm_run_max_tokens=_int(source, "LLM_RUN_MAX_TOKENS", 200_000),
        llm_run_max_cost_micros=_int(source, "LLM_RUN_MAX_COST_MICROS", 2_000_000),
        otlp_endpoint=source.get("API_OTLP_ENDPOINT") or None,
        breakglass_max_ttl_seconds=_int(source, "POLICY_BREAKGLASS_MAX_TTL", 3600),
        realtime_ping_interval_seconds=_int(source, "REALTIME_PING_INTERVAL", 20),
        realtime_idle_timeout_seconds=_int(source, "REALTIME_IDLE_TIMEOUT", 120),
        realtime_max_connections_per_user=_int(source, "REALTIME_MAX_CONNECTIONS_PER_USER", 4),
        realtime_max_connections_per_tenant=_int(source, "REALTIME_MAX_CONNECTIONS_PER_TENANT", 64),
        realtime_max_connections_per_process=_int(
            source, "REALTIME_MAX_CONNECTIONS_PER_PROCESS", 256
        ),
        internal_peer_cidrs=_csv(source.get("API_INTERNAL_PEER_CIDRS", "")),
        internal_ocr_service_ids=_csv(source.get("API_INTERNAL_OCR_SERVICE_IDS", "")),
        internal_agent_service_ids=_csv(source.get("API_INTERNAL_AGENT_SERVICE_IDS", "")),
        internal_export_service_ids=_csv(source.get("API_INTERNAL_EXPORT_SERVICE_IDS", "")),
        antivirus_host=source.get("AV_SCANNER_HOST") or None,
        antivirus_port=_int(source, "AV_SCANNER_PORT", 3310),
        antivirus_timeout_seconds=_float(source, "AV_SCANNER_TIMEOUT_SECONDS", 20.0),
        broker_backpressure_queue=source.get("QUEUE_BACKPRESSURE_QUEUE") or "ocr.extract",
        rabbitmq_max_queue_length=_int(source, "RABBITMQ_MAX_QUEUE_LENGTH", 1000),
        rabbitmq_message_ttl_ms=_int(source, "RABBITMQ_MESSAGE_TTL_MS", 3_600_000),
        rabbitmq_dlq_suffix=source.get("RABBITMQ_DLQ_SUFFIX") or ".dlq",
        rabbitmq_dlq_ttl_ms=_int(source, "RABBITMQ_DLQ_TTL_MS", 7 * 24 * 3_600_000),
        model_catalogue_path=source.get("LLM_MODEL_CATALOGUE_PATH") or None,
        qdrant_url=source.get("QDRANT_URL") or None,
        qdrant_api_key=(
            SecretRef(source[QDRANT_API_KEY_REF_VAR])
            if source.get(QDRANT_API_KEY_REF_VAR)
            else None
        ),
        qdrant_collection=source.get("QDRANT_COLLECTION") or "docagent_chunks",
        qdrant_timeout_seconds=_float(source, "QDRANT_TIMEOUT_SECONDS", 10.0),
    )


def _assert_internal_network_is_separate(
    proxy_cidrs: tuple[str, ...], internal_cidrs: tuple[str, ...]
) -> None:
    """`/internal/v1` must not be reachable from the edge, and that is asserted, not assumed.

    If the worker network overlapped the proxy network, a request arriving through `edge-auth`
    would satisfy the internal peer check and a browser could reach the worker callbacks. The
    overlap is refused at startup rather than discovered as an authorization bug: a route that is
    only unreachable because of a reverse-proxy rule is not an access control.
    """
    if not internal_cidrs:
        return
    try:
        proxies = [ipaddress.ip_network(cidr, strict=False) for cidr in proxy_cidrs]
        internals = [ipaddress.ip_network(cidr, strict=False) for cidr in internal_cidrs]
    except ValueError as exc:
        raise ValidationFailed("not a network", setting="API_INTERNAL_PEER_CIDRS") from exc
    for internal in internals:
        for proxy in proxies:
            if internal.overlaps(proxy):
                raise ValidationFailed(
                    "the internal peer network overlaps the trusted proxy network",
                    setting="API_INTERNAL_PEER_CIDRS",
                )


def _assert_qdrant_is_reachable_safely(settings: Settings) -> None:
    """Refused at boot: a key sent in clear to a non-HTTP scheme, or a URL with no key at all."""
    if settings.qdrant_url is None:
        return
    parts = urlsplit(settings.qdrant_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username:
        # Userinfo is refused too: the key travels by reference, never inside a URL.
        raise ValidationFailed("Qdrant URL must be http(s) with a host", setting="QDRANT_URL")
    if settings.qdrant_api_key is None:
        raise ValidationFailed("Qdrant URL is set without a key", setting=QDRANT_API_KEY_REF_VAR)
    if not QDRANT_COLLECTION_SHAPE.fullmatch(settings.qdrant_collection):
        raise ValidationFailed("not a collection name", setting="QDRANT_COLLECTION")
    if not 0 < settings.qdrant_timeout_seconds <= 60:
        raise ValidationFailed("Qdrant timeout outside (0, 60]s", setting="QDRANT_TIMEOUT_SECONDS")


# `run_claims.holder` in B's migration is CHECKed against this shape, deliberately: a
# pseudonymous user id is then structurally unrepresentable in a column whose retention row
# claims it holds no personal data. `identity._ID_PATTERN` is wider (it accepts `Admin_1`), so an
# agent service id that cannot be a holder has to be refused somewhere — and startup is the only
# place it is cheap. Otherwise the first `POST /runs/{id}/claim` of the deployment fails on a
# database CHECK, which reads as a worker bug.
_CLAIM_HOLDER_SHAPE: Final = re.compile(r"^(worker|svc)-[a-z0-9][a-z0-9-]{0,55}$")


def _assert_agent_services_can_hold_a_claim(service_ids: tuple[str, ...]) -> None:
    for service_id in service_ids:
        if not _CLAIM_HOLDER_SHAPE.match(service_id):
            raise ValidationFailed(
                "an agent service id must be able to hold a run claim",
                setting="API_INTERNAL_AGENT_SERVICE_IDS",
            )


def _csv(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _int(source: dict[str, str], name: str, default: int) -> int:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValidationFailed("setting is not an integer", setting=name) from exc


def _float(source: dict[str, str], name: str, default: float) -> float:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValidationFailed("setting is not a number", setting=name) from exc


def _bool(source: dict[str, str], name: str, default: bool) -> bool:
    raw = source.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


__all__ = ["REQUIRED_VARS", "Settings", "load_settings"]
