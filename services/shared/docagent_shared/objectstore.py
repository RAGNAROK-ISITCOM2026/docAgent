"""SigV4 signing and S3 configuration, shared by every unit that speaks to the object gateway.

The signing is ~40 lines of hmac and the configuration is six environment variables, which is
exactly the size at which a second copy looks cheaper than a shared module and is not. There are
two callers — the API writes a deposit into quarantine, `worker-ocr` reads it back and writes the
Document IR — and the region is the worked example of the drift: it is scoped *into* the
signature, so a unit signing for `us-east-1` against a gateway configured for `local` is refused
with `SignatureDoesNotMatch` on **every** request, reads included. Fixed in one copy, that failure
survives in the other.

No I/O lives here. `sigv4_headers` is pure and takes its clock as an argument, and `S3Config` only
reads a mapping, so this module imports and tests with no HTTP client present — which is what lets
the API keep its HTTP client in an optional extra while the rules stay checkable without it.

The credential is read once into `S3Config.secret_access_key` and goes nowhere else: never a log,
never a URL, never an error message. `log_fields()` deliberately exposes the timeout alone — not
the endpoint host, not a bucket name, never a key.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self
from urllib.parse import quote

ENDPOINT_ENV = "S3_ENDPOINT"
REGION_ENV = "S3_REGION"
QUARANTINE_BUCKET_ENV = "S3_BUCKET_QUARANTINE"
DOCUMENTS_BUCKET_ENV = "S3_BUCKET_DOCUMENTS"
ACCESS_KEY_ENV = "S3_ACCESS_KEY_ID"
SECRET_KEY_ENV = "S3_SECRET_ACCESS_KEY"
TIMEOUT_ENV = "S3_TIMEOUT_SECONDS"

#: The grants without which there is no storage adapter at all. `S3_REGION` is **not** here on
#: purpose: it has a default, and a deployment that omits it gets `DEFAULT_REGION` rather than a
#: startup refusal. That default is also how every request came to be signed for `us-east-1`
#: against a gateway configured for `local`. The examples in `infra/env/` therefore state the
#: requirement, and each adapter maps the gateway's 403 to an *environment* error rather than to a
#: verdict about the key — a misconfiguration must not read as "that object does not exist".
REQUIRED_ENV = (
    ENDPOINT_ENV,
    QUARANTINE_BUCKET_ENV,
    DOCUMENTS_BUCKET_ENV,
    ACCESS_KEY_ENV,
    SECRET_KEY_ENV,
)

DEFAULT_REGION = "us-east-1"
DEFAULT_TIMEOUT_SECONDS = 60.0
ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True, slots=True)
class S3Config:
    """Endpoint, grants and region. `secret_access_key` lives here and nowhere else."""

    endpoint: str
    quarantine_bucket: str
    documents_bucket: str
    access_key_id: str
    secret_access_key: str
    region: str = DEFAULT_REGION
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self | None:
        """Build a configuration, or return None when any required grant is absent.

        None means "no storage adapter", which a composition root turns into a startup refusal.
        It never means "run without storage".
        """
        environ = os.environ if env is None else env
        if missing_storage_env(environ):
            return None
        endpoint = environ[ENDPOINT_ENV].strip().rstrip("/")
        if "://" not in endpoint:
            endpoint = f"https://{endpoint}"
        raw_timeout = environ.get(TIMEOUT_ENV, "").strip()
        try:
            timeout = float(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_SECONDS
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        return cls(
            endpoint=endpoint,
            quarantine_bucket=environ[QUARANTINE_BUCKET_ENV].strip(),
            documents_bucket=environ[DOCUMENTS_BUCKET_ENV].strip(),
            access_key_id=environ[ACCESS_KEY_ENV],
            secret_access_key=environ[SECRET_KEY_ENV],
            region=environ.get(REGION_ENV, "").strip() or DEFAULT_REGION,
            timeout_seconds=timeout if timeout > 0 else DEFAULT_TIMEOUT_SECONDS,
        )

    def log_fields(self) -> dict[str, object]:
        """The timeout only. Not the endpoint host, not a bucket, never a key."""
        return {"duration_seconds": self.timeout_seconds}


def missing_storage_env(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Names of the absent storage variables. Names only — no value is ever reported."""
    environ = os.environ if env is None else env
    return tuple(name for name in REQUIRED_ENV if not environ.get(name, "").strip())


def uri_encode(value: str, *, encode_slash: bool) -> str:
    """RFC 3986 encoding with S3's unreserved set. `/` is a path separator unless asked."""
    return quote(value, safe="-_.~" if encode_slash else "-_.~/")


def _sign_key(secret: str, datestamp: str, region: str) -> bytes:
    key = f"AWS4{secret}".encode()
    for part in (datestamp, region, SERVICE, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


def sigv4_headers(
    *,
    config: S3Config,
    method: str,
    host: str,
    path: str,
    payload_sha256: str,
    extra_headers: Mapping[str, str] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, str]:
    """Signed headers for one request. Pure: no socket, and the clock is injectable so the
    signing can be tested without one.

    `config.region` is folded into the credential scope, so it must match the gateway's own
    configured region. A mismatch is not a partial failure — nothing is authorised.
    """
    moment = now or dt.datetime.now(tz=dt.UTC)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    datestamp = moment.strftime("%Y%m%d")
    signed: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_sha256,
        "x-amz-date": amz_date,
    }
    for name, value in (extra_headers or {}).items():
        signed[name.lower()] = value.strip()
    names = sorted(signed)
    canonical_headers = "".join(f"{name}:{signed[name]}\n" for name in names)
    signed_headers = ";".join(names)
    canonical_request = "\n".join(
        (
            method,
            uri_encode(path, encode_slash=False),
            "",  # none of the operations these callers make uses a query string
            canonical_headers,
            signed_headers,
            payload_sha256,
        )
    )
    scope = f"{datestamp}/{config.region}/{SERVICE}/aws4_request"
    string_to_sign = "\n".join(
        (ALGORITHM, amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest())
    )
    signature = hmac.new(
        _sign_key(config.secret_access_key, datestamp, config.region),
        string_to_sign.encode(),
        hashlib.sha256,
    ).hexdigest()
    headers = {name: signed[name] for name in names if name != "host"}
    headers["Authorization"] = (
        f"{ALGORITHM} Credential={config.access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return headers


__all__ = [
    "ACCESS_KEY_ENV",
    "ALGORITHM",
    "DEFAULT_REGION",
    "DEFAULT_TIMEOUT_SECONDS",
    "DOCUMENTS_BUCKET_ENV",
    "EMPTY_SHA256",
    "ENDPOINT_ENV",
    "QUARANTINE_BUCKET_ENV",
    "REGION_ENV",
    "REQUIRED_ENV",
    "SECRET_KEY_ENV",
    "SERVICE",
    "TIMEOUT_ENV",
    "S3Config",
    "missing_storage_env",
    "sigv4_headers",
    "uri_encode",
]
