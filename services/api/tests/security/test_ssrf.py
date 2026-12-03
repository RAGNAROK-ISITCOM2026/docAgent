"""The SSRF corpus for tenant-supplied endpoints.

Everything that is not provably a public HTTPS destination is refused, including the cloud
metadata address `169.254.169.254`, its IPv6 and NAT64 disguises, a DNS answer that points at it,
and a redirect that lands on it.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from app.errors import EndpointRefused
from app.llm.endpoints import (
    MAX_REDIRECTS,
    ValidatedEndpoint,
    reresolve_pinned,
    validate_endpoint,
    validate_redirect,
)

PUBLIC = "93.184.216.34"  # a genuinely global address; 203.0.113.0/24 counts as private


def public_resolver(host: str) -> Sequence[str]:
    return [PUBLIC]


def metadata_resolver(host: str) -> Sequence[str]:
    # The classic rebinding payload: a public-looking name resolving to the metadata service.
    return ["169.254.169.254"]


def empty_resolver(host: str) -> Sequence[str]:
    return []


def test_public_https_endpoint_is_accepted() -> None:
    endpoint = validate_endpoint("https://api.provider.example/v1", resolver=public_resolver)
    assert endpoint.host == "api.provider.example"
    assert endpoint.pinned_addresses == (PUBLIC,)


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254:443/",
        "https://[::ffff:169.254.169.254]/",
        "https://169.254.170.2/v2/credentials",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://metadata/computeMetadata/v1/",
        "https://100.100.100.200/latest/meta-data/",
    ],
)
def test_metadata_endpoints_are_refused(url: str) -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint(url, resolver=public_resolver)


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/v1",
        "https://localhost/v1",
        "https://[::1]/v1",
        "https://10.0.0.5/v1",
        "https://192.168.1.10/v1",
        "https://172.16.0.9/v1",
        "https://0.0.0.0/v1",
        "https://ollama.internal/v1",
        "https://service.cluster.local/v1",
    ],
)
def test_private_loopback_and_internal_hosts_are_refused(url: str) -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint(url, resolver=public_resolver)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.provider.example/v1",
        "ftp://api.provider.example/v1",
        "file:///etc/passwd",
        "gopher://api.provider.example/",
        "redis://api.provider.example:6379",
    ],
)
def test_non_https_schemes_are_refused(url: str) -> None:
    with pytest.raises(EndpointRefused) as excinfo:
        validate_endpoint(url, resolver=public_resolver)
    assert excinfo.value.code == "endpoint_refused"


def test_credentials_in_the_url_are_refused() -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://user:secret@api.provider.example/v1", resolver=public_resolver)


def test_unusual_port_is_refused() -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://api.provider.example:9000/v1", resolver=public_resolver)


def test_dns_answer_pointing_at_metadata_refuses_the_name() -> None:
    with pytest.raises(EndpointRefused) as excinfo:
        validate_endpoint("https://innocent.example/v1", resolver=metadata_resolver)
    assert excinfo.value.details["reason_code"] == "address_not_public"


def test_empty_dns_answer_refuses() -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://innocent.example/v1", resolver=empty_resolver)


def test_redirect_to_metadata_is_refused() -> None:
    origin = validate_endpoint("https://api.provider.example/v1", resolver=public_resolver)
    with pytest.raises(EndpointRefused):
        validate_redirect(
            "https://169.254.169.254/latest/meta-data/",
            origin=origin,
            resolver=public_resolver,
            hops=0,
        )


def test_redirect_chain_is_bounded() -> None:
    origin = validate_endpoint("https://api.provider.example/v1", resolver=public_resolver)
    with pytest.raises(EndpointRefused) as excinfo:
        validate_redirect(
            "https://other.example/v1", origin=origin, resolver=public_resolver, hops=MAX_REDIRECTS
        )
    assert excinfo.value.details["reason_code"] == "too_many_redirects"


def test_relative_redirect_keeps_the_validated_host() -> None:
    origin = validate_endpoint("https://api.provider.example/v1", resolver=public_resolver)
    assert validate_redirect("/v2", origin=origin, resolver=public_resolver, hops=0) == origin


def test_reresolution_refuses_a_widened_answer() -> None:
    endpoint = ValidatedEndpoint(
        url="https://api.provider.example/v1",
        host="api.provider.example",
        port=443,
        pinned_addresses=(PUBLIC,),
    )
    with pytest.raises(EndpointRefused) as excinfo:
        reresolve_pinned(endpoint, resolver=metadata_resolver)
    assert excinfo.value.details["reason_code"] == "dns_rebinding"


def test_reresolution_accepts_the_same_answer() -> None:
    endpoint = validate_endpoint("https://api.provider.example/v1", resolver=public_resolver)
    assert reresolve_pinned(endpoint, resolver=public_resolver) is endpoint


def test_private_endpoint_needs_both_the_flag_and_platform_approval() -> None:
    with pytest.raises(EndpointRefused):
        validate_endpoint("https://10.0.0.5/v1", resolver=public_resolver, allow_private=True)
    allowed = validate_endpoint(
        "https://10.0.0.5/v1",
        resolver=public_resolver,
        allow_private=True,
        platform_admin_approved=True,
    )
    assert allowed.pinned_addresses == ("10.0.0.5",)


def test_refusal_never_echoes_the_url() -> None:
    url = "https://169.254.169.254/latest/meta-data/iam/security-credentials?token=SECRET"
    with pytest.raises(EndpointRefused) as excinfo:
        validate_endpoint(url, resolver=public_resolver)
    rendered = f"{excinfo.value.message}{excinfo.value.details}"
    assert "SECRET" not in rendered and "security-credentials" not in rendered
