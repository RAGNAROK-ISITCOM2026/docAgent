"""Typed settings, validated once at startup. A missing required value aborts; nothing defaults
to something more permissive than the configured state.

Only environment variable NAMES appear here. Values that are secrets stay behind `SecretRef`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Final

from ..errors import ValidationFailed
from .secrets import SecretRef

# Secret-bearing settings are references: the env var named by `*_REF` holds the value.
DB_DSN_REF_VAR: Final = "API_DB_DSN_REF"
REDIS_URL_REF_VAR: Final = "API_REDIS_URL_REF"
RABBITMQ_URL_REF_VAR: Final = "API_RABBITMQ_URL_REF"
LLM_KEY_ENCRYPTION_KEY_REF_VAR: Final = "LLM_KEY_ENCRYPTION_KEY_REF"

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

    log_level: str = "INFO"
    log_sampling_rate: float = 1.0

    # VPS budget: bounded web workers and a reduced pool keep >= 1 GB system RAM free.
    web_concurrency: int = 2
    worker_max_requests: int = 1000
    db_pool_size: int = 4
    db_max_overflow: int = 2
    db_statement_timeout_ms: int = 5_000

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
        otlp_endpoint=source.get("API_OTLP_ENDPOINT") or None,
        breakglass_max_ttl_seconds=_int(source, "POLICY_BREAKGLASS_MAX_TTL", 3600),
        realtime_ping_interval_seconds=_int(source, "REALTIME_PING_INTERVAL", 20),
        realtime_idle_timeout_seconds=_int(source, "REALTIME_IDLE_TIMEOUT", 120),
        realtime_max_connections_per_user=_int(source, "REALTIME_MAX_CONNECTIONS_PER_USER", 4),
        realtime_max_connections_per_tenant=_int(source, "REALTIME_MAX_CONNECTIONS_PER_TENANT", 64),
        realtime_max_connections_per_process=_int(
            source, "REALTIME_MAX_CONNECTIONS_PER_PROCESS", 256
        ),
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
