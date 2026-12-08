"""Request context, settings validation and secret handling."""

from __future__ import annotations

import pytest
from docagent_shared import Role
from factories import make_context

from app.core.context import bind_context, build_context, current_context, reset_context, with_run
from app.core.identity import ForwardedIdentity
from app.core.secrets import SecretRef, SecretUnavailable
from app.core.settings import REQUIRED_VARS, load_settings
from app.errors import InternalError, ValidationFailed

ENV = {
    "API_ENV": "production",
    "API_TRUSTED_PROXY_CIDRS": "10.20.0.0/24, 2001:db8::/32",
    "API_DB_DSN_REF": "DOCAGENT_DB_DSN",
    "API_REDIS_URL_REF": "DOCAGENT_REDIS_URL",
    "API_RABBITMQ_URL_REF": "DOCAGENT_RABBITMQ_URL",
}


def test_settings_load_from_names_only() -> None:
    settings = load_settings(ENV)
    assert settings.db_dsn.name == "DOCAGENT_DB_DSN"
    assert settings.trusted_proxy_cidrs == ("10.20.0.0/24", "2001:db8::/32")
    assert settings.is_production


@pytest.mark.parametrize("missing", sorted(REQUIRED_VARS))
def test_a_missing_required_setting_aborts_startup(missing: str) -> None:
    env = {key: value for key, value in ENV.items() if key != missing}
    with pytest.raises(ValidationFailed):
        load_settings(env)


def test_pool_size_times_concurrency_is_bounded_for_the_vps() -> None:
    with pytest.raises(ValidationFailed):
        load_settings({**ENV, "API_DB_POOL_SIZE": "8", "API_WEB_CONCURRENCY": "8"})


def test_cache_ttl_cannot_exceed_one_hour() -> None:
    with pytest.raises(ValidationFailed):
        load_settings({**ENV, "API_REDIS_DEFAULT_TTL_SECONDS": "7200"})


def test_a_non_numeric_setting_is_refused_without_echoing_the_value() -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        load_settings({**ENV, "API_DB_POOL_SIZE": "lots"})
    assert "lots" not in str(excinfo.value.details)


QDRANT = {"QDRANT_URL": "https://qdrant.internal:6333", "API_QDRANT_API_KEY_REF": "QDRANT_KEY"}


def test_qdrant_is_off_by_default_and_loads_by_reference_when_set() -> None:
    assert load_settings(ENV).qdrant_url is None
    settings = load_settings({**ENV, **QDRANT})
    assert settings.qdrant_api_key is not None and settings.qdrant_api_key.name == "QDRANT_KEY"
    assert settings.qdrant_collection == "docagent_chunks"
    assert settings.qdrant_timeout_seconds == 10.0


def test_a_qdrant_url_without_a_key_reference_refuses_to_boot() -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        load_settings({**ENV, "QDRANT_URL": "http://qdrant:6333"})
    assert excinfo.value.details == {"setting": "API_QDRANT_API_KEY_REF"}


@pytest.mark.parametrize(
    "url", ["ftp://qdrant:6333", "qdrant:6333", "http://", "http://user:pw@qdrant:6333"]
)
def test_a_qdrant_url_that_is_not_plain_http_is_refused(url: str) -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        load_settings({**ENV, **QDRANT, "QDRANT_URL": url})
    assert excinfo.value.details == {"setting": "QDRANT_URL"}
    assert "pw" not in str(excinfo.value.details)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("QDRANT_COLLECTION", "../collections"),
        ("QDRANT_TIMEOUT_SECONDS", "0"),
        ("QDRANT_TIMEOUT_SECONDS", "600"),
    ],
)
def test_qdrant_collection_and_timeout_are_bounded(name: str, value: str) -> None:
    with pytest.raises(ValidationFailed) as excinfo:
        load_settings({**ENV, **QDRANT, name: value})
    assert excinfo.value.details == {"setting": name}


def test_secret_repr_is_redacted() -> None:
    ref = SecretRef("DOCAGENT_DB_DSN")
    assert "redacted" in repr(ref) and "redacted" in f"{ref}"


def test_secret_resolution_reads_the_environment_by_name() -> None:
    ref = SecretRef("DOCAGENT_DB_DSN")
    assert ref.resolve({"DOCAGENT_DB_DSN": "value"}) == "value"


def test_a_missing_secret_names_the_variable_not_the_value() -> None:
    with pytest.raises(SecretUnavailable) as excinfo:
        SecretRef("DOCAGENT_DB_DSN").resolve({})
    assert excinfo.value.details == {"secret_name": "DOCAGENT_DB_DSN"}


def test_context_is_built_from_the_trusted_identity() -> None:
    identity = ForwardedIdentity(
        tenant_id="tenant-a", roles=frozenset({Role.READER}), acl_version="7", user_id="user-1"
    )
    context = build_context(identity, correlation_id="cid-0123456789abcdef")
    assert context.tenant_id == "tenant-a"
    assert context.run_id == "req-cid-0123456789abcdef"


def test_cache_scope_contains_tenant_user_acl_version_and_corpus() -> None:
    scope = make_context().cache_scope()
    assert scope == "tenant-a:user-1:7:corpus-main"


def test_no_bound_context_is_a_wiring_bug_not_an_unscoped_request() -> None:
    with pytest.raises(InternalError):
        current_context()


def test_bound_context_is_visible_and_resettable() -> None:
    token = bind_context(make_context())
    try:
        assert current_context().tenant_id == "tenant-a"
    finally:
        reset_context(token)
    with pytest.raises(InternalError):
        current_context()


def test_with_run_replaces_only_the_run_id() -> None:
    context = with_run(make_context(), "run-99")
    assert context.run_id == "run-99" and context.tenant_id == "tenant-a"
